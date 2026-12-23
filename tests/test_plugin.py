"""Ensure marketplace installs can carry the self-contained plugin to either host."""
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PluginTests(unittest.TestCase):
    def test_both_marketplaces_resolve_the_same_plugin(self):
        codex = json.loads((ROOT / '.agents/plugins/marketplace.json').read_text())
        claude = json.loads((ROOT / '.claude-plugin/marketplace.json').read_text())
        self.assertEqual(codex['name'], claude['name'])
        sources = [codex['plugins'][0]['source']['path'], claude['plugins'][0]['source']]
        self.assertEqual(sources[0], sources[1])
        plugin = (ROOT / sources[0]).resolve()
        self.assertTrue(plugin.is_relative_to(ROOT))
        manifests = [json.loads((plugin / p).read_text()) for p in
                     ('plugin.json', '.codex-plugin/plugin.json', '.claude-plugin/plugin.json')]
        self.assertEqual({m['name'] for m in manifests}, {'token-max'})
        self.assertEqual(len({m['version'] for m in manifests}), 1)
        self.assertEqual(claude['plugins'][0]['version'], manifests[0]['version'])

    def test_installed_copy_has_no_checkout_dependencies(self):
        with tempfile.TemporaryDirectory() as temp:
            installed = Path(temp).resolve() / 'token-max'
            shutil.copytree(ROOT / 'plugins/token-max', installed,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            for path in installed.rglob('*'):
                self.assertFalse(path.is_symlink())
            skill = installed / 'skills/token-audit/SKILL.md'
            for target in re.findall(r'\]\(([^)]+)\)', skill.read_text()):
                reference = (skill.parent / target).resolve()
                self.assertTrue(reference.is_relative_to(installed))
                self.assertTrue(reference.is_file(), target)
            self.assertFalse((installed / 'hooks').exists())
            self.assertFalse((installed / '.mcp.json').exists())
            self.assertTrue((installed / 'skills/token-audit/scripts/audit.py').is_file())


class DistributionTests(unittest.TestCase):
    def test_release_zip_runs_outside_checkout(self):
        import os
        import subprocess
        import sys
        import zipfile

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = dict(os.environ, HOME=temp, PRKIT_HOME=str(home / "private"))
            env.pop("PYTHONPATH", None)

            def invoke(script, *args, check=True):
                return subprocess.run([sys.executable, script, *args], env=env, cwd=home,
                                      text=True, capture_output=True, check=check)

            invoke(ROOT / "scripts/package_release.py", home)
            names = {"compact-read", "pr-state", "pr-watch", "review-delta",
                     "merge-coordinator", "session-handoff", "token-audit", "token-focus"}
            links = home / ".gemini/config/skills"
            for client in ("claude", "codex"):
                with zipfile.ZipFile(home / f"token-max-{client}.zip") as archive:
                    archive.extractall(home / client)
                plugin = home / client / "token-max"
                self.assertEqual({p.parent.name for p in (plugin / "skills").glob("*/SKILL.md")}, names)
                result = invoke(plugin / "prkit_cli.py", "read", plugin / "skills/pr-state/SKILL.md",
                                "--start", "2", "--end", "2")
                self.assertIn("name: pr-state", json.loads(result.stdout)["text"])
                installer = plugin / "install_prkit.py"
                invoke(installer)
                invoke(installer)
                cli = home / ".local/bin/prkit"
                version = subprocess.check_output([cli, "--version"], cwd=home, env=env, text=True)
                self.assertIn("Made by swack-tools", version)
                self.assertIn(json.loads((ROOT / "plugins/token-max/plugin.json").read_text())["version"], version)
                self.assertTrue((home / ".local/share/man/man1/prkit.1").is_file())
                self.assertTrue((home / ".local/share/tealdeer/pages/prkit.page.md").is_file())
                invoke(installer, "--remove")
                self.assertFalse(cli.is_symlink())
                self.assertFalse((home / ".local/share/man/man1/prkit.1").is_symlink())
                self.assertFalse((home / ".local/share/tealdeer/pages/prkit.page.md").is_symlink())
                setup = plugin / "antigravity.py"
                invoke(setup)
                invoke(setup)
                self.assertEqual({p.name for p in links.iterdir()}, names)
                for p in links.iterdir():
                    self.assertEqual(p.resolve().parents[1], plugin.resolve())
                invoke(setup, "--remove")
                self.assertFalse(list(links.iterdir()))
                conflict = links / "token-audit"
                conflict.write_text("preserve")
                self.assertNotEqual(invoke(setup, check=False).returncode, 0)
                invoke(setup, "--remove")
                self.assertEqual(list(links.iterdir()), [conflict])
                self.assertEqual(conflict.read_text(), "preserve")
                conflict.unlink()

    def test_antigravity_status_and_repair_from_release_archive(self):
        import os
        import subprocess
        import sys
        import zipfile

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = dict(os.environ, HOME=temp)
            env.pop("PYTHONPATH", None)
            subprocess.run([sys.executable, str(ROOT / "scripts/package_release.py"), temp],
                           env=env, cwd=home, check=True, capture_output=True)
            with zipfile.ZipFile(home / "token-max-codex.zip") as archive:
                archive.extractall(home / "codex")
            plugin = home / "codex/token-max"
            setup = plugin / "antigravity.py"
            links = home / ".gemini/config/skills"

            def invoke(*args, check=True):
                return subprocess.run([sys.executable, str(setup), *args], env=env, cwd=home,
                                      text=True, capture_output=True, check=check)

            initial_status = invoke("--status", check=False)
            self.assertEqual(initial_status.returncode, 1)
            self.assertIn("token-audit: missing", initial_status.stdout)
            self.assertFalse(links.exists())

            invoke()
            unrelated = links / "custom-user-skill"
            unrelated.mkdir()
            (unrelated / "SKILL.md").write_text("keep")
            (links / "token-audit").unlink()
            stale_checkout = home / "old-checkout/pr-state"
            stale_checkout.mkdir(parents=True)
            (links / "pr-state").unlink()
            (links / "pr-state").symlink_to(stale_checkout)

            degraded = invoke("--status", check=False)
            self.assertEqual(degraded.returncode, 1)
            self.assertIn("token-audit: missing", degraded.stdout)
            self.assertIn(f"pr-state: mismatched -> {stale_checkout}", degraded.stdout)

            conflict_dir = links / "token-focus"
            conflict_dir.unlink()
            conflict_dir.mkdir()
            (conflict_dir / "marker").write_text("real-dir")
            failed_repair = invoke("--repair", check=False)
            self.assertNotEqual(failed_repair.returncode, 0)
            self.assertFalse((links / "token-audit").exists())
            self.assertEqual((links / "pr-state").readlink(), stale_checkout)
            self.assertTrue((conflict_dir / "marker").is_file())

            (conflict_dir / "marker").unlink()
            conflict_dir.rmdir()
            invoke("--repair")
            repaired = invoke("--status", check=False)
            self.assertEqual(repaired.returncode, 0)
            self.assertIn("token-audit: ok", repaired.stdout)
            self.assertEqual((links / "pr-state").resolve(), (plugin / "skills/pr-state").resolve())
            self.assertEqual((unrelated / "SKILL.md").read_text(), "keep")
