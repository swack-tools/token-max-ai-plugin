# Token Max menu bar

This optional local app works with Codex, Claude Code, and Antigravity. The plugin never starts it automatically. No notification permission or banners are used.

## Setup

Use macOS 14+ with Swift 6 command line tools, Python 3.12+ with venv and pip, and ripgrep on PATH. From the unpacked plugin root run these commands using your Python 3.12+ interpreter.

```sh
python3 meter/setup_meter.py prepare
python3 meter/setup_meter.py start
~/.local/bin/tm-focus status
```

Prepare creates a private copy at ~/.local/share/token-max-meter, downloads tiktoken 0.14.0 and its o200k_base encoding once, builds and ad hoc signs ~/Applications/Token Max.app locally, and creates three commands under ~/.local/bin. It refuses existing destinations. Review any partial installation before moving it aside for a retry. Start enables two per-user login agents for the viewer and one low-priority incremental scan per minute. Allow a minute for the first update. Quit exits only the viewer.

Use tm-focus for excerpts, literal search, and handoff notes. Use tm-prkit instead of prkit for measured PR Kit commands. Confirm GitHub account and host before GitHub reads. Use token-meter --minutes 60 for a terminal report. The background collector also measures bounded reads (including multi-range `sed -n` slices and local Codex JS `tools.exec_command` / `store()` worktree wrappers, excluding remote `ssh`/container runners and conditional shell branches), scoped file searches, quiet-monitor logs, capped tool outputs, and unwrapped PR Kit calls directly from local session logs without storing paths, commands, or helper text in `counts.db`.

## Update

Run `python3 meter/setup_meter.py update` from the unpacked plugin root to refresh `~/.local/share/token-max-meter/` (scripts, `README.md`, and `MenuBar/main.swift`) and rebuild `~/Applications/Token Max.app` while keeping `counts.db`, `.venv`, and cached encodings untouched. If the menu bar login agent is loaded, `update` restarts it so the updated viewer and Guide load right away. Custom or symlinked wrappers and agents are refused cleanly.

## Stop and removal

Run `python3 meter/setup_meter.py stop` from the same unpacked plugin root. This removes the two login agents. Explicit helper calls can still record comparisons. To uninstall, move the installed tm-focus, tm-prkit, and token-meter commands, app, and private directory to Trash after checking their paths. Moving the private directory also removes access to your measurement history. Keep a private backup if needed. Remove any instruction lines you added.

## Interpretation
- Codex uses changes in cumulative usage in active JSONL session logs. Claude uses assistant message IDs across the standard and metered project trees. Both start with the previous 15 minutes. Antigravity starts at installation, using new generation metadata in local conversation databases, timed at discovery. Its local protobuf format can change. Compressed archives, remote work, and unlogged usage are outside coverage.
- Input includes cache reads, counted once. Claude and Antigravity add cache writes and reads to reported fresh inputs. Reasoning is included in output when reported there. Cross-client totals mix tokenizers. PR phase rows are heuristic subsets tagged from nearby tool activity, can miss work or tag unrelated text, and should never be added to client totals.
- For read, the comparator is selected text before numbering. Each offset-zero read starts a comparison. Continuations count against the reduction at their actual time. Short windows can split a chain. Negative differences are retained. For paginated reads of at least 3,000 source tokens, the report counts 15-minute observation windows that ended in the requested period without another page. Handles are grouped by session ID when available, otherwise by content. No follow-up does not prove the task succeeded.
- Comparisons exclude known-unchanged responses, section-only requests, unmatched pages, oversized or pathological text, watches with 256+ snapshots, and failed measurements. They exclude instructions, framing, retries outside PR Kit, and downstream context reuse. Live wrapper calls and log-derived comparisons are deduplicated by output digest and 15-minute per-file baselines. No fixed 50% assumption. To establish causal cost savings would require comparable runs with and without compaction and equivalent outcomes.
- The private counts.db stores counters, labels, timestamps, hashed identifiers, and cursors locally until removed. The meter saves no commands, prompts, filenames, or tool bodies. Existing client logs and PR Kit storage retain their own policies. Run `.venv/bin/python test_meter.py` here for isolated tests.

## Token Max menu bar app


The tool output percentage is 100 × (sum of full tokens − sum emitted) / sum of full tokens. Negative numbers mean additional output. A dash indicates no denominator. A warning means the last scan was over three minutes ago. A comparison is one measured invocation, which can contain multiple polls.

