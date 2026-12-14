# Private and project memory in one agent session

A maintainer records “We chose Quartz for the parser.” Your own session
records “We chose Clay for the parser.” Ask a fresh agent “What did we decide
for the parser?” It receives both quoted records with separate citations.
It can tell you which choice was shared and which came from your local work.
A local experiment cannot rewrite the maintainer's snapshot.

## When to enable this

Use this only in a trusted **single-owner** host whose model provider may
see both sources. The combined prompt contains private evidence and can
appear in logs and agent output. Use a project-only profile for contributors,
shared bots or channels that should receive only approved records.
Access to both sources is an operator choice. A prompt or repository cannot
turn this on.

Install the team extra. Follow the [signed release setup](REVIEW.md#let-a-checkout-carry-corrections)
for the publisher key and minimum revision. Keep the timeline, settings and
cache outside the checkout. The project reader may download the signed asset
on a cache miss. TAPE never sends personal observations in the asset request.
Sharing a finding still requires a separate [review and export](REVIEW.md).

### Hermes

In the owner's [Hermes configuration](HERMES.md), keep the exact caller
settings. Use this as the value of `profile` in a dedicated CLI home.

```json
{
  "personal": {
    "root": "/Users/owner/.tape/private",
    "scope": "parser",
    "statements": true
  },
  "project": {
    "repo": "/Users/owner/src/parser",
    "cache": "/Users/owner/.tape/releases",
    "audience": "example/parser",
    "public_key": "<trusted Ed25519 public key in hex>",
    "minimum_revision": 7
  }
}
```

### Codex CLI

In the owner's [Codex hook configuration](CODEX.md), add the same `project`
object to the policy for the matching absolute checkout path. Retain
`scope`, `model`, `provider` and `statements` on that policy and `root` at the
top level. The nested `repo` must exactly match the checkout. Use the same
private root and scope as Hermes to share your own observations.

## What the host supplies

- If the values and types match, it sends the value once with both citations.
- If they differ, it labels both records and requests verification. It never
  assumes that one scope outranks the other. Different wording in two quotes
  may still describe compatible decisions.
- If a subject appears in only one source, the corresponding record can stand
  alone. Ambiguous matches, tied private timestamps and private withdrawals
  suppress the automatic answer. This avoids reviving a stale shared value.
- Questions containing “I”, “my”, “mine” or “myself” use only private memory.
  Project preferences cannot stand in for the owner's preferences.
- A signed withdrawal clears the published snapshot. Independent private
  observations remain available. A failed project verification produces no
  combined note. Explicit lookups remain available on each trusted source.
