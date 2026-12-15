"""Generate one private ClickHouse password per deployment, preserving existing settings."""
import os
import secrets
import subprocess
from pathlib import Path


def ensure_password():
    config = subprocess.check_output(["docker", "compose", "config", "--environment"], text=True)
    for line in config.splitlines():
        if line.startswith("REPORT_CH_PASSWORD="):
            if line.split("=", 1)[1]:
                return
            raise SystemExit("REPORT_CH_PASSWORD cannot be empty")
    path = Path(".env")
    flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "a") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write("\nREPORT_CH_PASSWORD=" + secrets.token_hex(32) + "\n")


if __name__ == "__main__":
    ensure_password()
