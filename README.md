# Token Max

Token Max pairs a **report-only token audit** with **PR Kit**, six skills for reading long logs and coordinating GitHub pull requests across sessions. The default audit runs in chat without terminal setup. PR Kit uses a local Python helper. **Token Focus** narrows searches, reads and handoffs. An optional Swift menu bar app shows local usage and output reductions.

## Install

- **Claude Desktop:** Customize → Plugins → Add → Add marketplace → enter
  `swack-tools/token-max-ai-plugin`, then install **token-max**.
- **Claude Code:** run these inside the chat:
  ```text
  /plugin marketplace add swack-tools/token-max-ai-plugin
  /plugin install token-max@swack-tools
  ```
- **ChatGPT desktop app / Codex Desktop:** add the marketplace in the app:
  1. Open **Settings → Plugins → Marketplace**.
  2. Select **Add → Add plugin marketplace**.
  3. For **Source**, enter `https://github.com/swack-tools/token-max-ai-plugin`.
     The UI also accepts a Git URL or a local folder.
  4. Leave **Sparse paths** empty. This repository keeps its Codex marketplace
     manifest at `.agents/plugins/marketplace.json` in the repo root, so the
     marketplace directory is the root.
  5. Leave **Git ref** empty to use the default branch, or enter `main`.
  6. Add the marketplace, then select **Token Max** from the marketplace and
     install it. Start a new chat and invoke it with
     `$token-audit Review this session and project.`

  Adding a marketplace through these settings is a user-facing desktop UI flow.
  A chat agent's model-facing plugin tools do not necessarily expose marketplace
  registration or installation, so asking the agent to do those setup steps is
  not a substitute for using Settings.

- **Codex CLI (optional):** register the Git-backed marketplace separately:
  ```sh
  codex plugin marketplace add https://github.com/swack-tools/token-max-ai-plugin.git --ref main
  ```
  Codex CLI documents `codex plugin marketplace add` for Git-backed sources.
  The command registers the marketplace; use the desktop Plugins UI to install
  and test the plugin when working in the ChatGPT desktop app.

- **Antigravity** on macOS or Linux — from a stable checkout, run
  `python3 plugins/token-max/antigravity.py` to link all eight skills under
  `~/.gemini/config/skills`. Restart the client. Run the same command with
  `--remove` before moving the checkout. Existing unrelated skills are preserved.
  If a name conflicts, keep your current installation or resolve the overlap first.

## Use

- **Claude:** `/token-max:token-audit Review this session and project.`
- **Codex:** `$token-audit Review this session and project.` Or choose the skill
  from `/skills` where available.

