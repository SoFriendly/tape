# Would the hook have warned before a repeated edit?

[Atlas counts](reverted-edits-atlas.json) · [Studio counts](reverted-edits-studio.json) · [Runner](../benchmarks/reverted_edits.py)

On December 14, 2026 we scanned 106 Claude Code and 5 Codex main logs on
Atlas and 212 Claude Code and 90 Codex main logs on Studio. Each machine
read its own logs. Only aggregates were retained.

| Local history | Edit proposals | Confirmed applied | Repeats caught | Wrong alerts | Repeats missed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Atlas | 109 | 109 | 0 | 1 | 0 |
| Studio | 718 | 714 | 2 | 1 | 0 |
| Total | 827 | 823 | 2 | 2 | 0 |

Four warnings, two correct under the definition below. Two of 825
negatives triggered a warning (0.24%). Both positives were in Studio
Claude Code sessions and each repeated a line addition or removal after
a reversal **within the same session**. No eligible repeat crossed a
session or agent boundary. A repeated line can be intentional. We have no
evidence that either repeat was a mistake or that a warning saved time.

## What counted

1. Collect timestamped direct Claude Code `Edit` requests and Codex
   `apply_patch` calls with a literal before and after. Deduplicate by
   provider and call ID. Keep the proposal even if the tool later fails.
   Include Claude Code `Write` replacements when the tool result records
   the original file, matching path and proposed new contents. The original
   file is for scoring only. The hook sees only the proposed arguments.
   All 827 eligible proposals came from Claude Code (799 direct edits and
   28 whole-file replacements). No direct Codex patch qualified.
   Shell and JavaScript wrappers, writes without a known original,
   natural-language proposals, subagents and edits outside recorded
   sessions are outside the denominator.
2. Independently walk earlier successful results in time order. A positive
   requires an edit A → B, a confirmed inverse B → A, then a proposal A → B
   in the same working directory and file. Compare whole edits and literal
   line changes within larger edits, including additions and deletions.
   Line comparisons skip whitespace-only changes, short lines and ambiguous
   replacements of unequal length. This is a mechanical proxy for retrying
   an approach. No independent human established semantic equivalence.
3. Run the collector and pre-edit warning code against the logged arguments.
   Restrict cards to timestamps strictly before the latest user prompt
   preceding that request, as a proxy for capture at the previous stop.
   Use disposable deduplication state. Historical Git conditions are unknown.
   Count a hit only when the warning cites the actual inverse result's
   session and turn. A different warning counts against precision even if
   it legitimately identifies a separate failed check.
4. Model setup in every observed proposal directory, plus currently
   registered project roots. An absolute edit may target a second registered
   checkout. Replaying with just the current local and paired registries
   (69 Atlas and 699 Studio proposals from registered directories) caught
   both repeats, emitted one wrong warning and missed none across the same
   full cohort. Registration today cannot establish past hook installation.

This is a **development replay**. We inspected the first misses and changed
the matcher using these histories. An exploratory file-based pass over the original 799 direct edits missed
both repeats and produced eight unmatched alerts. It used immediate capture,
so it is not a controlled comparison. The revised matcher uses private
change fingerprints for structured edits and routes registered paths.
The labels and matcher both use literal changes. Two positives are too few
to claim reliable automatic recall. No live hook invocation, agent response
or prevented repeat was measured. The [cross-agent test](../tests/test_auto_attempts.py)
uses generated inputs.

Run `uv run python -m benchmarks.reverted_edits` on each source machine.
The runner reads local histories and project registrations, never executes
logged commands, and prints aggregate JSON. Counts can change as logs grow.
