import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from devops.nomad.job import IMAGES


class NomadTest(unittest.TestCase):
    def test_images(self):
        self.assertEqual(set(IMAGES), {"dashboard", "control-plane", "cashflow", "data-prep", "event-bridge"})
        for image in IMAGES.values():
            self.assertRegex(image, r"^ghcr\.io/tzimmesteam/[a-z_-]+:[0-9a-f]{40}$")

    def test_down_only_stops_registered_stack_jobs(self):
        with tempfile.TemporaryDirectory() as home:
            tools = Path(home, "FinTech/tools")
            tools.mkdir(parents=True)
            (tools / "nomad.token").write_text("test")
            cli = tools / "nomad"
            cli.write_text("""#!/bin/sh
if [ "$2" = allocs ]; then echo "[]"; exit; fi
if [ "$2" = status ]; then
    echo '[{"Summary":{"JobID":"ft-store"}},{"Summary":{"JobID":"other"}},{"Summary":{"JobID":"ft-app"}}]'
else
    echo "$@"
fi
""")
            cli.chmod(0o700)
            result = subprocess.check_output(
                ["bash", "devops/nomad/deploy.sh", "down"],
                env={**os.environ, "HOME": home}, text=True,
            )
            self.assertEqual(result.splitlines(), ["job stop -yes ft-app", "job stop -yes ft-store"])

    def test_existing_secrets_survive_restart(self):
        with tempfile.TemporaryDirectory() as home:
            tools = Path(home, "FinTech/tools")
            tools.mkdir(parents=True)
            (tools / "nomad.token").write_text("test")
            cli = tools / "nomad"
            cli.write_text("""#!/bin/sh
[ "$1 $2" = "var list" ] || exit 1
echo '[{"Path":"nomad/jobs/ft-app"},{"Path":"nomad/jobs/ft-store"},{"Path":"nomad/jobs/ft-web"}]'
""")
            cli.chmod(0o700)
            subprocess.run(
                ["bash", "devops/nomad/deploy.sh", "secrets"],
                env={**os.environ, "HOME": home}, check=True,
            )
            self.assertFalse((tools / "ch.key").exists())