Harness and model labels use session identifiers, model information from local logs, and, where possible, matching hashed tool replies. The meter keeps model identifiers, hashed session IDs, and output digests, never the replies themselves. Unattributed comparisons still contribute to the overall result. A missing model means no matching prior model context was recorded. Antigravity can expose numeric model IDs. Group usage counts include all recorded activity in the interval, while savings cover only paired output comparisons.


### All sessions savings

The hourly headline compares 1× avoided tool output against 1× fresh (uncached) input plus output so cached prompt-prefix replays do not drown out the denominator. Let `active = max(0, input − cached) + output` and let `D` be the sum of full minus emitted tokens for comparisons linked to a harness with observed active tokens in the window. The estimate is `100 × D / (active + D)`. Unattributed comparisons remain in the tool figure. Model rows apply the same calculation within a harness and model.

Because both avoided and observed fresh tokens stay in context for roughly the same number of subsequent turns before compaction, this gives a realistic percentage estimate without counting cache reads over and over. No adjustment is made for provider-specific cache pricing, output truncation, tokenizer differences, or changes in agent behavior. A harness match does not prove model consumption, and a dash means insufficient data.

### Token Focus

Use ~/.local/bin/tm-focus in any repo. The shared token-focus skill explains search, read, handoff, and status. The incremental collector records live wrapper calls and also measures bounded file slice reads (single and multi-range `sed -n`, `head`, `tail`, ranged `read_file`/`Read`, and local Codex JS `tools.exec_command` / `store()` worktree helpers, excluding remote `ssh`/container runners and conditional branches), scoped file searches (`rg`/`grep`, file `grep_search`/`Grep`), `quiet-monitor` logs, and capped tool outputs directly from local session logs without storing paths, commands, helper definitions, or outputs in `counts.db`. No shell interception, additional agent, model request, remote tokenizer, or session replay is required. The existing incremental collector also watches for context and cache signals.

- Targeted reads and handoffs compare the whole provided UTF-8 file with the numbered JSON excerpt. Handoffs measure existing notes only. The cost of writing notes and effects of starting a new thread are unknown.
- Scoped searches compare the complete matching ripgrep lines including filename and line number with ranked file counts. Oversized searches fail with advice to narrow scope. A search that returns no matches has no full-output baseline.
- Each tool compares offline o200k tokens. For 15 minutes after the first measured baseline, identical content in the same session is charged for further output only. Without a session ID the fallback grouping uses the harness or a shared unknown bucket. A time window can split a chain. Changed content can start a new baseline. These comparisons measure output size only. A narrower alternative might already have been used.
- Fresh input excludes cache reads and includes reported writes. A cache drop is a request with ≥20k input and zero reported cache reads following a cache hit in the same log. Model switches and gaps of 15 minutes or more are clues and can overlap. Antigravity discovery times cannot establish gaps. Branches, concurrent activity, and missing fields can distort these signals. Detection begins after installation with the first observed pair. Large requests are those with ≥100k input. Cache hits and context signals add no savings to the numerator.
- At a safe boundary around 100k input tokens, preserve a concise handoff. Keep related work together and leave model and compaction settings alone. Never force a reset or keep a cache warm with extra traffic.

The collector runs silently. Only the menu bar and explicit command-line reports display usage.
PR Kit compares normalized full PR snapshots with emitted JSON, including individual watch polls. Its read comparator uses selected text before numbering. Continuation pages count against the reduction. The menu bar defaults to `24h` and tracks whichever period you select (`1h`, `24h`, or `All`). Hover over any **By skill** row to pop out a floating per-harness breakdown card without stealing window focus; scrolling immediately dismisses it. Click Guide for these notes.

## Validation evidence

On macOS and Linux, use `tm-focus delta KEY FILE` for a regular UTF-8 file up to 1 MiB. Compare saved outputs from quiet-monitor or PR Kit without repeating a probe. A preview has a limit of 2,400 characters. Open both evidence files for complete review.

Use `tm-focus verify KEY --check '["python3","-m","unittest"]'` for independent checks that require no input. Repeat the option up to 32 times. Each check runs once in order even after failures. The command returns the first failure code. It saves combined logs and a manifest with timings, hashes, and exit codes. Changed indices compare exact bytes and argument hashes. Unchanged results still require validation. Avoid nested monitors.

