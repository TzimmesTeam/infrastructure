"""Small, internal-only API for the IRRBB dashboard."""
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
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import islice
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import uploads
import pg8000.dbapi
import pyarrow.fs as fs
import pyarrow.parquet as pq
from portfolio import REPORT_DATE, REPORT_PROFILES, write_portfolio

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
}
for table in ("accepted_cashflow", "accepted_pv"):
    TABLES["worker_results." + table] = "run_id,batch_id,task_id,deal_id,flow_seq" + (
        ",scenario_code" if table.endswith("pv") else "")
CH = "default.report_payments"
FILES = ["raw", "curated", "quarantine", "curves"]
LIMITS = {p: 10_000_000 for p in REPORT_PROFILES}
# Conservative estimates for concurrent source, report and import storage.
COST = {p: 4096 if p == "million" else 2 << 20 if p in ("dense", "heavy") else 128 << 10
        for p in REPORT_PROFILES}
RESERVE = 8 << 30
lock = threading.Lock()
WRITE_ORIGINS = {"https://curves-dev.faberge-eggs.ru", "http://127.0.0.1:61945"}


def query(sql, *args):
    with closing(pg8000.dbapi.connect(host="postgres", database="control_plane",
                                     user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                                     timeout=15)) as db:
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


def deal_cards(run, ids):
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
        sql = "SELECT generation,run_id FROM cp_report_imports WHERE status='active'"
        args = []
        if run:
            sql += " AND run_id=%s"
            args.append(run)
        _, generations = query(sql, *args)
        owners = {str(uuid.UUID(str(g))): str(r) for g, r in generations}
        ids = ",".join(f"'{g}'" for g in owners)
        where = f" WHERE generation IN ({ids})" if ids else " WHERE 0"
        sql = f"SELECT * FROM default.report_payments{where} ORDER BY generation,ordinal LIMIT {PAGE+1} OFFSET {offset} SETTINGS max_execution_time=10 FORMAT JSONCompact"
        request = Request("http://clickhouse:8123/", data=sql.encode(), headers={
            "X-ClickHouse-User": "reporter", "X-ClickHouse-Key": os.environ.get("REPORT_CH_PASSWORD", "")})
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        grid = page([c["name"] for c in result["meta"]], result["data"])
        if not run and grid["rows"]:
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


def upload(body, run_name, profile):
    if not lock.acquire(False):
        return 409, {"message": "Дождитесь окончания загрузки портфеля."}
    try:
        try:
            content, count = uploads.normalize(body, REPORT_DATE)
        except ValueError as exc:
            return 400, {"message": str(exc)}
        snapshot = "ui-csv-" + uuid.uuid4().hex
        path = f"raw/source=generator/ingest_date={REPORT_DATE}/snapshot_id={snapshot}/portfolio.csv"
        with storage().open_output_stream(path, metadata={"Content-Type": "text/csv"}) as output:
            output.write(content)
        # Data Prep registers this snapshot asynchronously; Control Plane derives this same ID.
        run_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "control-plane/snapshot/" + snapshot))
        return 202, {
            "run_id": run_id, "run_name": run_name or snapshot, "profile": profile,
            "status": "pending", "deals_count_estimate": count, "message": "Файл принят.",
        }
    finally:
        lock.release()


def parse_upload(content_type, body):
    envelope = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + body)
    if not envelope.is_multipart() or envelope.defects:
        raise ValueError
    parts = {}
    for part in envelope.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if (part.get_content_disposition() != "form-data" or name not in ("file", "run_name", "profile")
                or name in parts or part.is_multipart() or part.defects):
            raise ValueError
        parts[name] = part
    file = parts.get("file")
    if not file or not (file.get_filename() or "").lower().endswith(".csv"):
        raise ValueError
    content = file.get_payload(decode=True)
    metadata = []
    for name in ("run_name", "profile"):
        value = parts[name].get_payload(decode=True).decode("utf-8").strip() if name in parts else ""
        if len(value) > 128 or "\0" in value:
            raise ValueError
        metadata.append(value)
    return content, *metadata


def generate(profile, deals):
    if profile not in LIMITS or type(deals) is not int or not 1 <= deals <= LIMITS[profile]:
        raise ValueError
    if shutil.disk_usage("/tmp").free < RESERVE + deals * COST[profile]:
        return 507, {"error": "Недостаточно места для портфеля и отчёта."}
    if not lock.acquire(False):
        return 409, {"error": "Генератор уже работает"}
    try:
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
            if self.headers.get("Origin") not in WRITE_ORIGINS:
                return 403, {"error": "Запуск разрешён только из интерфейса стенда"}
            size = int(self.headers.get("Content-Length", 0))
            content_type = self.headers.get_content_type()
            if url.path == "/api/v1/calculations/import-csv":
                if content_type != "multipart/form-data":
                    return 415, {"message": "Выберите файл CSV."}
                if not 0 < size <= uploads.LIMIT + 65536:
                    return 413, {"message": "Выберите непустой файл до 25 МиБ."}
                content, run_name, profile = parse_upload(self.headers["Content-Type"], self.rfile.read(size))
                if not 0 < len(content) <= uploads.LIMIT:
                    return 413, {"message": "Выберите непустой файл до 25 МиБ."}
                return upload(content, run_name, profile)
            if url.path != "/dashboard/generate":
                return 404, {}
            if content_type != "application/json" or not 0 < size <= 2048:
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
        if url.path == "/dashboard/deals":
            return 200, deal_cards(params.get("run", ""), params.get("ids", ""))
        if url.path == "/dashboard/table":
            return 200, table_page(params.get("name"), params.get("run"), int(params.get("offset", 0)))
        return 404, {}

    def do_GET(self):
        try:
            status, data = self.route()
        except ValueError:
            status, data = 400, {"error": "Проверьте параметры запроса"}
        except Exception:
            logging.exception("Dashboard request failed")
            status, data = 502, {"error": "Ошибка сервиса. Проверьте журнал dashboard."}
        if self.path.split("?", 1)[0] == "/api/v1/calculations/import-csv" and "error" in data:
            data["message"] = data["error"]
        self.send_json(status, data)

    do_POST = do_GET


if __name__ == "__main__":
    fs.initialize_s3()
    ThreadingHTTPServer(("0.0.0.0", 8091), Handler).serve_forever()
