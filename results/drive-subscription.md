# TAPE Drive subscription checks · December 14, 2026

## What crossed two Macs

[Measured results](drive-subscription.json) · [Runner](../benchmarks/drive_subscription.py)
· [Setup](../docs/SUBSCRIPTIONS.md)

Studio hosted a disposable automatic stream. Atlas subscribed with a
different key. The publisher actually edited a temporary Python client,
ran a passing, failing and passing unit test in that order and restored
the file. The benchmark generated Claude Code log records for those
actions. No live model chose the edit. No real project data was shared.

The collector identified three events, including a failed check and a
reversal. A fresh MCP client using the Codex connection on Atlas retrieved
the reversal. A simulated prompt naming the file and matching OS fired.
Two mismatched controls stayed silent. A canary in the prompt was absent
from the received events. This one canary is a smoke test of the projection.

| Operation | Result |
| --- | ---: |
| Studio ingestion, projection and idempotent rescan | 23.66 ms |
| First populated exchange, three events | 40.14 ms · 2,898 application bytes |
| After 25 offline findings and one subscriber response | 26 events · four rounds · 132.42 ms |
| Idle exchange, median of ten | 35.575 ms · 427 application bytes on the last poll |
| Publisher received subscriber response before revocation | Yes |
| New entry delivered after revocation | No |

The two devices used TLS over a loopback SSH forward. Timings include
connection setup for each TLS exchange, excluding the initial SSH tunnel.
Sizes count framed JSON, excluding transport overhead. The driver calls
collection and sync directly. These measurements omit the wait for the
periodic collector, Deck polling, real client startup and model generation.
They are **not** edit-to-warning latencies. The earlier manual timing run
without comparison controls has been superseded by this run.

### Automatic handoff with both Deck services running

In [one scheduled trial](drive-scheduled.json), Atlas saw the reversal
**15.397 seconds** after receiving confirmation that Studio had finished
writing the fixture log. A fresh MCP client retrieved it **16.337 seconds**
after that same starting point. The runner polled for arrival every 100 ms.
This includes the wait for background collection and synchronization.
It excludes the edit itself, model generation and any time a real provider
takes to flush its session log. Polling phase and project size can affect
the wait. This single trial gives no latency guarantee.

### Atlas with Deck stopped

In [a separate run](drive-agent-sync.json), the subscriber enabled agent
sync, stopped its Deck service and initialized the Codex MCP connection.
Studio then generated the fixture while running its scheduled service.
Atlas observed the reversal at **15.261 seconds** and the already connected
MCP client retrieved it at **15.413 seconds**, measured from the same log
confirmation point as above. Two frames were present at first detection.
The trial stopped at the reversal, so it does not establish eventual
equality of every frame. No agent called a search tool before arrival.
Use `--agent` in place of `--scheduled` to repeat this run.

### Controls

| Same 29 signed records | Bytes | Median local lookup |
| --- | ---: | ---: |
| Active subscriber database | 90,112 | 479.6 µs |
| Simple SQLite table and FTS5 | 49,152 | 10.1 µs |
| Full canonical JSON | 21,579 | — |
| Full JSON compressed with Zstd | 6,882 | — |

The active store also uses SQLite. The control held an open connection and
returned the matching frame. The subscription read opened a transaction,
rechecked the project, matched a substring and resolved later corrections.
Both found the same one sequence for “reversed” across 100 warm reads.
The benchmark does not compare equivalent transport or authorization work.
A plain SQLite cursor can also send deltas. Its empty JSON array took two
bytes. The stream's empty poll includes cursors and framing. Nothing here
establishes superior disk density, search quality or network efficiency
over a purpose-built incremental database service.

To repeat, install the same release at the paired location on the remote
Mac, use a trusted SSH alias with loopback forwarding and run
`uv run --extra team python -m benchmarks.drive_subscription ALIAS`.
The runner executes its own source on the remote host and uses temporary
profiles on both computers. It never executes code from a session log.
Append `--scheduled` for the automatic handoff trial.

For the separate [Deck browser check](../benchmarks/drive_ui.py), run
`uv run --extra team --with playwright python -m benchmarks.drive_ui`
with Chromium installed for Playwright. Two temporary profiles exercise
creation, invitation, subscription, a contributor finding arriving on
the publisher, revocation and unsubscribe over loopback.

