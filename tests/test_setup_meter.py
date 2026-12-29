"""Tests for updating an existing local meter installation safely."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SETUP_PATH = ROOT / "plugins/token-max/meter/setup_meter.py"


def load_setup():
    spec = importlib.util.spec_from_file_location("setup_meter_test", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SetupMeterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.base = self.home / ".local/share/token-max-meter"
        self.bin = self.home / ".local/bin"
        self.app = self.home / "Applications/Token Max.app"
        self.agents = self.home / "Library/LaunchAgents"
        self.py = self.base / ".venv/bin/python"
        self.setup = load_setup()
        self.setup.HOME = self.home
        self.setup.BASE = self.base
        self.setup.BIN = self.bin
        self.setup.APP = self.app
        self.setup.AGENTS = self.agents
        self.setup.PY = self.py

    def seed_existing_install(self):
        self.base.mkdir(parents=True)
        (self.base / ".venv/bin").mkdir(parents=True)
        self.py.write_text("#!/bin/sh\n")
        (self.base / "cache").mkdir()
        (self.base / "cache/sentinel").write_text("keep-cache")
        (self.base / "counts.db").write_bytes(b"sqlite-history-sentinel")
        (self.base / "counts.db-wal").write_bytes(b"wal-sentinel")
        (self.base / "MenuBar").mkdir()
        (self.base / "prkit").mkdir()
        (self.base / "prkit/stale.py").write_text("old")
        self.app.mkdir(parents=True)
        for name, _ in self.setup.METER_FILES:
            (self.base / name).write_text("stale")
        (self.base / "focus.py").write_text("stale")
        (self.base / "plugin.json").write_text("stale")
        for name, _ in self.setup.MENUBAR_FILES:
            (self.base / "MenuBar" / name).write_text("stale")
        self.bin.mkdir(parents=True)
        for name, script in self.setup.TOOLS.items():
            tool = self.bin / name
            tool.write_text(self.setup._wrapper_script(script))
            tool.chmod(0o700)

    def test_update_requires_existing_prepared_install(self):
        with self.assertRaises(SystemExit) as ctx:
            self.setup.update()
        self.assertIn("Run prepare first", str(ctx.exception))

    def test_prepare_still_refuses_existing_destination(self):
        self.base.mkdir(parents=True)
        with self.assertRaises(SystemExit) as ctx:
            self.setup.prepare()
        self.assertIn("Already exists", str(ctx.exception))

    def test_update_refreshes_files_and_preserves_history_and_venv(self):
        self.seed_existing_install()
        calls = []
        probe_ok = unittest.mock.Mock(returncode=0)
        with (
            patch.object(self.setup.subprocess, "run", return_value=probe_ok),
            patch.object(self.setup, "run", side_effect=lambda *a, **k: calls.append(a)),
            patch.object(self.setup, "loaded", return_value=False),
        ):
            self.setup.update()

        self.assertEqual((self.base / "counts.db").read_bytes(), b"sqlite-history-sentinel")
        self.assertEqual((self.base / "counts.db-wal").read_bytes(), b"wal-sentinel")
        self.assertEqual((self.base / "cache/sentinel").read_text(), "keep-cache")
        self.assertFalse((self.base / "prkit/stale.py").exists())
        self.assertTrue((self.base / "prkit/__init__.py").is_file())
        self.assertEqual(
            (self.base / "README.md").read_text(),
            (self.setup.SRC / "README.md").read_text(),
        )
        self.assertEqual(
            (self.base / "MenuBar/main.swift").read_text(),
            (self.setup.SRC / "MenuBar/main.swift").read_text(),
        )
        self.assertEqual(
            (self.base / "focus.py").read_text(),
            (self.setup.SRC.parent / "skills/token-focus/scripts/focus.py").read_text(),
        )
        for script in ("focus_work.py", "focus_signals.py", "focus_recovery.py", "focus_monitor.py"):
            self.assertEqual((self.base / script).read_bytes(),
                             (self.setup.SRC.parent / "skills/token-focus/scripts" / script).read_bytes())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], ("/bin/zsh", self.base / "MenuBar/build.sh"))
        self.assertEqual(calls[1][0], self.py)

    def test_update_refuses_symlinks_and_unmanaged_wrappers_without_writes(self):
        scenarios = [
            "symlink_readme",
            "symlink_prkit",
            "symlink_app",
            "symlink_app_contents",
            "symlink_app_macos",
            "symlink_app_info_plist",
            "symlink_menubar_tokenmax",
            "symlink_wrapper",
            "custom_wrapper",
            "custom_plist",
        ]
        for case in scenarios:
            with self.subTest(case=case):
                case_home = self.home / case
                self.setup.HOME = case_home
                self.setup.BASE = case_home / ".local/share/token-max-meter"
                self.setup.BIN = case_home / ".local/bin"
                self.setup.APP = case_home / "Applications/Token Max.app"
                self.setup.AGENTS = case_home / "Library/LaunchAgents"
                self.setup.PY = self.setup.BASE / ".venv/bin/python"
                self.base, self.bin, self.app, self.agents, self.py = (
                    self.setup.BASE, self.setup.BIN, self.setup.APP, self.setup.AGENTS, self.setup.PY
                )
                self.seed_existing_install()
                outside = case_home / "outside"
                outside.write_text("do-not-touch")

                if case == "symlink_readme":
                    (self.base / "README.md").unlink()
                    (self.base / "README.md").symlink_to(outside)
                elif case == "symlink_prkit":
                    (self.base / "prkit/stale.py").unlink()
                    (self.base / "prkit").rmdir()
                    (self.base / "prkit").symlink_to(outside)
                elif case == "symlink_app":
                    self.app.rmdir()
                    self.app.symlink_to(outside)
                elif case == "symlink_app_contents":
                    (self.app / "Contents").symlink_to(outside)
                elif case == "symlink_app_macos":
                    (self.app / "Contents").mkdir()
                    (self.app / "Contents/MacOS").symlink_to(outside)
                elif case == "symlink_app_info_plist":
                    (self.app / "Contents").mkdir()
                    (self.app / "Contents/Info.plist").symlink_to(outside)
                elif case == "symlink_menubar_tokenmax":
                    (self.base / "MenuBar/TokenMax").symlink_to(outside)
                elif case == "symlink_wrapper":
                    (self.bin / "tm-focus").unlink()
                    (self.bin / "tm-focus").symlink_to(outside)
                elif case == "custom_wrapper":
                    (self.bin / "tm-focus").write_text("#!/bin/sh\necho custom\n")
                elif case == "custom_plist":
                    self.agents.mkdir(parents=True)
                    (self.agents / "local.token-max.meter.plist").write_text("custom")

                with patch.object(self.setup, "run") as mock_run:
                    with self.assertRaises(SystemExit):
                        self.setup.update()
                mock_run.assert_not_called()
                self.assertEqual((self.base / "meter.py").read_text(), "stale")
                self.assertEqual(outside.read_text(), "do-not-touch")

    def test_update_installs_tiktoken_when_missing_and_restarts_loaded_menubar(self):
        self.seed_existing_install()
        (self.bin / "tm-prkit").unlink()
        calls = []
        probe_fail = unittest.mock.Mock(returncode=1)

        def fake_loaded(_domain, label):
            return label == self.setup.LABELS[1]

        with (
            patch.object(self.setup.subprocess, "run", return_value=probe_fail),
            patch.object(self.setup, "run", side_effect=lambda *a, **k: calls.append(a)),
            patch.object(self.setup, "loaded", side_effect=fake_loaded),
        ):
            self.setup.update()

        self.assertTrue((self.bin / "tm-prkit").is_file())
        self.assertEqual(calls[0][:4], (self.py, "-m", "pip", "install"))
        self.assertEqual(calls[1][0], self.py)
        self.assertEqual(calls[2], ("/bin/zsh", self.base / "MenuBar/build.sh"))
        self.assertEqual(calls[3][0], self.py)
        self.assertEqual(calls[4], ("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/local.token-max.menubar"))


if __name__ == "__main__":
    unittest.main()
