import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"scripts"), str(ROOT/"plugins/token-max/skills/token-focus/scripts")]
import benchmark_thresholds
import focus_signals as fs


class PressureTests(unittest.TestCase):
    def test_media_and_cache_join(self):
        state = {}
        for t, images, fresh in [(100, True, 20000), (200, True, 100), (300, False, 30000)]:
            parts = [{"type": "input_image"}] if images else []
            fs.compacted(state, t, dict(replacement_history=[dict(content=parts)]))
            fs.request(state, t+1, fresh, 40000)
            fs.request(state, t+2, 40000, 50000)
        row = fs.pressure(state, 305)
        self.assertEqual((row["cold_media"], row["cold"], row["cold_fresh"]), (1, 2, 50000))
        self.assertEqual(fs.pressure(state, 5000)["cold_fresh"], 0)

    def test_cold_and_expiry(self):
        state = {}
        for t in (100, 200, 300):
            fs.compacted(state, t, {})
            fs.request(state, t+1, 89000, 100000)
            fs.request(state, t+2, 1000, 101000)
            fs.request(state, t+3, 500, 102000)
        row = fs.pressure(state, 310, 120000)
        self.assertEqual(len(row["alerts"]), 5)
        self.assertEqual(row["recovery_input"], 270000)
        self.assertEqual(row["fresh_input"], 271500)
        self.assertEqual(row["cold"], 3)
        self.assertEqual(len(fs.pressure(state, 310, None)["alerts"]), 4)
        self.assertEqual(fs.pressure(state, 5000, 120000)["alerts"], [])

    def test_high_requests(self):
        state = {}
        fs.request(state, 100, 19999, 80000)
        self.assertFalse(fs.pressure(state, 101)["alerts"])
        fs.request(state, 102, 20000, 100000)
        fs.compacted(state, 103, {})
        fs.request(state, 104, 123, 500)
        fs.request(state, 105, 30000, 40000)
        row = fs.pressure(state, 106)
        self.assertEqual((row["high_requests"], row["high_recovery"], row["high_fresh"]), (2, 1, 50000))
        self.assertIn("High uncached input", " ".join(row["alerts"]))
        self.assertEqual(fs.pressure(state, 5000)["high_requests"], 0)

    def test_image_counts(self):
        state = {}
        image = dict(type="input_image", image_url="data:image/png;base64,"+"a"*262144)
        fs.output(state, 100, [image, image])
        self.assertNotIn("data:image", json.dumps(state))
        row = fs.pressure(state, 105)
        self.assertEqual((row["large_images"], row["duplicate_images"]), (2, 1))
        fs.output(state, 4000, [image])
        self.assertEqual(fs.pressure(state, 4000)["duplicate_images"], 0)

    def test_thresholds(self):
        trace = [[True, 100000, 1000]] + [[False, 100000+i*10000, 1000] for i in range(1, 10)]
        results = [benchmark_thresholds.replay(trace, n*1000) for n in (120, 160, 180, 200)]
        self.assertEqual({r["growth"] for r in results}, {91000})
        self.assertEqual([r["resets"] for r in results], [4, 1, 1, 0])
        with self.assertRaises(ValueError):
            benchmark_thresholds.replay(trace, 100000)
