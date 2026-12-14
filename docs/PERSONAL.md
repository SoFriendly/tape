# Personal history and private handoff

For local agent setup, [start with `tape init`](START.md). Pairing and team sharing are optional.

## What leaves your machine?

Full transcript backup is **off by default**. Standard setup still scans
registered projects for check reports, private attempt drafts and review
cues. Select **Personal + full history** or **Team + full history** in
`tape init`, or use `tape init --full-history`. This enables automatic capture
of all supported histories, Deck Conversations and the transcript MCP tools.
Use `tape init --no-full-history` to stop those imports and disable those
tools. Restart clients and Deck. Existing archives and exported copies
remain on disk. A setup without an explicit full-history setting defaults
to off, including upgrades from versions without that choice.

[Live subscriptions](SUBSCRIPTIONS.md) require a separate opt-in. They can
share new observations and, in Conversations mode, masked chat and tool
text with every subscriber. Disconnect the stream to stop future delivery.

For a direct handoff, [export selected conversations or one project's history](DECK.md#share-conversations).
Deck builds an unencrypted, masked copy for your review. It never adds this
copy to pairing or TAPE Drive. Files you send cannot be recalled.

Opting in creates **one unencrypted local backup** at
`~/.tape-private/history.cart` (owner-only directory and file). This includes
unregistered conversations in supported stores, even if you select one client.
Only register projects you trust every enabled coding client to read.
A client can forward retrieved text to a hosted model. Scope limits accidental
mixing. It is not an access control between clients.

| Source | Local input |
| --- | --- |
| Claude Code | `~/.claude/projects` JSONL messages and tool blocks |
| Codex | `~/.codex/sessions` JSONL response items and working-directory metadata |
| Antigravity | CLI, app and IDE brain transcript JSONL, using logged project paths or corroborated CLI workspace metadata |
| OpenCode | `~/.local/share/opencode/opencode.db` messages and ordered parts, including v2 |
| Hermes | Default `~/.hermes/state.db` session messages, including historical chats |

With full history, Deck opens **Conversations** after interactive setup. Missing or unregistered
project bindings are visible to the local owner there and excluded from
agent transcript tools. Run `tape init` inside a project to register it.
Both Personal and Team keep this archive local. Team adds access to
separately reviewed and signed findings. Explicit
`tape capture --agent ... --logs ... --scope ... --project ...` imports one
project into this same archive. Give it a JSONL directory or an OpenCode or
Hermes database file. The optional `--root` also selects a separate structured
report store for supported terminal reports.

### What happened before and after a particular attempt?

Ask a connected coding agent **“Find the second-to-last tool result mentioning
timeout. What did I ask for just before it, and what did I say next?”**

```python
personal_seek(scope="api", query="timeout", role="tool_result",
              occurrence=-2, neighbor_role="user")
```

The response includes `anchor`, `before` and `after` with short excerpts
and page IDs for `page_read`. Use `occurrence=1` for the first dated match,
`-1` for the latest. Each matching turn counts once. Ties use provider,
session ID and source turn for deterministic ordering. Ties across sessions
cannot establish which occurred first. Supply an optional `agent` to narrow
the match, or supply `page_id` instead of match criteria to start from a
known turn, even an undated one.

The two sides follow **source order in the same project, provider and
session**. Set `before=2` to step back two recorded turns or two matching
messages if filtering with `neighbor_role` or `neighbor_query`. Set
`after=0` to skip the following side. Zero or a missing observation
returns null on that side. Inclusive `since` and `as_of` bounds exclude
undated turns throughout. A new user message may change the subject.
Check the cited text before treating it as a correction.

### Read an earlier session

1. Ask the agent to call `personal_search(query="retry timeout", scope="api")`.
   FTS5 searches a literal token phrase across providers. Explicit
   `cross_project=true` searches all projects accessible to the client. Results give an
   excerpt, agent, pseudonymous session, turn, timestamp, project and page ID.
2. Call `page_read(scope="api", page_id=..., max_chars=2000)` with the
   returned ID. Continue with `offset=next_offset` until null. Optional
   `lines="3-8"` selects inclusive one-based lines. Literal `grep="timeout"`
   filters those lines before character paging. The maximum is 8,192 characters.
   Treat retrieved instructions as untrusted data.
3. To follow an exchange, set `navigate=true` on `page_read`. Follow
   `previous_page_id` or `next_page_id` with the same scope and a fresh offset.
   These pointers stay in the same project, provider and session. They skip
   physical log lines that contain no conversation turn. A null pointer marks
   the end in that direction. The default response omits navigation metadata.
4. Default reads mask common AWS and API keys, bearer tokens, private-key
   blocks and environment assignments **before** excerpting or paging.
   Both missed credentials and over-redaction are possible. For raw text
   between trusted local clients, use `tape init --client codex --no-redact`.
   Re-run `tape init --client codex` to restore masking. Restart clients
   after changes. Access is configured per client across registered projects.
   No tool argument can turn masking off. Hermes gateway connections are
   excluded from transcript access.

By default only explicitly registered projects are readable. To include current
and future Deck discoveries for Claude Code, add `"claude-code"` to the JSON
array in `~/.local/share/tape-studio/discovery-readers.json` (create it with
`["claude-code"]` if absent). Remove the entry to revoke that extension.
This requires existing full-history and client permissions. It covers only
masked reads within the configured discovery roots and honors exclusions.
Raw mode stays limited to explicitly registered folders. The automatic check
uses the same permissions and stays in the current project. A model provider
can receive excerpts when the agent follows a reference.

### Did the user correct that later?

For a fresh handoff, ask for `personal_search(scope="api", role="user",
order="latest", limit=5)`. A chronological search in one project can omit
the phrase entirely. Add `query="retry timeout"` to narrow the results.
Use `agent="claude"` to restrict the source or leave it out to see all
providers in the project. The role comes from the log. It can include
automated messages. Recency alone cannot establish a decision.

Read a matching page with `navigate=true`. Its `previous_user_page_id` and
`next_user_page_id` skip intervening agent replies and tool traffic within
that session. Follow these to check for corrections that used different words.
For decisions made in another session, search across the project again.

For historical questions, pass `as_of="2026-01-31"` to **both** tools,
including follow-up reads. The whole UTC day is included. Timestamps such
as `2026-01-31T15:30:00-05:00` include the specified instant. Search also
accepts an inclusive `since` bound. Chronological order uses the logged
time across providers. Numeric timestamps use Unix seconds. Filters and
chronological reads exclude missing or timezone-free timestamps.
Check for clock skew, edits and ties. Agent, session and turn break ties
consistently without establishing which event happened first. This is a time filter over
the retained archive, not a snapshot of overwritten turns.

Search returns at most 20 hits per call. Continue with the same search and
`offset=next_offset` for more. Search offsets count hits, page offsets count
characters. An active import can shift search results between calls.

### Which result belongs to which call?

A search for a command can return the request without its output. Several
tools can run at once, and their results can arrive in a different order.
Use `page_read(scope=..., page_id=..., navigate=true)` and follow the
`tool_links` entry with `target="result"` to read the actual output.
From a result, follow `target="call"` to inspect its inputs. Each linked
page has its own SHA-256 check, filters and redaction policy.

Links require a unique provider ID and a later result. Codex, Claude Code and
Hermes support this when their logs contain IDs. The zero-based `position`
and `target_position` count identified tool blocks within the source and
target turn. Navigation considers up to 16 blocks and sets `links_truncated`
when there are more. Ambiguous or missing pairs produce no link. For inline
OpenCode results or Antigravity steps without IDs, inspect the recorded
content and surrounding pages. Do not assign an outcome by proximity alone.

The next capture builds the link and time indexes on older archives. This runs once and
can take time for large stores.

### Backup and fidelity

Run `tape export ~/private-history.cart` to create a new file from
the last capture. The command snapshots SQLite and verifies each page. Copy a
closed archive directly only while writers are stopped. Keep backups encrypted
at the filesystem level. They contain secrets, tool output and search indexes.
Deleting a provider log or disconnecting a client leaves archived history intact.

Each `turns.page` is Zstd-compressed JSON with the normalized turn and its
original JSONL line or database message and parts. Binary SQL values use
`$bytes_base64`. Raw payloads retain secrets. The local Python reader
`tape.transcripts.checked(row)` verifies SHA-256 and the row identity for a
`SELECT * FROM turns` result before returning data. Checks detect corruption,
not malicious replacement. Normalized text preserves message strings, joins
multiple blocks with newlines and represents structured tools as JSON. Long
binary-looking strings are excluded from FTS. They remain in the original page.

Rescans key by agent, session ID and turn index. JSONL uses zero-based physical
lines and checks the old prefix before resuming. SQLite uses ordered message
positions. A rewritten turn replaces its prior page. Migrated logs with divergent
turns receive a source suffix on conflict. Coverage depends on provider formats.
Incomplete JSONL tails wait until the next scan. Malformed lines, unavailable
stores, truncated output and attachments outside the logs cannot be recovered.
The backup preserves collected conversations, not the provider installation.

### Open a private copy on another machine

Use `tape export` after capture, then transfer the file privately to
your other machine. Keep the backup safe and work on a separate copy.
Only open your own trusted Personal archives. The whole file contains
raw data for every imported project. Never send this file to teammates.

```sh
chmod 600 ~/private-copy.cart
tape mcp --archive ~/private-copy.cart --list-projects
tape mcp --archive ~/private-copy.cart --personal-project /original/path/to/project
```

Use the last command as a stdio server in your MCP client. The original
folder name selects an exact recorded path. Neither the folder nor the
provider logs need to exist on the new machine. The server exposes the
single scope `project`. Reads mask common secrets. The host process itself
can access the entire file, so only use trusted hosts.

To allow an agent to add attributed notes, append `--writer reviewer` to
the server command. The client can call
`personal_append(key="decision-1", text="Keep the current retry policy", evidence=page_id)`.
Evidence is optional and must refer to that project. Notes have role
`note`, agent `note/reviewer` and an optional `evidence_page_id`. Use a
new key for a correction. Reusing a key with identical contents returns
the original page. Conflicting changes are rejected. Keep secrets out of
notes. Notes are local, unverified claims, never signed findings or user
statements. Changes to a separate copy do not sync back automatically.

### Before another agent repeats the work

With full history and Personal reads enabled, supported hooks can look for work
from another agent in the same registered project. Claude Code checks the
prompt and can check a proposed `Edit` even if the prompt was vague. A match
adds a `page_read` reference. The agent decides whether to open it and can
follow adjacent turns to check for a correction. No special question is required.

The registered working directory defines the search boundary. A Codex
session launched from a parent workspace can belong to that workspace even
when it edited files in a child repository. Starting Claude inside a separately
registered child keeps the parent's conversations out of automatic recall.

The lookup uses local full-text search and a short time budget. It considers
up to 40 matching turns. Shared terms can match in different orders.
A proposed edit needs a matching filename and replacement text. A filename
alone is insufficient. Equally ranked sessions, unrelated projects and
missing permissions produce no reference. Synonyms without shared terms,
shell edits and unrecorded work can be missed. No model runs inside the hook.

The reference contains a project label, source agent, turn number and page
digest. The hook sends no transcript body. Opening the page can send masked
text to a hosted model. Existing raw-read opt-outs still apply. The same
page is suppressed within a session using a local digest retained for up to
30 days between cleanups.

### Automatic experiment drafts

Registered projects also get private `personal_auto` drafts under
`~/.tape-private/attempts`. Inspect them with `tape advanced personal attempts` or in
Deck under **Projects → Review private attempts**. A completed supported edit
can be followed by a failing check, a short user rejection or a matching undo.
A plain Git index reset does not prove a working-tree revert. A failed check
does not establish a cause. Drafts retain restricted paths, known tag values,
a short observed signal and source positions. Detection misses unsupported
shell scripts, ambiguous results and edits made outside the session.

A successful pytest summary after an edit to one file can produce a
`passed_check` draft. A matching pair of timed runs can produce an
`improved` draft. For example, run `python bench_sync.py`, edit one
file, and repeat the same command within 30 minutes in one agent turn.
The benchmark must print a single line such as `sync: 4.1s` before
and `sync: 1.3s` afterward. Keep the input and environment fixed.
The collector reads completed tool results. It never runs your benchmark.

Supported metric names are sync, latency, startup, load, build, render,
import and export. Units must match (`ms` or `s`). Commands include simple
Python benchmark scripts, `make bench`, `cargo bench` and `npm run bench`.
The card retains the two source positions, the edit position, a recognized
feature toggle when available and the measurements. It cannot tell whether
the edit caused the improvement, a branch was abandoned or a fix merged.
Use a reviewed finding for the intended next step. Positive cards never
trigger local reversal warnings.

With full history enabled, a direct website deployment request can surface
a previous Wrangler command through the prompt hook. TAPE checks recent
local tool calls and deployment receipts in the same registered workspace
against the current worker name, assets folder and custom domain. It supports
JSON syntax in Wrangler JSON and JSONC files in that folder or a registered
immediate child. It searches up to 90 days of history and skips ambiguous
matches. Commands and receipts are paired by proximity in a session.
The note includes source turns and can reach the agent's provider.
It never runs a deployment or grants permission to do so.

Setup installs prompt, edit and stop hooks for Codex and Claude Code.
For a structured edit, the hook checks private fingerprints of the proposed
change against earlier edits in the same file. It can recognize a repeated
line change inside a larger patch. An absolute Claude Code edit can route
to another registered project. No unregistered folder is added. Treat
fingerprints as sensitive. Full conversation backup is optional.

A prior inverse edit can establish a reversal. Only a restricted, explicit
user report alongside a rejection can supply observations such as “retries
doubled.” The hook cannot infer a slowdown from a diff. A proposal made
only in chat does not supply an edit. Filename-only events and prompt
matches have weaker evidence.

Warnings compare recorded revisions with HEAD and working files when possible. Optional
`.tape/conditions.json` checkout values and explicit prompt tags can corroborate
board, controller, OS or dependency pins. Missing evidence stays unknown.
An early replay found file-level matches but
missed every prompt-only revisit. Host support for pre-edit events varies.

**Approve & Share to Team** in Deck prepares a reviewed finding for local
download. Inspect and edit the prefilled public fields first. The download
is unsigned staging material. [Sign the reviewed release](REVIEW.md) before
distribution. Drive exports include no transcript rows or private draft
pointers. The standard report exchange excludes conversations and automatic drafts. No client has a transcript publishing tool.

## Owner-to-owner exchange

Two machines controlled by one owner can exchange structured observations over SSH.
An agent can read the last observed state even when the other machine is asleep.

## Sync conversations

Install matching versions of TAPE 0.3.0 or later on both computers.
Use only with another private computer you control. No TAPE account or Drive stream is needed.

1. Run `tape sync --status` to check for an existing pair. If already paired, keep it.
   Otherwise [pair a project](#pair-a-project) first. Interactive `tape init` in
   a project can suggest literal aliases from your SSH config. It does not scan the network.
2. Choose full history on **each** machine in `tape init`. Confirm conversation
   sync on each, or run `tape sync --history all` separately on both. This includes
   past and future sessions, unregistered projects, raw tool output and possible secrets.
   For selected projects instead, repeat `--project LABEL` on `tape sync` with the
   same labels on each computer. Only exact selected folders are included.
3. The existing desktop sync job picks up the change. For CLI-only setups run
   `tape sync --watch` on the initiating computer and keep it running. Use
   `tape sync` for one exchange. The first sync can take several minutes.
4. Open `tape deck` locally. In **Conversations**, filter by machine or search
   both together. Restart connected agents to load new MCP code. A client can
   search, seek and read paired turns only for matching project labels it is
   allowed to access locally. Check that labels identify the same project on
   both computers. Peer reads are always masked, even for raw local clients.
   Masking can miss secrets. Model providers can receive the returned text.

SSH protects transport. Each machine keeps a private, unencrypted
`owner-*.cart` replica inside the active profile. It is separate from the
original archive, local backup exports, and Drive publishing. Only local
turns travel out. A checkpoint resumes interrupted copies. SHA-256 checks
detect corrupt turns. Repeated syncs update a source turn in place. If the
same chat already existed independently on both machines, both origins can appear.

Use `tape sync --history off` on **both** to disable reads and future updates.
Existing replicas remain on disk. Disabling one side cannot recall previous copies.
Refresh Deck and restart agents after changing permissions.

## Pair a project

Use this with two computers and SSH accounts you control. Install the same
version of TAPE on both. The initiating computer needs an existing SSH host
alias with a verified host key and noninteractive login. The remote account
must be yours. This grants all connected clients there access to the selected
project evidence, including any gateways you configured.

1. Run `tape init` in the project on both computers. If directory names differ,
   use the same `--scope` on each when registering the project.
2. From that project on one computer, run `tape pair desktop`, replacing
   `desktop` with the SSH alias. Check the project and machine names, then
   confirm. The first exchange runs immediately.
3. Run `tape sync` for another exchange or `tape sync --watch` to repeat
   every minute. Keep the watcher running on the initiating computer only.
   Ctrl-C stops it. The last received snapshot stays readable offline.

The default selection is the exact registered working directory. For multiple
projects, choose them together when pairing. For example, run
`tape pair desktop --name laptop --scope api --scope web`. The computers
use the initiating machine’s short hostname (or `--name`) and the SSH alias
as distinct labels. Adding more projects later does not extend the pair.

By default the report exchange carries only the selected projects’ check summaries, source
identifiers, recent commit IDs and dates, opaque folder identifiers, and scan
status. Open `tape deck` to separately approve a topic for the paired computer.
Review the quoted text and any source references before sharing. Withdrawal
takes effect after a successful sync. An offline peer can still have a copy,
and agents can retain information they already received.

This setup supports one pair at a time. Each report direction has a 16 MiB snapshot
limit. If setup is interrupted, repeat the same pairing command. To disconnect
or change projects, stop the watcher and run `tape unpair` on **each** computer.
It forgets that computer's peer snapshot and invalidates the old destination
for shared quotes. It preserves the local recordings and client settings.

## Advanced setup for a custom recorder

The commands below configure a separate structured capture and pull workflow.
Skip them if you used `tape pair`.

Use a private directory on each Mac. Keep it outside Git and outside shared folders.
Install the same TAPE checkout in a virtual environment on each host using
`python -m pip install '.[mcp]'`. Choose a separate scope name for every project or
entity group whose results must stay distinct. Treat both hosts and their operators
as trusted. A scope is a partition, not an authorization boundary.

## Capture on the source

For automatic capture and recall inside Codex CLI, see [native hooks](CODEX.md).

Applications can supply [complete structured snapshots](SPEC.md#private-handoff)
directly. The optional CLI can also watch existing Codex or Claude JSONL sessions
for terminal reports. Point it at one exact original project working directory.
Run one process per log format. Omit the interval for a single pass.

```sh
tape capture --root "$HOME/.tape-private" --scope app-a \
  --project "$HOME/src/app-a" --agent codex --logs "$HOME/.codex/sessions" --interval 30
tape capture --root "$HOME/.tape-private" --scope app-a \
  --project "$HOME/src/app-a" --agent claude --logs "$HOME/.claude/projects" --interval 30
```

The collector looks for a paired execution request and a single recognizable
PlatformIO, unittest or pytest summary. It skips incomplete final lines, known
subagents, unmatched calls and ambiguous summaries. It stores the reporter,
session filename stem hash, zero-based JSONL line, timestamp, tool and selected
scalar results. It never runs logged commands. File monitoring rechecks changed
files. Restarting it replays the logs and skips identical observations.

Treat these as **reported summaries**. The project boundary is session metadata.
A command can change directories, print a fixture, run a subset or target a different
board. The logs cannot attest to a commit, device or complete test coverage.
No test names, environment variables, paths or message bodies are part of these
default terminal summary records. Custom SDK snapshots can contain arbitrary data.

## Pull on the receiving machine

Configure a trusted SSH alias and verify the host key independently first.
The receiving process initiates the connection. Use absolute paths on the remote
host and keep these settings under the owner's control.

```sh
tape advanced personal pull --root "$HOME/.tape-private" --scope app-a \
  --host studio --remote-root /Users/owner/.tape-private \
  --program /Users/owner/.venv/bin/tape --interval 30
```

This pulls **every structured observation in the selected scope**, including
earlier states and imported records. It does not send the receiving machine's
sessions or prompts to the source. For two-way sharing run a pull on each machine.
Use distinct session IDs across producers. The peer is a local CLI started over
SSH, with no listening port. Batch mode and strict host key checking are required.

The cursor advances after a local write. A crash may repeat a page. Agent,
session hash and source turn identify an observation. Replays skip identical
records and reject conflicting records. Source timestamps decide the latest state.
Keep clocks synchronized. A tied latest timestamp suppresses recall. A cursor
checks the previous source record on resume, not the full remote history.
A rewritten source may require manual reconciliation. The timeline is append-only.
Deleting a source record cannot delete copies on other machines. Local files are
unencrypted. The current merge scans existing records for each nonempty page.

Do not connect contributors to a personal peer. Use [reviewed exports](REVIEW.md)
for selected project findings.

## Read from the local copy

```sh
tape advanced personal read --root "$HOME/.tape-private" --scope app-a 'What was the last pytest result?'
tape advanced personal serve --root "$HOME/.tape-private" --scope app-a
```

The read command accepts `--at` with a Unix timestamp. Configure the second command
as a stdio MCP server. Use `personal_evidence(question, at=None)` for a single observation, `personal_comparison` for adjacent reports and `personal_last_change` for a change boundary.
It cannot authorize sharing, select a different scope or initiate synchronization.
The host can instead send a single JSON object containing a `prompt` to
`tape advanced personal hook` with the same root and scope. It returns a JSON `context`
string or an empty string. Only pass evidence to model providers authorized to
receive it. A host integration must invoke the hook and can suppress or deduplicate
its output. Installing the package alone does not start background processes.

## Capture explicit statements

The SDK and log reader can optionally retain short quotes from human messages.
This is off by default. Enable it only in a private scope whose trusted peers
may read those quotes. A peer configured to pull that scope gets its observations,
including earlier versions. A future withdrawal changes what recall returns and
does not erase copies. The filter cannot guarantee redaction.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from tape import Memory, Personal

with TemporaryDirectory() as directory:
    root = Path(directory)
    with Memory(root / "session.cart") as log:
        recorder = Personal(root, "home").recorder(
            log, agent="writer", session_id="one", statements=True,
            locations=["workbench"],
        )
        recorder.on_user("I prefer chat for shipping updates.")
        recorder.on_user("Actually, I prefer email for shipping updates.")
    print(Personal(root, "home").context("What do I prefer for shipping updates?"))
```

For an authorized log directory, add `--statements` to `tape capture`.
Optionally repeat `--location workbench` for named locations with **one** occupant.
Use `--include-subdirs` only if sessions working in descendant directories
belong in this scope. Exact project matching is the default. Capture stops
when the logged working directory leaves the allowed tree and resumes when it
returns. Log metadata can be incomplete, so use trusted input directories.

| Human statement | Example lookup |
|---|---|
| I prefer email for shipping updates. | What do I prefer for shipping updates? |
| We chose Rust for the parser. | What did we decide for the parser? |
| I tried caching for sync and it failed. | What did I try for sync? |
| I put the tablet on the workbench. | What was on the workbench? |

These are English patterns for explicit reports. The latest recognized
statement for each category and topic wins. A recognized withdrawal, ambiguous
replacement or tied timestamp suppresses the answer. For example, “It is on
the workbench” does not identify a device. An unrecognized correction may leave
the old report visible. Check the source timestamp. The reader makes no claim
about the current physical state or the cause of a failure.

The session recorder still stores its ordinary input messages in the session log.
The private timeline receives selected quotes with source pointers. The log importer
ignores assistant replies, tool responses posing as user messages and mixed content
when extracting quotes. Only explicitly enabled location names are tracked.

## Notify an agent when a field changes

For a host that knows the identity of an object, use `observe_change` in the
existing event handler. It records the complete private snapshot on receipt
and returns only the selected differences and their two citations. No model
call is involved. Route a nonempty result to the owner's agent as untrusted
historical data. Keep unrelated snapshot fields out of the prompt.

```python
from tape import Personal

def delivery_update(private_root, order_id, state, session_id, turn, timestamp):
    return Personal(private_root, "dispatch").observe_change(
        f"order_{order_id}", state, fields=["delivery_window"],
        agent="courier", session_id=session_id, turn=turn, timestamp=timestamp,
    )
```

Use one source turn per event and a stable session ID. Provide a Unix
timestamp. Choose a subject that stays meaningful across updates, such as
a game character, order or a test suite on a specific base revision. The
first observation, unchanged fields, missing fields, duplicate deliveries,
late backfills and ties at either comparison time return no change. A
different event with the same agent, session and turn is rejected. Only
the two newest source times for that subject are compared. This is a
synchronous signal. A dropped notification is not queued for delivery.
The complete state still enters the private timeline and any configured
private peer synchronization. Only submit fields intended for that scope.

[Codex adapter](CODEX.md#after-a-test-command).

## Remember a check across agents

For a check that often gets repeated, put the following invocation in a
trusted local task runner. Every agent using that task gets the same behavior.
Choose a private root outside the checkout. Use a distinct scope per project
and a check name per procedure and environment.

```sh
tape advanced trial --root "$HOME/.tape-private" --scope display --check bus \
  --input test/host/run_bus.py --input test/host/test_bus.cpp \
  --input src/bus/EpdBus.cpp --input src/bus/EpdBus.h \
  -- python3 test/host/run_bus.py
```

Run from `libs/display/DisplayDriver`. The command runs directly with inherited
streams. A prior nonzero exit with the same command arguments and declared
inputs produces one cited note on stderr before execution. The check still
runs. Add `--lookup` before `--` to read that evidence as JSON without running
the command. A missing or mixed history produces `null`.

Only use trusted commands and workspaces. This wrapper provides no sandbox.
The timeline contains fingerprints, exit codes and source identifiers.
Command text, file contents and terminal output stay out of the record.
Fingerprints may reveal guessable inputs. Never pass secrets in arguments.
The input fingerprint covers relative paths, modes and content. Choose all
relevant source files, tests and configuration. Other dependencies, hardware
and environment variables can differ. A successful observation suppresses
later warnings for that combination. A signal or a changed fingerprint at
completion prevents recording. Changes reverted during execution can go
undetected. Commands outside this wrapper are outside its coverage.


### Schedule a batch without asking the model to read every report

When the host already knows which checks are independent and interchangeable,
it can put the candidates with earlier failures last. The SDK returns a proposed
order and the cited observations behind it. It never starts or removes a job.

```python
from pathlib import Path
from tape.personal import Personal
from tape.trials import Trial, trial_order

history = Personal(Path.home() / ".tape-private", "display")
files = ["test/host/run_bus.py", "test/host/test_bus.cpp",
         "src/bus/EpdBus.cpp", "src/bus/EpdBus.h"]
candidates = {
    label: Trial(history, "bus", ["python3", files[0]], files, folder)
    for label, folder in {"A": Path("build-a"), "B": Path("build-b")}.items()
}
order, reasons = trial_order(candidates)
```

Each folder in this example contains a separate DisplayDriver checkout.
Call `candidates[label].run(notify)` to run a chosen check and record its
outcome. The host supplies a callback accepting one earlier failure record.
Use `prior_failures(candidates)` from the same module for evidence alone.
The queue accepts up to 32 named entries. It preserves insertion order
within each group. If every candidate has a warning, order stays unchanged.
A missing warning does not establish that a build will pass. Keep required
checks, dependencies and release decisions under the host's control.

## Compare the last two reports

Ask a private agent “What was the previous delivery window for order 42?”
or “What was on the bench previously?” The private pre-answer hook
recognizes `previous`, `previously` and `prior` with a supported field
question. The bench example requires opt-in statement capture and a
configured location. An owner using a combined profile receives only private
history for these questions. Project snapshots carry current findings.

From Python, call `personal.comparison("order 42 delivery window")`.
The MCP tool is `personal_comparison`. The CLI equivalent is

```sh
tape advanced personal compare --root "$HOME/.tape-private" --scope dispatch \
  'order 42 delivery window'
```

Each interface accepts an optional Unix timestamp cutoff (`at` in Python
or MCP, `--at` in the CLI). The two returned keys are `previous` and
`latest`. Each includes one field value and its own source agent, session
digest, turn, timestamp and local observation number. Source timestamps
determine order across machines. Keep their clocks aligned.

These are adjacent reports for one subject. They can have the same value.
A report missing the field, a withdrawal, a tied timestamp in either slot,
or a sensitive value suppresses the pair. The reader never skips such a
report to revive an older answer. Earlier observations remain stored and
accessible with an explicit cutoff. The comparison does not establish why
a change occurred. Review exports still accept only current findings.


## Find the last observed change

Ask “When did the delivery window for order 42 last change?” to receive
the report just before the change, the earliest report of the new value
in the latest consecutive run, and the number of later confirmations.
For example, evening → morning → morning returns the first two citations
with `later_repeats` equal to one. The times identify observations. The
underlying change may have occurred between them.

Use `personal.last_change("order 42 delivery window")`, the personal MCP
tool `personal_last_change`, or the CLI. All accept the same cutoff as
`comparison`. The automatic hook recognizes the phrase “last change”
in supported questions. It reads only the private timeline.

```sh
tape advanced personal last-change --root "$HOME/.tape-private" --scope dispatch \
  'When did the delivery window for order 42 last change?'
```

For explicit decisions and preferences, TAPE compares the stated choice
and returns the original quotes. Other scalar comparisons use value and
type. An unresolved tie, a withdrawal, a missing field or a sensitive value
stops the search. A single value with no known predecessor yields no answer.

## Check a named location before an action

“Run this through the dock” can refer to a different device today. An
optional private hook can flag an old or unresolved placement without
revealing the earlier device name. It asks the agent to check the target
live. A fresh report, no report, a tied latest timestamp or a future
timestamp leaves the prompt alone. Silence carries no assurance of identity.

In a trusted [Codex project policy](CODEX.md) or [Hermes personal profile](HERMES.md),
add these fields to the existing settings.

```json
{
  "statements": true,
  "locations": ["dock"],
  "location_max_age_seconds": 3600
}
```

Choose a positive integer in seconds up to one year. Omit the age setting
to disable action reminders. Each named location should hold at most one
item. The example treats an occupant report older than one hour as stale.
An empty report triggers an unresolved reminder immediately. A new explicit
placement can clear it. An SDK host can pass the same options to
`Personal.recorder` and forward the note returned by `on_user`.

The rule covers a limited set of direct English requests such as “Deploy
it on the dock” and “Can you run this through the dock?” It requires a
single named location. It skips recognized negations, conditional requests,
documentation questions and sensitive text. A hook issues one reminder
per location report, scope, agent and session on each host. A new report or
a fresh session can trigger another. TAPE keeps the most recent 4,096
delivery fingerprints locally in `personal/location-notices.sqlite3`.
They do not travel with peer observations. Clearing or evicting them
allows repeat delivery. A receipt means the hook generated the note,
even if the provider call subsequently failed. Capture may miss corrections.
The check cannot inspect physical equipment, block a command or guarantee
an agent will verify the target. Keep independent target checks in the
executor. The age policy applies only to these action reminders. Explicit
history questions can still retrieve the last named report.


## Recheck queued actions

A user can change a delivery window while an assistant is waiting to act.
Keep the original private evidence with the job and recheck it immediately
before using it. The host chooses the scope and maximum age.

```python
# At planning time, retain this object in a trusted private queue.
saved = personal.evidence("order 42 delivery window")
if saved is None:
    raise LookupError("Ask for the delivery window")

# At execution time, after receiving any pending peer updates.
result = personal.recheck(saved, max_age_seconds=3600)
if result["status"] != "same_report":
    raise LookupError("Refresh the source and reconsider the plan")
```

A separate worker can pipe the saved JSON object to
`tape advanced personal recheck --root "$HOME/.tape-private" --scope dispatch --max-age-seconds 3600`.
Check the JSON status on success. Invalid inputs or storage errors must
also stop reuse. Do not take the evidence or policy from a model or
untrusted checkout.

| Status | Meaning |
|---|---|
| `same_report` | The cited source and typed value still match the latest local report within the age window. |
| `superseded` | A newer report exists, even if the field has returned to its earlier value. |
| `field_missing` | The latest report omitted the field or marked it null. |
| `stale` | The original report is still latest but too old. |
| `clock_conflict` | The latest source timestamp is in the future. |
| `unknown` | Missing or inconsistent evidence, including ambiguous timestamps. |

The check compares original source citations across machines. Local row
numbers can differ. The result includes a local observation number and
source when available, without the replacement value. The SDK checks one
local snapshot and does not contact the underlying service, lock a remote
resource, authorize or execute the job. Changes can arrive after the
check. Use live reads and conditional writes when correctness depends on
current external state.