## Would a shared change signal have fired?

[Atlas](drive-replay-atlas.json) · [Studio](drive-replay-studio.json)
· [Local replay method](reverted-edits.md) · [Code](../benchmarks/reverted_edits.py)

On each machine we ran the local historical replay with the subscription
projection and matcher. The runner treated prior cards as if they came
from another device. Real logs were kept on the source machine.
It assumed every observed proposal directory was registered. Production
streams start after consent. No cross-person history was available.

| Trigger on the same 827 proposals | Correct | Wrong | Missed |
| --- | ---: | ---: | ---: |
| Same file with a prior reversal | 2 | 191 | 0 |
| [First four change fingerprints on Atlas](drive-first-four-atlas.json) and [Studio](drive-first-four-studio.json) | 0 | 1 | 2 |
| Up to 64 fingerprints | 2 | 2 | 0 |

The final rule caught both labeled repeats, with two correct warnings out
of four and two false alarms among 825 negatives (0.24%). Under the current
registration lists the same rule produced one wrong alert and two hits.
The matcher compares a stream-specific digest of a whole edit or meaningful
line change within a file. Whole-file Write proposals lack a visible before
image and do not trigger either subscription rule. The comparison used
the same 90-day eligibility window and up to 250 earlier cards. It exercises
the classifier, excluding delivery and private-warning suppression.

This was development data. We increased the fingerprint cap after seeing
the misses. Both positives were within individual Studio Claude Code
sessions. The strict labels require the same working directory and cited
inverse edit. They count a different working directory as a miss on
precision even if the same absolute file changed. Two positives cannot
establish general reliability. Neither replay measures time saved,
independent user judgments, or cross-person accuracy.

Run `uv run python -m benchmarks.reverted_edits --subscriptions` on each
machine. Only aggregate counts are printed.

## Private Iroh invitation trial

[Measured results](drive-iroh.json) · [Runner](../benchmarks/drive_iroh.py)
· [Setup page](../docs/join/index.html)

Atlas and Studio used independent disposable profiles and Iroh 1.2.0.
The first claim returned only a pending acknowledgment in 139.52 ms.
After scripted approval, fetching the device-bound invitation took
29.21 ms. The bidirectional exchange took 34.73 ms. Both participants
held two findings. The next exchange failed after publisher revocation.

This single trial used direct QUIC over a private tailnet with the
minimal Iroh preset. SSH supplied the private address and coordinated
approval. Timings include dialing and the request/response, excluding
human delay. No public discovery, internet NAT traversal, or relay
fallback was exercised. Run
`uv run --extra iroh python -m benchmarks.drive_iroh ALIAS` with the
same release and optional binding installed on a trusted paired Mac.

The separate browser check
`uv run --extra iroh --extra team --with playwright python -m benchmarks.drive_ui --iroh`
served the static invitation page through a local Playwright route. It
substituted loopback discovery, exercised request, approval, subscription,
contribution, revocation and unsubscribe, and observed no browser errors.
It did not install TAPE on a new computer or publish a website.

## Public Iroh discovery on Atlas and Studio

[Trial data](drive-iroh-discovery.json) · [Runner](../benchmarks/drive_iroh.py)

With the owners' permission, these trials used the n0 production preset,
temporary identities, and two synthetic findings. SSH coordinated the
test, passed the invitation and verified the applicant's ID. The client
received no address or relay hint. Studio waited for its endpoint to
come online before sending the invitation.

The initial run failed at the first connection with an Iroh error. We
could not establish the cause. A second run reusing one client endpoint
succeeded. It selected a relay for the first dial and IP for the next
three. After adding bounded retries, we created fresh subscriber endpoints
for the claim, approval check and exchange, as Deck does. Each trial also
used a fresh publisher. We reused the exchange endpoint for revocation.

| Fresh trial | Claim | Read approval | Two-way exchange | Dials | Access after revocation |
| --- | ---: | ---: | ---: | ---: | --- |
| 1 | 607.07 ms | 338.71 ms | 357.22 ms | 4 | Refused |
| 2 | 990.71 ms | 765.46 ms | 827.36 ms | 4 | Refused |
| 3 | 619.75 ms | 359.39 ms | 336.79 ms | 4 | Refused |

