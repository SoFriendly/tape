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

To try the dashboard with generated data, run `tape deck --demo`.
For Drive invitation links and encrypted checkpoints, install
`pipx install 'tape-drive[team,iroh]'` instead.

## Privacy

Full conversation backup is opt-in and stores raw history locally,
including any secrets, without file-level encryption. Connected agents
can send retrieved content to their providers. Default masking can miss
credentials. Review the project, recipients and sharing mode before
enabling a live subscription.

[Visit TAPE](https://tape.page) · [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
