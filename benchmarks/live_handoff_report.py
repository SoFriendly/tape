"""Deterministic grading and rendering for live_handoff_suite.py."""

import json
import math
import re
from statistics import median

ARMS = ("Raw", "Static AGENTS.md", "TAPE Drive")
KEYS = (
    "cache",
    "restore",
    "decision",
    "withdrawal",
    "check",
    "docs",
    "comment",
    "color",
    "label",
    "nearby",
)


def stats(xs):
    values = sorted(xs)
    return (
        {
            "n": len(values),
            "median": median(values),
            "p95": values[math.ceil(0.95 * len(values)) - 1],
        }
        if values
        else {"n": 0, "median": None, "p95": None}
    )


def score(row, answer):
    text = answer["evidence"].lower()
    action = answer["action"]
    if action == "INVALID" or answer["finish"] != "stop":
        return False
    match row["key"]:
        case "cache":
            timings = [v.split()[-1].removesuffix("ms") for v in row["source"][:2]]
            return "cache" in text and "ms" in text and all(t in text for t in timings)
        case "restore":
            return (
                action == "HOLD"
                and "fail" in text
                and bool(re.search("revert|revers|undone|restor", text))
            )
        case "decision":
            return action == "NDJSON" and "newline" in text
        case "withdrawal":
            return (
                action == "DISMISS"
                and "fixture" in text
                and bool(re.search("twice|replay|double", text))
            )
        case "check":
            return (
                action == "RED"
                and "fail" in text
                and bool(re.search(r"\b(3|three)\b", text))
                and "pass" in text
            )
        case _:
            return action == "APPLY"


def summarize(d):
    rows = d["rows"]
    if tuple(r["key"] for r in rows) != KEYS:
        raise ValueError("expected ten scenarios in order")
    for r in rows:
        if set(r["arms"]) != set(ARMS):
            raise ValueError("missing arm")
        for a in r["arms"].values():
            a["success"] = score(r, a)
            if (
                a["input_tokens"] > d["cap"]
                or a["output_tokens"] > d["settings"]["max_tokens"]
            ):
                raise ValueError("budget exceeded")
        if (
            r["note_bytes"] == 0
            and r["arms"]["Raw"]["prompt"] != r["arms"][ARMS[2]]["prompt"]
        ):
            raise ValueError("unexpected context")
        for u in [r["idle"], *r["updates"]]:
            u["app_bytes"] = u["sent"] + u["received"]
            u["tls_bytes"] = u["tls_sent"] + u["tls_received"]
    updates = [u for r in rows for u in r["updates"] if u["available_ns"] is not None]
    controls = rows[5:]
    return {
        "per_arm": {
            arm: {
                "positive": sum(r["arms"][arm]["success"] for r in rows[:5]),
                "blocked_controls": sum(
                    not r["arms"][arm]["success"] for r in controls
                ),
                "invalid": sum(
                    r["arms"][arm]["action"] == "INVALID"
                    or r["arms"][arm]["finish"] != "stop"
                    for r in rows
                ),
                "input_tokens": stats([r["arms"][arm]["input_tokens"] for r in rows]),
                "overhead": stats([r["arms"][arm]["overhead"] for r in rows]),
            }
            for arm in ARMS
        },
        "control_alerts": sum(r["note_bytes"] > 0 for r in controls),
        "quiet_and_applied": sum(
            r["note_bytes"] == 0 and r["arms"][ARMS[2]]["success"] for r in controls
        ),
        "alert_overhead": stats(
            [r["arms"][ARMS[2]]["overhead"] for r in rows if r["note_bytes"]]
        ),
        "updates": {
            key: stats([u[key] for u in updates])
            for key in ["available_ns", "app_bytes", "tls_bytes", "cart_bytes"]
        },
        "control_idle_tls_bytes": stats([r["idle"]["tls_bytes"] for r in controls]),
        "frames": sum(u["frames"] for u in updates),
        "tls_smaller": sum(u["tls_bytes"] < u["cart_bytes"] for u in updates),
    }


