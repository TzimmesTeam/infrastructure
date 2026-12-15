"""Build a dated, offline RUB snapshot from Bank of Russia tables."""
import argparse
import json
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

DEFAULT = Path(__file__).resolve().parents[1] / "devops/apps/market"


def table(name, start, end):
    params = urlencode({"UniDbQuery.Posted": "True", "UniDbQuery.From": start.strftime("%d.%m.%Y"),
                        "UniDbQuery.To": end.strftime("%d.%m.%Y")})
    url = f"https://www.cbr.ru/hd_base/{name}/?{params}"
    with urlopen(url, timeout=40) as response:
        return url, response.read().decode("utf-8")


def parse_curve(html, as_of):
    axis = re.findall(r"<th>([0-9,]+)</th>", html)
    rows = [r for r in html.split("</tr>") if f'>{as_of:%d.%m.%Y}</a>' in r]
    quotes = re.findall(r"<td>([-0-9,]+)</td>", rows[0]) if len(rows) == 1 else []
    if len(axis) < 2 or len(axis) != len(quotes):
        raise ValueError(f"missing or malformed ZCYC for {as_of}")
    return [[float(x.replace(",", ".")), float(y.replace(",", "."))] for x, y in zip(axis, quotes)]


def parse_rates(html, as_of):
    fixes = []
    for day, rate in re.findall(r"<td>(\d\d\.\d\d\.\d{4})</td>\s*<td>([\d,]+)</td>", html):
        dt = datetime.strptime(day, "%d.%m.%Y").date()
        if dt <= as_of:
            fixes.append((dt.isoformat(), round(float(rate.replace(",", ".")) / 100, 8)))
    if not fixes or max(fixes)[0] != as_of.isoformat():
        raise ValueError(f"no key rate published on {as_of}")
    result = []
    for day, value in sorted(fixes):
        if not result or value != result[-1]["value"]:
            result.append({"from": day, "value": value})
    return {"CBKEY1M": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=date.fromisoformat)
    parser.add_argument("output", type=Path)
    parser.add_argument("--template", type=Path, default=DEFAULT / "curve.json")
    args = parser.parse_args()
    config = json.loads(args.template.read_text())
    url, html = table("zcyc_params", args.date, args.date)
    start = args.date.replace(year=args.date.year - 8, month=1, day=1)
    rates_url, history = table("KeyRate", start, args.date)
    config.update(report_date=args.date.isoformat(), source=url, rates_source=rates_url,
                  zcyc_percent=parse_curve(html, args.date))
    rates = parse_rates(history, args.date)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, value in (("rates", rates), ("curve", config)):
        (args.output / (name + ".json")).write_text(json.dumps(value, indent=2) + "\n")


if __name__ == "__main__":
    main()
