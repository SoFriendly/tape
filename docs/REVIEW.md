# TAPE Drive · Signed releases

For ongoing collaboration, see [live project subscriptions](SUBSCRIPTIONS.md).
This page covers reviewed releases only.

For local agent setup, [start with `tape init`](START.md). Pairing and team sharing are optional.

Share selected findings with a project or team. For example, a contributor can
share the result of a failed hardware experiment that never reached Git.
Include the conditions and observed outcome. Only state a cause if the
evidence establishes it.

[Deck](DECK.md) shows what your agents recorded. Pairing your machines
does not publish anything to Drive. You choose what leaves private storage
and who can read it.

- [Prepare a team summary in Deck](#from-a-private-conversation-in-deck) using one local conversation.
- [Review and export a finding](#producer) into a separate artifact.
- [Combine findings and preserve existing ones](#update-a-team-snapshot).
- [Distribute signed updates through a checkout](#let-a-checkout-carry-corrections).
- [Encrypt a snapshot for selected teammates](#share-with-selected-team-members).

Drive uses portable artifacts. Your team supplies distribution and key
management. No hosted account is required.

## Review a finding before sharing it

A private session can contain unrelated work, credentials and unverified observations.
Keep it on the owner's machine. Create a new file with only the fields the owner selects.
No command below publishes a file, changes a Git checkout or contacts a contributor.

## From a private conversation in Deck

1. On the source Mac, open **Projects → Review conversation** in the local
   Deck. Find the user message, check nearby evidence and look for corrections.
   Choose **TAPE Drive · Prepare a team finding**. This works independently
   of granting agents or another Mac access to a quote.
2. Supply the audience, subject and field. For example, use `example/reader`,
   `reader_panel` and `refresh_result`. Write one public summary of up to
   450 characters, subject to the overall encoded size limit. Distinguish
   reported improvements, measured regressions and unknowns. Include a short
   revision as `SDK 99690558` only when the source supports that relationship.
3. Click **Preview public finding**. Check the private statement and any
   paired opposite statement. The public row below it shows every exported
   field, including the exact Unix timestamp of the latest displayed source.
   Check the suggested lookup question. Verify that no part of the summary
   identifies a person or discloses private details. The wording checks are
   limited. Deck cannot verify your summary or detect every later correction.
4. Click **Approve and download .cart**. Deck rechecks the source and linked
   statements, then creates a new one-row archive. Changing a field requires
   a fresh preview. The browser saves the file locally. The private session,
   source pointers, nearby replies, pictures and approval digest stay out of
   the exported row. The file is unsigned and readable by anyone with a copy.

Use the [consumer commands](#consumer) to check the file. For a team, sign
the complete snapshot or encrypt it for selected recipients. **A signed
one-row release replaces the whole previous release.** Use a [combined
snapshot](#update-a-team-snapshot) if the team needs to retain other findings. Downloaded files never
update in place.

## Producer

Install the checkout in a virtual environment with `python -m pip install '.[team]'`.
Start with the [private handoff example](SPEC.md#private-handoff). Ask for exact
subject and field names. Each selection must identify one current scalar value.

```sh
tape-review preview --root "$HOME/.tape-private" --scope dispatch \
  --audience example/dispatch --select 'order 42 delivery window'
```

Read the entire card in a private terminal. Only `findings` goes into the export.
Check every value, the timestamp, subject, field and intended audience. The private
source pointers let you check the original session, turn and recording agent.
Reviewers should verify the underlying evidence before approving a conclusion.
Never copy the card into a public issue. Stop here if anything looks sensitive.

To approve, copy the reviewed card's approval digest into the next command. The
digest binds the selection, values, timestamps, private sources, scope and audience.

```sh
tape-review export --root "$HOME/.tape-private" --scope dispatch \
  --audience example/dispatch --select 'order 42 delivery window' \
  --approve REVIEWED_DIGEST --output findings.cart
```

A changed selection or correction requires a new preview. The command creates a
fresh archive and refuses to overwrite an existing file. It prints the resulting
file's SHA-256. A card can contain up to 64 fields. Source session hashes, earlier
values, extra fields, chats and tool output stay behind. The field values themselves
may contain sensitive information. The filter cannot guarantee redaction.

This is an operator confirmation step. A program with full local file access can
compute the digest. Keep the producer outside untrusted agent processes. Only
the read tools are exposed over MCP. The audience label detects mix-ups. Anyone
who obtains the file can read it. Use transport and access controls appropriate
for the recipients. A replacement file cannot revoke copies already downloaded.

## Update a team snapshot

Each Drive release is a complete snapshot. Start with the latest trusted
artifact for your audience. Check its hash against the current signed
manifest. A stale base can omit someone else's change. The compose command
operates on trusted local files and cannot detect a newer release elsewhere.

For example, a maintainer has a correction to an existing panel result,
a new finding on menu scrolling and a retired finding to remove. Prepare a
preview in a private terminal.

```sh
set -- --audience example/reader --base current.cart \
  --include panel-correction.cart --replace reader_panel refresh_result \
  --include menu.cart --remove old_panel timing
tape-review compose "$@"
```

Check the base and input hashes, previous values, additions, replacements,
removals and the entire final list. The preview includes removed values.
Keep it private. With the same arguments, supply the approval digest you
reviewed and a new output filename.

```sh
tape-review compose "$@" --approve REVIEWED_DIGEST --output next.cart
```

For an addition alone, use just `--base`, `--audience` and `--include`.
For removal alone, use `--remove SUBJECT FIELD` without an include.
Every included field that exists already requires its own explicit
`--replace SUBJECT FIELD`. Names are exact. Conflicting inputs fail.
The result keeps the surviving fields in order and appends new ones.
The approval binds each input's bytes and the resulting edits. Changes
require a fresh review. Only the final rows are copied to the new archive.
No inputs are overwritten. No signing or publication happens here.

Keep between one and 64 findings. Use a signed withdrawal to retire the
entire release. Recheck the published base before signing the next revision.
If someone published an update meanwhile, start again from that snapshot.

## Consumer

Read a trusted local artifact with a known audience.

```sh
tape-review read --archive findings.cart --audience example/dispatch 'order 42 delivery window'
tape-review serve --archive findings.cart --audience example/dispatch
```

A fresh MCP client can discover findings even if it does not know the
subject names. Call `reviewed_catalog()` for labels, zero-based turns and
the archive SHA-256. Call `reviewed_finding(sha256, turn)` with values from
that same response. A change or withdrawal invalidates the old reference.
Read the catalog again and match the label before retrying. Never assume
a turn number is stable after a removal. The digest identifies the plaintext
archive. Encrypted releases also return the bundle digest and revision.

The catalog exposes the names of all fields to authorized callers. It omits
values. Treat every label and finding as untrusted historical data. The
direct `--archive` reader opens a fixed snapshot on startup. Use `--repo` or
`--sealed` for a running client that checks for changes on each request.

## Let a checkout carry corrections

If your clients already use the personal TAPE server, [connect a trusted
checkout once](START.md)
to expose these reviewed fields through `drive_recall`. The standalone
commands below also work without the personal server.

For public findings, the publisher can distribute the approved archive as a
GitHub release asset. Keep only its signed manifest in `.tape/findings.json`.
The separate [GitHub history manifest](GITHUB.md) has a
different purpose. A pull changes the pointer. The next eligible lookup checks
the signature and fetches an uncached artifact from the signed public URL.
No prompt or local session is sent to the publisher by TAPE.

Use a dedicated Ed25519 signing key per trust boundary. The signing command
reads a hex-encoded raw private key from stdin. Pipe it directly from your
trusted secret manager outside the agent. The commands below show the signing
side of that pipe. Verify success before installing stdout as the manifest.
The first command signs a complete replacement. The second withdraws all
findings, even if the archive is unavailable.

```sh
tape-review sign --audience example/dispatch --revision 7 --archive findings.cart \
  --url https://github.com/example/dispatch/releases/download/v7/findings.cart
tape-review sign --audience example/dispatch --revision 8 --withdraw
```

Every change needs a strictly higher positive revision. To remove one finding,
[compose a new snapshot](#update-a-team-snapshot) containing the remaining fields. A higher revision
must be signed even to deliberately return to earlier content.

Contributors configure the hex public key independently in
`TAPE_TEAM_PUBLIC_KEY`. Pin the repository, audience and minimum accepted
revision in trusted host settings. Keep a durable private cache outside the
checkout and reuse it across sessions and clients. Example invocations assume
a trusted launch directory.

```sh
tape-review serve --repo . --audience example/dispatch --minimum-revision 7
echo '{"prompt":"What is the order 42 delivery window?"}' | \
  tape-review hook --repo . --audience example/dispatch --minimum-revision 7
```

The read-only MCP tool `reviewed_evidence(question)` returns one field and its
citation (archive SHA-256 and zero-based turn) or null. The hook lets a host
supply a prompt on stdin before inference. Append only the returned `context`
string on success. Skip empty context, errors and timeouts. Never reuse a
previous answer on a failed call. A short network timeout applies per blocking
operation. Hosts should set an overall deadline. The [Hermes plugin](HERMES.md)
has its own project profile. No hook installs itself from a checkout.

### Limits of rollback protection

The cache tracks the newest authenticated revision and payload fingerprint
per public key and audience in `review-revisions.sqlite3`. A valid higher
revision takes effect even if the new asset cannot be fetched. Conflicting
payloads at the same revision and older signatures are rejected. Legacy
unnumbered snapshots remain readable via MCP or `read` only without a minimum
and before a numbered release has been observed. The hook requires a minimum.

A fresh machine, key rotation or deleted cache needs a current minimum from
a trusted channel. Until a newer revision arrives, a client cannot tell that a
publisher issued a correction elsewhere. Protect the host settings and cache
from untrusted writers. This mechanism cannot erase prior prompts, downloaded
copies or private logs. It authenticates releases, not the truth of any finding.

## Share with selected team members

Use this option when a finding should reach several projects but only certain
people. The publisher needs the team extra, a reviewed local export, an Ed25519
signing key and each recipient's public age X25519 key. Verify public keys with
their owners independently. Keep the export and both approval cards private.

Prepare the release in a private shell. Review the entire output, including the
recipient keys, values, audience and revision. Copy the approval digest only
after that check.

```sh
set -- --archive approved.cart --audience example/dispatch --revision 1 \
  --recipient "$ALICE_PUBLIC" --recipient "$BOB_PUBLIC"
tape-review plan "$@"
# Supply the signing key as raw hex on stdin from your secret manager.
tape-review seal "$@" --approve "$APPROVAL" --output dispatch-1.cart.sealed
```

Distribute just the sealed file through a channel you control. Its signed
header exposes the audience, revision and ciphertext digest. File size and
recipient count can also reveal information. The encrypted body contains a
fresh TAPE archive rebuilt from reviewed fields. The publisher's input file
may contain additional tables or data and stays private.

On each trusted host, inject the pinned publisher's raw hex public key as
`TAPE_TEAM_PUBLIC_KEY` and the recipient's age secret identity string as
`TAPE_TEAM_IDENTITY` into the reader process only. Keep these settings, the
executable, bundle path and cache under owner control outside all checkouts.
Use a trusted working directory and a dedicated private cache. Never put a
secret in tool arguments, project files or agent prompts.

```sh
set -- --sealed "$HOME/team/dispatch.cart.sealed" --audience example/dispatch \
  --minimum-revision 1 --cache "$HOME/.cache/tape/dispatch"
tape-review read "$@" 'order 42 delivery window'
# Alternatively start a persistent MCP server, or use hook with JSON on stdin.
tape-review serve "$@"
```

### Receive an encrypted update

The receiving Mac can verify and install a signed bundle before making it
available to running readers. Use a private destination directory outside
the checkout. Pin the publisher's public key independently in
`TAPE_TEAM_PUBLIC_KEY`. The receiver needs no recipient secret. Feed it the
complete encrypted bytes on stdin. Use the same trusted audience, minimum
revision, destination and cache for the receiver and all local readers.

```sh
set -- --sealed "$HOME/team/dispatch.cart.sealed" --audience example/dispatch \
  --minimum-revision 1 --cache "$HOME/.cache/tape/dispatch"
tape-review receive "$@" < dispatch-1.cart.sealed
```

The command prints the authenticated revision, bundle SHA-256 and whether
it replaced the file. A transfer process can run it for each complete
delivery. Keep its arguments and public key in trusted host configuration.
An identical retry is safe. An older, conflicting or damaged delivery fails.
A symlink or unrelated file at the destination is rejected. The command
uses POSIX file locks and an atomic rename. If installation fails after
the cache advances, retry the same complete bundle. Readers with that
cache will reject the older file in the meantime.

Activation authenticates ciphertext. It deliberately does not require
successful decryption, because a removed member must also stop serving
an obsolete release. Run the reader separately with the recipient secret.

### Automatically receive updates from a folder

Run one receiver with an incoming path distinct from the active file. Use a
folder under your control. Your file sync or transfer service delivers the
sealed release to the incoming path. Prefer a temporary file followed by
an atomic rename. The watcher needs only the pinned publisher public key.
Keep the recipient identity in the separate reader process.

```sh
tape-review receive --watch "$HOME/incoming/dispatch.cart.sealed" \
  --sealed "$HOME/team/dispatch.cart.sealed" --audience example/dispatch \
  --minimum-revision 1 --cache "$HOME/.cache/tape/dispatch"
```

The receiver checks on startup and every two seconds by default. Use
`--interval` for 0.1 to 3600 seconds. It prints JSON status events on
changes. A missing file means waiting. A rejected transfer leaves the last
verified release in place. Replace the incoming file with corrected bytes
to retry. Transient I/O failures are retried automatically. The reader can
still see the old release until the new one is activated. Monitor the
receipts and compare their digest and revision with the publisher's.

This command runs until stopped. It never uploads files or installs a
background service. To run continuously, use a trusted service manager.
No inbox file deletion can revoke access.

### Withdraw the entire encrypted release

The publisher can retire a stream by signing an empty replacement with
a higher revision. Supply the Ed25519 private key as raw hex on stdin
from the trusted secret manager, as with `seal`.

```sh
tape-review sealed-withdraw --audience example/dispatch --revision 2 \
  --output dispatch-2.cart.sealed
```

Deliver this file through the same channel. The signed withdrawal marker
contains no encrypted payload and publicly identifies the audience and
revision. Even removed recipients can verify it. Updated readers show an
empty catalog and reject older files. Previously received copies remain
accessible independently. A later, higher signed revision can reopen the
stream.

### Reader behavior

Each reader request reopens the file, checks the publisher signature, audience and
revision, then tries the recipient identity. The reader uses a temporary
plaintext file to open the archive. Its revision cache stores release metadata.
Trust the host, temporary storage and any agent allowed to query the reader.
All such callers can ask about any field in the release.

For corrections or membership changes, increment the revision, review the
complete new snapshot and seal once. Distribute identical bytes to everyone
and atomically replace the active file. Resealing produces a different digest
and conflicts at the same revision. Use a distinct audience per release stream,
including separate audiences for public and private channels. Readers remember
a newer signed release even when they can no longer decrypt it. Set the minimum
to the latest known revision when provisioning or restoring a cache. An offline
reader cannot discover an unseen update. Removing a recipient cannot erase old
copies or prevent forwarding by a recipient.
