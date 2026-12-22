import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import sys

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/token-max"
sys.path.insert(0, str(PLUGIN))
from prkit import compact, github, store
from prkit.__main__ import parser, run


def sample():
    return {
        "headRefOid": "h",
        "baseRefOid": "b",
        "baseRefName": "main",
        "state": "OPEN",
        "mergeCommit": None,
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": None,
        "checks": [
            {
                "id": "1",
                "name": "build",
                "isRequired": True,
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
            }
        ],
        "threads": [],
        "comments": [],
        "reviews": [],
        "reviewRequests": [],
        "reactions": [],
    }


class Local(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(
            os.environ,
            PRKIT_HOME=str(self.home),
            HOME=str(self.home),
            CODEX_HOME=str(self.home / ".codex"),
            CLAUDE_CONFIG_DIR=str(self.home / ".claude"),
        )
        env.start()
        self.addCleanup(env.stop)
        self.k = store.key("Org/Project", 2)
        self.pr = sample()
        mock = patch.object(
            github, "fetch", side_effect=lambda k, deadline=None: deepcopy(self.pr)
        )
        self.fetch = mock.start()
        self.addCleanup(mock.stop)
        self.v = store.refresh(self.k)[0]["version"]
        store.edit(self.k, "one", "claim")

    def edit(self, action, **kwargs):
        return store.edit(self.k, "one", action, version=self.v, **kwargs)

    def test_transfer(self):
        with self.assertRaises(ValueError):
            store.edit(self.k, "two", "claim")
        self.edit("handoff", to="two", note="hold")
        with self.assertRaises(ValueError):
            self.edit("handoff", to="three", note="")
        self.pr["baseRefOid"] = "new"
        r, _ = store.refresh(self.k)
        self.assertEqual(r["owner"], "two")
        self.assertNotEqual(r["handoff"]["version"], r["version"])

    def test_review_binding(self):
        self.pr["reviews"] = [
            {
                "id": "r",
                "author": {"login": "chatgpt-codex-connector[bot]"},
                "commit": {"oid": "h"},
                "state": "COMMENTED",
            }
        ]
        self.v = store.refresh(self.k)[0]["version"]
        with self.assertRaises(ValueError):
            self.edit("reserve", reviewer="codex", scope="full")
        self.pr["headRefOid"] = "new"
        self.v = store.refresh(self.k)[0]["version"]
        self.edit("reserve", reviewer="codex", scope="full")
        with self.assertRaises(ValueError):
            self.edit("reserve", reviewer="chatgpt-codex-connector", scope="full")

    def test_recovery(self):
        opts = {"reviewer": "codex", "scope": "full"}
        self.edit("reserve", **opts)
        with self.assertRaises(ValueError):
            self.edit("cancel-reservation", **opts)
        self.edit("cancel-reservation", confirmed_unsent=True, **opts)
        r = self.edit("reserve", **opts)
        self.assertIn("cancelled", r["requests"][0])
        self.assertNotIn("cancelled", r["requests"][1])

    def test_board(self):
        store.refresh(store.key("org/project2", 3))
        store.refresh(store.key("org/project", 4))
        board = store.board("Org/Project")
        self.assertEqual(board["total"], 2)
        self.assertEqual(board["items"][0]["owner"], "one")
        self.pr["state"] = "MERGED"
        store.refresh(self.k)
        self.assertEqual(store.board("org/project")["total"], 1)

    def test_timeout(self):
        self.fetch.side_effect = TimeoutError
        result, status = store.watch(self.k, "one", 1, self.v)
        self.assertEqual(status, 124)
        self.assertTrue(result["incomplete"])
        self.assertIsNone(store.active_watcher(self.k, {"watcher": "dead"}))

    def test_pending(self):
        self.pr["reviewRequests"] = [
            {"id": "q", "requestedReviewer": {"login": "codex"}}
        ]
        self.v = store.refresh(self.k)[0]["version"]
        with self.assertRaises(ValueError):
            self.edit("reserve", reviewer="codex", scope="full", reconciled=True)

    def test_comment(self):
        self.pr["comments"] = [
            {"id": "i", "author": None, "requests": ["codex"], "url": "url"}
        ]
        self.v = store.refresh(self.k)[0]["version"]
        with self.assertRaises(ValueError):
            self.edit("reserve", reviewer="codex", scope="full")
        self.edit("reserve", reviewer="codex", scope="full", reconciled=True)

    def test_simultaneous_turns(self):
        def take(i):
            k = store.key("github.com/org/project", i)
            v = store.refresh(k)[0]["version"]
            store.edit(k, str(i), "claim")
            try:
                store.edit(
                    k,
                    str(i),
                    "turn",
                    version=v,
                    target="main",
                    checks=[],
                    proof="evidence",
                )
            except ValueError as e:
                self.assertIn("turn held", str(e))
                return None
            return i

        with ThreadPoolExecutor(6) as pool:
            winners = list(filter(bool, pool.map(take, range(3, 9))))
        self.assertEqual(len(winners), 1)
        self.assertEqual(take(9), None)
        i = winners[0]
        store.edit(store.key("org/project", i), str(i), "release", version=self.v)
        self.assertEqual(take(10), 10)

    def test_concurrent_claim(self):
        k = store.key("org/project", 3)
        store.refresh(k)

        def claim(i):
            try:
                store.edit(k, str(i), "claim")
            except ValueError:
                return False
            return True

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(claim, range(5))), 1)

    def test_drift(self):
        for field in ["baseRefOid", "headRefOid"]:
            self.pr[field] += "x"
            with self.assertRaisesRegex(ValueError, "changed"):
                run(
                    parser().parse_args(
                        [
                            "turn",
                            "org/project",
                            "2",
                            "--actor",
                            "one",
                            "--version",
                            self.v,
                            "--proof",
                            "r",
                            "--target",
                            "main",
                        ]
                    )
                )
            self.v = store.digest(self.pr)

    def test_gates(self):
        for changes in [
            {"threads": [{"id": "t"}]},
            {"checks": []},
            {"reviewDecision": "CHANGES_REQUESTED"},
            {"isDraft": True},
            {"state": "MERGED"},
            {"mergeable": "UNKNOWN"},
            {"baseRefName": "other"},
            {"checks": [{"context": "test", "state": "PENDING", "isRequired": True}]},
        ]:
            with self.subTest(changes=changes):
                self.pr = sample() | changes
                self.v = store.refresh(self.k)[0]["version"]
                with self.assertRaises(ValueError):
                    self.edit("turn", target="main", checks=[], proof="r")

    def test_ci(self):
        self.assertEqual(github.ci(self.pr, ["extra"])["missing"], ["extra"])
        self.pr["checks"][0].update(status="IN_PROGRESS")
        self.assertTrue(github.ci(self.pr)["blocking"])

    def test_watch(self):
        with store.lock("watch:" + self.k), self.assertRaises(ValueError):
            store.watch(self.k, "two", 10, self.v)
        with (
            patch("prkit.store.time.monotonic", side_effect=[0, 0, 1]),
            patch("prkit.store.time.sleep") as sleep,
        ):
            self.assertEqual(store.watch(self.k, "one", 1, self.v)[1], 124)
            sleep.assert_called_once_with(1)
        self.pr["headRefOid"] = "other"
        result, status = store.watch(self.k, "one", 2, self.v)
        self.assertEqual(status, 0)
        self.assertIn("headRefOid", result["changed"])
        with store.transaction() as db:
            self.assertNotIn("watcher", store.record(db, self.k))

    def test_read(self):
        f = self.home / "text"
        f.write_text("abc\n日🙂xyz\nabc")
        page = compact.read(str(f), 0, 3, "日", 1, 0, None)
        self.assertEqual(page["text"], "2 日")
        self.assertIn(
            "unchanged", compact.read(str(f), 0, 3, "日", 1, 0, page["handle"][1:])
        )
        f.write_text("another file")
        self.assertEqual(
            compact.read(page["handle"], page["next"], 30, None, 1, 0, None)["text"],
            "🙂xyz\n",
        )
        self.assertNotIn(
            "unchanged", compact.read(str(f), 0, 3, "日", 1, 0, page["handle"][1:])
        )
        with self.assertRaises(ValueError):
            compact.read("@../x", 0, 3, None, 1, 0, None)

    def test_plugin_entrypoint(self):
        out = subprocess.check_output(
            [sys.executable, PLUGIN / "prkit_cli.py", "show", "org/project", "2"], cwd=self.home
        )
        self.assertEqual(json.loads(out)["owner"], "one")

    def test_standalone_package_without_manifest(self):
        import shutil

        standalone = Path(self.home) / "standalone"
        shutil.copytree(PLUGIN / "prkit", standalone / "prkit")
        for flag in ("--help", "--version"):
            out = subprocess.check_output(
                [sys.executable, "-m", "prkit", flag],
                cwd=standalone,
                text=True,
                env={**os.environ, "PYTHONPATH": str(standalone)},
            )
            self.assertIn("prkit unknown (Token Max)", out)


class Pages(unittest.TestCase):
    def page(self, head="h"):
        def empty():
            return {"nodes": [], "pageInfo": {"hasNextPage": False}}

        return {
            "headRefOid": head,
            "reviewThreads": empty(),
            "reviews": empty(),
            "comments": empty(),
            "reactions": empty(),
            "reviewRequests": empty(),
            "commits": {
                "nodes": [{"commit": {"oid": head, "statusCheckRollup": None}}]
            },
        }

    def test_paging(self):
        first = self.page()
        first["comments"]["pageInfo"] = {"hasNextPage": True, "endCursor": "x"}
        last = self.page()
        last["comments"]["nodes"] = [{"id": "a", "body": "@codex review"}]
        with patch.object(github, "query", side_effect=[first, last]):
            self.assertEqual(
                github.fetch("k")["comments"], [{"id": "a", "requests": ["codex"]}]
            )
        with (
            patch.object(github, "query", side_effect=[first, self.page("z")]),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            github.fetch("k")

    def test_wrong_commit(self):
        p = self.page()
        p["headRefOid"] = "y"
        with self.assertRaisesRegex(ValueError, "mismatch"):
            github.page(p, "checks")
