# Automatic private handoff from Codex CLI

[Combine your private history with signed project findings](COMBINED.md) in a trusted owner session.

When you finish a turn, TAPE can copy selected observations from that session
into your private timeline. A fresh Codex process or a different trusted agent
using the same root and scope can recover the evidence without the first agent
calling a save tool.

## Owner setup

Install TAPE in a trusted virtual environment outside the project. Use a
dedicated Codex home with a trusted provider. Start with generated data.
Evidence injected into a prompt is visible to its model provider and may be
written to the agent's logs. Keep the settings, timeline and transcripts
outside the checkout. A process with equal filesystem access can still read
them. Model and provider labels are routing checks, not endpoint authentication.

Save a private file such as `/Users/owner/.tape/bindings.json` with permissions
`0600`. Replace the paths with canonical absolute paths and use your actual
Codex model name and session metadata's `model_provider`. The hook checks exact
project directories. Add a separate project entry for each working directory.

```json
{
  "root": "/Users/owner/.tape/private",
  "logs": "/Users/owner/.codex/sessions",
  "projects": {
    "/Users/owner/src/parser": {
      "scope": "parser",
      "model": "your-model",
      "provider": "your-provider",
      "statements": true,
      "compact": true
    },
    "/Users/owner/src/reader": {
      "scope": "reader",
      "model": "your-model",
      "provider": "your-provider"
    }
  }
}
```

Merge the two hook entries into the owner's `$CODEX_HOME/hooks.json`.
Keep existing hooks. Use the absolute Python executable for the environment
where TAPE is installed. Review the commands through the host's trust flow
before enabling them. No project script or server is needed.

```json
{
  "hooks": {
    "UserPromptSubmit": [{
      "hooks": [{
        "type": "command",
        "command": "/Users/owner/tape-env/bin/python -I -m tape.peer codex --config /Users/owner/.tape/bindings.json"
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "/Users/owner/tape-env/bin/python -I -m tape.peer codex --config /Users/owner/.tape/bindings.json"
      }]
    }]
  }
}
```

## Try the handoff

1. In the parser checkout, say “We chose Rust for the parser.” Let the turn finish.
2. In a new session there, ask “What did we decide for the parser?” The hook can
   supply a quote with the original agent, session and source turn.
3. Connect a [Hermes personal profile](HERMES.md) to the same private root and
   scope, with statements enabled. Tell it “We chose Zig for the parser.”
   The next matching Codex question should receive the new quote.
4. Say “We withdrew our decision for the parser.” After that turn finishes,
   a fresh question should receive no quote. Existing chat histories may
   still contain previous answers.

Use different scopes to isolate unrelated projects. Set the same scope only
for deliberately shared contexts. An authorized [Claude or Codex log collector](PERSONAL.md)
can add observations to the same scope. Matching source turns are deduplicated.

## What gets captured

The Stop hook rechecks the current transcript for paired terminal reports
from pytest, unittest and PlatformIO. For example, ask “What was the unittest
result?” These are reported summaries and carry no guarantee of branch or
suite coverage. A turn that never reaches Stop can be missed. Long sessions
cost more to rescan. Use the collector for historical backfill.

Statements are off by default. Enable `statements` for the [limited English
patterns](PERSONAL.md#capture-explicit-statements) and optionally set
`locations` to an array of single-occupant places. Compact citations apply
only to statements. Unrecognized corrections can leave stale evidence.

The hook skips missing or mismatched identities, subagent session sources,
noncanonical paths and unconfigured projects. It requires a local rollout
file with a matching session header. The tested source is `exec`. The adapter
also accepts `cli`. Desktop and remote Codex sessions were not tested.

## After a test command

For an opt-in comparison of directly executed checks, set
`"check_changes": true` in the matching project policy. Add the following
entry inside the owner's `hooks` object alongside the other entries.
Use the same absolute paths and review the hook before enabling it.

```json
{
  "PostToolUse": [{
    "hooks": [{
      "type": "command",
      "command": "/Users/owner/tape-env/bin/python -I -m tape.peer codex --config /Users/owner/.tape/bindings.json"
    }]
  }]
}
```

After a matching command finishes, the model's next request can receive a
comparison of the previous and current reported test summaries. This happens
after execution and never blocks or skips tests. It can show a status change
or a change to a tracked count. The first run and identical results stay quiet.
The two citations point to the original tool requests in their session logs.
Order follows request timestamps, so overlapping checks may finish out of order.

The adapter accepts a single recognized summary from a direct Bash
`exec_command` for pytest, unittest or PlatformIO. A typical invocation is
`python -m unittest test_sample`. It compares the literal command, project
directory, login setting and tool using a digest. It does not interpret
shell programs, pipelines, redirects or arbitrary wrappers. A digest can
still be guessed from likely inputs. Treat the comparison records as private.
Neither the command nor output is copied into these comparison records.
The original Codex transcript can contain both. The ordinary Stop hook can
also capture a broader terminal report independently.

Identical invocation text says nothing about code revisions, dependencies,
devices or test coverage. This adapter had **zero direct matches** in the
initial historical replay. Use the SDK with trusted
resource identifiers when the host has them.

## Optional location reminders

Set `location_max_age_seconds` and `locations` in the project policy to flag
direct action requests involving an old or unresolved placement.
[Configuration and limits](PERSONAL.md#check-a-named-location-before-an-action)

## Automatic GitHub status

Add a [signed GitHub profile](GITHUB.md)
under `github` in the trusted working-directory entry to check direct
requests such as “Review PR #4643” without an additional tool call.
