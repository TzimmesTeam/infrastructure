"""Check the frozen single-deal workbook against the separate 100-unit factors."""
import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

from compare_reference import MANIFEST


def sheet(path, name, number):
    pins = json.loads(MANIFEST.read_text())["diagnostic"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != pins[name]:
        raise ValueError(f"unrecognized revision: {name}")
    with ZipFile(path) as book:
        strings = ["".join(item.itertext()) for item in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        xml = ET.fromstring(book.read(f"xl/worksheets/sheet{number}.xml"))
        cells = {}
        for cell in xml.iterfind(".//{*}c"):
            value = cell.findtext("{*}v")
            if value:
                cells[cell.get("r")] = strings[int(value)] if cell.get("t") == "s" else value
        return cells


def reconcile(deal, factors):
    totals = []
    for column, source, target in [("J", "8", "K353"), ("L", "9", "M353")]:
        rates = {factors[key + "2"]: Decimal(factors[key + source]) / 100
                 for key in "BCDEFGHIJKLMNOPQRST"}
        if len(rates) != 19:
            raise ValueError("incomplete bucket set")
        total = Decimal(0)
        for row in range(19, 353):
            value = Decimal(deal[f"G{row}"]) * rates[deal[f"I{row}"]]
            if abs(value - Decimal(deal[f"{column}{row}"])) > Decimal("1e-8"):
                raise ValueError(f"PV mismatch at {column}{row}")
            total += value
        if abs(total - Decimal(deal[target])) > Decimal("1e-7"):
            raise ValueError(f"total mismatch at {target}")
        totals.append(total)
    base, stress = totals
    if abs(stress - base - Decimal(deal["N353"])) > Decimal("1e-7"):
        raise ValueError("dNPV mismatch")
    return base, stress, stress - base


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analytics", type=Path)
    parser.add_argument("factors", type=Path)
    args = parser.parse_args()
    print("Diagnostic only: base, stress, dNPV", *reconcile(
        sheet(args.analytics, "analytics.xlsx", 5), sheet(args.factors, "factors.xlsx", 1)))
