"""Small, internal-only API for the local Compose dashboard."""
import csv
import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import islice
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import tracer
import pg8000.dbapi
import pyarrow.fs as fs
import pyarrow.parquet as pq
from portfolio import REPORT_DATE, REPORT_PROFILES, SNAPSHOT, write_portfolio

PAGE = 50
# Only constants from this map enter the SQL text.
TABLES = {
    "public.cp_runs": "updated_at DESC,id",
    "public.cp_batches": "run_id,seq,id",
    "public.cp_tasks": "run_id,id",
    "public.cp_accepted_attempts": "run_id,batch_id,task_id",
    "public.cp_reports": "run_id",
    "public.cp_report_imports": "run_id,revision",
    "public.zimmes_schema_migrations": "version",
    "worker_results.completed_attempts": "run_id,batch_id,task_id",
}
for table in ("cashflow", "pv", "accepted_cashflow", "accepted_pv"):
    TABLES["worker_results." + table] = "run_id,batch_id,task_id,deal_id,flow_seq" + (
        ",scenario_code" if table.endswith("pv") else "")
CH = "default.report_payments"
FILES = ["raw", "curated", "quarantine", "curves"]
LIMITS = {p: 10_000_000 for p in REPORT_PROFILES}
# Plan for the whole pipeline including S3, temporary files and ClickHouse.
# Double the compact SIMPLE benchmark estimate for runs beyond 1.5M.
COST = {p: 4096 if p == "million" else 2 << 20 if p in ("dense", "heavy") else 128 << 10
        for p in REPORT_PROFILES}
RESERVE = 30 << 30
lock = threading.Lock()
trace_slots = threading.BoundedSemaphore(2)


def query(sql, *args):
    with closing(pg8000.dbapi.connect(host="postgres", database="control_plane",
                                     user="zimmes_reader", password="zimmes_reader", timeout=15)) as db:
        cursor = db.cursor()
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute(sql, args)
        return [col[0] for col in cursor.description], cursor.fetchall()


def page(columns, rows):
    return dict(columns=columns, rows=rows[:PAGE], more=len(rows) > PAGE)


def storage():
    return fs.S3FileSystem(access_key=os.environ["S3_ACCESS_KEY_ID"],
                         secret_key=os.environ["S3_SECRET_ACCESS_KEY"],
                         endpoint_override=urlsplit(os.environ["S3_ENDPOINT"]).netloc,
                         region=os.environ["S3_REGION"], scheme="http")


DEAL_COLUMNS = ["deal_id", "discriminator", "product", "currency_id", "current_principal_amt",
                "deal_dttm", "maturity_dttm", "rate_type_cd", "interest_rate", "sub_rate_type_cd"]


def deal_cards(run, ids, *, full=False):
    # The same deal number can belong to unrelated portfolios. Only use this run's Parquet.
    wanted = set(ids.split(","))
    if not 1 <= len(wanted) <= PAGE or any(not v.isascii() or not v.isdecimal() or len(v) > 20 for v in wanted):
        raise ValueError
    _, records = query("SELECT body->>'prepared_uri' FROM cp_runs WHERE id=%s", str(uuid.UUID(run)))
    if not records or not (records[0][0] or "").startswith("s3://curated/"):
        return {}
    cards = {}
    with storage().open_input_file(records[0][0][5:]) as stream:
        parquet = pq.ParquetFile(stream)
        index = parquet.schema.names.index("deal_id")
        for group in range(parquet.num_row_groups):
            stats = parquet.metadata.row_group(group).column(index).statistics
            if stats and stats.has_min_max and isinstance(stats.min, int):
                if not any(stats.min <= int(v) <= stats.max for v in wanted):
                    continue
            keys = parquet.read_row_group(group, columns=["deal_id"]).column(0).to_pylist()
            positions = [i for i, key in enumerate(keys) if str(key) in wanted]
            if positions:
                if full:
                    return parquet.read_row_group(group).take([positions[0]])
                data = parquet.read_row_group(group, columns=DEAL_COLUMNS)
                for card in data.take(positions).to_pylist():
                    key = str(card["deal_id"])
                    card["deal_id"] = key
                    cards[key] = card
                    wanted.discard(key)
            if not wanted:
                break
    return cards


