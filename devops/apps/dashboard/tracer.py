"""Reproduce one deal with the instrumented worker and verify against published CF."""
import csv
import io
import json
import os
import subprocess
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


EPOCH = date(1970, 1, 1)
NOTES = {
    "opening": "Долг и накопленные проценты на отчётную дату",
    "interest_accrual": "Начисление процентов за интервал",
    "principal_basis_accrual": "Проценты для расчёта тела платежа, не отдельное списание",
    "subsidy_accrual": "Начисление субсидии за интервал",
    "interest": "Выплата процентов",
    "subsidy": "Выплата субсидии",
    "principal": "Изменение основного долга",
    "prepayment": "Досрочное погашение по текущему остатку",
    "repricing": "Пересмотр ставки, без платежа",
    "subsidy_repricing": "Пересмотр ставки субсидии, без платежа",
    "close": "Закрытие сделки",
}
COLUMNS = """run_id revision deal_id currency scenario step sequence event description from_date date days
day_count denominator year_fraction rate_before rate_after balance_before balance_after balance_end_of_day
accrued principal_basis cash_amount pv annuity_payment prepayment_fraction bucket""".split()


class Mismatch(Exception):
    pass


def iso(day):
    return (EPOCH + timedelta(days=int(day))).isoformat()


def replay(table):
    import pyarrow as pa
    from portfolio import MARKET

    market = json.loads((MARKET / "rates.json").read_text())
    lines = ["1" if os.environ.get("FLOAT_RATE_FORMAT", "all_in") == "all_in" else "0"]
    for code, history in market.items():
        for item in history:
            day = (date.fromisoformat(item["from"]) - EPOCH).days
            lines.append(f"fix {code} {day} {item['value']}")
    if os.environ.get("PREPAYMENT_FILE"):
        model = json.loads(Path(os.environ["PREPAYMENT_FILE"]).read_text())
        for field, kind in [("monthly_rates", "model"), ("mai_account_rates", "account")]:
            for key, value in model.get(field, {}).items():
                lines.append(f"{kind} {key} 0 {value}")
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "deal.arrow")
        with pa.ipc.new_stream(path, table.schema) as writer:
            writer.write_table(table)
        proc = subprocess.run(["/usr/local/bin/deal-trace", path], input="\n".join(lines)+"\n",
                              stdout=subprocess.PIPE, text=True, timeout=30, check=True)
    return proc.stdout.splitlines()


def render(run, revision, deal, scenario, lines, payments):
    published = {p["sequence"]: p for p in payments}
    if not published or len(published) != len(payments):
        raise Mismatch
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=COLUMNS, delimiter=";")
    writer.writeheader()
    convention = ""
    checked = set()
    seen = set()
    for step, line in enumerate(lines, 1):
        kind, *values = line.split()
        if kind == "check":
            seq, amount, closing = values
            p = published.get(seq)
            if not p or float(amount) != float(p["amount"]) or float(closing) != float(p["balance"]):
                raise Mismatch
            checked.add(seq)
            continue
        if kind == "opening":
            day, balance, accrued, code = values
            convention = {"1": "ACT/ACT", "2": "ACT/ACT ISDA", "3": "ACT/365"}[code]
            row = dict(event=kind, date=iso(day), balance_before=balance, balance_after=balance, accrued=accrued)
        elif kind == "interval":
            leg, start, end, balance, rate, denominator, amount = values
            days = int(end)-int(start)
            row = dict(event=leg+"_accrual", from_date=iso(start), date=iso(end), days=days,
                       denominator=denominator, year_fraction=days/float(denominator),
                       balance_before=balance, balance_after=balance, rate_before=rate, rate_after=rate)
            row["principal_basis" if leg == "principal_basis" else "accrued"] = amount
        else:
            seq, event, day, days, before, after, old, new, amount, annuity = values
            p = published.get(seq)
            if not p or (p["deal"], p["date"], p["event"], p["days"], p["scenario"]) != (
                    deal, iso(day), event, days, scenario):
                raise Mismatch
            seen.add(seq)
            row = dict(event=event, sequence=seq, date=p["date"], days=days, rate_before=old,
                       rate_after=new, balance_before=before, balance_after=after,
                       balance_end_of_day=p["balance"], annuity_payment=annuity if float(annuity) else "",
                       cash_amount="0" if "repricing" in event else p["amount"], pv=p["pv"], bucket=p["bucket"])
            if event == "prepayment" and float(before):
                row["prepayment_fraction"] = float(amount)/float(before)
        # Shortest lossless decimal representation for C++ double diagnostics.
        for field in ("balance_before", "balance_after", "accrued", "principal_basis",
                      "rate_before", "rate_after", "annuity_payment"):
            if row.get(field):
                row[field] = repr(float(row[field]))
        writer.writerow(dict(run_id=run, revision=revision, deal_id=deal, scenario=scenario, step=step,
                             currency=payments[0]["currency"], day_count=convention,
                             description=NOTES[row["event"]], **row))
    if checked != set(published) or seen != checked:
        raise Mismatch
    return output.getvalue().encode("utf-8-sig")


def download(run, deal, scenario, table):
    if scenario not in ("base", "parallel_up", "parallel_down", "steepener", "flattener", "short_up", "short_down"):
        raise ValueError
    root = f"http://control-plane:8081/v1/runs/{run}"
    with urlopen(root+"/summary", timeout=10) as response:
        revision = json.load(response).get("revision")
    if not revision:
        raise Mismatch
    params = urlencode(dict(revision=revision, format="csv", deal=deal, scenario=scenario))
    with urlopen(root+"/export?"+params, timeout=90) as response:
        payments = list(csv.DictReader(io.TextIOWrapper(response, encoding="utf-8-sig")))
    return render(run, revision, deal, scenario, replay(table), payments)
