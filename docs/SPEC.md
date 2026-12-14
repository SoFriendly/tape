# TAPE · Temporal Agent Persistence Engine

One package, `tape-memory`, supplies the embedded SDK and the `tape-mcp` server, read-only by default.

## What runs today

The host records actions, their results and the complete structured state after each action.
TAPE seek stores independently decodable events in SQLite with Zstandard page dictionaries.
The model can ask for a field by action, occurrence, outcome and side of the transition.
A caller can pin a failure, fork its history and run candidate fixes in isolated worktrees.
The host owns the worktrees, tests and external side effects. [Coding example](../examples/coding_agent_replay.py)

### Query a change from a fresh agent

For a custom agent, game or assistant, record state after each event.
Here one assistant changes a delivery time twice. Another opens the tape
and asks what the schedule said immediately before and after the second change.

```python
from tape import Memory

with Memory("delivery.cart") as history:
    history.record_many([
        ("schedule", {"window": "morning"}, None, True),
        ("reschedule", {"window": "afternoon"}, None, True),
        ("reschedule", {"window": "evening"}, None, True),
    ])

with Memory("delivery.cart", read_only=True) as history:
    for side in ("before", "after"):
        result = history.lookup("reschedule", "window", occurrence=2, side=side)
        print(f"{side}: {result['value']}")  # before: afternoon → after: evening
```

