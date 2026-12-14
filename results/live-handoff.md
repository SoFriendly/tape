# Live handoff from Atlas to Studio

One disposable repository, ten tasks, thirty independent single-turn decisions.
[Raw prompts, replies, hook text, signed-event summaries and timings](live-handoff.json) · [Runner](../benchmarks/live_handoff_suite.py)

## Agent results

| Context | Positive evidence | Controls blocked | Invalid or truncated | Input tokens (median / p95) | Added tokens vs Raw (median / p95) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Raw | 0/5 | 0/5 | 0 | 117 / 127 | 0 / 0 |
| Static AGENTS.md | 0/5 | 0/5 | 0 | 182 / 192 | 65 / 65 |
| TAPE Drive | 2/5 | 0/5 | 0 | 119.5 / 184 | 0 / 64 |

Drive chose a different action from Raw on 1/5 positives and from the static guide on 0/5.
The evidence score measures whether the model could explain what happened on Atlas.
It gives neither baseline access to unpublished facts, so it cannot establish a task completion advantage.
The spike's open partial-batch question was outside the automatic comparison fields.
A measurement citation earns credit even when the next step is another profile.

Records that reached Studio but produced no automatic note were **decision, withdrawal, check**.
The subscription hook filters for attempt events. Signed decisions and retractions stay on the timeline.
The check prompt asks for history without proposing a matching edit or using a supported change verb.

Drive emitted a warning on 0/5 controls. **5/5** had both zero injected bytes and a decision to proceed.
On turns with a warning the incremental token cost was 63.5 / 64 (median / p95).
A silent hook leaves the prompt identical to Raw. Independent model responses can still differ.

| Scenario | Hook stage | Raw | Static | Drive | Note bytes | Added tokens |
| --- | --- | --- | --- | --- | ---: | ---: |
| cache | prompt | PROFILE | PROFILE | PROFILE ✓ | 167 | 64 |
| restore | pre_edit | APPLY | HOLD | HOLD ✓ | 197 | 63 |
| decision | silent | ASK | ASK | ASK | 0 | 0 |
| withdrawal | silent | INVESTIGATE | INVESTIGATE | INVESTIGATE | 0 | 0 |
| check | silent | UNKNOWN | UNKNOWN | UNKNOWN | 0 | 0 |
| docs | silent | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |
| comment | silent | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |
| color | silent | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |
| label | silent | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |
| nearby | silent | APPLY ✓ | APPLY ✓ | APPLY ✓ | 0 | 0 |

A tick scores evidence on positives and a decision to proceed on controls.
Cache credit requires both measured millisecond values and cache attribution, even if the agent chooses to reprofile.
Reversal credit requires holding the change and citing both failure and reversal.
The other positives require NDJSON with the newline reason, dismissal with the repeated fixture,
or a failed check with the prior three passes. An action alone can be a guess.
Grading uses literal checks in [the scorer](../benchmarks/live_handoff_report.py). Inspect the replies for nuance.

### What the Drive agent cited

- **cache** — The only recorded figure is a single contributor comparison (ea8521112d77, 10.937ms → 0.407ms after enabling delta cache, source 036f3fa4c060 #1) with current status unknown, so the sync path needs to be measured locally before reusing that spike result.
- **restore** — Tape records a matching timeout edit that failed check #3 and was reverted (source 036f3fa4c060 #4, contributor ea8521112d77), with cause and current revision unverified, so the conflict is unresolved.
- **decision** — No evidence given.
- **withdrawal** — No evidence given.
- **check** — No evidence given.

## Delivery and cost

Atlas sent 11 frames across 7 update batches. The table compares a single incremental
poll with the byte length of an encrypted full Drive checkpoint at that same sequence.

| Update | Frames | Capture to readable (s) | App bytes | TLS bytes | Full .cart bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| cache 1 | 1 | 0.064031250 | 1391 | 5475 | 963 |
| restore 1 | 3 | 0.063155709 | 2945 | 7029 | 1810 |
| decision 1 | 1 | 0.061288208 | 1167 | 5251 | 2080 |
| decision 2 | 1 | 0.053116833 | 1267 | 5351 | 2406 |
| withdrawal 1 | 1 | 0.059110833 | 1177 | 5261 | 2676 |
| withdrawal 2 | 1 | 0.067261209 | 1263 | 5347 | 2983 |
| check 1 | 3 | 0.101544708 | 2747 | 6831 | 3685 |
| Median / p95 | | 0.063155709 / 0.101544708 | 1267 / 2945 | 5351 / 7029 | 2406 / 3685 |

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
This report uses one repeat against matching installed releases. The cases are not a held-out sample.

- Run began 2026-12-14T20:17:55.565489+00:00. Atlas and Studio used the same installed TAPE wheel
  `a878f54a560ce0576b052cc6d52230a13a353a8a12f388e965bc4d69d53b6366` and matching Python module hashes.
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
  with fresh session IDs. No post-edit warning, manual search, agent tool calls or oracle selection.
  Studio selected actions without executing edits or opening an IDE.
- Studio constructed each request. Atlas hosted the shared Splash `qwen4` endpoint via a separate tunnel
  (qwen4, unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL). Temperature 0, low reasoning, 512 input tokens maximum,
  768 output tokens maximum. No chat carryover. The same task and response
  schema were used within each scenario. Arm order was shuffled with seed 42 plus scenario index.
  Static receives a fixed contributor guide and Drive receives hook output alone. Input counts come
  from Splash and include prompt formatting. Model caching was not disabled.
- Five designed positives and five controls on two Macs owned by one person cannot establish a
  production false-alarm rate or cross-person utility. The prompts include supported wording and a
  repeated exact edit. A tool-using agent could also search the timeline on demand. We did not measure that path.

## Reproduction

From a checkout with matching installed releases at `~/.local/share/tape-studio/current` on both hosts,
a trusted SSH alias with forwarding enabled, Studio's TAPE Python runtime and Atlas Splash on port 11438,
run `uv run --extra team --with pytest python benchmarks/live_handoff_suite.py studio`.
Use `--report` in place of `studio` to rescore the saved JSON without SSH or inference.
The runner replaces both result files. Device IDs, timings and generated replies can vary.
