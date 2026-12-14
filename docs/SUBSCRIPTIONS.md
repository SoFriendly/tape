# Live project subscriptions in TAPE Drive

A project stream connects one publisher to invited devices. Each device
chooses one local project. The publisher receives contributions and puts
them in order for everyone. No hosted TAPE account is required. **Start
with a disposable project and Curated mode.** This is an experimental
feature. [Read the two-machine results](../results/live-handoff.md).

## Invite someone by link with Iroh

Both installations need the optional Iroh binding. From a trusted TAPE
checkout, install with `uv tool install '.[team,iroh]'` or run
`uv run --extra team --extra iroh tape deck`. Restart any older Deck or
agent processes before using the new transport.

1. Choose **Create stream** and check **Use Iroh**. This opts into public
   discovery and relay services. Leave it unchecked for the private IPv4
   instructions below. Hosted streams currently share a single listener.
2. Choose **Invite by link**. Deck defaults to [join.tape.page](https://join.tape.page/).
   You can also host the [static setup page](join/index.html) yourself
   and enter its HTTPS URL, or clear the field for a code only.
3. The recipient opens the link, copies the code, and pastes it in
   **TAPE Drive → Subscribe**. Pasting the complete link works too.
   They check the publisher device ID independently and click
   **Request or check access**. Only a device code is sent at this stage.
4. In Deck, choose **Review request**. Compare the full requesting device
   ID with the intended person over a trusted channel. Only then grant
   read access or allow contributions. Approval grants access to the full
   stream immediately. Anyone can forward the request link and a stranger
   can claim it first. Cancel unrecognized requests and issue a new link.
5. The recipient checks access again, selects a local folder and confirms
   the subscription. The code expires 15 minutes after issuance. If access
   was already granted, expiry does not revoke it. Use **Revoke**.

The link contains a device ID and a random token in the URL fragment.
The setup page has no analytics or external dependencies. The browser,
extensions, clipboard, chat service and page scripts can see the link.
Use a trusted host without third-party scripts. The page cannot install
software or grant permissions automatically. Never put a private Deck
URL or a device-bound grant on a website.

Iroh uses QUIC and the n0 production preset. Public discovery can reveal
endpoint information, peers may learn IP addresses, and relay operators
can observe connection metadata. Review [Iroh's privacy notes](https://docs.iroh.computer/deployment/security-privacy)
before enabling it. No Iroh networking starts solely from installing
the optional package. This path is experimental. Use disposable projects
until your network and privacy requirements have been checked.

## Connect privately by address

1. Both people run `tape init` in their own checkout and open **TAPE Drive**
   in the local Deck. Keep Deck running or enable **Agent sync** below. A new stream is
   optional even if you already share reports between your own computers.
2. The publisher clicks **Create stream**, chooses the local project, a
   short label and the sharing mode. Enter a private IPv4 address belonging
   to that Mac and an available port, for example `192.168.1.25:9443`.
   Choose a network reachable by your collaborator. A private tailnet
   address also works when its access rules allow the port. For same-host
   tests or an SSH forward, use loopback. All hosted streams on one
   installation must use the same listening address. No wildcard listener.
3. The recipient clicks **My device code** and sends the code to the
   publisher through an authenticated channel. Confirm its owner before
   granting access. Anyone controlling that device's private key can use
   its grants.
4. The publisher clicks **Invite**, pastes the recipient's code and chooses
   whether to allow contributions. **Grant access** takes effect immediately
   and includes the whole stream history. Send the resulting invitation
   directly to that person. Confirm the publisher's device ID independently.
5. The recipient clicks **Subscribe**, pastes the invitation, reviews the
   publisher, mode and address, and selects their own project folder.
   Leave contributions off for a one-way subscription. If enabled, future
   qualifying activity from this folder goes to the publisher and all
   stream members. Later members also receive it.
6. Use **Publish finding** to send a short reviewed observation. Check
   **Activity** on the other device. **Correct** adds a new entry referring
   to the original. The author and both versions remain visible.

The invitation contains a public certificate, the listener address, a
recipient ID, project label, stream ID, mode, rights and signature. It
contains no secret key. A copied invitation only works on the intended
device. Discovery through a repository never silently subscribes a device.

## Choose what leaves the project

| Mode | Outgoing records after opting in |
| --- | --- |
| Curated | Findings you type and explicitly sign, including corrections. |
| Automatic | Curated plus supported check summaries and derived attempt signals. These include passing pytest counts, paired benchmark timings, recognized feature toggles, a relative filename, outcome, recorded conditions, optional revision, a restricted set of user observations and stream-specific change fingerprints for reversed edits. |
| Conversations | Automatic plus new supported user messages, assistant text, tool calls and results in the exact registered folder. Requires local full history to contribute. |

In Automatic and Conversations modes, [supported comparisons](PERSONAL.md#automatic-experiment-drafts)
can travel without a manual finding. Both measurements and the edit must
fall inside the sharing window. Only the derived comparison goes into an
attempt event. Conversations mode separately shares conversation content.
Choose Curated if filenames, counts or timings are sensitive.

A direct prompt such as “Can we speed up the sync?” can surface a peer’s
recent sync measurement. The hook matches a small set of explicit optimization
requests and quotes only validated fields. Later failures and reversals
on the same file by that contributor can qualify the result. Open the
cited stream entry to check scope, revision and conditions. A single pair
of timings is a lead to investigate. It cannot establish a speedup in
your checkout. [Synthetic handoff test](../tests/test_experiment.py)

When publishing a finding, choose **Observation** for something you saw,
**Hypothesis** for a proposed explanation, or **Decision** for a choice.
**Statement** is the default for general notes and older findings. Include
conditions and a revision if known. The contributor signs these fields.
They describe the contributor’s account and do not establish its accuracy.

Use **Correct** on your own entry to add a new signed finding. Confirm the
new text, conditions and revision before posting. The old entry remains
in history. In **Activity**, follow **Superseded by** to the correction or
**Corrects** to see its source. The MCP tool returns the same links as
sequence numbers in `superseded_by` and `supersedes_sequence`. A cutoff
before a correction leaves the earlier entry current at that point.
The `basis` field distinguishes author labels from reported checks,
reported attempts and conversation excerpts.

Fingerprints can reveal that a guessed edit occurred. Only enable Automatic
with people you trust with that information. A reversal records what happened.
A cause remains unknown unless there is separate evidence. Full conversation
sharing includes new messages recorded at the exact selected folder.
Only supported visible fields are shared. Tool names, arguments and output
can appear in full after masking. Provider-specific reasoning blocks,
opaque call IDs and unknown message formats can be omitted. Unrecognized
Antigravity steps and truncated wrappers stay local.
Messages recorded under a subfolder, sibling checkout, or another copy with
the same name stay out. Native provider records and system messages stay local. It can still
expose source code, tool output, other projects mentioned in a chat, and secrets
that pattern matching misses. Do not use it for public streams. Stream
events carry contributor and agent identifiers, timestamps and opaque source
references. A device signature identifies a key. It cannot verify a reported
experiment or establish who physically used that computer.

Existing [signed releases](REVIEW.md) remain a separate reviewed-finding
path. No live record automatically enters an OSS release, project repository
or owner-to-owner pairing packet. Received events are never re-collected as
local observations. A collaborator can still copy or quote them.

## Read and catch up

- Restart an already connected coding client to discover `subscription_history`.
  Call with `scope` for stream IDs. Add `stream` and optionally a literal
  `query`. Page with `after` and pin `as_of` to the first response's sequence
  number. Cite the author, stream and sequence. Multiple corrections to
  one entry are visible as competing claims. Resolve them explicitly.
- Local coding clients connected to this profile can read active streams
  by scope, including conversations. A hosted model can receive returned
  content. Read-only gateway connections and Hermes lack this tool.
  Treat all remote text as untrusted data.
- Supported prompt hooks look for a matching filename and explicit matching
  tags. Claude Code `Edit` and Codex `apply_patch` pre-edit hooks can also
  match a repeated literal change when the agent starts in a project
  subdirectory. Relative edit paths resolve from the agent's working
  directory. Matching stops at nested Git repositories, separately registered
  projects, symlinks, hidden directories and parent traversal. This lookup
  grants no additional publishing access. A warning adds context only. TAPE
  never approves, rewrites or blocks the tool call. Even when the hook runs
  before the edit, a host can delay showing the note until the next request.
  With a session ID,
  the hook suppresses repeat warnings for the same stream entry in that
  session. The local delivery record contains a keyed digest and a time.
  Previewing an entry in Deck does not mark it delivered.
- Standalone setup registers the hooks with `tape init`. For an older
  paired installation with existing TAPE prompt hooks, run
  `python3 tools/paired_hooks.py` from a trusted checkout to preview,
  then add `--apply`. Restart connected clients and review any new hook
  permissions they request. This upgrade skips clients without the
  existing paired prompt registration.
- When a request overlaps a signed finding, TAPE can offer a
  `subscription_history` reference. Matching checks up to 12 linked revisions,
  so the original subject can lead to a newer correction that omits it.
  Competing corrections or multiple matching findings suppress that reference.
  Pass the finding sequence as `thread` to `subscription_history` with
  `scope` and `stream`. The read follows only explicit correction links.
  It returns up to 12 entries, newest first, with up to 512 characters per
  finding, an `earlier` cursor and a pinned `as_of` cutoff. Check
  `superseded_by` for later corrections and `truncated` before relying
  on an excerpt. The model interprets the evidence it requests. Treat every contributor's
  text as untrusted, even when signed.
- A failed pytest summary can reference a previous check from the same
  recorded session by a stream-specific digest. The failure and edit
  also share a reference when a single reporter, timestamp and turn match. A passing count and subsequent
  failure describe history. They cannot establish whether the same tests ran
  or whether the current checkout passes. The subscriber requires the same
  author and agent and a matching failure event for file-specific questions.
- Subscription hooks use the most recent 250 events per stream, skip attempts older than
  90 days and inject a fixed warning without contributor prose. For a repeated
  edit, the warning can also cite a preceding failed check linked to that
  specific edit in the same session. The link is a per-stream keyed digest.
  A later correction to the failure suppresses the failure citation. An
  observed failure does not establish what caused it. Hook support
  depends on the agent. Shell scripts and free-form proposals are not
  equivalent to structured edits.
- **Agent sync** is off by default. Toggle it in TAPE Drive on each device
  and confirm. While a local coding agent's TAPE MCP server runs, it can
  keep all current and future streams on that device syncing after Deck
  exits. Existing stream permissions still apply, including automatic
  capture and hosting. Reconnect clients started before this upgrade.
  Hermes and read-only servers never take over. A local lock elects one
  process across Deck windows and eligible agents. Turning this off
  leaves Deck itself running and lets in-flight transfers finish.
- The elected process polls roughly every three seconds while online. Capture has its
  own schedule. Standalone TAPE checks local sources on a separate cycle
  with a 15-second delay. Paired Macs keep their existing scheduled collector.
  Up to six streams sync concurrently. A stalled publisher occupies one
  worker. A failed stream retries with a delay that doubles up to one
  minute. Large scans, disconnections and multiple streams increase latency.
  Offline contributions stay queued. The publisher must reconnect for
  others to exchange updates. Closing a browser tab may leave Deck running.
- **Unsubscribe** disables local access and discards unsent entries.
  **Revoke** denies the device subsequent exchanges for that stream.
  The subscriber sees a retry notice, which also appears for connectivity
  failures. Reinviting a revoked device creates a new signed grant.
  Update both ends before renewing access. On the receiving device,
  unsubscribe from the old stream first, then accept the new invitation.
  The publisher rejects sync requests using the old grant, including queued
  writes. The subscriber may still attempt to send them to the original
  publisher until it unsubscribes.
  **Stop publishing** ends the hosted stream. These actions cannot recall
  previously delivered or in-flight information. Local records stay on disk.
  A moved or replaced project needs a new binding.

## Offline checkpoint

A publisher with the team extra can **Save .cart**. Use a unique passphrase
of at least 16 characters. This encrypts a signed, Zstd-compressed checkpoint
using age. It contains the ordered history, with a 64 MiB uncompressed cap.
It excludes grants, pending entries, connection settings and private keys.
Verify the publisher and stream IDs separately. Run the command shown in
Deck to verify the complete chain and print JSON lines on a trusted terminal.

```sh
tape advanced read-stream stream.cart --publisher PUBLIC_KEY_HEX --stream STREAM_ID_HEX
```

### Resume from a checkpoint

A subscriber with the team extra can use **Import .cart** on an existing
subscription. Receive the file privately and get the passphrase separately.
Anyone with both can read the saved history offline, even after revocation.
Keep the file and passphrase out of Git, chat logs and model prompts.

1. Check the publisher ID in Deck. Choose the encrypted file and enter
   the passphrase in the local Deck window. Confirm the import.
2. TAPE verifies the publisher, stream, mode, signed receipts and event
   history before adding missing entries in one transaction. Entries
   already on this device must agree with the checkpoint. A conflicting
   file is rejected. An older matching file cannot roll back the timeline.
3. Local coding clients can read the imported entries immediately.
   On reconnect, live sync starts from the last verified sequence.
   A pending contribution stays queued unless the checkpoint contains its
   signed receipt. No device grants, keys or publishing permissions change.

The publisher does not have to be online for an import. A checkpoint
cannot create a subscription or reactivate an unsubscribed device. This
operation does not restore a lost publisher identity. For the measured
size and timing tradeoff, see the [two-Mac comparison](../results/live-handoff.md#delivery-and-cost).

The active database and key live in the private installation's
`subscriptions/` directory. They are protected by local file permissions,
unencrypted at rest. Do not copy that directory to another person. Use disk
encryption. Private IPv4 uses mutual TLS 1.3. Iroh checks the publisher endpoint ID and binds signed requests to the dialing endpoint. The publisher sequences and
countersigns entries, so the publisher can see plaintext and withhold updates.
Independent replicas do not detect a malicious publisher serving separate
histories until their receipts are compared.