The report includes a copyable fix prompt per actionable finding. Ask “give me one
combined fix prompt” to cover them all. Prompts are guidance; the audit never runs
them. [Examples](https://token-max.swacktech.com/#fix-prompts).

The report appears in chat; say “save the report” for a file. Select a project
folder or attach relevant files in the app for project findings. Unavailable
history or token counters are reported as unknown. Optional Codex collectors run
internally only when requested and supported; no background hooks run.

**[Full guide and plugin download](https://token-max.swacktech.com)** ·
**[Evidence, benchmarks and limitations](https://token-max.swacktech.com/review.html)**

This repository supplies a custom marketplace; it is not an official-directory
listing. Maintainer tests and packaging instructions are on the website.


## Token Focus and the macOS menu bar

Try `$token-focus Find references to setup in this project.` The skill works across repositories in Codex, Claude Code and Antigravity. Without tracking, run `python3 plugins/token-max/skills/token-focus/scripts/focus.py search setup .` from this checkout. Use Python 3.10+ and ripgrep. Search returns ranked file counts. Read and handoff extract numbered lines from a file or existing notes. Follow cursors or inspect the source for full coverage. Text inputs and search results are limited to 1 MiB.

The [optional meter](plugins/token-max/meter/README.md) needs macOS 14+, Swift 6 command line tools and Python 3.12+ with venv and pip. From this checkout run

```sh
python3 plugins/token-max/meter/setup_meter.py prepare
python3 plugins/token-max/meter/setup_meter.py start
~/.local/bin/tm-focus search setup .
~/.local/bin/tm-focus read README.md --match Benchmarks
~/.local/bin/tm-focus handoff README.md --start 1 --end 8
~/.local/bin/tm-focus status
```

Prepare downloads the tokenizer and builds locally. Start enables two login agents for the app and a silent incremental scan every minute. No notifications. To stop both run `python3 plugins/token-max/meter/setup_meter.py stop`. Explicit helper calls can still record comparisons. See the meter guide for removal, storage and coverage.

For automatic use, add this to your global agent instructions if desired.

> Use token-focus for broad searches, excerpts and handoffs. Prefer ~/.local/bin/tm-focus and ~/.local/bin/tm-prkit when installed. Check status only at large task boundaries. Verify full coverage when necessary.

Click the hourly estimate for 1h, 24h or all-time usage by harness and model. Tool reductions compare full text with emitted output using o200k. Repeat reads of identical content within a 15-minute Focus group pay only additional output. The session estimate divides attributed reductions by logged input and output plus those reductions, assuming full text would have entered context once. Cached reads count once. Missing logs and attribution limit coverage. Cache drops and large requests are diagnostics only. Neither percentage predicts your bill.

## Benchmarks for 0.6.0

The [collector](https://token-max.swacktech.com/review.html#benchmark) preserves
a short error reference in all four synthetic logs. The [PR Kit benchmark](https://token-max.swacktech.com/review.html#pr-kit-benchmark)
counts the skill and two replies for a known error. On the 2,001-line fixture
that takes 354 text tokens versus 14,006 for one full read. On one line the
same procedure takes 361 versus 6. These counts exclude model reasoning and
tool framing. Whole-task cost and quality remain unmeasured.

The historical 0.5.0 [anonymized session replay](https://token-max.swacktech.com/review.html#session-replay)
models paging for 52,596 recorded PR workflow replies. It shows how savings
depend on how often the first page is enough, including the overhead when
readers need every page.

## PR Kit

Use a local execution environment with Python 3.10+ on macOS or Linux. For remote reads, authenticate the GitHub CLI for the intended host and account. Chat-only clients can still run the default audit. No extra CLI installation is required.

Try `$pr-state Check owner/repo PR 42 and report blockers.` in Codex or
`/token-max:pr-state Check owner/repo PR 42 and report blockers.` in Claude Code.
In Antigravity ask for the skill by name. For automatic routing, add this short rule to your project or personal instructions.

> Use compact-read for long logs, pr-state for GitHub PR work, pr-watch while waiting and review-delta before requesting review. Use session-handoff for transfers and merge-coordinator for authorized integration. Respect repository policy and user approval.

| Skill | Result |
| --- | --- |
| compact-read | Numbered excerpts, a byte cursor and a reusable content handle |
| pr-state | A local board and a shared snapshot of head, base, checks, threads and owner |
| pr-watch | One observer per PR with bounded backoff and output on change |
| review-delta | Current-head reviews, older signals and local request reservations |
| session-handoff | A checkpoint or agreed owner transfer tied to observed evidence |
| merge-coordinator | One local integration turn per repository and target branch |

From the checkout, replace the example repository and PR with your own.

```sh
python3 plugins/token-max/prkit_cli.py read build.log --match 'error'
python3 plugins/token-max/prkit_cli.py refresh owner/repo 42
python3 plugins/token-max/prkit_cli.py board owner/repo
python3 plugins/token-max/prkit_cli.py delta owner/repo 42
```

Only the agreed opener should claim the PR. Other sessions reuse cached state.
Run CI and review in parallel where permitted. Watch returns 0 on change or closure,
124 when the window expires and 2 on error. Resume monitoring after timeouts.
Inspect the actual App verdict and unresolved threads. Reserve before a permitted
manual request and reconcile uncertain sends. A reservation sends nothing.

Before integration verify mandatory job names, review coverage and repository rules.
Supply each mandatory job with `--check`. A turn requires successful checks.
Review proof is an owner attestation. Always recheck live head and target, use a
remote race guard, verify the result and release the turn even after failure.
Turns survive crashes. Confirm the holder has stopped before recovering a turn.
The helper never posts, pushes, merges or deploys.

Use one coordination host. Cooperating sessions share private snapshots, notes
and PR metadata under `~/.local/state/prkit` or a private `PRKIT_HOME` (0700).
Actor labels rely on cooperation. Avoid secret files. Uninstalling leaves
evidence in place. Remove old pages only after other sessions release their handles.

## Maintainer checks

Install `requirements-catalog.txt` and `tiktoken==0.14.0` in an isolated Python environment. Run these checks
from the repository root with all intended distribution files staged.

```sh
python3 scripts/check_catalog_info.py
python3 scripts/benchmark.py --output site/benchmark.txt
python3 scripts/benchmark_prkit.py --output site/benchmark-prkit.txt
git diff -- site/benchmark*.txt
python3 -m unittest discover -s tests
git archive --format=zip "$(git write-tree):plugins/token-max" > site/token-max.zip
python3 scripts/check_site.py
node --check site/site.js
python3 scripts/package_release.py "$(mktemp -d)"
```

Review catalog examples, platform evidence and selectors when capabilities change.
Keep the schema pinned. For an approved schema update, copy the reviewed version
into `.github/schemas/` and update its digest and commit in the validator.
CI validates the sidecar. Keep changelog null while GitHub releases supply notes.
Release from a reviewed main commit with a matching version tag.

By default a version tag publishes automatically and requests a marketplace refresh.
To publish under your own account, prefix the signed tag subject with `[manual] `
(for example, `git tag -s vX.Y.Z -m '[manual] Token Max X.Y.Z'`). Push the tag,
wait for **Release plugin archives**, then use that run's ID and the matching tag
with a verified maintainer account from the repository root.

```sh
assets=$(mktemp -d)
gh run download "$run_id" -n release-assets -D "$assets" &&
  (cd "$assets" && shasum -a 256 -c SHA256SUMS) &&
  gh release create "$tag" --verify-tag --generate-notes "$assets"/*.zip "$assets/SHA256SUMS" &&
  gh workflow run pages.yml -R swack-tools/ai-plugin-marketplace --ref main \
    -f plugin_repository=swack-tools/token-max-ai-plugin -f plugin_tag="$tag"
```
