# Dependency pin replay

Five consumer checkouts each pinned a different SDK revision. The reader
queried seven suites per checkout. The latest record per suite would have
selected a different revision in all 35 lookups. This is a historical
local replay. The original repositories, revisions and logs are private.
These counts summarize the run and cannot independently verify those pins.

| Checkout | Unique revisions matched | Suites matched | Passed |
| --- | ---: | ---: | ---: |
| 1 | 1 | 7 | 7 |
| 2 | 1 | 7 | 7 |
| 3 | 1 | 7 | 7 |
| 4 | 1 | 7 | 7 |
| 5 | 1 | 7 | 7 |
