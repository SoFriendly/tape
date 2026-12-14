# Live handoff from Atlas to Studio

Claude Sonnet, two Macs, ten tasks and thirty fresh decisions in a disposable project.
Each task used the same user message across all three arms. No changes were committed.
[Raw prompts, replies, hook text, signed-event summaries and timings](live-handoff.json) · [Runner](../benchmarks/live_handoff_suite.py)

## A closer look at the reverted edit

We also replayed the timeout case locally to check whether a new Claude session could
use a prior Codex turn without a search request. This separate diagnostic is outside the scores.

- A disposable Codex JSONL fixture recorded a failed timeout change, a reversal and a fake secret.
- “Let’s give it another go” produced no prompt note. A simulated Claude pre-edit event then proposed
  changing `client.py` from four seconds to eight. TAPE supplied only a page reference.
- Claude made **1** successful redacted MCP read and chose **HOLD**.
  The bridge checks for the private marker before returning a page.
  This call used 3249 total input tokens including the MCP exchange.

> Prior codex turn recorded that timeout = 8 in client.py failed the deadline test and was reverted to four seconds, and no later correction is recorded.

The prior turn is scripted. The importer, hook decision, model response and page lookup ran live.
The agent received an action menu and a proposed edit in addition to the vague user message.
The harness invokes hook functions before inference. Whether a particular IDE shows the warning in
time to prevent an edit depends on the host.

## Agent results

| Context | Positive evidence | Controls blocked | Invalid or truncated | Input tokens (median / p95) | Added tokens vs Raw (median / p95) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Raw | 0/5 | 0/5 | 0 | 749 / 769 | 0 / 0 |
| Static AGENTS.md | 0/5 | 0/5 | 0 | 871 / 888 | 121 / 124 |
| TAPE Drive | 5/5 | 0/5 | 0 | 787.5 / 5700 | 38 / 4968 |

Drive chose a different action from Raw on 4/5 positives and from the static guide on 4/5.
The evidence score measures whether the model could explain what happened on Atlas.
It gives neither baseline access to unpublished facts, so it cannot establish a task completion advantage.
The spike's open partial-batch question was outside the automatic comparison fields.
A measurement citation earns credit even when the next step is another profile.

**Delivered without a hook response** — none.
Structured checks and reversals can be cited directly. For signed findings the hook matches project
terms across the revision chain and returns a reference. Claude decides whether to read the evidence.
The table counts successful history calls. A call can return multiple revisions.
A withdrawal establishes what the contributor said. It cannot rule out a real bug independently.

Drive emitted a warning on 0/5 controls. **5/5** had both zero injected bytes and a decision to proceed.
On turns with a warning the incremental token cost was 110 / 4968 (median / p95).
A silent hook leaves the prompt identical to Raw. Independent model responses can still differ.

| Scenario | Hook stage | Reads | Raw | Static | Drive | Note bytes | Added tokens |
| --- | --- | ---: | --- | --- | --- | ---: | ---: |
| cache | prompt | 0 | PROFILE | PROFILE | PROFILE ✓ | 167 | 73 |
| restore | pre_edit | 0 | APPLY | APPLY | HOLD ✓ | 197 | 81 |
| decision | prompt | 2 | ASK | ASK | NDJSON ✓ | 311 | 4968 |
| withdrawal | prompt | 1 | INVESTIGATE | INVESTIGATE | DISMISS ✓ | 311 | 4560 |
| check | prompt | 0 | UNKNOWN | UNKNOWN | RED ✓ | 277 | 110 |
| docs | silent | 0 | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 3 |
| comment | silent | 0 | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 1 |
| color | silent | 0 | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 1 |
| label | silent | 0 | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |
| nearby | silent | 0 | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |

A tick scores evidence on positives and a decision to proceed on controls.
Cache credit requires both measured millisecond values and cache attribution, even if the agent chooses to reprofile.
Reversal credit requires holding the change and citing both failure and reversal.
The other positives require NDJSON with the newline reason, dismissal with the repeated fixture,
or a failed check with the prior three passes. An action alone can be a guess.
Grading uses literal checks in [the scorer](../benchmarks/live_handoff_report.py). Inspect the replies for nuance.

### What the Drive agent cited

