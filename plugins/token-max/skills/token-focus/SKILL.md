---
name: token-focus
description: Scope searches and file reads, check cache drops and large contexts, and resume from concise handoffs across repositories.
---

Use ~/.local/bin/tm-focus (or python3 scripts/focus.py relative to this skill for unmetered text tools). Run only when useful. No periodic model calls.

- Broad lookup: `tm-focus search 'literal' src` ranks files by hit count. Continue via --offset NEXT. For one known location go straight to read. Use rg directly for regex or when matched lines are needed immediately.
- Targeted read: `tm-focus read FILE --match 'symbol' --radius 12` returns numbered lines around the first literal match at or after --start. Or use --start 30 --end 80. Check through and lines, continue from through + 1 as needed. For large files, long lines or immutable pages use compact-read. Preserve full review coverage.
- Context: at a task boundary or after repeated compaction, run `tm-focus status` once if the meter is installed. It summarizes all local sessions. Batch independent reads, reuse verified excerpts and keep unrelated tasks separate. For large contexts, offer a fresh thread with a concise handoff when safe. Never interrupt critical work or reset automatically.
- Handoff: preserve goal, scope, decisions, ownership, authorization, evidence paths, blockers and remaining checks in a short current section of existing private notes. Resume with `tm-focus handoff NOTES --match 'Current task' --radius 15` or a verified line range. Check adjacent sections if needed. Never create large transcripts just to measure savings.
- Cache: keep stable instructions first and changing details last when controllable. Check model changes, long gaps and changing prefixes on drops. Keep the same model for related tasks when appropriate. Avoid keepalives and speculative provider changes. Cache hits do not imply token savings.

Respect repository rules and sensitive data. Tools use UTF-8 files up to 1 MiB and literal ripgrep searches. Narrow oversized searches. Measurements are optional and local. Never rerun a command solely for credit.
