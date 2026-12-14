# One command for TAPE

TAPE 0.4.0 replaces the separate executables shipped in 0.3.0.
Use `pipx upgrade tape-drive` to upgrade. Run `tape init` in a trusted
project, then `tape deck` to open your library. Try `tape deck --demo` without
connecting agents. Every command accepts `--help`.

| Command | Purpose |
| --- | --- |
| [`tape init`](START.md) | Connect local agents and choose a history policy |
| [`tape deck`](DECK.md) | Browse history, share reviewed copies and manage live streams |
| [`tape pair`, `tape sync`, `tape unpair`](PERSONAL.md#sync-conversations) | Connect two computers you own, check status or disconnect |
| [`tape capture`](PERSONAL.md#capture-on-the-source) | Import logs for one project manually |
| [`tape export DESTINATION`](PERSONAL.md) | Back up the entire local raw transcript archive, unencrypted |
| [`tape mcp`](ARCHIVES.md) | Serve a specific archive to an MCP client |
| [`tape github`](GITHUB.md) | Sync, pack and verify GitHub history |
| [`tape review`](REVIEW.md) | Review and export selected findings |
| [`tape ci`](CI.md) | Build or query CI evidence |
| `tape advanced` | Local build receipts, camera imports, repeatable checks, structured observations and standalone views |

## Updating scripts

Replace `tape-capture`, `tape-github`, `tape-review` and `tape-mcp` with
`tape capture`, `tape github`, `tape review` and `tape mcp`. For an MCP config,
set the executable to `tape` and put `mcp` first in the argument array.
Replace `tape export-backup` with `tape export`. Raw backups can contain
secrets. Use Deck’s **Share & export** for a reviewed conversation copy.

- Use `tape deck` for the regular dashboard. For standalone `tape-deck`
  options such as `--source` and `--worm`, use `tape advanced deck`.
- The old CI verbs `build`, `pull`, `recall`, `topics`, `serve` and `prior`
  now follow `tape ci`. For example, `tape ci build` takes JUnit results.
- The old `tape-build` records a local build receipt. Use `tape advanced build`.
  Likewise use `tape advanced camera`, `tape advanced trial`,
  `tape advanced personal` or `tape advanced read-stream`.
- In a Python environment with TAPE installed, legacy tools remain available
  as `python -m tape.history`, `python -m tape.shared` and `python -m tape.feed`
  (formerly `tape-memory`, `tape-share` and `tape-feed`). The history tool
  reads TDM3 and TCL1 archives. Use its `export` command for JSONL. The
  shared server and feed are a separate local protocol from TAPE Drive.