def file_page(name, run, offset):
    _, records = query("SELECT body->>'prepared_uri', body->>'curves_uri' FROM cp_runs WHERE id=%s", run)
    if not records:
        raise ValueError
    prepared, curves = records[0]
    uri = curves if name == "curves" else prepared
    if not uri or not uri.startswith("s3://curated/"):
        return page([], [])
    path = uri[5:]
    if name in ("raw", "quarantine"):
        path = name + path[len("curated"):]
    if name == "raw":
        path = path.rsplit("/", 1)[0] + "/portfolio.csv"
    s3 = storage()
    if s3.get_file_info(path).type == fs.FileType.NotFound:
        return page([], [])
    with s3.open_input_file(path) as stream:
        if name == "raw":
            text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
            header = text.readline()
            delim = max(",;\t|", key=header.count)
            rows = csv.reader(text, delimiter=delim)
            return page(next(csv.reader([header], delimiter=delim)), list(islice(rows, offset, offset+PAGE+1)))
        parquet = pq.ParquetFile(stream)
        rows = []
        for i in range(parquet.num_row_groups):
            size = parquet.metadata.row_group(i).num_rows
            if offset >= size:
                offset -= size
                continue
            for batch in parquet.iter_batches(512, row_groups=[i]):
                take = batch.slice(offset, PAGE+1-len(rows))
                rows.extend(zip(*(col.to_pylist() for col in take.columns)))
                offset = max(0, offset-batch.num_rows)
                if len(rows) > PAGE:
                    break
            if len(rows) > PAGE:
                break
        return page(parquet.schema_arrow.names, rows)


def table_page(name, run, offset):
    if not 0 <= offset <= 1000000000:
        raise ValueError
    if run:
        run = str(uuid.UUID(run))
    if name in FILES:
        return file_page(name, run, offset)
    if name == CH:
        where = ""
        if run:
            _, generations = query("SELECT generation FROM cp_report_imports WHERE run_id=%s AND status='active'", run)
            where = " WHERE 0" if not generations else " WHERE generation='%s'" % uuid.UUID(str(generations[0][0]))
        sql = f"SELECT * FROM default.report_payments{where} ORDER BY generation,ordinal LIMIT {PAGE+1} OFFSET {offset} SETTINGS max_execution_time=10 FORMAT JSONCompact"
        request = Request("http://clickhouse:8123/", data=sql.encode(), headers={
            "X-ClickHouse-User": "reporter", "X-ClickHouse-Key": os.environ["REPORT_CH_PASSWORD"]})
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        grid = page([c["name"] for c in result["meta"]], result["data"])
        if not run and grid["rows"]:
            generations = list({row[0] for row in grid["rows"]})
            placeholders = ",".join(["%s"] * len(generations))
            _, matches = query("SELECT generation,run_id FROM cp_report_imports WHERE generation IN (" +
                               placeholders + ")", *generations)
            owners = {str(g): str(r) for g, r in matches}
            grid["columns"].insert(0, "run_id")
            for row in grid["rows"]:
                row.insert(0, owners.get(row[0]))
        return grid
    if name not in TABLES:
        raise ValueError
    args = []
    where = ""
    if run and name != "public.zimmes_schema_migrations":
        where = " WHERE id=%s" if name == "public.cp_runs" else " WHERE run_id=%s"
        args.append(run)
    return page(*query(f"SELECT * FROM {name}{where} ORDER BY {TABLES[name]} LIMIT {PAGE+1} OFFSET %s", *args, offset))