For `tm-focus checkpoint KEY`, send a JSON object up to 8 KiB on standard input. Use nonempty text fields for `goal`, `helpers`, `decisions`, `completed`, `evidence`, `risks`, `next`, and `gates`. Use `tm-focus resume KEY` to retrieve it. Keep keys unique in a shared directory if no session ID exists.

The installed commands keep private files in `~/.local/share/token-max-meter/work`. Standalone commands use `~/.local/share/token-max-focus/work`. Resume with the same command installation. Files remain until you remove them. Exclude secrets. No evidence goes into the distribution. A local collector can use `focus_signals.py` to track repeated lines, request bursts, and fresh input after compaction. The optional status summary expires in five minutes. Treat the signals as inspection prompts. Preserve tests, CI, evidence, and independent review.

### Prepare for compaction

In a session with an ID, use an immutable revision and a stable task key. Pass the actual base and a separate reviewer ID for each review. The tools never infer a Git revision or treat a checkpoint as approval.

```sh
tm-focus ranges task --revision REV --base BASE --reviewer ID --range source.py 10 40 --range source.py 35 60
tm-focus checkpoint task --revision REV --base BASE --reviewer ID --file source.py < note.json
tm-focus resume task --revision REV --base BASE --reviewer ID
tm-focus compare baseline.log first.log second.log
```

- Ranges combine inclusive requests per file. Follow `--cursor NEXT` with the same arguments until `next` is null. Each page budgets 5,000 characters for numbered lines. Split plans that exceed 64 ranges or 12 files. Use compact-read for oversized lines and files. A cursor binds file bytes, scope, and requested spans.
- Add `--context TURN-RESET` only when you can identify a single turn and context. The private ledger keeps paths, labels, file hashes, displayed ranges, pending ranges, and recent overlap. It retains up to 64 files and 128 displayed spans per file. A page counts only after the command flushes its output. Downstream tools can still truncate that output. Overlap measures potential repetition. Every requested line remains available. Never use overlap to skip review.
- To reuse a source excerpt or privately saved diff, refresh the file first. After inspecting a full page with a unique context label, pass its final `--reuse RECEIPT` with the same context. The command lists omitted spans in `reused`. It checks the session, directory, key, reviewer, revision, base, context, and exact file bytes. It retains up to 16 receipts. Omit reuse to see everything. Never reuse a receipt across reviews, after truncation, or when earlier text has left context.
- For the latest page, keep the same options and supply `--cursor NEXT` without repeating ranges. Keep the original receipt throughout pagination. If the host cuts off output, retry the incomplete page from the same starting cursor with `--page-bytes 1800`. This limits numbered rows to 1–5,000 UTF-8 bytes per page. Allow extra space for metadata. Repeat the original ranges if the saved cursor has advanced. Never advance on incomplete output.
- Use `resume KEY --brief` to keep all handoff fields and pending ranges while omitting old line lists and hashes. Resume clears receipts. It can return a cursor for an unchanged, fully pinned selection made without reuse. Confirm delivery of the prior page before continuing. The context label on a historical cursor only reconstructs that selection. Use a fresh label for new work.
- Keep observer IDs, ownership, authority, evidence paths, blockers and next unchecked steps in the note. Repeat `--file` up to 12 times. Resume verifies the snapshot and checks file bytes again. Treat displayed ranges as historical. Scope mismatches or changed files invalidate coverage. Refresh live jobs, head, base, tests, and reviews. Keep independent reviewers separate.
- Compare up to 12 saved variants to one fixed baseline. This command saves private snapshots and runs no tests. Run all checks for each variant, including identical results. Read full JSON Lines diffs when the shared preview runs out. Each edit gives the zero-based start and exclusive stop in the baseline, removed lines, and replacement lines. Apply edits in reverse order. Line endings and whitespace survive. Large comparisons can use one full replacement.

Existing untracked checkpoints remain readable under their original session key. Confirm ownership when a legacy note has no client label. Save it again to bind the client. Finish earlier pages or use a new key when the pending range limit is reached.

### Recovery signals

The optional meter observes local Codex events during its regular scan. It keeps per-thread counters and short-lived line hashes in the private database. After a recent input of at least 100k tokens, the next installed read, search, ranges or status command can print one checkpoint hint on standard error per observed context. It never forces a reset or starts a model call.

