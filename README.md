# TAPE · Temporal Agent Persistence Engine

**Git syncs code. TAPE syncs what your agents know.**

Shared context for your own coding agents (Claude Code, Codex, Antigravity, OpenCode, Hermes), plus optional live sharing with teammates and open-source contributors. Start where your last agent left off, or where a teammate's did: picking up promising experiments, skipping reverted dead ends, and checking what actually happened even when none of it made it into Git.

[tape.page](https://tape.page) · [Quickstart](#quickstart) · [Supported agents](#which-agents-can-use-it) · [Privacy](#what-leaves-your-machine) · [Evidence](#what-have-we-measured)

---

## Claude can pick up where Codex left off

Codex tried an eight-second timeout. The deadline test failed, so the change
was reversed. Days later, you ask Claude to give it another go.

With **full history** enabled, TAPE can recognize a proposed edit even when
the prompt gives no details. Claude gets a reference to the old turn and can
read it before deciding whether to proceed. You don't have to ask it to
search. [How matching and permissions work](docs/PERSONAL.md#before-another-agent-repeats-the-work)

For teammates, [TAPE Drive](docs/SUBSCRIPTIONS.md) can share measurements,
reversals and corrected decisions across machines. You choose what leaves
your project.

## Why not just `AGENTS.md`?

Keep `AGENTS.md` (or `CLAUDE.md`) for **static rules you write by hand**: style guides, test commands, and repo conventions.

**TAPE** gives your own agents **live shared context** across sessions, tools, and machines, and extends externally to teammates or contributors when you choose to share: reverted experiments, changed minds, pinned CI runs, and partial spikes nobody ever stops to document.

- **Capture:** Automatically records supported project checks (`pytest`, `unittest`, PlatformIO) and attempted changes. Full local conversation backup is opt-in (`--full-history`).
- **Seek:** Ask *“What did we know on Tuesday?”* or *“What did I say after the second timeout?”* [Follow the timeline](docs/PERSONAL.md#what-happened-before-and-after-a-particular-attempt) across agents and cite the original turns.
- **Share:** Move your private `.cart` cartridge across your own machines, invite teammates to a [live encrypted TAPE Drive stream](docs/SUBSCRIPTIONS.md), or publish [signed releases](docs/REVIEW.md).

## Quickstart

Requires Python 3.11+ on macOS or Linux. Automatic cross-agent references require TAPE 0.2.0 or later and opt-in full history.

```sh
pipx install tape-drive
cd /path/to/your/project
tape init
```

*(For live TAPE Drive invitation links and encrypted checkpoints, install `pipx install 'tape-drive[team,iroh]'`. From a local checkout, use `python -m pip install .` inside a persistent virtual environment.)*

1. Review detected clients and project directory (`tape init --dry-run` to preview). Choose **Personal** or **Team**.
2. Opt into **full history** if you want local transcript backup and cross-agent conversation search. **TAPE Deck** opens in your browser.
3. Restart connected clients so they pick up the hooks and read tools. Work as usual.

<p align="center">
  <img src="docs/deck-conversations.png" width="920" alt="TAPE Deck showing six sample conversations across Claude Code and Codex and the original retry timeout discussion">
</p>

**To share one project live:** open **TAPE Drive → Create stream** in Deck, choose **Curated** (approved findings) or **Automatic** (checks and reversals), and invite a collaborator via [private network or optional Iroh link](docs/SUBSCRIPTIONS.md).

**Two computers you own?** [Personal conversation sync](docs/PERSONAL.md#sync-conversations) requires TAPE 0.3.0 or later on both. Check `tape sync --status` before pairing. Deck can show both machines in one library.

[Command reference](docs/CLI.md) · Run `tape --help` for the available commands.

Use `tape deck` to reopen Deck, `tape deck --demo` for a [sample check timeline](docs/DECK.md), or `tape init --remove` to disconnect clients cleanly.

## Which agents can use it?

[Setup and supported formats](docs/START.md) · [Personal history](docs/PERSONAL.md)

| Client | Read project memory | Local history import |
| --- | --- | --- |
| Claude Code, Codex, Antigravity, OpenCode | Yes, through MCP | Supported local session formats |
| Grok Build Desktop | Yes, through MCP | No session import |
| [Hermes](docs/HERMES.md) | Opt-in, read-only | Local `state.db` import, separate optional recorder |

Register each [Git worktree](docs/START.md#git-worktrees) separately; changing branches in place keeps the same project history. [Building your own agent?](docs/SPEC.md#query-a-change-from-a-fresh-agent)

## What can a fresh agent look up?

| Ask your agent | Evidence it can cite |
| --- | --- |
| “What did I say after the second timeout?” | [`personal_seek`](docs/PERSONAL.md#what-happened-before-and-after-a-particular-attempt) returns the matching turn and nearest user messages on either side |
| “Which parallel check produced this error?” | [Original tool call and result](docs/PERSONAL.md#which-result-belongs-to-which-call) when the provider recorded a unique ID |
| “When did the build start failing?” | Failure and nearest passing checks on either side in the same session |
| “Did CI pass on the dependency we actually use?” | [CI artifact](docs/CI.md) matched to the exact pinned Git revision |
| “Is someone already working on this?” | [GitHub snapshot](docs/GITHUB.md) of open PRs and past fixes |

Hosts can [verify and display sources](docs/CITATIONS.md) beside every answer. TAPE can only recover what the source recorded: a failing check proves *what* failed; explaining *why* requires additional evidence.

## What leaves your machine?

Everything is **private by default**. No TAPE cloud account is required.

- **Local backup (opt-in):** `tape init --full-history` stores raw supported conversations in `~/.tape-private/history.cart`. Keep it out of Git. [Backup and controls](docs/PERSONAL.md#backup-and-fidelity)
- **Connected local agents:** Can call `personal_search`, `personal_seek`, and `page_read` on registered projects and any discoveries you explicitly authorize. Common credentials are masked by default (`--no-redact` opt-out for trusted private clients). Redaction can miss secrets.
- **Your other machines:** [Optional SSH pairing](docs/PERSONAL.md#pair-a-project) syncs reports and approved topics by default. Separate consent on both devices enables raw conversation copies over SSH. Both copies are unencrypted on disk.
- **Direct export:** [Share & export](docs/DECK.md#share-conversations) creates a masked copy (offline HTML, text, or searchable `.cart`) for review before sending.
- **Live subscriptions (experimental):** [TAPE Drive](docs/SUBSCRIPTIONS.md) syncs invited devices over encrypted incremental transfers in **Curated**, **Automatic**, or **Conversations** mode; access can be revoked from Deck.
- **Signed team/public releases:** [TAPE Drive](docs/REVIEW.md) publishes Ed25519-signed snapshots of explicitly reviewed findings. TAPE never publishes raw conversations or drafts automatically.

## What have we measured?

| Live handoff | Evidence cited | Unrelated edits interrupted |
| --- | --- | --- |
| [Claude Sonnet 5.5 on Atlas and Studio](results/live-handoff.md) | **5/5** with TAPE Drive, **0/5** with either no history or static `AGENTS.md` | **0/5** in all three arms |

One owner, two Macs, ten scripted tasks used during development. Only Drive had
the unpublished facts. Claude changed its action on four of five handoffs.
[Inspect every prompt, reply, lookup and transfer](results/live-handoff.json).

[Python SDK and architecture](docs/SPEC.md)

## Development

```sh
uv run --extra team --extra related --extra iroh --with pytest python -m pytest -q
```

[Contributing](CONTRIBUTING.md) · [Reporting security issues](SECURITY.md) · Licensed under [Apache 2.0](LICENSE) ([NOTICE](NOTICE)).
