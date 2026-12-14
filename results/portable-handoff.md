# Moving a Personal tape to a fresh agent

[Aggregate output](portable-handoff.json) · [Runner](../benchmarks/portable_handoff.py) · [Access controls](../docs/PERSONAL.md#open-a-private-copy-on-another-machine)

The runner imported 35,601 Codex and 26,158 Claude Code turns into a
temporary archive on Atlas with zero reported scan errors. It made a
verified copy and removed the temporary source archive. It selected the
project with the most dated user turns among projects present in both stores.

Two separate MCP processes ran with empty home directories on the same
Mac. The first found each provider's latest dated user turn and appended
a scripted reference to each. Retrying both writes created no duplicates.
The second, read-only process searched for the two notes, reopened both
source pages and checked redaction was enabled. The writer rechecked two
citations and the reader four. All six matched. Every original page kept
its SHA-256. All 61,761 pages after the additions passed verification.

This tests portability across fresh profiles on one host. It does not measure
network transfer, model reasoning or whether a note is correct. Original
provider stores remained on the host. Neither process needed their paths.
Only the counts were retained.

Run `uv run python -m benchmarks.portable_handoff` with both local provider
stores available. The run creates temporary unencrypted files containing
private data. Use a private filesystem.
