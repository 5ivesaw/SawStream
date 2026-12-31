"""Exercise the public installer without touching the user's environment."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import install


class InstallerTests(unittest.TestCase):
    def test_repair_rolls_back_on_package_error(self):
        with TemporaryDirectory() as tmp, patch.object(install, "ROOT", Path(tmp)):
            old = Path(tmp, "venv")
            old.mkdir()
            (old / "original").touch()

            def fail_after_venv(*args):
                if "venv" in args:
                    old.mkdir()
                    (old / "partial").touch()
                else:
                    raise subprocess.CalledProcessError(1, args)

            with patch.object(install, "run", side_effect=fail_after_venv):
                with self.assertRaises(subprocess.CalledProcessError):
                    install.install(["unused"], repair=True)
            self.assertTrue((old / "original").exists())
            self.assertFalse((old / "partial").exists())

    def test_bad_interpreter_triggers_rebuild(self):
        with TemporaryDirectory() as tmp, patch.object(install, "ROOT", Path(tmp)):
            (Path(tmp) / "venv").mkdir()
            with patch.object(install, "run") as run, patch.object(install, "launchers"):
                install.install(["unused"], repair=False)
            self.assertIn("venv", run.call_args_list[0].args)
            self.assertIn("--doctor", run.call_args_list[-2].args)
            self.assertIn("sawstream.selftest", run.call_args_list[-1].args)
