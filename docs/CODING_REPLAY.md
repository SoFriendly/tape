# Replay a coding session

Run these commands from the [project root](../README.md) after installing `.[mcp]`.

In a [real Atlas Codex session](../results/codex-session.jsonl), a change to a query parser broke a regression test.
We pinned the failure, applied three candidate patches in separate temporary source trees and ran the tests in each.
Two passed both focused checks. The archive hash stayed unchanged. [Replay results](../results/coding-agent-replay.json)

**242 versus 1,514 input tokens per proposed fix** on average.
Each review got the same patch and test result. We compared sending the pinned failure with sending every preceding
tool record through the failure. [Per-patch measurements](../results/coding-agent-replay.json)

This measures prompt size for reviewing an already executed patch.
It excludes patch generation, test execution, output quality and any provider discount for cached prefixes.
An agent with an equivalent projection from SQL could send the same prompt.

```sh
python examples/coding_agent_replay.py session.cart
```

The [example](../examples/coding_agent_replay.py) runs without a model or a Mac.
It uses a [reviewed projection](../results/codex-session.jsonl) of a real Codex JSONL session on Atlas.
It preserves tool categories, references to selected project files, test summaries and the failed test name.
Raw prompts, tool arguments, private reasoning, session identifiers and arbitrary output stay out of the fixture.
Edit requests are inferred from tool input. A report is an observed test summary and may repeat a prior run.

- **Handoff.** A new MCP subprocess opens only the archive. The client requests the test counts before and after
  the failure, the latest status and the second reported count. It uses explicit tool arguments and no chat history.
- **Fork.** The example recreates the recorded dispatch bug in the current checkout’s source, then applies
  reviewed changes in separate temporary copies. Each runs [two portable regression checks](../examples/replay_checks.py).
  This is a controlled reproduction. A log alone cannot restore a historical machine or external services.
- **Verify.** The example compares every imported event with its source and checks the archive SHA-256 after replay.
  It never runs commands extracted from the Codex log.

Import your own completed tool calls into a new archive with the [bounded importer](../examples/codex_session.py).

```sh
python examples/codex_session.py /path/to/rollout.jsonl my-session.cart
tape-mcp --archive my-session.cart
```

Use `--session /path/to/rollout.jsonl` on the flagship example only to re-extract the original incident.
The generic importer works without that incident. Review its allowlist and resulting data before sharing.

## Optional local model and browser evidence

```sh
python -m pip install playwright
python -m playwright install chromium
python examples/coding_agent_replay.py measured.cart --qwen --visual
```

Either flag can run alone. `--qwen` uses the local `qwen4` endpoint at `127.0.0.1:11435`.
The model receives labeled MCP answers or the complete **sanitized tool trace**, never the original private conversation.
The [initial unlabeled run](../results/coding-replay-initial.json) swapped two counts despite correct retrieval.
The [labeled run](../results/coding-agent-replay.json) answered both prompts correctly. Always check model output.

`--visual` needs macOS, Xcode command-line tools and hardware VideoToolbox support.
It captures Chromium rendering the session replay, stores a separate HEVC track bound to the archive hash and
exports the failing turn as a PNG. This is a later rendering of the trace. No original desktop footage was collected.
The [measured comparison](../results/coding-agent-replay.json) reports encoded payloads separately from database bytes.
The JPEG control decodes from memory. HEVC lookup includes a database read.
