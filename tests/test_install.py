import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, HOME=self.temp.name, XDG_DATA_HOME=str(self.root / 'data'))

    def run_install(self, *args):
        self.assertTrue((ROOT / 'scripts/install.py').exists(), 'installer is missing')
        return subprocess.run([sys.executable, str(ROOT / 'scripts/install.py'),
                              '--skills-dir', str(self.root / 'skills'),
                              '--codex-home', str(self.root / 'codex'), *args],
                              env=self.env, capture_output=True, text=True)

    def test_install_is_idempotent_and_skill_is_self_contained(self):
        first = self.run_install(); second = self.run_install()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        target = self.root / 'skills/token-audit'
        self.assertTrue((target / 'SKILL.md').exists())
        result = subprocess.run([sys.executable, str(target / 'scripts/audit.py'), '--help'], capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertFalse((self.root / 'codex/prompts').exists())

    def test_cli_and_reference_pages(self):
        self.run_install().check_returncode()
        plugin = ROOT / 'plugins/token-max'
        cli = self.root / '.local/bin/prkit'
        self.assertEqual(cli.resolve(), (plugin / 'prkit_cli.py').resolve())
        version = json.loads((plugin / 'plugin.json').read_text())['version']
        for flag in ('-h', '--help', '-V', '--version'):
            result = subprocess.run([cli, flag], cwd=self.root, env=self.env, check=True,
                                    capture_output=True, text=True)
            self.assertIn('Made by swack-tools', result.stdout)
            self.assertIn(version, result.stdout)
        self.assertIn('prkit read', subprocess.check_output(
            [cli, '-h'], cwd=self.root, env=self.env, text=True))
        for page in ('.local/share/man/man1/prkit.1', 'data/tealdeer/pages/prkit.page.md'):
            self.assertIn('Made by swack-tools', (self.root / page).read_text())

    def test_preserve_standalone_cli_and_support_skill_only(self):
        cli = self.root / '.local/bin/prkit'
        cli.parent.mkdir(parents=True)
        cli.symlink_to(self.root / 'standalone')
        self.assertNotEqual(self.run_install().returncode, 0)
        self.assertFalse((self.root / 'skills/token-audit').exists())
        self.run_install('--skip-prkit').check_returncode()
        self.assertEqual(cli.readlink(), self.root / 'standalone')
        self.assertFalse((self.root / '.local/share/man/man1/prkit.1').exists())

    def test_reference_conflict_prevents_partial_install(self):
        page = self.root / 'data/tealdeer/pages/prkit.page.md'
        page.parent.mkdir(parents=True)
        page.write_text('custom')
        self.assertNotEqual(self.run_install().returncode, 0)
        self.assertEqual(page.read_text(), 'custom')
        self.assertFalse((self.root / '.local/bin/prkit').is_symlink())

    def test_failed_page_install_rolls_back_only_new_links(self):
        # A regular file blocks creation of the last page's parent directory.
        blocker = self.root / 'data/tealdeer'
        blocker.parent.mkdir()
        blocker.write_text('preserve')
        self.assertNotEqual(self.run_install().returncode, 0)
        self.assertFalse((self.root / '.local/bin/prkit').is_symlink())
        self.assertFalse((self.root / '.local/share/man/man1/prkit.1').is_symlink())
        self.assertEqual(blocker.read_text(), 'preserve')

    def test_existing_unmanaged_skill_is_preserved(self):
        target = self.root / 'skills/token-audit'
        target.mkdir(parents=True)
        (target / 'SKILL.md').write_text('my skill')
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((target / 'SKILL.md').read_text(), 'my skill')

    def test_legacy_prompt_is_optional_and_resolves_skill_path(self):
        result = self.run_install('--legacy-prompt')
        self.assertEqual(result.returncode, 0, result.stderr)
        prompt = (self.root / 'codex/prompts/token-audit.md').read_text()
        self.assertIn(str(self.root / 'skills/token-audit/SKILL.md'), prompt)
        self.assertIn('$ARGUMENTS', prompt)

    def test_existing_legacy_prompt_is_preserved_before_any_install(self):
        prompt = self.root / 'codex/prompts/token-audit.md'
        prompt.parent.mkdir(parents=True)
        prompt.write_text('my prompt')
        result = self.run_install('--legacy-prompt')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(prompt.read_text(), 'my prompt')
        self.assertFalse((self.root / 'skills/token-audit').exists())


if __name__ == '__main__':
    unittest.main()
