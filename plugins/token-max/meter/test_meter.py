import datetime, json, os, tempfile
from pathlib import Path
from unittest.mock import patch
import meter as m, bridge as b


def test():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "cache").symlink_to(m.B / "cache")
        os.environ["PRKIT_HOME"] = tmp
        m.B = root
        d = m.connect()

        def line(type, **kwargs):
            return (
                json.dumps(
                    dict(
                        type=type,
                        timestamp=datetime.datetime.now().isoformat(),
                        **kwargs,
                    )
                )
                + "\n"
            )

        path = root / "test.jsonl"

        def usage(i):
            return line(
                "event_msg",
                payload=dict(
                    type="token_count",
                    info=dict(
                        total_token_usage=dict(
                            input_tokens=i, cached_input_tokens=i // 2, output_tokens=10
                        )
                    ),
                ),
            )

        path.write_text(
            usage(100)
            + usage(100)
            + line(
                "response_item",
                payload=dict(type="function_call", arguments="gh pr checks"),
            )
            + usage(200).rstrip()
        )
        s = {}
        m.logs(d, path, "Codex", s, 0)
        assert m.totals(d, 0) == (100, 50, 10)
        with path.open("a") as f:
            f.write("\n")
        m.logs(d, path, "Codex", s, 0)
        m.logs(d, path, "Codex", {}, 0)
        assert m.totals(d, 0) == (200, 100, 10)
        assert (
            d.execute("select sum(i) from usage where phase='CI'").fetchone()[0] == 100
        )
        path.write_text(
            "".join(
                line(
                    "assistant",
                    message=dict(
                        id="a",
                        usage=dict(
                            input_tokens=5,
                            cache_creation_input_tokens=10,
                            cache_read_input_tokens=30,
                            output_tokens=o,
                        ),
                    ),
                )
                for o in [1, 3, 3]
            )
        )
        m.logs(d, path, "Claude", {}, 0)
        assert m.totals(d, 0) == (245, 130, 13)
        assert d.execute("select tokens from cumulative").fetchone()[0] == 258
        d.commit()
        path.write_text("gh pr checks\n" * 2000)
        b.install()

        def run(*args):
            return b.cli.run(b.cli.parser().parse_args(args))

        r, _ = run("read", str(path))
        run("read", r["handle"], "--offset", str(r["next"]))
        run("read", r["handle"], "--known", r["handle"][1:])
        assert d.execute(
            "select sum(full),sum(sent),count(*) from pairs"
        ).fetchone() == (8000, 3677, 2)
        with (
            patch.object(
                b.cli.store, "refresh", return_value=({"pr": {"body": "x " * 1000}}, [])
            ),
            patch.object(b.cli.store, "summary", return_value={"ok": True}),
        ):
            assert run("refresh", "example/example", "1") == (
                {"ok": True, "changed": []},
                0,
            )
        assert d.execute(
            "select full>sent from pairs where op='refresh'"
        ).fetchone() == (1,)
        # Out-of-sandbox bounded read + privacy invariant + idempotent re-scan.
        sample = root / "bounded_sample.py"
        sample.write_text("".join(f"item_{i} alpha beta gamma\n" for i in range(1, 81)))
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        codex_log = root / "bounded.jsonl"
        codex_log.write_text(
            line("turn_context", payload=dict(cwd=str(root), model="gpt-test"))
            + line("response_item", payload=dict(type="function_call", call_id="b1", name="exec", arguments="sed -n '1,5p' bounded_sample.py"))
            + line("response_item", payload=dict(type="function_call_output", call_id="b1", output="ok"))
        )
        bs = {}
        before_pairs = d.execute("select count(*) from pairs").fetchone()[0]
        m.logs(d, codex_log, "Codex", bs, 0)
        m.logs(d, codex_log, "Codex", {}, 0, emit_usage=False)
        after_pairs = d.execute("select count(*) from pairs").fetchone()[0]
        assert after_pairs == before_pairs + 1, (before_pairs, after_pairs)
        m.put(d, "bounded-state", bs)
        state_dump = " ".join(r[0] for r in d.execute("select data from state").fetchall())
        assert "bounded_sample.py" not in state_dump and "sed -n" not in state_dump
        print("PASS")


if __name__ == "__main__":
    test()
