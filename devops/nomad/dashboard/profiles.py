"""Freeze the shared generator presets at image build time."""
from pathlib import Path
from portfolio import REPORT_DATE, REPORT_PROFILES, write_portfolio

Path("profiles").mkdir(exist_ok=True)
for profile in REPORT_PROFILES:
    path = Path("profiles", profile + ".yml")
    write_portfolio(path, profile, "snapshot-placeholder", 1)
    text = path.read_text().replace("snapshot-placeholder", "@SNAPSHOT@")
    text = text.replace("\ndeals: 1\n", "\ndeals: @DEALS@\n")
    for key in ("report_date", "  ingest_date"):
        text = text.replace(f"\n{key}: {REPORT_DATE}\n", f"\n{key}: @DATE@\n")
    assert text.count("@DATE@") == 2 and "@DEALS@" in text and "@SNAPSHOT@" in text
    path.write_text(text)
