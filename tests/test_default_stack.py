import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from scripts.stack_images import SOURCES

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI required")
class DefaultStack(unittest.TestCase):
    def test_isolated_deployment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copyfile(ROOT / "docker-compose.yml", root / "docker-compose.yml")
            shutil.copytree(ROOT / "devops/apps", root / "devops/apps")
            env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
            password = ["python3", str(ROOT / "scripts/stack_password.py")]
            for _ in range(2):
                subprocess.run(password, env=env, cwd=root, check=True)
            secret = root / ".env"
            self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
            self.assertEqual(secret.read_text().count("REPORT_CH_PASSWORD="), 1)
            raw = subprocess.check_output(["docker", "compose", "--profile", "tools",
                                           "config", "--format", "json"], env=env, cwd=root)
            services = json.loads(raw)["services"]
            for name, (_, revision, _, _) in SOURCES.items():
                self.assertTrue(services[name]["image"].endswith(":" + revision[:7]), name)
            for name in ("clickhouse", "report-ui"):
                self.assertFalse(services[name].get("profiles"))
            self.assertFalse(services["report-ui"].get("volumes"))
            cp = services["control-plane"]
            self.assertEqual(cp["deploy"]["replicas"], 5)
            self.assertEqual(cp["environment"]["NATIVE_S3"], "true")
            self.assertEqual(cp["environment"]["REPORT_CH_URL"], "http://clickhouse:8123")
            key = services["clickhouse"]["environment"]["CLICKHOUSE_PASSWORD"]
            self.assertTrue(key and key == cp["environment"]["REPORT_CH_PASSWORD"])
            self.assertEqual(services["data-prep"]["environment"]["PREP_MAI_SOURCE_CD"], "PORT_RISKS")
            worker = services["cashflow"]
            self.assertEqual(worker["deploy"]["replicas"], 4)
            self.assertEqual(worker["environment"]["WORKER_THREADS"], "2")
            self.assertEqual(worker["environment"]["WORKER_MAX_ACTIVE"], "1")
