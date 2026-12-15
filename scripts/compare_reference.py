"""Compare restricted semicolon CSV exports, printing only aggregate diagnostics."""
import argparse
import csv
import hashlib
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / "tests/reference/manifest.json"
EVENT = ("deal_id", "date", "event_type")


def diagnostic(path, portfolio):
    pins = json.loads(MANIFEST.read_text())["diagnostic"]
    for source, name in [(path, "MAI-check.csv"), (portfolio, "mai-input.csv")]:
        if hashlib.sha256(source.read_bytes()).hexdigest() != pins[name]:
            raise ValueError(f"unrecognized revision: {name}")
    rows = read(path)
    deals = {item["deal_id"]: item for item in read(portfolio)}
    reference = [row for row in rows if row["Эталон"]]
    missing = {row["Сделка"] for row in reference} - deals.keys()
    prepayments = [row for row in reference if row["Тип"] == "prepayment"]
    unconfigured = sum(not deals[row["Сделка"]]["behavior_model_cd"]
                       for row in prepayments if row["Сделка"] in deals)
    print("Diagnostic only:", dict(Counter(row["Сверка"] for row in rows)))
    print(f"Inputs: {len(deals)}, reference events: {len(reference)}, missing deals: {len(missing)}")
    print(f"Prepayments: {len(prepayments)}, missing model code: {unconfigured}")


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";", strict=True)
        fields = reader.fieldnames
        if not fields or not all(fields) or len(set(fields)) != len(fields):
            raise ValueError("invalid or duplicate headers")
        rows = list(reader)
        if not rows or any(None in row or None in row.values() for row in rows):
            raise ValueError("empty file or malformed row")
        return rows


def indexed(rows, keys):
    counts = Counter()
    result = {}
    for row in rows:
        key = tuple(row[name] for name in keys)
        if not all(key):
            raise ValueError("empty identity")
        counts[key] += 1
        result[key + (counts[key],)] = row
    return result


def equivalent(left, right):
    if not left or not right:
        return left == right
    try:
        expected = Decimal(left.replace(",", "."))
        actual = Decimal(right.replace(",", "."))
    except ArithmeticError:
        return left == right
    return expected.is_finite() and actual.is_finite() and expected == actual


def compare(expected, actual, keys=EVENT):
    errors = Counter()
    for field in expected[0].keys() ^ actual[0].keys():
        errors["unmatched column: " + field] += 1
    reference = indexed(expected, keys)
    observed = indexed(actual, keys)
    for key in reference.keys() - observed.keys():
        errors["missing"] += 1
    for key in observed.keys() - reference.keys():
        errors["duplicate" if key[:-1] + (1,) in reference else "unexpected"] += 1
    if ([key for key in reference if key in observed] !=
            [key for key in observed if key in reference]):
        errors["order"] += 1
    for key in reference.keys() & observed.keys():
        for name, value in reference[key].items():
            if name in observed[key] and not equivalent(value, observed[key][name]):
                errors["different: " + name] += 1
    return errors


def release(root, actual):
    pins = json.loads(MANIFEST.read_text())["release"]
    for name, digest in pins.items():
        if not digest or hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError("missing approval or hash mismatch: " + name)
    deals = read(root / "mai-input.csv")
    events = read(root / "mai-events.csv")
    identifiers = {row["deal_id"] for row in deals}
    if (len(deals) != 60 or len(identifiers) != 60 or len(events) != 3069
            or {row["deal_id"] for row in events} != identifiers):
        raise ValueError("incomplete MAI coverage")
    errors = compare(events, read(actual / "mai-events.csv"))
    values = read(root / "excel-values.csv")
    errors.update(compare(values, read(actual / "excel-values.csv"), ("scenario", "bucket")))
    print(dict(errors))
    return bool(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--actual", type=Path)
    parser.add_argument("--diagnostic", type=Path)
    parser.add_argument("--portfolio", type=Path)
    args = parser.parse_args()
    if args.diagnostic and args.portfolio:
        diagnostic(args.diagnostic, args.portfolio)
    elif args.release and args.actual and args.release.resolve() != args.actual.resolve():
        try:
            raise SystemExit(release(args.release, args.actual))
        except (ValueError, KeyError, OSError, csv.Error) as error:
            parser.error(str(error))
    else:
        parser.error("provide separate reference and actual directories")
