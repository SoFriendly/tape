# Hermes and TAPE

## Read shared project memory

Use a personal Hermes profile that only you control. Anyone who can call
tools through that profile, including gateway users, could read your
registered project evidence. TAPE leaves Hermes disconnected during
automatic setup.

After [installing TAPE with the MCP extra](START.md), run the following
from your project directory. Set `HERMES_HOME` first if you use a separate
trusted profile under your home directory.

```sh
tape init --client hermes
```

Confirm the displayed profile path and registered projects, then restart
Hermes. The command adds a local stdio entry to the profile's `config.yaml`
and preserves other settings. It defaults to `~/.hermes/config.yaml`.
Use a block mapping for existing MCP servers. Setup stops on a conflicting
TAPE registration. The profile can see all projects in this owner's
`tape init` store. It has no `report_check` tool.

Try asking Hermes to list TAPE projects, reopen the latest failure and
cite the reporting session. For conversations, use `tape deck` to review
and approve specific evidence first. Ask Hermes for that topic through
`approved_recall`. Model providers may receive the returned evidence.

To disconnect, run `tape init --client hermes --remove` with the same
profile selected and restart Hermes. The private recorder below is
independent. Connecting MCP does not enable recording or expose the
recorder's session archives to other agents.

### Use an existing paired installation

