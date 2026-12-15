"""Derive reproducible workload profiles from the infrastructure template."""

import json
import os
import re
from datetime import date
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
MARKET = INFRA / "devops/apps" / os.environ.get("MARKET_DIR", "market")
SNAPSHOT = json.loads((MARKET / "curve.json").read_text())
REPORT_DATE = date.fromisoformat(os.environ.get("BASELINE_REPORT_DATE", SNAPSHOT["report_date"])).isoformat()
if REPORT_DATE != SNAPSHOT["report_date"]:
    raise ValueError("portfolio date does not match the market snapshot")
FIXINGS = json.loads((MARKET / "rates.json").read_text())["CBKEY1M"]
if not FIXINGS or any(row["from"] > REPORT_DATE for row in FIXINGS):
    raise ValueError("empty history or future CB fixing")
KEY_RATE = max(FIXINGS, key=lambda row: row["from"])["value"]
DEAL_COUNTS = {"ordinary": 256, "heavy": 1024, "coverage": 1024, "million": 1_000_000}


REPORT_PROFILES = ("million", "ordinary", "heavy", "annuity", "floating", "prepayment", "dense")


def write_portfolio(path, profile, snapshot_id, deals=None):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", snapshot_id):
        raise ValueError(f"invalid snapshot id {snapshot_id!r}")
    if deals is None:
        deals = DEAL_COUNTS[profile]
    if deals < 1:
        raise ValueError("deals must be positive")

    config = (INFRA / "devops/apps/portfolio.yml").read_text()
    fields = {
        "name": f"baseline-{profile}",
        "seed": "20261209",
        "deals": str(deals),
        "workers": "4",
        "report_date": REPORT_DATE,
        "  base_rate": f"{{ min: {KEY_RATE}, max: {KEY_RATE} }}",
        "  ingest_date": REPORT_DATE,
        "  snapshot_id": snapshot_id,
    }
    for field, value in fields.items():
        config, count = re.subn(rf"^{field}: .*$", f"{field}: {value}", config, flags=re.M)
        if count != 1:
            raise ValueError(f"generator example must define {field} once")
    if profile != "coverage":
        # Reference profiles exercise the conventions and rules the legacy kernel supports.
        replacements = {
            "  ACT/360": "0",
            "  30/360": "0",
            "  30E/360": "0",
            "  rgm_without_rules_share": "0",
            "deal_age": "{ min: 0d, max: 5y }",
        }
        for field, value in replacements.items():
            config, count = re.subn(rf"^{field}: .*$", f"{field}: {value}", config, flags=re.M)
            if count != 1:
                raise ValueError(f"generator example must define {field} once")
    if profile == "million":
        # Keep PostgreSQL results and WAL within the budget of a workstation.
        config, count = re.subn(
            r"(?m)^discriminator_mix:\n(?:^  [A-Z]+: [^\n]*\n)+",
            "discriminator_mix:\n  SIMPLE: 1\n", config,
        )
        if count != 1:
            raise ValueError("generator example must define discriminator_mix once")
        for field, value in {
            "  interest_period": "{ ENDDATE: 1 }",
            "  simple_enddate_share": "1",
        }.items():
            config, count = re.subn(rf"^{field}: .*$", f"{field}: {value}", config, flags=re.M)
            if count != 1:
                raise ValueError(f"generator example must define {field} once")
        for section in ("float_rate", "repricing_schedule", "principal_schedule", "subsidy"):
            config, count = re.subn(rf"^{section}:\n  share: .*$", f"{section}:\n  share: 0", config, flags=re.M)
            if count != 1:
                raise ValueError(f"generator example must define {section}.share once")
    if profile in {"annuity", "prepayment", "dense"}:
        config = re.sub(r"(?m)^discriminator_mix:\n(?:^  [A-Z]+: [^\n]*\n)+",
                        "discriminator_mix:\n  ANN: 1\n", config)
    if profile in {"floating", "dense"}:
        config = re.sub(r"(?m)^float_rate:\n  share: .*", "float_rate:\n  share: 1", config)
    if profile == "prepayment":
        config = re.sub(r"(?m)^liabilities: .*", "liabilities: { share: 0 }", config)
        config = re.sub(r"(?m)^  assets:\n(?:    - [^\n]*\n)+",
                        "  assets:\n    - { product: mortgage, behavior_model: PREPAYMENT_MORTGAGE, weight: 1 }\n", config)
    if profile == "dense":
        config = re.sub(r"(?m)^remaining_term:\n(?:^  - [^\n]*\n)+",
                        "remaining_term:\n  - { min: 39y, max: 40y }\n", config)
        config = re.sub(r"(?m)^  (regular_period|repricing_period): .*", r"  \1: { 1M: 1 }", config)
    if profile in {"ordinary", "million", "annuity", "floating", "prepayment"}:
        upper_term = "3m" if profile == "million" else "5y"
        config, count = re.subn(
            r"(?m)^remaining_term:\n(?:^  - [^\n]*\n)+",
            f"remaining_term:\n  - {{ min: 1m, max: {upper_term} }}\n",
            config,
        )
        if count != 1:
            raise ValueError("generator example must define remaining_term once")
    path.write_text(config)
    return deals
