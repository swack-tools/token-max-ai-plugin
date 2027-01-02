# Token Max

Token Max helps your AI coding tools use fewer tokens without losing important details. It works with **Claude**, **Codex**, and **Antigravity**, and installs no background hooks or notification banners.

**[Full documentation](https://token-max.swacktech.com)** · **[Benchmarks and evidence](https://token-max.swacktech.com/review.html)** · **[Install](#install)** · **[Menu bar app](#menu-bar-app)**

![How Token Max works](site/assets/how-token-max-works.svg)

## Benefits

- **Find waste fast.** Run a report-only audit in chat to spot bloated instructions, repeated reads, and noisy logs. Each finding includes a copyable fix prompt.
- **Read only what matters.** Search code with ranked file counts, inspect small line ranges, and page long build logs without dumping whole files into chat.
- **Run parallel PR sessions.** Share one local snapshot, one watcher, and one merge turn across Claude, Codex, and Antigravity sessions.
- **Stay private and silent.** Track token usage, cache drops, and tool-output savings offline on your machine. No API key, telemetry upload, or macOS notification banner is used.

![Illustrative before and after context comparison for a fake acme/orbit-api PR #42 task](site/assets/before-after-context.svg)

*All numbers in this README and its screenshots are fake sample scenarios. See [measured benchmarks and limits](https://token-max.swacktech.com/review.html).*

## Menu bar app

On macOS, the optional **Token Max** menu bar app tracks recent local activity across Claude, Codex, and Antigravity silently using offline SQLite counts.

![Token Max macOS menu bar strip with fake sample data](site/assets/menubar-strip.png)

Click the status item to switch between **`1h`**, **`24h`**, and **`All`**:

<p align="center">
  <img src="site/assets/menubar-dropdown.png" alt="Token Max macOS menu bar dropdown popover with fake sample data" width="420">
</p>

<p align="center">
  <img src="site/assets/menubar-skill-hover.png" alt="Token Max By skill hover breakdown card by harness with fake sample data" width="420">
</p>

*Synthetic sample data shown for illustration only.*

- **Tool output (`88.2%`).** Shows how much smaller compact replies were than the full output they replaced (`38,000` full → `4,500` emitted).
- **All sessions · savings (`12.2%`).** Compares `1×` avoided tool output against `1×` fresh (uncached) input plus output (`33,500 / (240,000 + 33,500)`), so repeated cached prompt reads do not skew the percentage.
- **By skill.** Breaks down savings for PR Kit, targeted reads, scoped searches, and context handoffs. Hover over any skill row to pop out a per-harness breakdown card; scrolling dismisses it immediately.
- **Cache & context.** Flags large requests (`≥100k` input) and cache drops (`≥20k` input with zero cache reads after a hit) alongside model changes and idle gaps.

Read the [menu bar math and privacy guide](https://token-max.swacktech.com/#menubar) for full details.

## Install

Start with chat-only install, or add the local command-line tools and silent macOS menu bar app when you want them. This repository provides a custom marketplace.

### Claude Desktop

1. Open **Customize → Plugins → Add → Add marketplace**.
2. Enter `swack-tools/token-max-ai-plugin`.
3. Install **token-max**.

### Claude Code

Run these slash commands inside chat:

```text
/plugin marketplace add swack-tools/token-max-ai-plugin
/plugin install token-max@swack-tools
```

### Codex Desktop / ChatGPT app

1. Open **Settings → Plugins → Marketplace**.
2. Select **Add → Add plugin marketplace**.
3. For **Source**, enter `https://github.com/swack-tools/token-max-ai-plugin`.
4. Leave **Sparse paths** empty.
5. Leave **Git ref** empty (or enter `main`).
6. Add the marketplace, select **Token Max**, and install it.

> Use the desktop **Settings** UI to register the marketplace. Chat-side plugin tools might not expose marketplace setup.

**Codex command-line tool (optional):**

```sh
codex plugin marketplace add https://github.com/swack-tools/token-max-ai-plugin.git --ref main
```

### Antigravity

From a stable checkout on macOS or Linux, link all eight skills into `~/.gemini/config/skills`:

```sh
python3 plugins/token-max/antigravity.py
```

Restart Antigravity after installing. Run the same command with `--status` to verify all eight links, `--repair` to relink missing or moved symlinks, or `--remove` before moving the checkout. Existing unrelated skills are preserved.

### PR Kit command-line tool (`prkit`)

Requires Python 3.10+ on macOS or Linux. From a stable checkout (or an extracted plugin ZIP), install `prkit`, its manual, and its Tealdeer page:

```sh
python3 plugins/token-max/install_prkit.py
export PATH="$HOME/.local/bin:$PATH"
prkit --version
man prkit
tldr prkit
```

Pass `--remove` to unlink only this copy's command and help pages.

### macOS menu bar app and local meter (optional)

Requires macOS 14+ with Swift 6 command line tools, Python 3.12+ (with `venv` and `pip`), and `ripgrep` on `PATH`. From the unpacked plugin directory (`plugins/token-max`):

```sh
python3 meter/setup_meter.py prepare
python3 meter/setup_meter.py start
~/.local/bin/tm-focus status
```

`prepare` creates a private copy at `~/.local/share/token-max-meter`, installs `tiktoken 0.14.0` and `o200k_base` once, builds `~/Applications/Token Max.app`, and creates `tm-focus`, `tm-prkit`, and `token-meter` under `~/.local/bin`. Run `python3 meter/setup_meter.py update` after pulling new changes to refresh the local files and menu bar app while preserving `counts.db` and `.venv`. `start` enables two silent login agents (viewer and once-per-minute background scan). No macOS notifications are sent. Run `python3 meter/setup_meter.py stop` to remove the login agents. See [meter setup and removal](plugins/token-max/meter/README.md).

## Use

These examples use a fake project called `acme/orbit-api`.

### Audit a session in chat

- **Claude:** `/token-max:token-audit Review this session and project.`
- **Codex:** `$token-audit Review this session and project.`
- **Antigravity:** ask for `token-audit` by name on the current session and workspace.

Each actionable finding includes a copyable fix prompt. Ask *"give one combined fix prompt"* to merge them. Audits never edit files or run commands on their own. See [fix prompt examples](https://token-max.swacktech.com/#fix-prompts).

### Scope searches and reads (`tm-focus`)

```sh
tm-focus search 'dispatch_job' src
tm-focus read src/router.py --match 'def dispatch_job' --radius 12
tm-focus handoff NOTES.md --match 'Current task' --radius 15
tm-focus status
```

Use `tm-focus` (installed by `setup_meter.py`) for metered lookups, or run `python3 plugins/token-max/skills/token-focus/scripts/focus.py` directly without the meter. Read the [Token Focus guide](https://token-max.swacktech.com/#token-focus).

- **Generate one observer.** Run `tm-focus observe 123 456` for two existing sessions or `tm-focus observe --launch 2` for independent commands. Use `--watch` for one PR watcher. Review the printed cell before use. The optional meter flags short wait budgets and separates overlapping launches from repeated idle waits. These signals are estimates. Act on each yield. Resume the same live cell. Use `tm-focus continue-cell CELL --budget-ms ORIGINAL` for wait arguments. Use 370000 if you inherit a cell with no known budget. Set `--limit-ms` for a host or authorization limit. Keep ownership on watch exit 124.
- **Plan concurrent waits.** Use `tm-focus wait-plan 55000,110000,165000 55000,110000,165000` to budget two parallel jobs. See [the helper](plugins/token-max/skills/token-focus/SKILL.md#concurrent-jobs) for early completion and errors.
- **Monitor one job.** Use `tm-focus monitor` with a trusted read-only status command. Share one observer across local sessions and keep full evidence.
- **Compare validation runs.** Use `tm-focus delta KEY FILE` for changed lines, `verify` for independent checks, and `checkpoint` and `resume` to preserve handoffs. These opt-in commands retain private snapshots and logs. See [storage and limits](plugins/token-max/meter/README.md#validation-evidence).
- **Right-size reads.** Read `<250`-line files once in full when making several edits; on `>=250`-line files, search first and read non-overlapping slices instead of truncating `cat`.
- **Use one blocking wait.** Wait with `prkit watch` (or one bounded loop) rather than polling logs every few seconds across chat turns.
- **Prepare for compaction.** Around 100k input tokens, save a checkpoint at the next safe boundary. Keep the current model and compaction settings. Pin the revision, files, and next unchecked step. On resume, verify changing state.
- Check `tm-focus status` for reset frequency, low cache reuse, and image alerts with the optional meter. The retained context alert uses 70% of the configured total limit when available. The meter flags three resets in 30 minutes, recovery exceeding 30% of measured fresh input, or two first requests with at least 20,000 fresh tokens and at most half cached in an hour. Large inline images start at 256 KiB of encoded data. These signals only advise.
- Each checkpoint saves a private manifest beside the complete evidence. Confirm the new owner and revalidate jobs, authority, checks, and reviews before a handoff. Keep the current owner until acknowledgment.
- **Check who can write before switching clients.** A checkpoint saves progress. An idle desktop client can still hold the thread's writer lock. If a resume reports `already has an active writer`, stop the handoff. Leave the lock intact. Cancel any queued pause requests and confirm the original owner has resumed work. Verify live jobs, tests, CI, and independent reviews before continuing.
- **Measure a threshold trial.** Keep the global setting fixed. Verify the session override took effect and record actual compactions. Compare uncached input and output per request for similar work with the same model and reasoning effort. Report client changes separately. A failed resume provides no trial sample. Replay alone cannot establish savings.
- Keep small changing reports direct. Auto mode chooses the shorter JSON representation by byte length for complete text. Use regular mode for explicit evidence paths. Replay numeric traces with `python3 scripts/benchmark_thresholds.py < traces.json`. Supply an array of sessions with rows `[first_after_reset, input_tokens, output_tokens]` beginning after a reset. The replay holds median retained input fixed and counts later crossings. It cannot predict cache hits or quality.
- For overlapping source reads, combine up to 16 receipts with `--ack=FIRST,SECOND` on `tm-lines` or `tm-focus read`. Only include complete pages you inspected for this file in the same turn and context. Keep the list fixed while paging. If any receipt fails, read again without acknowledgment. Never reuse across resets, edits, or independent reviews.
- Use `tm-focus observe --batch 123 456` only for independent jobs whose silent successes can wait until the group finishes. Each result stays visible. Output, failures, errors, and pending jobs still surface. Use ordinary observation for time-sensitive follow-up and PR watches.
- For stable repeated reports, `--auto` can return a complete unified diff with `full: false`. Keep the previous baseline in context. Inspect raw files for truncated changes or uncertainty. Use direct output for short reports.
- Run trusted, nonsensitive text reports that need no input with `tm-focus report --auto TURN-RESET -- PROGRAM ARG...`. Use a unique key for each stream and reset. Every call runs the program. Successful UTF-8 reports up to 1 MiB show a preview, changes, or an unchanged status. Inspect both files for truncated changes. Inspect every failure in full. Use fresh output for independent review.
- **Bundle same-file ranges.** Prefer `tm-lines FILE 1 30 TURN-RESET --also 20 45 --also 80 90` over separate reads. Token Max returns lines 1–45 and 80–90 once in source order. It counts 11 duplicate lines and leaves gaps unread. Use up to 16 ranges on `tm-lines` or `tm-focus read`. Check the ranges and keep every argument fixed while following each `--cursor NEXT` until null. Reviewers use fresh `--full` reads. This works within one snapshot without relying on prior delivery.
- **Reduce repeated output.** For a trusted, nonsensitive report with a baseline still in context, `tm-focus report --auto` can select a shorter complete diff with line numbers and no surrounding lines. Check raw evidence on failure or truncation. Use full output for review.
- **Group simultaneous results.** The observer combines notifications for results ready together. Every result stays visible. A failure can wake the caller while another job is pending. Keep urgent work and PR watches separate.
- **Reuse inspected lines automatically.** Start with `tm-lines FILE 1 30 TURN-RESET`. After inspecting the entire result, run `tm-lines FILE 20 45 TURN-RESET --inspected`. This confirms that you inspected **every** prior single-page read of this file in this unique serial context and still have it in view. Token Max finds unchanged spans and returns new lines plus reused ranges. No receipt list is needed. The same option works with `tm-focus read`. Keep it fixed while paging. For partial inspection, use specific receipts instead. After concurrent reads, truncation, edits, or resets, start a new context with `--full`. Reviews always require fresh text. Check `tm-focus read-stats` for automatic reuse counts.
- After compaction, use `tm-focus resume KEY --compact` with the original revision, base, and reviewer to group unchanged files without pending ranges. This keeps all handoff fields, changed or missing files, and pending spans. It omits matching scope metadata. Refresh live checks once and reopen only what needs verification. Check live state and delivery. Use `--brief` for the complete file list.
- For overlapping reads, start with `tm-focus lines FILE 1 40 TURN-RESET`. After inspecting the full page in the same context, pass its receipt to `tm-focus lines FILE 35 70 TURN-RESET --ack=RECEIPT`. Verify reused spans and new lines. Continue with the same selection and acknowledgment until the cursor ends. Use fresh reads after edits, resets, or uncertainty and for independent reviews.

- Fresh slices share 1,800 bytes of escaped text per batch. Follow each cursor. Retry a damaged page separately from its start with `--full --page-bytes 1200`. If needed, increase the budget for long lines. Checksums cover tracked reads too. They never prove inspection. Use `report --auto` for repeated nonsensitive reports and inspect raw failures.
- For a standalone read use `tm-focus sed -n '1,20p;15,40p' FILE`. It returns a merged JSON slice. Follow every cursor. Keep native commands in pipelines and scripts. After repeated cold resets, status reports uncached input on the first requests and how many resets retained images. Checkpoint once when safe. Verify ownership, evidence, pending work and authorization before moving to a fresh thread. Keep all tests and independent reviews.
- For numeric print ranges, use `tm-focus slice FILE '1,20p;15,40p'`. When sharing a response across N reads, pass `--batch-size N` (1 to 8) to each. This divides the text budget. Metadata and long lines can still exceed it. Follow each cursor to the end. A checksum distinguishes intact slices from damaged neighbors. It never proves inspection or permits reuse. After repeated resets with images, check saved evidence before sending it again. Keep all required visual checks and fresh reviews.
- **Read fresh ranges.** For routine reads use `tm-focus slice FILE 1:20 15:40`. It merges up to 16 ranges, skips gaps, and issues no receipts. Keep the same selection through each `--cursor NEXT` until null. Compact text starts at `start`. The default text budget is 1,800 bytes. For reviews use `--full` with a distinct `--reviewer ID`. Use `tm-lines` for serial reuse.
- **Check delivery.** The optional meter flags incomplete rows and truncation warnings. For a saved, unmodified single JSON page with a receipt, run `tm-focus check-page < page.json` in the original session and directory. This compares the retained bytes with the emitted page. It cannot establish inspection. Only acknowledge pages you inspected in this context. On uncertainty restart with `--full --page-bytes 1200` and a new context for tracked reads. Never reuse clipped output.
- **Reduce recovery overhead.** Use `tm-focus resume KEY --lean` with the original scope. A field with `same_as` refers to identical text in another field in this response. Keep every obligation. Refresh live state and inspect pending work. Use `--compact` for literal fields.
- **Check expensive requests.** With the optional meter, `tm-focus status` flags requests with at least 20,000 uncached input tokens over the past hour. Recovery counts cover the first two requests after compaction. Check cold starts and required evidence before changing your workflow.
- **Choose line numbers.** The default for `tm-lines` is now compact. Use `--numbered` for explicit coordinates. Restart unfinished numbered reads from older versions with `--numbered` if needed.
- **Plan reads before opening a file.** Use `tm-lines FILE 1 40 TURN-RESET --also 30 60 --compact`. It merges ranges first and reads one snapshot. Add `--plan` only for a preview without file access. The 11 shared positions may extend beyond the file. They do not prove prior delivery or unchanged content. This helper does not intercept shell commands.
- **Read compact pages.** When `compact=true`, text starts at `start` without line numbers. Short pages, gaps, and full reviews retain numbers. Follow each cursor with the same flags until null. Use fresh `--full` reads with distinct reviewer IDs for independent reviews.

- **Inspect overlapping reads.** In Token Max 0.7.19, start with `tm-focus read FILE --context TURN-RESET --start 1 --end 80`. The helper measures overlap locally. Only after inspecting a complete page in that context can you add `--ack=RECEIPT` on the next selection. Repeat the selection with `--cursor NEXT` until the next cursor is null. Keep the original acknowledgment while paging. For truncated output, retry the same starting page with `--page-bytes 1800`. Use `--full` for a fresh read. A resume clears assisted receipts for this session and directory. Give each worker a separate context and each reviewer a distinct `--reviewer ID`.
- **Check reuse.** Run `tm-focus read-stats` for local page, overlap, fallback, and reused line counts. These counts measure tool output. Account usage also depends on request overhead and caching. Conventional shell reads do not participate.
- **Compare tracked edits.** Use `tm-focus git-diff --base FULL_COMMIT_ID --context TURN-RESET -- PATH` for nonsensitive tracked files. It saves a private patch and compares against an explicitly acknowledged patch with `--ack=RECEIPT`. Inspect both snapshots if the preview is incomplete. Check untracked files separately. Always use fresh evidence for independent reviews.
- **Read fresh ranges.** For routine reads use `tm-focus slice FILE 1:20 15:40`. It merges up to 16 ranges, skips gaps, and issues no receipts. Keep the same selection through each `--cursor NEXT` until null. Compact text starts at `start`. The default text budget is 1,800 bytes. For reviews use `--full` with a distinct `--reviewer ID`. Use `tm-lines` for serial reuse.
- **Check delivery.** The optional meter flags incomplete rows and truncation warnings. For a saved, unmodified single JSON page with a receipt, run `tm-focus check-page < page.json` in the original session and directory. This compares the retained bytes with the emitted page. It cannot establish inspection. Only acknowledge pages you inspected in this context. On uncertainty restart with `--full --page-bytes 1200` and a new context for tracked reads. Never reuse clipped output.
- **Reduce recovery overhead.** Use `tm-focus resume KEY --lean` with the original scope. A field with `same_as` refers to identical text in another field in this response. Keep every obligation. Refresh live state and inspect pending work. Use `--compact` for literal fields.
- **Check expensive requests.** With the optional meter, `tm-focus status` flags requests with at least 20,000 uncached input tokens over the past hour. Recovery counts cover the first two requests after compaction. Check cold starts and required evidence before changing your workflow.
- **Choose line numbers.** The default for `tm-lines` is now compact. Use `--numbered` for explicit coordinates. Restart unfinished numbered reads from older versions with `--numbered` if needed.
- **Plan reads.** Use `tm-focus ranges` to combine overlapping line ranges within a request. By default, it returns every line. Give a unique context label and pass `--reuse RECEIPT` only for a fully inspected page still in context. Refresh saved diffs before reading them. Follow the latest `--cursor` without repeating the ranges. After compaction, use `resume --brief` to find pending work. Never continue past a truncated page. Give independent reviewers separate keys. Use `tm-focus compare BASELINE VARIANT...` to compare each saved run to one baseline. Run every required check for every variant.

## PR Kit

PR Kit bundles six skills for long build logs and multi-session GitHub PR work. GitHub access is **read-only** through your authenticated `gh` command-line tool.

![Multi-session PR coordination diagram for fake acme/orbit-api PR #42](site/assets/multi-session-pr-flow.svg)

| Skill | What it does |
| --- | --- |
| `compact-read` | Returns numbered log excerpts, a byte cursor, and a reusable `@hash` handle |
| `pr-state` | Shares a local board and snapshot of head, base, checks, threads, and owner |
| `pr-watch` | Runs one polling observer per PR and exits only when evidence changes |
| `review-delta` | Separates current-head reviews from older signals and reserves manual requests |
| `session-handoff` | Saves a checkpoint or agreed ownership transfer tied to observed evidence |
| `merge-coordinator` | Serializes one local integration turn per repository and target branch |

Try a fake PR workflow (use `tm-prkit` instead of `prkit` to record meter comparisons):

```sh
prkit read build.log --match 'ERROR:'
prkit refresh acme/orbit-api 42
prkit board acme/orbit-api
prkit delta acme/orbit-api 42
```

For automatic routing, add this rule to your project or personal instructions:

> Use `token-focus` for scoped code lookups, `compact-read` for long logs, `pr-state` for GitHub PR work, `pr-watch` while waiting, and `review-delta` before requesting review. Use `session-handoff` for transfers and `merge-coordinator` for authorized integration. Respect repository policy and user approval.

See the [full PR Kit workflow and limits](https://token-max.swacktech.com/#pr-kit).

## Documentation

- **[Full guide](https://token-max.swacktech.com).** Install options, Token Focus, PR Kit, silent menu bar app, privacy rules, and troubleshooting.
- **[Benchmarks & evidence](https://token-max.swacktech.com/review.html).** Synthetic collector and PR Kit benchmarks, anonymized session replay, research links, and known limits.
- **[Menu bar & meter reference](plugins/token-max/meter/README.md).** Setup, stop, removal, and metric formulas.
- **[Local manual](plugins/token-max/docs/prkit.1).** Available after installing `prkit` via `man prkit` and `tldr prkit`.

## Maintainer checks

Install `requirements-catalog.txt` and `tiktoken==0.14.0` in an isolated `.venv`, stage intended distribution files, and run from the repository root:

```sh
vale sync
vale .
python3 scripts/check_catalog_info.py
python3 scripts/benchmark.py --output site/benchmark.txt
python3 scripts/benchmark_prkit.py --output site/benchmark-prkit.txt
python3 scripts/benchmark_reuse.py
python3 -m unittest discover -s tests
git archive --format=zip "$(git write-tree):plugins/token-max" > site/token-max.zip
python3 scripts/check_site.py
node --check site/site.js
python3 scripts/package_release.py "$(mktemp -d)"
```

The reuse benchmark counts command and output tokens on identical local inputs. It verifies every selected line. Pass `--baseline PATH` for a trusted previous checkout. Receipts vary in length after tokenization. These figures exclude the model and account billing.

See [release and GitHub Pages instructions](https://token-max.swacktech.com/#hosting) for signed tag publishing and deployment setup.