If you already run the [paired collector](PERSONAL.md#pair-a-project), use the following
command instead of creating another local store.

```sh
tape init --client hermes --paired
```

This connects the selected profile to the existing pair's read-only
server. Both machines' project evidence and configured reviewed datasets
are available to everyone with tool access through that profile. It does
not change the project list, enable a recorder or set up a new pair.
Use `tape init --client hermes --paired --remove` to disconnect this entry.
Start a fresh session if the current one has a cached tool list.

## Automatic session recording for Hermes

[Combine your private history with signed project findings](COMBINED.md) in a trusted owner session.

The [plugin](../integrations/hermes) observes the start of a user turn, tool results
and the final assistant reply. The agent never needs a save action. Each hook asks
Hermes to redact credentials before sending text over stdin to an isolated local
Python worker. It appends to a session-specific TAPE seek archive using
[Memory.record_tool](../src/tape/memory.py). The agent can call one read tool,
`tape_recall`. Before Hermes answers, [automatic recall](../src/tape/auto_recall.py) can supply
one short piece of historical evidence without a model tool call.

## Automatic recall

- “I prefer an aisle seat on flights.” Later, “Book a seat for tomorrow.”
  A single shared word of four or more characters can surface a short explicit
  preference on a short request. Other prior messages require a recall cue and
  at least two shared words covering half the query terms after filtering.
  Personal recall ranks prior user statements by matching terms, breaking ties by
  recency. It skips questions, assistant text, tool output, long messages and some
  sensitive patterns. Matches are heuristic and can be stale or irrelevant.
- “Who held the key before the gate opened?” With the snapshots below,
  the hook finds the named event and selects the prior owner from that tool.
  Repeated events require first, second, third, fourth or last. Ambiguous matches
  return no automatic game evidence. Use the exact tool for other ordinals.
- The current message is excluded. Evidence includes turn numbers and is limited
  to 850 characters of JSON plus the historical-data warning. No extra model
  plans the search. Unrelated prompts can return no evidence. Injected facts can
  be sent to your model provider. Redaction cannot guarantee privacy.
- By default the hook scans this session only. It does not share private memories between
  campaigns or sessions. Explicit lookup remains available for missed matches.

## Optional cross-session evidence

Use a dedicated single-owner CLI home with a trusted model endpoint. Save
`$HERMES_HOME/tape-profile.json` as a private file owned by your user (mode
`0600`). Adapt the absolute path and exact Hermes caller metadata.

```json
{
  "caller": {"platform":"cli","model":"qwen4","sender_id":""},
  "profile": {"personal":{"root":"/absolute/private/memory","scope":"demo","statements":true}}
}
```

With [statement capture](PERSONAL.md) enabled, tell one session “I prefer chat
for shipping updates.” Then correct it with “Actually, I prefer email for
shipping updates.” A fresh matching session asking “What do I prefer for
shipping updates?” can receive the corrected quote and source turn. A scoped
miss stays quiet. The explicit lookup tool still reads only its own session.

For a shorter prompt, set `"compact": true` inside `personal`. Explicit statement
quotes then carry the agent, first 12 hex digits of the session digest, source
turn and local observation number. Use the original private scope and
`Personal.evidence` for the full citation. The short digest is a display hint,
never an integrity check. Structured tool evidence retains its full metadata.

For [approved findings](REVIEW.md), replace the entire `profile` value with
`{"reviewed":{"archive":"/absolute/team.cart","audience":"org/project","sha256":"<approved SHA-256>"}}`.
Pin the digest from a trusted review. Updates need a new pin. The hook verifies
the bytes before opening the snapshot. User messages remain in local session
archives and never update that snapshot.

For updates from a [signed checkout](REVIEW.md#let-a-checkout-carry-corrections),
install the team extra and use this replacement `profile` value. Pin the key and
minimum revision independently of Git. Use a dedicated profile for this checkout.
Hermes does not supply a trusted working directory to this hook, so a question
in that profile always uses the configured project. The repository cannot
select a different cache, key or audience.

```json
{"project":{
  "repo":"/absolute/dispatch",
  "cache":"/absolute/private/tape-artifacts",
  "audience":"example/dispatch",
  "public_key":"<trusted Ed25519 public key in hex>",
  "minimum_revision":7
}}
```

Only top-level CLI calls with an explicitly empty parent session ID and matching
caller fields qualify. Missing metadata or a different model leaves ordinary
session recall enabled. These fields select a profile and cannot authenticate
a provider or isolate users who share a home or session. Evidence goes into the
model prompt. Keep the profile outside repositories and use separate homes for
separate trust boundaries.

## A changing world

Suppose the game engine already returns the following complete snapshots from
its `world` tool. Each row is one result.

```jsonl
{"event":"start","state":{"owner":"Ada"}}
{"event":"transfer","state":{"owner":"Bea"}}
{"event":"gate","state":{"owner":"Bea"}}
{"event":"transfer","state":{"owner":"Cal"}}
```

The answer to “Who held the key just before the gate opened?” is Bea. The
latest snapshot says Cal. Use the following arguments to recover the earlier fact.

```json
{"tool":"world","event":"gate","side":"before","field":"owner"}
```

Use `occurrence: 2` for the second matching event. Omit occurrence for the latest.
The result identifies both the anchor and the snapshot that supplied the value.
A previous state comes from the previous complete snapshot from that tool. Use
one campaign per session and one authoritative tool per state stream. A snapshot
is a post-event state. Do not send partial diffs as complete snapshots.

For ordinary conversations, ask for a literal match or a neighboring record.

```json
{"role":"user","contains":"brass key","occurrence":1,"offset":1}
```

This selects the next recorded item after the user's first mention. A zero-based
turn counts each message or tool result separately. Use `turn`, `start` and `limit`
to page through long text. Text filters scan the archive. The plugin does not
infer inventory changes from dialogue. The game engine must supply them.
A game can also use the embedded SDK directly for fast indexed state lookup.

[Isolated smoke test](../integrations/hermes_smoke.py) runs actual Hermes plugin
hooks and registry dispatch in two processes, without an LLM. It checks an
unpredictable receipt, ownership before and after the transfers, and separation
between session IDs.

## Install from this checkout on macOS

For a new installation with the default Hermes home, run the following once.

```sh
uv venv --python 3.12 ~/.hermes/tape-runtime
uv pip install --python ~/.hermes/tape-runtime/bin/python .
mkdir -m 700 ~/.hermes/plugins/tape-memory
cp integrations/hermes/__init__.py integrations/hermes/plugin.yaml ~/.hermes/plugins/tape-memory/
printf '%s\n' "$HOME/.hermes/tape-runtime/bin/python" > ~/.hermes/plugins/tape-memory/python-path
hermes plugins doctor tape-memory --ci
hermes plugins enable tape-memory --no-allow-tool-override
```

Start a new session for tool discovery. To stop future capture, use
`hermes plugins disable tape-memory` and close existing clients. Archives persist
in `$HERMES_HOME/tape-memory/` until removed separately. The file name is the
SHA-256 of the host session ID followed by `.cart`. No automatic retention policy.

## Boundaries

These limits describe the Hermes plugin. Separately, `tape init` imports the
default Hermes state database into the [Personal backup](PERSONAL.md). Other
trusted coding clients can read registered project transcripts. The Hermes
gateway does not receive the transcript tools.

- Capture starts when hooks load. No import of earlier private chats. No cross-session
  search. Only Hermes supplies the session identity. The plugin skips its own results,
  private reasoning, system prompts and tool arguments. Outputs can contain private
  information even after redaction. The local archive is unencrypted. Retrieved text
  can enter the configured model's context. Treat it as untrusted evidence.
- Only visible hook data is available. A truncated result or spillover pointer stays
  that way. Missing hooks and capture errors can leave gaps. Failures log the exception
  class and let the agent continue. Duplicate hook deliveries count as separate events.
- Each hook starts a worker and reopens the archive. A file lock serializes access.
  This first implementation favors isolation over throughput. No cost or latency win
  over Hermes's own SQLite search is established.

## Optional location reminders

Set `location_max_age_seconds` and `locations` in the personal profile to flag
direct action requests involving an old or unresolved placement.
[Configuration and limits](PERSONAL.md#check-a-named-location-before-an-action)

## Automatic GitHub status

Add a [signed GitHub profile](GITHUB.md)
under `profile.github` for a single-checkout CLI home. The chosen project
also applies when the shell changes directory.