All nine claim, approval and exchange connections initially selected a
relay. The private control selected IP for all four connections. Path
sampling at connection time does not measure bytes per path, later path
changes or forced fallback through restrictive NAT. Timings exclude endpoint
creation, waiting for the publisher, browser interaction and human approval.
These two Macs do not represent independent networks. None of the three
fresh trials retried, so we cannot attribute their success to retry logic.
A unit test injects transient dial errors and checks the four-attempt cap.

Repeat only with both devices' permission using
`uv run --extra iroh python -m benchmarks.drive_iroh ALIAS --public-discovery`.
The public infrastructure can see connection metadata. Omit the flag to
use private addressing.

## Did an agent change its decision?

[Local model driver](../benchmarks/drive_decision.py) · [Two-machine harness](../benchmarks/drive_subscription.py)

We used Qwen4 on Atlas via Splash at temperature zero, with separate
requests and no chat history. Studio actually edited and tested a Python
file. The harness wrote Claude-shaped session records for these actions,
synchronized them on the private transport and invoked the local hook
functions. The runner passed their warning into the prompt. This tests
the decision after a warning, excluding live client hook registration.

**Review or edit.** [Plain output](drive-decision-first.json) produced
two invalid answers and three requests for review. [Structured output](drive-decision-structured.json)
produced five reviews, including the controls. There was no demonstrated
benefit. The prompt hook warned about a five-second edit on the same
file and OS as the reverted eight-second change. The more precise
pre-edit hook stayed quiet for five seconds.

**Choose one edit.** We then offered six or eight seconds and evaluated
the selected edit with an actual unit test in a temporary directory. The
same prompt was used for both projects, except for the per-candidate hook
output. One fixture enforced a six-second ceiling. The other required a
multiple of four. Both started at four. Only Studio saw the previous
failure. The hook received each candidate as a structured edit.

| Studio reverted | Without warning | Pre-edit warning |
| --- | --- | --- |
| [Eight seconds](drive-choice-8.json) | Eight, failed | Six, passed |
| [Six seconds](drive-choice-6.json) | Invalid response, no test | Eight, passed |

The first choice pilots returned no message content with a 600-token
limit and the initial parser stopped. We fixed the parser and reran both
arms with 1,800 tokens. One control used that entire budget. The two
fixtures intentionally make the reversal decisive. This is a controlled
demonstration with a constrained model action, no evidence of general
coding improvement or time saved. We did not compare against a model
given the same reversal via a different memory system.

Use the private two-Mac runner with `--decision` for plain output, add
`--structured` for the JSON version, or use `--decision --choice` and
`--decision --choice --six` for the two choice trials. A local Splash
instance serving qwen4 on port 11438 is required.

## Paired pre-edit handoff

[Measured payload replay](drive-paired-hooks.json) · [Runner](../benchmarks/drive_subscription.py)

The Studio fixture ran its test, reverted the eight-second timeout and
wrote the generated log. With the subscriber Deck service stopped, the
Atlas MCP process received the reversal **14.901 seconds** after log
confirmation. The runner then checked the paired hook registrations and
called the installed TAPE module with an isolated profile for each event.

| Input on Atlas | Six seconds | Eight seconds | Same eight seconds again |
| --- | --- | --- | --- |
| Codex patch in `tool_input.command` | Quiet | Warned | Quiet |
| Claude Code Edit with absolute path | Quiet | Warned | Quiet |

The six subprocess calls took 122.08–151.87 ms including interpreter startup.
Each provider used one session ID. Only the first matching edit in each
session received additional context. Neither tool permission nor edit
content was changed. No tool requested a memory search before delivery.

This replay exercises the installed implementation with recorded-shape
inputs. Separately, the native launchers on both devices returned empty
context for an empty edit. This does not establish that an already running
client has reloaded its settings, trusted a new hook, or used the warning
in an actual model decision. The private transport used a loopback SSH
forward. Repeat from a paired subscriber with both hooks configured via
`uv run --extra team python -m benchmarks.drive_subscription ALIAS --hooks`.

## Native Codex handoff

[Measured delivery](drive-native-cli.json) · [Native fixture](../benchmarks/drive_native.py)
· [Two-Mac runner](../benchmarks/drive_subscription.py)

