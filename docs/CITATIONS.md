# Showing retrieved evidence beside an agent answer

A host can display an **Evidence retrieved** panel for each answer, even if
the model forgets to cite a source. Keep it separate from inline citations.
An agent may retrieve irrelevant facts or contradict them.

## Python host

Create one trail per answer on an initialized, trusted MCP session. Route
the agent's supported memory calls through that trail. Keep normal tool
permissions and validation in the host.

```python
from tape.citations import EvidenceTrail

trail = EvidenceTrail(session)
reply = await trail.call_tool("bench_recall", {"records": True})
# Pass reply.structuredContent to the agent as usual.
# Render this list separately in the local client.
panel = trail.retrieved
# Optional, only when the host wants to check the sources again.
checked = await trail.recheck()
```

The trail retains unique locators in memory. No follow-up calls are made
until the host asks for a recheck. Rechecking reads each locator once
through the same session. A turn read may retrieve the full state into
the host process. A team lookup may check a signed release. A camera
lookup can reread local media. A transport failure can interrupt the
check. Treat incomplete checks as unverified.

| Lookup | What the host can reopen |
| --- | --- |
| `personal_search`, `personal_seek`, `page_read` | Each returned Personal turn by project and SHA-256 page ID, with the original `as_of` cutoff |
| `bench_recall` | A finding or source by ID, including boot evidence |
| `approved_recall` | A topic in its project with the original date cutoff, including both accounts of a conflict |
| `drive_recall` | A reviewed finding by project, archive SHA-256 and turn |
| `recall`, `handoff` | The requested field at its state turn. Before uses the turn preceding the action |
| `turn` | The complete returned state and events at that turn |

For Personal history, rechecking asks for one character from each page.
The reader verifies the whole page against its SHA-256 first. The trail
compares turn identity and redaction policy. It retains neither the query
nor the excerpt. This checks that the original turn is still available.
It does not repeat the search or determine if a newer message supersedes it.

Catalog listings, unsupported scopes and values-only handoffs produce no references.
The trail rejects other tools. Keep each trail bound to its original
server and archive. Discard it at the end of the answer.

## Other MCP clients

The installed Studio server and the default `tape mcp` CLI add
`_meta["tape-memory/sources-v1"]` on supported hits. The Python MCP client
exposes this as `reply.meta`. Each entry has a tool, exact arguments, a
SHA-256 of the selected result and, for field queries, the field to compare.
With the in-process archive factory, pass `citations=True` to opt into MCP
result objects. The Python trail independently derives locators from typed
results. Never dispatch arbitrary tool names or actions from metadata.

The server leaves the normal text and structured response intact. Some
clients omit metadata or offer no UI for it. Installing TAPE alone does
not add a panel to those apps. Hosts that forward the entire MCP envelope
to the model may also forward the metadata.

## Interpreting rechecks

- `matched` means the same selected content was returned. For a field,
  this compares its value at the recorded position. For a topic, this
  compares the record and origins while ignoring unrelated sync times.
- `changed` means the locator now returns different content.
- `unavailable` means the server returned no comparable evidence. This
  can happen after withdrawal, a failed media check or an access change.

The digest checks the returned projection. It does not authenticate a
server, validate an inference, prove the original device build or recover
withdrawn text. Treat IDs, topic names, field names and digests as private.
Short values may be guessable from a hash. Keep locators local and render
labels as untrusted text. No prompts, quote bodies or generated answers
are needed in the panel.

## Keeping limitations visible when an answer omits them

A client can render a separate **Limits on retrieved evidence** panel
directly from the typed result. This works even when the generated answer
omits a caveat or ends early. No answer text or extra model call is needed.

```python
from tape.citations import EvidenceTrail, limitations

trail = EvidenceTrail(session)
reply = await trail.call_tool("bench_recall", {"records": True})
if not reply.isError:
    panel = limitations("bench_recall", reply.structuredContent)
# When freshness matters, replace the panel after a successful recheck.
checked = await trail.recheck(include_limits=True)
```

For each item, show its source arguments and each string in `limits` as
plain, untrusted text. A direct panel describes the current response only.
Every entry includes the same digest as its source locator. A recheck adds
limits only for matching evidence. Clear the old text on failure, change or
withdrawal. Missing limits do not establish that a result is safe to apply.

A finding includes its reviewed limitations and SDK verdict. Other supported
cases include camera and boot evidence,
dated approvals, differing accounts and team records. A limitation applies
to the referenced evidence. It says nothing about whether the model used it
correctly. Keep this display local. The trail itself continues to retain only
locators. Clients must opt in to the display. In local Deck, open **Preview
agent memory**, enable the additional search and expand **Limits on retrieved
evidence**. This uses the direct response and shows only the current page.