def generate(profile, deals):
    if profile not in LIMITS or type(deals) is not int or not 1 <= deals <= LIMITS[profile]:
        raise ValueError
    if not lock.acquire(False):
        return 409, {"error": "Генератор уже работает"}
    try:
        required = RESERVE + deals * COST[profile]
        free = shutil.disk_usage("/tmp").free
        if free < required:
            return 507, {"error": f"С учётом резерва нужно {required / 2**30:.1f} ГиБ, свободно {free / 2**30:.1f} ГиБ. Уменьшите число сделок."}
        snapshot = f"ui-{profile}-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "portfolio.yml"
            write_portfolio(config, profile, snapshot, deals)
            env = {k: v for k, v in os.environ.items() if k.startswith(("S3_", "GENERATOR_"))}
            subprocess.run(["/usr/local/bin/deals-generator", "-config", str(config)],
                           cwd=tmp, env=env, timeout=3500, check=True, stdout=subprocess.DEVNULL)
        return 202, {"snapshot": snapshot}
    finally:
        lock.release()


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        body = json.dumps(data, default=str, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        url = urlsplit(self.path)
        params = dict((k, v[0]) for k, v in parse_qs(url.query).items())
        if self.command == "POST":
            if (url.path != "/dashboard/generate" or self.headers.get_content_type() != "application/json"
                    or self.headers.get("Origin") != "http://" + self.headers.get("Host", "")):
                return 403, {"error": "Запуск разрешён только из интерфейса стенда"}
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 2048:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict) or not isinstance(body.get("profile"), str):
                raise ValueError
            return generate(body["profile"], body.get("deals"))
        if url.path == "/dashboard/runs":
            snapshot = params.get("snapshot")
            sql = """SELECT id, snapshot_id, body->>'state', body->>'total_deals',
                     body->>'report_dttm', updated_at FROM cp_runs"""
            if snapshot:
                _, rows = query(sql + " WHERE snapshot_id=%s", snapshot)
            else:
                _, rows = query(sql + " ORDER BY updated_at DESC,id")
            return 200, dict(runs=rows, tables=[*TABLES, CH, *FILES], limits=LIMITS, date=REPORT_DATE,
                             storage=dict(free=shutil.disk_usage("/tmp").free, reserve=RESERVE, cost=COST))
        if url.path == "/dashboard/deal_tracer.csv":
            run = str(uuid.UUID(params.get("run", "")))
            deal = params.get("deal", "")
            if not deal.isascii() or not deal.isdecimal():
                raise ValueError
            if not trace_slots.acquire(False):
                return 429, {"error": "Заняты оба процесса трассировки. Повторите позже."}
            try:
                table = deal_cards(run, deal, full=True)
                if not table:
                    return 404, {"error": "Сделка не найдена в принятом портфеле"}
                return 200, tracer.download(run, deal, params.get("scenario", "base"), table)
            except tracer.Mismatch:
                return 409, {"error": "Пересчёт не совпал с опубликованными потоками. Проверьте снимок ставок и версию модели."}
            finally:
                trace_slots.release()
        if url.path == "/dashboard/deals":
            return 200, deal_cards(params.get("run", ""), params.get("ids", ""))
        if url.path == "/dashboard/table":
            return 200, table_page(params.get("name"), params.get("run"), int(params.get("offset", 0)))
        if url.path == "/dashboard/curves":
            with urlopen("http://curves:8090/api/v1/curves", timeout=10) as response:
                rows = pq.read_table(io.BytesIO(response.read())).to_pylist()
            return 200, dict(market=SNAPSHOT, rows=rows)
        return 404, {}

    def do_GET(self):
        try:
            status, data = self.route()
        except ValueError:
            status, data = 400, {"error": "Проверьте параметры запроса"}
        except Exception:
            logging.exception("Dashboard request failed")
            status, data = 502, {"error": "Ошибка сервиса. Проверьте журнал dashboard."}
        if isinstance(data, bytes):
            self.send_response(status)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="deal_tracer.csv"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_json(status, data)

    do_POST = do_GET


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8091), Handler).serve_forever()
