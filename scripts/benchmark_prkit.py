"""Measure the shipped compact-read command on synthetic CI logs in isolated state."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins/token-max'
SKILL = PLUGIN / 'skills/compact-read/SKILL.md'
ERROR = 'ERROR: migration checksum mismatch\n'


def fingerprint():
    digest = hashlib.sha256()
    files = [Path(__file__).resolve(), SKILL, PLUGIN / 'prkit_cli.py',
             *(PLUGIN / 'prkit').glob('*.py')]
    for path in sorted(files):
        digest.update(path.relative_to(ROOT).as_posix().encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest()


def benchmark():
    import tiktoken

    encoding = tiktoken.get_encoding('o200k_base')

    def count(text):
        return len(encoding.encode_ordinary(text))

    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / 'build.log'

        def read(*args):
            return subprocess.check_output(
                [sys.executable, str(PLUGIN / 'prkit_cli.py'), 'read', str(log),
                 '--match', 'ERROR:', *args], text=True,
                env={**os.environ, 'PRKIT_HOME': str(Path(tmp) / 'state')})

        cases = []
        for n in (0, 100, 2000):
            body = ''.join(f'PASS test_{i:04d} completed\n' for i in range(n)) + ERROR
            log.write_text(body, encoding='utf-8')
            first = read()
            page = json.loads(first)
            token = page['handle'].removeprefix('@')
            repeat = read('--known', token)
            log.write_text(body + 'ERROR: rollback failed\n', encoding='utf-8')
            changed = json.loads(read('--known', token))
            expected = f'{n+1} {ERROR}'
            if (page['text'] != expected or page['next'] is not None
                    or json.loads(repeat) != {'unchanged': token}
                    or changed['text'] != expected + f'{n+2} ERROR: rollback failed\n'):
                raise ValueError('Unexpected error selection or change detection')
            cases.append(dict(lines=n+1, fixture_sha256=hashlib.sha256(body.encode()).hexdigest(),
                              raw=count(body), match=count(first), unchanged=count(repeat),
                              two_reads_with_skill=count(SKILL.read_text()) + count(first) + count(repeat)))
    return dict(plugin_version=json.loads((PLUGIN / 'plugin.json').read_text())['version'],
                encoding=encoding.name, tiktoken_version=importlib.metadata.version('tiktoken'),
                source_sha256=fingerprint(), skill_tokens=count(SKILL.read_text()), cases=cases,
                measurement='Synthetic text tokens only. Full CLI stdout, skill counted once. '
                            'Excludes commands, tool framing, reasoning, latency and model quality.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = json.dumps(benchmark(), indent=2) + '\n'
    if args.output:
        args.output.write_text(result)
    else:
        print(result, end='')
