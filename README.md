# TAPE · Temporal Agent Persistence Engine

## Your agents remember what you decided, and when you changed your mind

**Even the work that never made it into Git.**

| When | Decision | Conditions and observations |
| --- | --- | --- |
| Monday · OpenCode | Keep the timeout at four seconds. | Normal connections work. |
| Tuesday · Claude Code | Try eight seconds, then revert to four. | Slow connections succeed. You report that retries doubled. |
| Wednesday · Codex | Revisit the timeout. | The same four-to-eight-second change is on the table. |

TAPE gives your agents one shared, portable memory.
Each can build on earlier work, check the original evidence
and add what it learns next.

Here’s how a warning can reach the next agent without anyone asking for it.

```text
Codex   I changed the timeout to eight seconds.
TAPE    Tried Tuesday in Claude Code. You reported retries doubled. Reverted. See turns 3 and 5.
Codex   I’ll restore four seconds and test backoff.
```

This is an [illustrative handoff](tests/test_auto_attempts.py), shortened for
readability. TAPE recognizes repeated edits and adds context. In a
[two-Mac Codex test](results/drive-subscription.md#native-codex-handoff),
the model received the warning **after the edit**, in its next request.
The agent decides whether to revise the change.
[See the replay and its limits](#would-tape-have-spoken-up).

[Get started](#quickstart) · [Supported agents](#which-agents-can-use-it) · [Privacy](#what-leaves-your-machine) · [Evidence](#what-have-we-measured)

## How the tape grows

- **Capture** — TAPE records supported project checks and attempted changes automatically. Full conversation backup is opt-in.
- **Seek** — Ask “What did we know on Tuesday?” or “What did I say after the second timeout?” [Follow the timeline](docs/PERSONAL.md#what-happened-before-and-after-a-particular-attempt) across agents, then open the original turns.
- **Share** — Take your [private tape](docs/PERSONAL.md#backup-and-fidelity) to another machine. Invite a collaborator to a [live project stream](docs/SUBSCRIPTIONS.md) or publish [reviewed findings](docs/REVIEW.md).

**Git synchronizes code. TAPE synchronizes what your agents know.**

## Quickstart

After installation, run one command in your project folder.

```sh
tape init
```

**First install** · From a trusted TAPE checkout, run `python -m pip install .`
in a persistent Python 3.11+ virtual environment on macOS or Linux.

1. Check the detected clients and project. Choose **Personal** or **Team**.
2. Choose the **full history** variant if you want the local transcript
   backup and conversation tools. Deck opens in your browser.
3. Restart connected clients. Ask a fresh agent “What did we try last time?
   Show me what happened before and after the change.”

<p align="center">
  <img src="docs/deck-conversations.png" width="920" alt="TAPE Deck showing six sample conversations across Claude Code and Codex and the original retry timeout discussion">
</p>

With full history enabled, run setup from home to browse without registering a project.
Only registered projects are searchable by connected coding clients.
**Team** adds signed releases to TAPE Drive. Verify a publisher before connecting a release.
Neither choice publishes anything. [What leaves your machine?](#what-leaves-your-machine)

**To share one project live**, open **TAPE Drive → Create stream**.
Choose **Curated** to publish individual findings or **Automatic** for
supported checks and reversals. Invite a reader or contributor. Both
people can use a [private network or an optional Iroh invitation link](docs/SUBSCRIPTIONS.md).
For links and encrypted checkpoints, install `python -m pip install '.[team,iroh]'` instead of the base package.

Use `tape init --dry-run` to preview changes, `tape deck` to reopen Deck
or `tape deck --demo` for a [sample check timeline](docs/DECK.md).

## Which agents can use it?

[Setup and supported formats](docs/START.md) · [Personal history](docs/PERSONAL.md)

| Client | Read project memory | Local history import |
| --- | --- | --- |
| Claude Code, Codex, Antigravity, OpenCode | Yes, through MCP | Supported local session formats |
| Grok Build Desktop | Yes, through MCP | No session import |
| [Hermes](docs/HERMES.md) | Opt-in, read-only | Local state.db import, separate optional recorder |

Coding agents can report checks through MCP. With full history enabled,
supported session logs feed the same Personal tape. A trusted agent can
also [open a private copy and append notes](docs/PERSONAL.md#open-a-private-copy-on-another-machine).

[Building your own agent?](docs/SPEC.md#query-a-change-from-a-fresh-agent)

The collector recognizes selected pytest, unittest and PlatformIO summaries
from sessions started in the registered directory. Register each [Git worktree](docs/START.md#git-worktrees)
separately. Changing branches in place keeps the same project history.

## What can a fresh agent look up?

| Ask your agent | Evidence it can cite |
| --- | --- |
| “What did I say after the second timeout?” | [`personal_seek`](docs/PERSONAL.md#what-happened-before-and-after-a-particular-attempt) finds the second matching turn and the nearest user messages on either side in that session |
| “Which parallel check produced this error?” | [The original tool call and its result](docs/PERSONAL.md#which-result-belongs-to-which-call) when the provider recorded a unique ID |
| “When did the build start failing?” | A failure and the nearest passing checks on either side in the same session, if available |
| “Did CI pass on the dependency we actually use?” | A [CI artifact](docs/CI.md) matched to the pinned revision |
| “Is someone already working on this?” | A [GitHub snapshot](docs/GITHUB.md) of open PRs and past fixes |

Hosts can [show and recheck the sources](docs/CITATIONS.md) beside an answer.
TAPE can only recover what the source recorded. A failing check shows
what failed. Explaining why takes additional evidence.

## What leaves your machine?

- **Full backup is opt-in.** `tape init --full-history` stores supported conversations, including secrets, unencrypted in `~/.tape-private/history.cart`. [Backup and controls](docs/PERSONAL.md#backup-and-fidelity)
- **Local agents.** With full history, connected coding clients can use `personal_search`,
  `personal_seek` and `page_read` across registered projects. Providers may receive responses.
  Common credentials are masked by default. Redaction can miss secrets.
  Only use `tape init --client codex --no-redact` for a trusted private client.
  The Hermes gateway has no transcript tools.
- **Other computers.** [Optional SSH pairing](docs/PERSONAL.md#pair-a-project)
  shares project reports and separately approved topics. Transcripts and
  automatic drafts stay on this machine.
- **Direct sharing.** [Share & export](docs/DECK.md#share-conversations) creates a
  masked, unencrypted copy of selected conversations or one project's history.
  Review it before sending. Choose offline HTML, text or a searchable `.cart`.
  Recipients can [add the copy to a project](docs/DECK.md#add-a-shared-conversation-to-your-project)
  so their coding agents can cite past attempts and recorded outcomes.
- **Live subscriptions (experimental).** [TAPE Drive](docs/SUBSCRIPTIONS.md)
  connects invited devices. Curated mode shares approved findings. Automatic
  adds project signals. Conversations also shares new masked chats and tool
  activity. All subscribers and their coding agents can read the stream.
  Transfers and exported stream checkpoints are encrypted. The active
  local database and device key rely on file permissions and any disk
  encryption you enable.
- **Team and public.** [TAPE Drive](docs/REVIEW.md) publishes signed releases
  of explicitly reviewed findings. Deck prepares a separate file for signing.
  TAPE never publishes a conversation archive or a draft automatically.

No TAPE account is required. To disconnect the automatically configured
clients, run `tape init --remove`. Local records remain on disk.

## What have we measured?

| Task | Result |
| --- | --- |
| [Automatically import local conversations](results/personal-archive.md) | **73,273 turns** imported and verified across Claude Code, Codex, Hermes and Antigravity. |
| [Find the CI run for the exact dependency pin](results/ci-pins.md) | **35/35** SDK lookups matched the pinned revision across five checkouts. Using the latest run would have cited the wrong revision every time. |
| [Share a failed edit across two Macs](results/drive-subscription.md#automatic-handoff-on-tape-project-discovery) | In one controlled trial, the reversal arrived in **10.39 seconds**. Local Qwen kept the failing edit without a warning and restored the passing version with one. It also undid a harmless edit without a warning. |
| [Reopen a private tape](results/portable-handoff.md) | Two fresh MCP profiles preserved **61,759** original turns, appended two notes and rechecked six citations. |

For single-machine search, SQLite FTS can be faster. [See the controls](results/drive-subscription.md#controls).

## Would TAPE have spoken up?

We [replayed real edit proposals](results/reverted-edits.md) against earlier
history. A repeat meant proposing the same change after a confirmed reversal.

| Machine | Edits | Caught | Wrong alerts | Missed |
| --- | ---: | ---: | ---: | ---: |
| Atlas | 109 | 0 | 1 | 0 |
| Studio | 718 | 2 | 1 | 0 |
| **Total** | **827** | **2** | **2** | **0** |

Two of four warnings matched. Both repeats were individual line changes
within Claude Code sessions. We tuned on these histories. No direct Codex
edit qualified, so cross-agent reliability remains unproven.

[Reproduce a coding handoff](docs/CODING_REPLAY.md) · [Building your own agent?](docs/SPEC.md)

## Development

```sh
uv run --extra team --extra related --extra iroh --with pytest python -m pytest -q
```

[Contributing](CONTRIBUTING.md) · [Reporting security issues](SECURITY.md)

Licensed under [Apache 2.0](LICENSE). See [NOTICE](NOTICE).
