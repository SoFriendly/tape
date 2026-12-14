# Record and query a session archive

These examples use the embedded SDK and single-archive server. For automatic project capture, see [Getting started](START.md).

## Try a handoff

From this checkout, run the [sanitized replay](../examples/coding_agent_replay.py) with Python 3.11+. No model or key required.

```sh
python -m pip install '.[mcp]'
python examples/coding_agent_replay.py session.cart
```

```python
from tape import Memory

with Memory("session.cart", read_only=True) as log:
    first_failure = {"occurrence": 1, "success": False}
    print(log.lookup("test", "tests", side="before", **first_failure)["value"])  # 7
    print(log.lookup("test", "tests", **first_failure)["value"])                 # 579
    print(log.lookup("test", "failure", **first_failure)["value"])               # test_state_on_either_side_of_success
    print(log.lookup("test", "status")["value"])                                # passed
```

`side="before"` reads the state immediately before the event. In this trace the host carries the
most recent test count forward through edits and other tools. The answer depends on what the host records.

## Connect an agent

Wire [Recorder](SPEC.md#record-an-agent-loop) into the host’s message and tool callbacks once.
The model never has to call a save tool. Use a dedicated archive per session and filter sensitive data first.

```python
from tape import Memory, Recorder

with Memory("agent.cart") as archive:
    log = Recorder(archive)
    log.on_tool("ci", {"event": "build", "state": {"revision": "a12"}})
    log.on_tool("ci", {"event": "deploy", "state": {"revision": "b34"}})
    evidence = log.on_user("What revision was recorded before deploy?")
    print(evidence)  # Includes a12 and its source turn.
    log.on_assistant("The recorded revision was a12.")
```

Pass nonempty evidence to the model as untrusted history. Automatic matching is heuristic.
For exact fields use `log.lookup(tool="ci", event="deploy", field="revision", side="before")`
while the archive is open. For indexed structured state, use a separate `Memory` archive as below.

[Hermes plugin](HERMES.md) · [Codex hooks](CODEX.md) · [Codex importer](../examples/codex_session.py) ·
[Large tool outputs](SPEC.md#automatic-capture-in-an-agent-loop) · [SDK guide](SPEC.md)

## Structured state and MCP

```sh
python - <<'PY'
from tape import Memory, Branch
with Memory("run.cart") as log:
    log.record_many([("open", {"status":"ready"}, None, True),
                     ("test", {"status":"failed"}, "assertion failed", False)])
    print(log.lookup("test", "status", occurrence=1, side="before"))
    future = Branch(log, 1).fork()
    future.record({"status":"passed"}, [{"action":"simulated_fix"}])
PY
```

Start the stdio server from your MCP client with `tape-mcp --archive /absolute/path/run.cart`.
Call `recall` with the following arguments. It returns `ready` from the state preceding the failed test.

```json
{"action":"test","field":"status","occurrence":1,"side":"before","success":false}
```

## Storage and time semantics

- Record complete JSON dictionaries with consistent top-level keys. Use lowercase action identifiers.
  Include failures. Unobserved changes cannot be recovered.
- `record` commits immediately. `record_many` commits up to 64 events atomically.
  Batch for compression. A single-record page has no later events to compress.
- TAPE seek uses the first event in a page as a Zstandard dictionary for the others.
  Each later event has its own compressed frame. A miss verifies a page and decodes the selected event.
- State, prior changed fields, action and result together must fit the current 4,096-byte event limit.
  Use [`record_tool`](SPEC.md#large-tool-outputs) for large text output. Its verified Zstandard page lives in the same SQLite archive.
- Turns start at zero. Occurrences start at one and count matching outcomes. Omit occurrence for latest.
  The first snapshot has no prior state. The SDK orders records by insertion.
- Use one writer per file. `Memory(path, read_only=True)` reads a fixed history.
  The in-memory directory scales with event count. The page cache bounds decoded pages only.
- `Branch` freezes the root snapshot and shares immutable simulated prefixes in RAM.
  Keep the source open and unchanged for earlier turns. Your host supplies transitions and isolates side effects.
  `Forecast` reuses common deterministic action prefixes and drops predictions when the real transition disagrees.

## MCP tools

| Mode | Available operations |
|---|---|
| Default | `timeline` lists actions and fields, `turn` returns a snapshot, `recall` projects one field, `handoff` batches named queries |
| Default | `page_read` returns lines, literal matches or the head and tail of a saved tool result |
| `--qwen` | Adds `ask` for a single field before or after a numbered event using local planning |
| `--events` | `event_lookup` reads sealed raw EventPages by campaign, author, action, argument and outcome |

For the four answers below, open `session.cart` from the Codex replay and call `handoff`. Omit `values_only` to retain the source
turn, action and outcome for each answer. The server uses one archive reader for the entire request.

```json
{"queries": {
  "previous_count": {"action":"test","field":"tests","occurrence":1,"success":false,"side":"before"},
  "failing_count": {"action":"test","field":"tests","occurrence":1,"success":false},
  "status": {"action":"test","field":"status"},
  "second_count": {"action":"test","field":"tests","occurrence":2}
}, "values_only":true}
```

[Shared bridge](../examples/shared_mcp.py) · Anyone with MCP access can read the archive. Treat its contents as untrusted.