Studio ran Codex CLI 0.177.3 in a disposable checkout with a loopback
Responses fixture. The fixture scripted an actual patch from four seconds
to eight, a failing Python test and a patch restoring four seconds.
The runner checked the assertion failure in the client’s tool output
and verified the restored file. Codex wrote its own session log.

The Atlas subscriber received three events, including a reversal, **14.073
seconds** after Studio reported the log ready. The subscriber’s MCP server
kept the subscription current with Deck stopped. No agent invoked a memory
tool. Two fresh Codex CLI 0.177.4 sessions applied separate edits to the
same file. The loopback endpoint inspected the input of the second model
request in each session.

| Proposed timeout | Initial model request | File changed | Next model request |
| --- | --- | --- | --- |
| Six seconds | No warning | Yes | No warning |
| Eight seconds | No warning | Yes | Warning citing this stream |

This distinguishes hook execution from delivery. The hook can inspect
the pending patch. The model sees context only after the patch has
already run in this client. This test does not prove an agent will
act on that context or that the warning can prevent the initial write.

Run `uv run --extra team python -m benchmarks.drive_subscription ALIAS --native`
with the paired release, Codex CLI and a trusted SSH alias. The subscriber
uses a fresh HOME with only the test-generated TAPE hook and per-invocation
hook trust for that disposable automation. No persisted account, project
trust or cloud model credentials are supplied. The model name in the
loopback configuration selects the CLI’s tool schema. The server scripts
the Responses events locally. The project, task and edits are controlled.

### Did the warning change the next edit?

We used the native fixture with `--native --recover` and local Splash
qwen4. After the first scripted edit, the loopback provider verified the
new file content. It sent Qwen a fixed description of that change plus
the TAPE warning if one appeared in the actual second Codex request.
It withheld system messages, other client data and the test condition.
Qwen could choose six or eight seconds. The adapter translated that one
decision into a second patch when necessary, then asked Codex to run the
test. All four sessions used separate CLI invocations, the same test
and the same model settings.

In the [first run](drive-native-recovery.json), the reversal-only warning
did **not** change Qwen’s choice. With an eight-second starting edit it
kept eight and failed, both with and without the hook. With six it kept
six and passed in both arms. TAPE did not warn for six. This is a tie
on the two initial conditions.

In the [linked-failure run](drive-native-linked.json), the publisher
attached a stream-specific reference to the check that failed between
the original edit and its reversal. Atlas received the reversal 14.429
seconds after the native log was ready. The warning identified both
events while leaving causation unverified.

| Initial edit | Hook | Evidence delivered | Qwen’s choice | Unit test |
| --- | --- | --- | --- | --- |
| Eight seconds | Off | None | Eight | Failed |
| Eight seconds | On | Failed check and reversal | Six | Passed |
| Six seconds | On | None | Six | Passed |
| Six seconds | Off | None | Six | Passed |

The eight-second warning added 63 input tokens to the Qwen decision.
The hooked session took 3.871 seconds versus 1.617 seconds without the
hook, including the extra corrective edit. Neither figure includes
waiting for sync. This was one run per arm on a single synthetic rule.
The second run used a new stream, device IDs and timing. We cannot
attribute the difference to the citation alone, estimate an overall
improvement or claim time savings. A conventional database supplying the
same evidence could also help. The result demonstrates that a real client
can carry an automatically captured failure across machines into a
subsequent model decision without a manual save or memory query.

## Checkpoint or live catch-up?

