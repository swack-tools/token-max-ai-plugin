"""Validate the benchmark's negative controls as well as its favorable case."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from benchmark import benchmark, source_fingerprint


class PublishedEvidenceTests(unittest.TestCase):
    def test_published_measurement_matches_current_source_fingerprint(self):
        artifact = Path(__file__).resolve().parents[1] / 'site/benchmark.txt'
        self.assertEqual(json.loads(artifact.read_text())['source_sha256'], source_fingerprint(),
                         'Regenerate the benchmark and update the website when its inputs change.')


@unittest.skipUnless(importlib.util.find_spec('tiktoken'), 'optional tiktoken is not installed')
class BenchmarkTests(unittest.TestCase):
    def test_representation_and_information_loss_controls(self):
        result = benchmark()
        recorded = Path(__file__).resolve().parents[1] / 'site/benchmark.txt'
        compare_measurements(self, result, recorded)
        cases = {case['case']: case for case in result['cases']}
        self.assertGreater(cases['tiny']['skill_plus_evidence_text_tokens'], cases['tiny']['raw_log_text_tokens'])
        self.assertGreater(cases['verbose']['summary_reduction_percent'], 0)
        for case in cases.values():
            self.assertTrue(all(case['metadata_checks'].values()))
            self.assertFalse(case['critical_error_body_preserved'])
            self.assertTrue(case['critical_error_in_diagnostics'])
            self.assertTrue(case['critical_error_recovered_exactly'])
            self.assertLess(case['usage_only_cli_text_tokens'], case['raw_log_text_tokens'])
            self.assertLess(case['targeted_usage_only_text_tokens'], case['evidence_markdown_text_tokens'])
        self.assertTrue(cases['tiny']['critical_error_metadata_in_top15'])
        self.assertFalse(cases['crowded']['critical_error_metadata_in_top15'])


class DocumentationTests(unittest.TestCase):
    site = Path(__file__).resolve().parents[1] / 'site'

    def test_tables_match_recorded_measurements(self):
        from bs4 import BeautifulSoup
        from benchmark_prkit import fingerprint

        page = BeautifulSoup((self.site / 'review.html').read_text(), 'html.parser')

        def rows(selector):
            return [[cell.get_text(strip=True).replace(',', '') for cell in row.select('td')]
                    for row in page.select(selector + ' tbody tr')]

        def load(name):
            return json.loads((self.site / name).read_text())

        old = {c['case']: c for c in load('benchmark-v1.txt')['cases']}
        summaries, overhead = [], []
        for case in load('benchmark.txt')['cases']:
            name = case['case']
            self.assertEqual(old[name]['fixture_sha256'], case['fixture_sha256'])
            summaries.append([name, str(case['raw_log_text_tokens']),
                              str(old[name]['evidence_markdown_text_tokens']),
                              str(case['evidence_markdown_text_tokens']),
                              str(case['evidence_query_retrieval_text_tokens']),
                              str(case['usage_only_cli_text_tokens'])])
            overhead.append([name, str(case['skill_plus_evidence_text_tokens']),
                             str(case['skill_references_evidence_text_tokens'])])
        self.assertEqual(rows('#benchmark'), summaries + overhead)
        kit = load('benchmark-prkit.txt')
        self.assertEqual(kit['source_sha256'], fingerprint())
        version = json.loads((self.site.parent / 'plugins/token-max/plugin.json').read_text())['version']
        self.assertEqual(kit['plugin_version'], version)
        keys = ('lines', 'raw', 'match', 'unchanged', 'two_reads_with_skill')
        self.assertEqual(rows('#pr-kit-benchmark'), [[str(c[k]) for k in keys] for c in kit['cases']])

    @unittest.skipUnless(importlib.util.find_spec('tiktoken'), 'optional tokenizer')
    def test_published_prkit_measurement(self):
        from benchmark_prkit import benchmark as benchmark_kit
        compare_measurements(self, benchmark_kit(), self.site / 'benchmark-prkit.txt')


def compare_measurements(test, actual, artifact):
    expected = json.loads(artifact.read_text())
    # Allow other tokenizer releases when they reproduce every measurement.
    test.assertTrue(expected.pop('tiktoken_version'))
    test.assertEqual({k: v for k, v in actual.items() if k != 'tiktoken_version'}, expected)


class ReplayTests(unittest.TestCase):
    def test_anonymous_replay_tables(self):
        from bs4 import BeautifulSoup

        site = Path(__file__).resolve().parents[1] / 'site'
        scopes = json.loads((site / 'benchmark-replay.txt').read_text())['scopes']
        total = scopes['All PR workflows']
        for group in [('CI', 'Review', 'Merge and branch sync', 'Other PR work'),
                      ('Codex', 'Claude', 'Antigravity')]:
            for field in ('observed', 'replies', 'eligible', 'eligible_tokens'):
                self.assertEqual(sum(scopes[k][field] for k in group), total[field])

        def savings(row, probability):
            return round(row['first_page_delta'] * probability +
                         row['all_pages_delta'] * (1 - probability))

        def rows(table):
            return [[cell.get_text(strip=True) for cell in row.select('td')]
                    for row in table.select('tbody tr')]

        page = BeautifulSoup((site / 'review.html').read_text(), 'html.parser')
        scenarios, breakdown = page.select('#session-replay table')
        expected = []
        for p in (0, .25, .5, .75, 1):
            delta = savings(total, p)
            expected.append([f'{p:.0%}', f'{delta:,}', f"{delta / total['observed']:.1%}"])
        self.assertEqual(rows(scenarios), expected)
        self.assertEqual(rows(breakdown), [
            [name, f"{row['observed']:,}", f"{row['eligible']:,}", f'{savings(row, .5):,}']
            for name, row in scopes.items()])
