# TAPE · Temporal Agent Persistence Engine

TAPE gives coding agents a shared timeline of project decisions, checks,
and reverted changes. Browse the history in TAPE Deck or let a connected
agent retrieve the evidence through MCP.

With full history enabled, Claude Code can check a prior Codex turn
before repeating an edit. TAPE supplies a reference when it finds a
strong match. The agent can then read the source with credentials
masked by default.

## Install

Use Python 3.11 or newer on macOS or Linux. Run setup in a trusted project.

```sh
pipx install tape-drive
tape init
```

The package installs one executable. Run `tape --help` for commands or
`tape advanced --help` for specialized workflows. Upgrading from 0.3.0?
[Update your scripts and MCP configuration](https://github.com/SoFriendly/tape/blob/v0.4.0/docs/CLI.md#updating-scripts)
to use the new subcommands.

To try the dashboard with generated data, run `tape deck --demo`.
For Drive invitation links and encrypted checkpoints, install
`pipx install 'tape-drive[team,iroh]'` instead.

## Two computers, one library

Upgrade both computers with `pipx upgrade tape-drive` and check
`tape sync --status`. If you already have a pair, keep it. Otherwise,
[set up SSH pairing](https://github.com/SoFriendly/tape/blob/v0.4.0/docs/PERSONAL.md#pair-a-project)
in a project you use on both computers.

With full history enabled, approve `tape sync --history all` on both
computers, or use `tape sync --project LABEL` for matching project labels.
For CLI-only installations, run `tape sync --watch` on the initiating
computer. Open `tape deck` to filter conversations by machine.

## Privacy

Full conversation backup is opt-in and stores raw history locally,
including any secrets, without file-level encryption. Optional owner sync transfers
raw history over SSH and stores a separate unencrypted copy on the other
computer. Use `tape sync --history off` on both to stop. Existing copies
remain on disk. Connected agents
can send retrieved content to their providers. Default masking can miss
credentials. Review the project, recipients and sharing mode before
enabling a live subscription.

[Visit TAPE](https://tape.page) · [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
