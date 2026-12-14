# Share project memory between coding agents

Install once in a persistent Python 3.11+ environment on macOS or Linux.
From the trusted TAPE checkout, run `python -m pip install .`.
Keep that environment available to your clients. In the project where
your agent sessions start, run

```sh
tape init
```

Check the displayed histories, project and client access. Choose **Personal**
or **Team** to apply setup. Blank input cancels. Both collect project evidence
and open [Deck](DECK.md) in your browser. Leave the terminal
running while browsing. Press Ctrl-C to stop Deck and reopen with `tape deck`.

- **Personal** opens Memory. Run setup
  from your home directory for browsing without registering your home folder.
  Run it inside a trusted project to make that folder's evidence available
  to connected coding clients. Other registered projects stay connected.
- **Team** adds signed releases in TAPE Drive. Deck checks registered projects for
  `.tape/findings.json`. Obtain the audience, minimum revision and public key
  independently from your team. **Verify and connect** checks the signed
  release and enables automatic updates. Switching back to Personal hides
  signed releases and leaves existing Drive connections in place.
- **Full history** is optional in either mode. Choose option 3 or 4 to
  archive all supported conversations and enable Conversations and agent
  transcript tools. Options 1 and 2 leave this off. With an explicit
  `--full-history` or `--no-full-history` flag, that flag sets the policy.
- **Automation** can use `tape init --personal --yes` or `tape init --team --yes`.
  These preserve existing consent and default to off on new installs.
  They skip the prompt and leave Deck closed. Use `--no-open` to suppress
  browser launch during interactive setup.

Restart configured clients. Some clients ask you to approve the tool.
Try asking a new agent for the last recorded check or, with full history,
to cite an earlier exchange from another agent.

## What gets connected?

| Client | Local session import | Setup |
| --- | --- | --- |
| Codex, Claude Code | Supported local JSONL sessions | MCP |
| Antigravity CLI and IDE | Supported transcript layouts and available metadata | MCP |
| OpenCode | Supported local SQLite records | MCP |
| Grok Build Desktop | None | MCP |
| Hermes | Default state.db and optional separate recorder | [Opt-in read-only MCP](HERMES.md#read-shared-project-memory) |

Setup detects Grok Build Desktop
([formerly Cursor](https://forum.cursor.com/t/cursor-is-now-grok-build/179623)).
The desktop app [keeps its existing MCP settings](https://forum.cursor.com/t/grok-build-cursor-folder/179689)
in `~/.cursor/mcp.json`. The older `--client cursor` spelling remains an alias.
Setup leaves the separate Grok Build terminal client alone.

For a trusted personal Hermes profile, run `tape init --client hermes` in
the same project. This adds Hermes alongside already connected clients.
Default discovery leaves Hermes disconnected because a profile can also
serve other people through a gateway.

Detection uses standard user directories and settings files. Custom config
locations and some client versions may need manual configuration. Use
`tape init --dry-run` to inspect the plan. To choose the clients to configure,
run `tape init --client codex --client claude-code`. The selection changes
MCP registration, client read policy and supported hooks. The scanner still checks all supported local log
sources, and previously connected clients retain access. Automatic discovery preserves recognized paired TAPE connections. Unrecognized conflicting TAPE
entries or unsupported settings stop setup before edits. Close applications
that rewrite their settings during setup.

**One owner, one shared local store.** Each client can see all registered
project labels, recent commit IDs where available, numeric check reports and
explicitly approved topics. Clients other than Hermes can also submit a
self-reported check. Clients can
send responses to their model providers. Use only clients you trust with
all these projects. Scope names organize evidence and provide no access control.

With `--full-history`, setup archives all supported local conversations at `~/.tape-private/history.cart`.
The archive contains raw secrets. Connected coding clients can search and
read registered projects across agents, with common secrets masked by default.
See [Personal history](PERSONAL.md) for backup, `--no-redact`, hook and gateway limits.

The first scan runs at setup. On subsequent MCP calls or Deck startup the
collector refreshes if the last scan was at least a minute ago. No background
service is installed. Large histories can delay a call. Run setup again to
rescan immediately. Use `tape init --remove` to disconnect matching entries.
Use `tape init --client hermes --remove` separately for the selected
Hermes profile. Restart clients to close running servers. The CLI uses the existing paired desktop profile when detected. Otherwise it
uses `~/.local/share/tape-local`. Older profiles remain on disk. Client permissions
and project registrations from separate profiles are never silently combined.
The local raw archive lives at `~/.tape-private/history.cart`.

## Git worktrees

Run `tape init` inside each worktree, with a distinct label if necessary.

```sh
tape init --project ../reader-main --scope reader-main
tape init --project ../reader-fix --scope reader-fix
```

Capture routes by exact session directory. Changing branches in place
or reusing a directory does not create a new history. The owner workspace
scanner skips linked worktrees by default. Explicit registration makes
them visible, but automatic recent-commit discovery still skips their
Git redirects. A worktree finding is not proof that a fix merged.

For a [signed GitHub snapshot](GITHUB.md), point
`tape github serve --repo` at the desired checkout. Each server follows
that checkout's manifest while sharing verified downloads by digest.

## When you're ready to share

For [live subscriptions](SUBSCRIPTIONS.md), open TAPE Drive in Deck.
Start in Curated mode and invite one trusted collaborator.
Automatic mode shares supported project checks and reversals.
Conversations mode requires full history and a separate sharing decision.

For a second computer, [pair a project over SSH](PERSONAL.md#pair-a-project), then [choose whether to sync conversations](PERSONAL.md#sync-conversations).
Use `tape sync` for a single exchange or `tape sync --watch` to keep both
copies updated while the command runs. For teammates,
[review a short finding and choose recipients](REVIEW.md). A signature
identifies the publisher. It cannot establish that a claim is true.