Connect [Recorder](SPEC.md#record-an-agent-loop) to your host’s callbacks
for automatic capture. Choose what to record and redact sensitive inputs first.
The SDK writes the data you supply. Keep private archives out of source control.

For a single archive, launch `tape-mcp --archive /absolute/path/delivery.cart`
from an MCP client. Anyone with access to that server can read the archive.
[Archive examples and MCP tools](ARCHIVES.md) · [Simulate alternative outcomes](SPEC.md#timeline-control)

### Record an agent loop

The public [Recorder](../src/tape/recording.py) wraps an open `Memory` archive. Use one
archive per session. Your application decides which session the caller may access.
The delivery example above uses only the SDK.

| Host event | Call | Result |
|---|---|---|
| A user message arrives | `recorder.on_user(text)` | Saves the message and returns evidence from earlier turns, or an empty string |
| A tool finishes | `recorder.on_tool(name, result, status="ok")` | Saves text or a JSON result and returns its zero-based turn |
| A final answer is ready | `recorder.on_assistant(text)` | Saves the answer and returns its turn |

Pass an optional `timestamp` to any hook. Insertion order defines the timeline.
Send only content you intend to keep. The SDK does not redact, encrypt or expire it.
The host decides whether to add retrieved evidence to a prompt. Treat it as untrusted.

For structured lookup, return a JSON object with a short `event` name and a complete
post-event `state` dictionary. A field query with `side="before"` reads the preceding
snapshot from the same tool, skipping intervening messages. Keep a separate stream
for each independent entity. A missing or partial snapshot cannot reveal omitted facts.
For arbitrary text, filter by `role`, `tool` or literal `contains`. An `offset` counts
recorded items, including messages. Use `turn`, `start` and `limit` to read longer text.

Automatic recall scans prior events for matching event and field names, including
multiword identifiers such as `delivery_window`. It can also surface a relevant earlier
user statement. It does not run a second model. The [Hermes adapter](HERMES.md)
uses these same hooks through a separate worker. Its redaction and session management
are host-specific.

For indexed queries over compact, fixed-schema state, use `Memory.record` and
`Memory.lookup` directly in their own archive. Recorder stores tool snapshots in text
pages alongside event metadata, so the two archive layouts should stay separate.

### Timeline control

A replayable coding checkpoint needs the exact revision and local changes, the factual
turn and tool evidence, the model and tokenizer revision, and the input prefix. Record
whether inference resumed from a verified KV snapshot, reused a cached prefix or replayed
the input. Only a verified snapshot supports a claim of KV restoration. A Git revision
alone cannot reproduce an unsaved worktree or a running service.

### Large tool outputs

Use a new archive for this example. Capture the output in the host's tool completion handler.
Filter secrets before recording. Every reader of the archive can retrieve the text.

```python
from tape import Memory

with Memory("tests.cart") as log:
    log.record("edit", {"status": "changed"})
    turn = log.record_tool("test", {"status": "failed"},
                           "collecting\n" * 5000 + "FAILED test_auth\n", success=False)
    page = log.recall(turn)[1][0]["outcome"]
    assert log.page_read(page["page_id"]).endswith("FAILED test_auth\n")
```

The event and compressed UTF-8 output commit in one SQLite transaction. The event holds the
archive-local page ID, original byte count and SHA-256. The SDK verifies the entire output on read.
Line selection limits returned text. Reading currently decompresses the entire result in memory.

Start `tape-mcp --archive tests.cart` from a client. Use `recall` to find a matching turn,
then `turn` to get its `events[0].outcome.page_id`. For this example the request to `page_read` is

```json
{"page_id":"p_1","mode":"grep","query":"FAILED","max_chars":1024}
```

- `lines` returns numbered lines with original terminators. `grep` selects lines by literal substring.
  Pass `next_line` and `next_char` as `start_line` and `start_char` until the cursor is null.
  Lines start at one and character offsets at zero. Each response includes at most 100 lines.
- `head_tail` returns the beginning, end and omitted character count.
- `max_chars` limits output text to 1–16,384 Unicode characters, default 4,096.
  JSON framing, escaping and tool metadata cost additional tokens. The server never executes stored output.

### Automatic capture in an agent loop

Use one dedicated archive per conversation and branch. Pass the complete original OpenAI-style
message list to `ToolPager.prepare` before each inference. The host must expose `page_read` from
the same archive and route the model's tool calls.

```python
from tape import Memory, ToolPager

def prepare_request(messages, archive):
    with Memory(archive) as log:
        return ToolPager(log).prepare(messages)
```

- Keep the original list in the host. Send the returned copy to the model. Each completed text
  result is stored once with its call ID, function name and a digest of the call. Capture success
  means a result arrived. Log domain-level outcomes separately when they matter.
- Tool calls need unique IDs and complete result groups. The pager rejects divergent tool results,
  shortened tool sequences and unsupported content. It leaves the host's input untouched on error.
  Each result commits separately. A retry can resume after a partially captured batch.
- The default policy protects the last four tool groups and all `page_read` results. Older outputs
  of at least 4,096 characters become eligible. Each time projected savings reach 16,384 characters,
  the pager verifies the saved text and substitutes handles for that batch. Configure `hot_groups`,
  `min_chars` and `epoch_chars` for other workloads.
- The SDK scans the full history on each invocation. It preserves message envelopes in the host.
  The archive alone cannot reconstruct the conversation. Filter sensitive content before capture.
  Character thresholds do not model token budgets or cache economics.

### Repeated search results in one turn

When a model rephrases a search it can receive the exact same evidence twice.
For OpenAI-style text messages, run this on the **visible** message list after
any truncation or paging and immediately before inference.

```python
from tape import ToolPager

prompt = ToolPager.fold_repeats(messages, tools={"history", "bench_recall"})
```

Supply a set of read-only tool names. Calls still execute and the host keeps
the original responses. Within one turn, later identical results from the
same named tool become short references to the first visible copy. The
number counts all tool results since the last user, system or other
non-assistant, non-tool message. Changed text, short results (under 256
characters by default) and `page_read` output stay intact. The helper uses
no persistent store. Run it again from the original messages if context
changes. Removing the first copy afterward could leave a dangling reference.
The helper is opt-in. It cannot alter an external agent's own message loop.

### Optional screen evidence

For a closed archive, call `VisualTrack(archive, sidecar).write(frames)` with one 960×576 RGB
image per turn, starting at zero. HEVC requires hardware VideoToolbox. Use `codec="xor"` or
`codec="rgb"` for exact pixels, or `exact_box=(left, top, right, bottom)` to protect a region.
Keep the archive unchanged. The sidecar records its SHA-256 and each frame's turn.
Enable `--visual PATH` explicitly to expose `picture` over MCP. Set `require_lossless=true`
to reject any crop containing unprotected HEVC pixels. Checks detect mismatches and corruption.
Only open trusted archives and sidecars. Use text for logs and screen capture for visual evidence.

Use `picture_at(action, occurrence, success, offset)` in default or Bell mode to seek by action.
Occurrences start at one after filtering by outcome. Use `"last"` for the latest match.
The [local vision example](../examples/visual_recall.py) discovers MCP tools from a fresh session.

## Private handoff

Two trusted host processes can use the same private directory and scope name while
keeping separate session tapes. The first process maps trusted tools to stable subjects.
The second can read observations without the first conversation.

```python
from pathlib import Path
from tape import Memory, Personal

root = Path.home() / ".tape-private"
root.mkdir(mode=0o700, exist_ok=True)
personal = Personal(root, "dispatch")

with Memory(root / "a.cart") as archive:
    writer = personal.recorder(archive, agent="a", session_id="a",
                               subjects={"dispatch": "order_42"})
    writer.on_tool("dispatch", {"event": "booked", "state": {"window": "morning"}}, status="ok")
    writer.on_tool("dispatch", {"event": "changed", "state": {"window": "evening"}}, status="ok")

with Memory(root / "b.cart") as archive:
    reader = personal.recorder(archive, agent="b", session_id="b")
    print(reader.on_user("What is the window for order 42?"))
```

The host passes the returned context to the agent. Only mapped tool results with
status `ok` and a complete event/state snapshot enter the private timeline.
Ordinary messages stay in the session archive. This opt-in recorder uses private
lookup in place of session-local prompt selection. It requires matching subject
and field words. The latest timestamp wins, even when older evidence arrives
late. Missing fields and tied timestamps suppress recall. Use
`personal.evidence(question, at=unix_seconds)` for an earlier view.

Each result cites the source agent, hashed session ID, zero-based source turn and
Unix timestamp. Keep the original session archive and ID mapping for verification.
Choose a distinct subject per entity, use consistent clocks, and redact before capture.
Scope labels partition queries. They do not enforce permissions. Use a separate
owner-only directory per trust boundary. The files are unencrypted, use POSIX
locking and remain local unless you configure [private peer synchronization](PERSONAL.md). Writes to the session and private
timeline are separate. Source-time lookup scans the timeline.
