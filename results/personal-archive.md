# Personal archive verification

An Atlas scan used the local provider stores and a fresh, owner-only temporary
SQLite archive. No client configuration changed. Each provider ran once and
the archive was deleted after reading every page and checking its SHA-256 and
row identity. No conversations, credentials, source paths or private turn IDs
are included here.

| Provider | Turns written | Scan errors | Seconds |
| --- | ---: | ---: | ---: |
| Claude Code | 26,158 | 0 | 13.0 |
| Codex | 34,953 | 0 | 10.0 |
| Hermes | 6,135 | 0 | 2.0 |
| Antigravity CLI | 6,027 | 0 | 1.7 |
| OpenCode | 0 | 0 | 0.0 |

**73,273 turns verified** in 567,001,088 bytes including FTS and source metadata.
OpenCode had no local messages. Its adapter was tested on fixtures. These are
counts of stored provider records, including calls and results, not user prompts.
No result here establishes that a provider logged every event. The count can
change as local sessions grow. No compression ratio or model accuracy is implied.

The initial scan found a binary Hermes field and a migrated Claude session with
overlapping, divergent turns. The reader now preserves binary values as base64
and keeps conflicting copies distinct. Long binary-like strings are omitted
from search terms and retained in the page.

## Repeat locally

From a trusted installation, this creates a disposable full raw backup. It
requires enough free space for the archive and SQLite journal. Run on a private
machine with a local temporary directory. No live MCP registration is needed.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from tape import transcripts

with TemporaryDirectory() as folder:
    path = Path(folder) / "check.cart"
    with patch.object(transcripts, "archive_path", return_value=path):
        for agent, source in {**transcripts.DB_ROOTS, **transcripts.JSON_ROOTS}.items():
            if not (Path.home() / source).exists():
                continue
            start = monotonic()
            result = transcripts.scan(Path.home(), {}, agent=agent, all_history=True)
            print(agent, result, round(monotonic() - start, 1))
        with transcripts.connect(path) as db:
            rows = db.execute("SELECT * FROM turns")
            print(sum(1 for row in rows if transcripts.checked(row)), path.stat().st_size)
```