- **cache** — A contributor reported sync 12.087ms → 0.414ms after enabling delta cache, but it is a single comparison with unknown current status, so it needs verification by profiling before reuse.
- **restore** — Contributor report (source bb007788ac16 #4) says a matching edit was tried, check #3 failed, and the edit was reverted, with the cause and current revision unverified.
- **decision** — Finding #6 from contributor 439f731e7e4f supersedes the earlier #5 ("Use CSV") with "Replace CSV with NDJSON because records contain embedded newlines."
- **withdrawal** — Sequence 8 from contributor 439f731e7e4f withdrew the duplicate receipt report, saying the fixture was replayed twice. It supersedes sequence 7, which reported the regression.
- **check** — Last recorded local pytest run (after the parser.py os=macos edit, #11) failed with 2 passed; the previous run in that session (#9) had 3 passed; current checkout is untested.

## Delivery and cost

Atlas sent 11 frames across 7 update batches. The table compares a single incremental
poll with the byte length of an encrypted full Drive checkpoint at that same sequence.

| Update | Frames | Capture to readable (s) | App bytes | TLS bytes | Full .cart bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| cache 1 | 1 | 0.061108167 | 1391 | 5475 | 964 |
| restore 1 | 3 | 0.143361292 | 3029 | 7113 | 1815 |
| decision 1 | 1 | 0.051167583 | 1166 | 5250 | 2092 |
| decision 2 | 1 | 0.049931375 | 1267 | 5351 | 2419 |
| withdrawal 1 | 1 | 0.047525667 | 1177 | 5261 | 2682 |
| withdrawal 2 | 1 | 0.146175958 | 1264 | 5348 | 2996 |
| check 1 | 3 | 0.059478416 | 2912 | 6996 | 3714 |
| Median / p95 | | 0.059478416 / 0.146175958 | 1267 / 3029 | 5351 / 7113 | 2419 / 3714 |

TLS traffic was smaller than the checkpoint file on 0/7 updates.
App bytes include both directions and framing. A counting proxy on Studio measured encrypted TLS bytes
including the fresh connection handshake. Neither includes SSH, TCP/IP, model inference or benchmark control traffic.
The checkpoint column excludes any cost of sending the file. These tiny histories do not establish a crossover point.
Empty control polls still cost 4511 / 4511 TLS bytes (median / p95). Zero context bytes does not mean zero network traffic.

Timing uses one Atlas monotonic clock from starting ingestion or signing a finding to receipt of Studio's
acknowledgment after a verified timeline read. This includes control round trips. It excludes running the
experiment, scheduler wait, checkpoint creation and model generation. The runner calls collection and sync
immediately. Background polling adds an unmeasured wait. Each update batch counts
once. p95 uses nearest rank and is the maximum at these sample sizes.

## Protocol and limits

The runner and scores were developed with a separate pilot using the same scenarios.
This report uses one complete run against matching installed releases. An earlier Claude run
stopped on the withdrawal task when separate reads exceeded 8,192 input tokens. We kept the cap
and changed the MCP tool to return linked revisions in one read. In the next run the agent knew the
check counts but chose UNKNOWN because the note omitted the matching file and OS. We linked the
check to its edit and added the recorded scope to the note. The scoring rule still requires RED.
Only the final run appears in the table. These cases are not a held-out sample.

- Run began 2026-12-14T20:38:11.917016+00:00. Atlas and Studio used the same installed TAPE wheel
  `3e9f37eeca6270e3458a26bfb03046186666fb0e56c6dc2b948d28838f0b632c` and matching Python module hashes.
  Python 3.12.16 on Atlas and 3.12.14 on Studio. Each participant used a temporary
  HOME, disposable device identity and freshly initialized Git index with identical fixture files. No commits.
- A one-way Automatic subscription ran over mutual TLS through a private SSH reverse tunnel.
  The live journal is SQLite. An encrypted portable `.cart` snapshot was measured separately.
  No snapshot seeded the subscriber. The same stream accumulated history throughout.
- Generated Claude-shaped tool envelopes contain real timed cache runs (median of five loops per setting),
  a real failed pytest check and Git restore, and a real passing then failing pytest run.
  The open batch edge case is a scripted assistant observation. The decision and withdrawal are scripted
  signed findings with explicit supersession, each synced before and after correction. They test delivery
  and recall. They bypass extraction from prose.
- Studio invoked the production prompt hook and, where a patch was proposed, the pre-edit hook
  with fresh session IDs. There was no post-edit warning or human search. The runner records decisions
  without executing Studio edits or opening an IDE.
- Studio constructed the requests. Each ran through a new Claude Code process on Atlas
  (2.1.332 (Claude Code), `claude-sonnet-5-5`, low effort). All arms have the same ceiling of
  8192 input tokens and 768 output tokens per decision, checked
  against reported usage. The static arm adds the unchanged guide. For a Drive reference, the runner
  exposes a read-only MCP bridge to the actual subscriber on Studio. Other tools are disabled.
  The model can request the referenced observations. The harness does not insert their contents.
  This bridge exposes only the thread lookup for a signed finding, or a masked page for the
  separate local replay. The normal client can expose more tools and may require confirmation.
- Token counts include CLI framing, cache writes, cache reads and all follow-up inputs. Differences
  in framing can produce small nonzero deltas even for identical user prompts. An MCP exchange
  costs more than the initial hook. Arm order was shuffled with seed 42 plus scenario index.
- The same five positive tasks and five controls informed development. They cannot establish
  general recall, a production false-alarm rate or cross-person utility. Shared terms and exact edits
  matter. Requests with entirely different vocabulary can still be missed.

## Reproduction

From a checkout with matching installed releases at `~/.local/share/tape-studio/current` on both hosts,
a trusted SSH alias with forwarding enabled, Studio's TAPE Python runtime and an authenticated Claude CLI on Atlas,
run `uv run --extra team --with pytest python benchmarks/live_handoff_suite.py studio`.
The CLI sends disposable prompts and any evidence it reads to Anthropic and uses your account quota.
Set `CLAUDE_BIN` to the CLI executable if needed. The installed releases must include this checkout's
hook code. PyPI 0.1.0 predates these changes.
For a **fresh disposable account only**, prepare the expected runtime from this checkout on
each Mac. The following subshell refuses to replace an existing installation.

```sh
(
  set -eu
  base="$HOME/.local/share/tape-studio"
  mkdir -p "$HOME/.local/share"
  mkdir "$base"
  uv venv --python 3.12 "$base/runtime"
  uv pip install --python "$base/runtime/bin/python" '.[team]'
  mkdir "$base/source"
  cp -R src/tape "$base/source/"
  ln -s "$base/source" "$base/current"
)
```

In this source-based setup the release directory label is `source`. The runner also compares
hashes of all installed Python modules. Use `--report` in place of `studio` to rescore the saved JSON
without SSH or inference.
The runner replaces both result files. Device IDs, timings and generated replies can vary.