Use `tm-focus status` at a task boundary. The thread section covers the past hour in minute buckets. Summary input excludes cached tokens and requires a matching response ID. Missing matches leave the summary count incomplete. First and second fresh inputs come from distinct ordinary requests after a reset. Repeated characters use trimmed lines of 40 to 8,192 characters across results. The cross-reset subset splits at five minutes. These counts can include necessary review, changed whitespace, and truncated results. Never add them to usage totals or interpret them as savings.

The truncated subset counts repeated characters in results containing a truncation marker. It can overlap the cross-reset subset. Coverage shows how many marked results included this measurement, since older meters recorded only the marker. When the count is high, narrow the next read and keep the full evidence available for tests and review.

## Monitor

Run `tm-focus monitor --seconds 300 JOB -- PROGRAM ARG...` for an authorized read-only probe. Place options before JOB. Add `--windows 3` before JOB to continue across three consecutive windows in one process. The combined time must stay within authorization and 86,400 seconds. Use a unique, stable service, repository, run, and attempt ID across worktrees on this machine. Use explicit arguments from a trusted source. Keep the same working directory and environment when resuming. Never use a build, test, deployment, or other mutation as the probe.

The probe must exit zero and print exactly one ASCII state. It must finish within 30 seconds and the remaining window. Polling backs off from 5 to 60 seconds. Resume with the same command after a pending change or an elapsed window. A host yield does not stop the observer. Wait on its existing session.

| Event | Exit | Action |
|---|---:|---|
| success | 0 | Confirm required artifacts and gates independently. |
| failure, cancelled, `timed_out` | 1 | Inspect the failure and recover within scope. |
| Unknown status, invalid output, or probe error | 2 | Inspect logs and correct the probe. |
| waiting, blocked, `action_required` | 3 | Resolve the blocker. |
| Change between queued, requested, pending, starting, running, or `in_progress` | 10 | Inspect and resume. |
| Another session owns this job | 75 | Reuse the owner. Avoid a second observer. |
| Probe timeout or elapsed window | 124 | Inspect the event. Fix a stalled probe or resume the window. |

Use `tm-focus monitor JOB` for the last saved observation. A snapshot is historical. Verify live state before acting. Private logs and counters remain under `~/.local/share/token-max-focus/observers` until you remove them. The unchanged count measures quiet checks inside a single command. It cannot establish avoided model turns or subscription savings. The optional wait classifier counts short empty yields followed by a matching resume and records associated uncached input and output. Compare equivalent workloads before estimating savings.

### Polling diagnostics

For opt-in dashboards, give `focus_signals.polling_event(state, kind, payload)` separate state per session and feed ordered tool calls and results. Count a launch only after an empty return under three seconds and an immediate same-cell resume. Count further empty continuations by duration. Intervening calls break the pair. A long empty resume can reflect a host limit. Treat these counts as investigation candidates. Keep the earlier `wait_event` metric separate.

Call `polling_summary(requests, launches, short, long)` for each session over the last hour. Display candidates per 100 requests and alert at five fast candidates or five longer continuations. Inspect evidence before changing waits. Compare context recovery and model switches on similar tasks before changing compaction settings. Preserve tests and independent review.

### Session rollout

Use `observer_event(state, kind, payload, now, rollout)` with ordered records, a private state per thread, and Unix seconds. Include calls, results, task completion, and aborts. Keep the rollout boundary stable for a replay. Group the returned events by session over the last hour with `observer_summary`. This counts empty returns at any duration only after a matching resume. Timing hints cover simple literal loops. They cannot parse arbitrary JavaScript or establish waste. A cell can represent multiple jobs. A new cell can continue an older process.

Show activity before rollout, inherited cells, unknown origins, and new cells separately. Only new cells trigger regression alerts for a suspected loop mismatch, five rapid returns, or three consecutive empty resumes on one cell. Inspect the actual job before intervening. Keep the older polling series separate.

Feed instruction messages and tool results to `rollout_evidence`. Display the last reported PR Kit version, skill catalog, delivered policy, and independently metered helper use separately. An output line can quote an older run. Missing evidence means unknown.

Run `node scripts/benchmark_waits.mjs` from the repository root. Nine simulated failure times from 1 to 330 seconds produced 24 fixed 55-second waits versus 17 adaptive waits. Returning to the model after every fixed wait would generate 15 empty turns. The helper and ideal completion events produced zero under a single uninterrupted outer window. Both fixed and adaptive waits can finish early on exit. Host yields and workload changes affect real results. This simulation measures no subscription savings.
