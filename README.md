# TAPE · Temporal Agent Persistence Engine

**Git syncs code. TAPE syncs what your agents know.**

Your agent starts where your teammate’s left off—picking up promising experiments, skipping reverted dead ends, and checking what actually happened across sessions, machines, and tools, even when none of it made it into Git.

[tape.page](https://tape.page) · [Quickstart](#quickstart) · [Supported agents](#which-agents-can-use-it) · [Privacy](#what-leaves-your-machine) · [Evidence](#what-have-we-measured)

---

## Pick up what worked. Skip what didn’t.

```text
# Pick up a promising unmerged spike
you         Can we speed up the sync?
tape        Julia’s agent prototyped a delta cache yesterday (4.1s → 1.3s).
            Not merged yet — batching edge cases were still open.
your agent  Starting from her approach and picking up the batching cases.

# Skip a reverted dead end
your agent  I changed the timeout to eight seconds.
tape        Julia’s agent reverted that change Tuesday. Retries doubled on slow connections.
your agent  Restoring four seconds. I’ll test backoff instead.
```

*Illustrative handoffs ([tests/test_auto_attempts.py](tests/test_auto_attempts.py)). Automatic capture reports supported checks, timings and reversals; human notes supply open questions and merge status. In our [two-Mac Codex test](results/drive-subscription.md#native-codex-handoff), warnings arrived after an edit in the agent’s next request. [See measured replay limits](#would-tape-have-spoken-up).*

## Why not just `AGENTS.md`?

Keep `AGENTS.md` (or `CLAUDE.md`) for **static rules you write by hand**—style guides, test commands, and repo conventions.

**TAPE** records **what actually happened** across sessions, agents, and teammates: reverted experiments, changed minds, pinned CI runs, and partial spikes nobody ever stops to document.

- **Capture** — Automatically records supported project checks (`pytest`, `unittest`, PlatformIO) and attempted changes. Full local conversation backup is opt-in (`--full-history`).
- **Seek** — Ask *“What did we know on Tuesday?”* or *“What did I say after the second timeout?”* [Follow the timeline](docs/PERSONAL.md#what-happened-before-and-after-a-particular-attempt) across agents and cite the original turns.
- **Share** — Move your private `.cart` cartridge across your own machines, invite teammates to a [live encrypted TAPE Drive stream](docs/SUBSCRIPTIONS.md), or publish [signed releases](docs/REVIEW.md).

## Quickstart

Requires Python 3.11+ on macOS or Linux.

```sh
pipx install tape-drive
cd /path/to/your/project
tape init
```

*(For live TAPE Drive invitation links and encrypted checkpoints, install `pipx install 'tape-drive[team,iroh]'`. From a local checkout, use `python -m pip install .` inside a persistent virtual environment.)*

1. Review detected clients and project directory (`tape init --dry-run` to preview). Choose **Personal** or **Team**.
2. Opt into **full history** if you want local transcript backup and cross-agent conversation search. **TAPE Deck** opens in your browser.
3. Restart connected clients and ask a fresh agent: *“What did we try last time? Show me what happened before and after the change.”*

<p align="center">
  <img src="docs/deck-conversations.png" width="920" alt="TAPE Deck showing six sample conversations across Claude Code and Codex and the original retry timeout discussion">
</p>

**To share one project live:** open **TAPE Drive → Create stream** in Deck, choose **Curated** (approved findings) or **Automatic** (checks and reversals), and invite a collaborator via [private network or optional Iroh link](docs/SUBSCRIPTIONS.md).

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
- **Connected local agents:** Can call `personal_search`, `personal_seek`, and `page_read` on registered projects. Common credentials are masked by default (`--no-redact` opt-out for trusted private clients). Redaction can miss secrets.
- **Your other machines:** [Optional SSH pairing](docs/PERSONAL.md#pair-a-project) syncs project reports and approved topics; raw transcripts stay where recorded.
- **Direct export:** [Share & export](docs/DECK.md#share-conversations) creates a masked copy (offline HTML, text, or searchable `.cart`) for review before sending.
- **Live subscriptions (experimental):** [TAPE Drive](docs/SUBSCRIPTIONS.md) syncs invited devices over encrypted incremental transfers in **Curated**, **Automatic**, or **Conversations** mode; access can be revoked from Deck.
- **Signed team/public releases:** [TAPE Drive](docs/REVIEW.md) publishes Ed25519-signed snapshots of explicitly reviewed findings. TAPE never publishes raw conversations or drafts automatically.

## What have we measured?

| Task | Measured result |
| --- | --- |
| [Local history capture](results/personal-archive.md) | **73,273 turns** imported and SHA-256 verified across Claude Code, Codex, Hermes, and Antigravity (0 scan errors). |
| [Pinned dependency CI lookup](results/ci-pins.md) | **35/35** SDK lookups matched the exact pinned revision across five checkouts (latest green run was wrong 35/35 times). |
| [Portable private handoff](results/portable-handoff.md) | Two fresh MCP profiles preserved **61,759** original turns, appended two notes, and rechecked six citations. |
| [Two-Mac live reversal sync](results/drive-subscription.md#automatic-handoff-on-tape-project-discovery) | Reversal synced across two Macs in **10.39 s** in a controlled trial (single-trial pilot; see caveats in report). |

For single-machine search, SQLite FTS can be faster ([see controls](results/drive-subscription.md#controls)).

## Would TAPE have spoken up?

We [replayed real edit proposals](results/reverted-edits.md) against earlier history. A repeat meant proposing the same change after a confirmed reversal.

| Machine | Edits | Caught | Wrong alerts | Missed |
| --- | ---: | ---: | ---: | ---: |
| Atlas | 109 | 0 | 1 | 0 |
| Studio | 718 | 2 | 1 | 0 |
| **Total** | **827** | **2** | **2** | **0** |

Two of four warnings matched (both single-line repeats within Claude Code sessions tuned on these histories). No direct Codex edit qualified, so cross-agent edit-warning reliability remains unproven.

[Reproduce a coding handoff](docs/CODING_REPLAY.md) · [Python SDK & architecture](docs/SPEC.md)

## Development

```sh
uv run --extra team --extra related --extra iroh --with pytest python -m pytest -q
```

[Contributing](CONTRIBUTING.md) · [Reporting security issues](SECURITY.md) · Licensed under [Apache 2.0](LICENSE) ([NOTICE](NOTICE)).