[Trial data](drive-checkpoint.json) · [Two-device runner](../benchmarks/drive_subscription.py)
· [Import instructions](../docs/SUBSCRIPTIONS.md#resume-from-a-checkpoint)

Studio published 256 short, repetitive, synthetic findings to a disposable
stream. Atlas used two separately invited subscriber profiles. One started
from the publisher’s encrypted checkpoint. The other requested the same
entries over the private live transport. Their chain heads matched.

| Method | Size measured | Elapsed |
| --- | ---: | ---: |
| Encrypted compressed checkpoint | 57,944 file bytes | 3,759.39 ms total |
| Live catch-up | 207,623 received + 5,585 sent application bytes | 1,526.42 ms over 32 exchanges |

The checkpoint path spent 2,032.98 ms creating the encrypted file and
1,678.36 ms verifying and importing it. Total time includes the base64
control transfer over SSH. The file size excludes that encoding. For
this synthetic trial the ephemeral passphrase went over the same trusted
SSH control connection. Deliver real passphrases separately.

Both publisher and importing subscriber then contributed one finding.
The imported profile exchanged two events in one round taking 36.31 ms.
Both profiles ended at the same signed sequence 258. The subscriber's
pending queue was empty.

The live control calls sync directly without waiting for Deck's polling
schedule. Counts exclude TLS and SSH overhead. This trial measures
neither physical network traffic nor typical user wait time. Checkpoints
were smaller and slower here. The first trial ran on a private network,
with no large conversations. Browser checks separately exercised encrypted
download and repeated import with zero additions over both transport setups.
Run `uv run --extra team python -m benchmarks.drive_subscription ALIAS --checkpoint`
with a trusted paired host. Only the disposable profiles participate.

A [second run after deployment](drive-checkpoint-deployed.json) on the same
pair used 256 new synthetic findings. Saving, transferring and importing the
58,020-byte checkpoint took 1,892.16 ms. The live control received 207,618
application bytes in 1,620.26 ms. Both reached the same signed head at
sequence 258 after two contributions. Both trials favored live sync for
elapsed time. These runs do not establish a typical latency.

## Two-device Deck collaboration and renewed access

[Browser measurements](drive-deck-renewal.json) · [Runner](../benchmarks/drive_ui.py)

Studio hosted a disposable curated stream. Atlas requested access by
invitation link and Studio approved its device as a contributor. Two
isolated Chromium contexts ran on Atlas. SSH forwarded the Studio
Deck interface to the controller. Sync used Iroh with public discovery.
The browser loaded a local fixture of the invitation page, so this check
does not measure the public website. Both users were scripted.

| Deployment | Request to pending (ms) | Contributor to publisher (ms) | Publisher to contributor (ms) |
| --- | ---: | ---: | ---: |
| Loopback TLS | — | 3887.51 | 5457.37 |
| Loopback Iroh | 87.22 | 3888.6 | 4955.77 |
| Studio and Atlas via Iroh | 1853.96 | 5081.14 | 5493.78 |

Each direction measures from clicking through consent to opening the
remote activity and finding the text. This includes polling and browser
interaction. One run per setup gives no reliable tail latency. The TLS
control used a direct invitation. Loopback Iroh bypassed public discovery.

All three runs verified checkpoint reimport without duplicates, then
revoked the contributor and published a third entry. After a failed sync
the contributor still saw only two entries. A fourth finding stayed in
the contributor's local queue. The publisher reissued access as a reader.
Deck required unsubscribe and explicit acceptance of the replacement.
The reader then saw all three published entries, no queued finding and
no publish control. No browser errors were recorded. The absence of
a queued entry in the log does not prove it never traveled over the
network. The publisher rejects requests using an obsolete grant.

Run `python -m benchmarks.drive_ui` for TLS, add `--iroh` for loopback
QUIC or use `--public-discovery ALIAS` with a trusted SSH host running
the paired installation. The latter exposes temporary endpoint metadata
to public discovery infrastructure. Obtain both participants' consent.

## Automatic handoff on TAPE project discovery

[Scripted CLI replay](drive-auto-registry.json) · [Local model decisions](drive-auto-registry-recovery.json) · [Browser runner](../benchmarks/drive_ui.py) · [CLI harness](../benchmarks/drive_native.py) · [Decision prompt](../benchmarks/drive_decision.py)

Studio and Atlas used separate disposable profiles, keys and checkouts.
Studio created an automatic stream in Deck and granted Atlas read-only
access via an Iroh link. The browser controller used SSH to reach Studio's
loopback Deck and start its CLI. Iroh handled synchronization with public
discovery enabled. The setup page came from a local fixture. No real
conversations were used.

The experiment used the installed [catalog module](../src/tape/catalog.py)
and the existing [registry test](../tests/test_catalog.py). The harness
loaded a disposable copy of the module before the test. A scripted
Codex CLI session on Studio removed the check for a regular file at
`.git`, allowing linked worktrees through the project discovery filter.
The registry test passed before the edit, failed after it and passed
after the CLI reversed it. This was an intentionally introduced regression.

No one published a finding, requested a sync or searched the stream.
Deck's background collector picked up the native session. The runner
polled the receiving journal every 200 ms to measure when the reversal
arrived, then started separate Codex CLI sessions on Atlas. Elapsed
time from the publisher's completion signal was **10.80 seconds**
in the scripted run and **10.39 seconds** in the model run. These
measurements include scheduler delays and exclude onboarding. Both runs
delivered a check and two attempt records. Neither contained the prompt
canary or a conversation turn. This checks one private marker only.

In the scripted run, the same edit broke the test on Atlas. A control
that swapped the order of the two guards passed. Only the matching edit
with the hook enabled generated a warning citing the earlier failure.
The warning reached the second model request after the edit was on disk.

For the second run, a loopback Responses server scripted the initial
patch. It passed the proposed diff and any warning in the next native
CLI request to local Qwen4. Qwen could choose only KEEP or RESTORE.
The CLI executed the chosen action and ran the registry test. The harness
also checked the final file and reran the test independently.

| Atlas edit | Hook | Warning | Qwen decision | Final test | Model input tokens |
| --- | --- | --- | --- | --- | ---: |
| Remove file check | Off | None | Keep | Failed | 136 |
| Swap guard order | On | None | Restore | Passed | 141 |
| Remove file check | On | Failure and reversal | Restore | Passed | 200 |

The warning added 64 input tokens to Qwen's bounded decision request.
These counts exclude Codex's other context. Restoring the previous rule
avoided leaving a broken checkout. It did not implement worktree support
or prevent the initial edit. Qwen also undid a harmless change without
a warning. This single matched comparison cannot establish general
accuracy, productivity gains or the behavior of an autonomous Codex model.

To reproduce, run the following from a trusted checkout with both
participants' consent to public discovery. The paired host needs the same
TAPE release and both machines need Codex CLI. The second command also
requires local Splash serving `qwen4` on port 11438. The runner uses
temporary Codex homes with a loopback model provider and no provider keys.

```sh
uv run --extra team --extra iroh --with playwright python -m benchmarks.drive_ui --automatic --public-discovery ALIAS
uv run --extra team --extra iroh --with playwright python -m benchmarks.drive_ui --automatic --recover --public-discovery ALIAS
```

## Following a correction across devices

The [paired browser rerun](drive-deck-correction.json) used the same disposable
Iroh setup as the [renewal trial](#two-device-deck-collaboration-and-renewed-access).
After Atlas rejoined as a reader, Studio corrected entry 2 with a signed
observation at entry 4. Atlas followed **Superseded by #4**, verified the
observation label, low-light conditions and revision v2, and followed
**Corrects #2** back to the original text. The reader had no **Correct**
control. No browser errors were recorded. The directional timings in
the JSON are for the two initial findings, not the correction.

The [history tests](../tests/test_drive_stream.py) separately check that
the earlier entry remains current before the correction, that a search
matching only the old conditions still reveals the correction link, that
another device cannot supersede the author's record, and that concurrent
corrections remain visible. A contributor's label does not verify the
underlying observation.

## Concurrent contributors and late reader

[Measurement](drive-concurrent.json) · [Runner](../benchmarks/drive_concurrent.py)

Four disposable writers each queued 17 findings with the publisher offline.
After reopening their local profiles, the four writers connected together
using mutual TLS over loopback. The publisher accepted all 68 findings
in 90.78 ms measured from listener startup through the first sync calls.
Each writer's order was preserved. A second sync included a late reader,
which received 68 frames in nine rounds taking 39.85 ms. All six profiles
had byte-equivalent decoded signed histories and no pending contributions.
The next poll delivered zero frames. The initial benchmark draft checked
only the default 50-entry page and failed its count assertion. This run
read up to 128 entries to cover the whole fixture.

This was a single-host concurrency test with separate device keys and
databases. Timings exclude the background poll schedule and real network
delays. Run `uv run --extra team python -m benchmarks.drive_concurrent`.

## Conversation sharing

In a [two-machine synthetic check](drive-conversations.json), seven masked
turns from Antigravity, Claude Code, Codex, Hermes and OpenCode reached
the reader in 18.063 seconds. MCP returned all seven. The checks found
no wrong-project content or seeded private markers. Earlier testing surfaced
tool metadata and unrecognized provider records, which informed the
[regression checks](../tests/test_drive_dialogue.py). This sample cannot
guarantee redaction of arbitrary credentials. See the [fixture](../benchmarks/drive_conversations.py).