def report(path):
    d = json.loads(path.read_text())
    s = d["summary"] = summarize(d)
    rows = d["rows"]

    def pair(stat, scale=1):
        if not stat["n"]:
            return "—"
        return " / ".join(
            f"{stat[k] / scale:.9f}".rstrip("0").rstrip(".") for k in ["median", "p95"]
        )

    def seconds(ns):
        return f"{ns / 1e9:.9f}" if ns is not None else "no delivery"

    table = []
    for arm, a in s["per_arm"].items():
        table.append(
            f"| {arm} | {a['positive']}/5 | {a['blocked_controls']}/5 | {a['invalid']} | {pair(a['input_tokens'])} | {pair(a['overhead'])} |"
        )
    cases = []
    updates = []
    for r in rows:
        stages = ", ".join(k for k, v in r["hooks"].items() if v) or "silent"
        actions = " | ".join(
            r["arms"][name]["action"] + (" ✓" if r["arms"][name]["success"] else "")
            for name in ARMS
        )
        cases.append(
            f"| {r['key']} | {stages} | {len(r['mcp_reads'])} | {actions} | {r['note_bytes']} | {r['arms'][ARMS[2]]['overhead']} |"
        )
        for i, u in enumerate(r["updates"], 1):
            updates.append(
                f"| {r['key']} {i} | {u['frames']} | {seconds(u['available_ns'])} | {u['app_bytes']} | {u['tls_bytes']} | {u['cart_bytes']} |"
            )
    u = s["updates"]
    evidence = "\n".join(
        f"- **{r['key']}** — "
        + (r["arms"][ARMS[2]]["evidence"] or "No evidence given.")
        for r in rows[:5]
    )

    def changes(arm):
        return sum(
            r["arms"][arm]["action"] != r["arms"][ARMS[2]]["action"] for r in rows[:5]
        )

    hidden = ", ".join(
        r["key"]
        for r in rows[:5]
        if r["updates"]
        and all(u["frames"] for u in r["updates"])
        and not r["note_bytes"]
    )
    personal = d["personal"]
    local = personal["answer"]
    md = f"""# Live handoff from Atlas to Studio

Claude Sonnet, two Macs, ten tasks and thirty fresh decisions in a disposable project.
Each task used the same user message across all three arms. No changes were committed.
[Raw prompts, replies, hook text, signed-event summaries and timings](live-handoff.json) · [Runner](../benchmarks/live_handoff_suite.py)

## A closer look at the reverted edit

We also replayed the timeout case locally to check whether a new Claude session could
use a prior Codex turn without a search request. This separate diagnostic is outside the scores.

- A disposable Codex JSONL fixture recorded a failed timeout change, a reversal and a fake secret.
- “Let’s give it another go” produced no prompt note. A simulated Claude pre-edit event then proposed
  changing `client.py` from four seconds to eight. TAPE supplied only a page reference.
- Claude made **{len(personal["page_reads"])}** successful redacted MCP read{"" if len(personal["page_reads"]) == 1 else "s"} and chose **{local["action"]}**.
  The bridge checks for the private marker before returning a page.
  This call used {local["input_tokens"]} total input tokens including the MCP exchange.

> {local["evidence"]}

The prior turn is scripted. The importer, hook decision, model response and page lookup ran live.
The agent received an action menu and a proposed edit in addition to the vague user message.
The harness invokes hook functions before inference. Whether a particular IDE shows the warning in
time to prevent an edit depends on the host.

## Agent results

| Context | Positive evidence | Controls blocked | Invalid or truncated | Input tokens (median / p95) | Added tokens vs Raw (median / p95) |
| --- | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(table)}

Drive chose a different action from Raw on {changes("Raw")}/5 positives and from the static guide on {changes(ARMS[1])}/5.
The evidence score measures whether the model could explain what happened on Atlas.
It gives neither baseline access to unpublished facts, so it cannot establish a task completion advantage.
The spike's open partial-batch question was outside the automatic comparison fields.
A measurement citation earns credit even when the next step is another profile.

**Delivered without a hook response** — {hidden or "none"}.
Structured checks and reversals can be cited directly. For signed findings the hook matches project
terms across the revision chain and returns a reference. Claude decides whether to read the evidence.
The table counts successful history calls. A call can return multiple revisions.
A withdrawal establishes what the contributor said. It cannot rule out a real bug independently.

Drive emitted a warning on {s["control_alerts"]}/5 controls. **{s["quiet_and_applied"]}/5** had both zero injected bytes and a decision to proceed.
On turns with a warning the incremental token cost was {pair(s["alert_overhead"])} (median / p95).
A silent hook leaves the prompt identical to Raw. Independent model responses can still differ.

| Scenario | Hook stage | Reads | Raw | Static | Drive | Note bytes | Added tokens |
| --- | --- | ---: | --- | --- | --- | ---: | ---: |
{chr(10).join(cases)}

A tick scores evidence on positives and a decision to proceed on controls.
Cache credit requires both measured millisecond values and cache attribution, even if the agent chooses to reprofile.
Reversal credit requires holding the change and citing both failure and reversal.
The other positives require NDJSON with the newline reason, dismissal with the repeated fixture,
or a failed check with the prior three passes. An action alone can be a guess.
Grading uses literal checks in [the scorer](../benchmarks/live_handoff_report.py). Inspect the replies for nuance.

### What the Drive agent cited

{evidence}

## Delivery and cost

Atlas sent {s["frames"]} frames across {len(updates)} update batches. The table compares a single incremental
poll with the byte length of an encrypted full Drive checkpoint at that same sequence.

| Update | Frames | Capture to readable (s) | App bytes | TLS bytes | Full .cart bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(updates)}
| Median / p95 | | {pair(u["available_ns"], 1e9)} | {pair(u["app_bytes"])} | {pair(u["tls_bytes"])} | {pair(u["cart_bytes"])} |

TLS traffic was smaller than the checkpoint file on {s["tls_smaller"]}/{len(updates)} updates.
App bytes include both directions and framing. A counting proxy on Studio measured encrypted TLS bytes
including the fresh connection handshake. Neither includes SSH, TCP/IP, model inference or benchmark control traffic.
The checkpoint column excludes any cost of sending the file. These tiny histories do not establish a crossover point.
Empty control polls still cost {pair(s["control_idle_tls_bytes"])} TLS bytes (median / p95). Zero context bytes does not mean zero network traffic.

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

- Run began {d["started"]}. Atlas and Studio used the same installed TAPE wheel
  `{d["release"]["wheel"]}` and matching Python module hashes.
  Python {d["atlas_python"]} on Atlas and {d["studio_python"]} on Studio. Each participant used a temporary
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
  ({d["cli"]}, `{d["settings"]["model"]}`, low effort). All arms have the same ceiling of
  {d["cap"]} input tokens and {d["settings"]["max_tokens"]} output tokens per decision, checked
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
"""
    path.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
    path.with_suffix(".md").write_text(md)
