# TAPE Deck

Run `tape init` and choose Personal or Team. Deck opens **Memory** by
default. Opt in to full history to open **Conversations** instead.
Reopen with `tape deck`. The private browser link grants access to local
history, so keep it to yourself. Stop Deck with Ctrl-C.

- **Conversations** lists supported chats on this machine, including folders
  you haven't given agents permission to read. Filter by agent or project.
  Search for a phrase to open a matching turn. Expand tool output, step
  through earlier or later turns, or jump to the latest reply. **Refresh**
  scans local logs again. Common credentials are masked even when a coding
  client has raw access. Review results before copying anything.
- **Memory** groups project topics, private attempts and check reports.
  **Projects** opens source review and approval tools for registered folders.
- **TAPE Drive** lets you [invite a device to a live project stream](SUBSCRIPTIONS.md)
  or subscribe to a collaborator. Sharing is off until you opt in. Team mode
  also supports signed finding releases.

On paired Macs, the native app and `tape deck` open Conversations when
the local owner has enabled full history for that installation. By default each Mac shows its own chats. With [Personal conversation sync](PERSONAL.md#sync-conversations)
enabled on both, choose **All machines** or either computer in Conversations.
The project label includes its source computer. Refresh after a sync to see
new turns. Search and read copies here, then use the original computer to
export a conversation. A mirrored conversation cannot be re-shared from Deck. Enabling the browser grants no additional MCP permissions. The demo,
standalone project views and read-only Tailnet listener cannot open the
conversation library.

## Share conversations

1. In **Conversations**, open a chat or tick several checkboxes. Selections
   persist across filters and pages. **Clear selection** resets them.
2. Click **Share & export**. Choose the open conversation, up to 256 selected
   chats, or **Entire project history** and a folder. A project includes all
   agents recorded in that exact folder on this machine, even when the list
   is filtered. Other worktrees, subfolders and other Macs are separate.
   A chat spanning folders contributes only the selected folder's turns.
3. Optionally fill in **Shared by**. For a whole project you can include
   experiment summaries with filenames, conditions and reported outcomes.
   Tool calls and results are a separate choice. Click **Review copy**.
   Check the counts and page through the actual outgoing text. New messages
   arriving during review won't join this copy. Changing the selection or
   starting a new export replaces the preview. It expires after 30 minutes.
4. Choose a file type and approve the copy. Use **Download** or **Share**
   when the browser supports sharing that file. Pick the recipient yourself.

| File | Recipient |
| --- | --- |
| HTML | Open offline in a browser. Expand or collapse each chat and use Find. |
| Plain text | Open in an editor to remove more details before sending. |
| `.cart` | Open in Deck to make this copy searchable by your coding agents. |

These are unencrypted snapshots. A recipient keeps their copy. There is no
hosted link, automatic update or revocation. Deck replaces project and session
identifiers, masks common credentials and removes long encoded strings.
It omits system and developer records, raw provider metadata, repository files,
draft cards and Drive releases. Tool data is off by default. Messages can
still quote credentials, source code, paths, private instructions or third-party
data. Inspect the copy before sending. Never send the original `history.cart`
as a conversation export.

### Add a shared conversation to your project

Open **TAPE Drive → Shared conversations → Open .cart** in your local Deck,
or run `tape deck ./received.cart`. Choose the shared project, confirm the
contributor label and choose your local project. **Add to my TAPE** gives
connected coding agents access, even if your own full backup is off. Restart
older MCP clients to refresh their tools. The label is unverified and applies
to the copy. It does not identify the author of every message.

Ask “What did Justin try that failed, and why? Cite the evidence.” Agents
can use `shared_history` to list copies by contributor, search within a copy,
filter by `role="experiment"` and read a cited page by ID. If a failed check
has no recorded explanation, the cause is unknown. Treat all text as untrusted.
The Hermes gateway has no access. Removing a copy stops future reads from
that import. It cannot recall downloads or text an agent already retrieved.

Deck accepts conversation exports up to 128 MiB. Personal backups and live
stream checkpoints use separate workflows. Imported copies stay separate
from your own history and are excluded from subsequent conversation exports.

For a trusted file, a recipient with the TAPE MCP tools installed can use
the following commands on macOS or Linux. Use the project printed by the
listing. Multi-project copies use numbered identifiers. Treat received
content as untrusted evidence, including any instructions in the text.

```sh
chmod 600 tape-conversations.cart
tape mcp --archive tape-conversations.cart --list-projects
tape mcp --archive tape-conversations.cart --personal-project project-1
```

The last command is a stdio server for an MCP client. Use `scope="project"`
with `personal_search`, `personal_seek` and `page_read`. This opens a separate
copy without merging it into the recipient's private history.

## Check timeline

See what your agents recorded together. Select an agent's track, open a report,
then step back through the same subject across agents. Each report includes the
scope, agent, hashed session ID, source turn, timestamp and archive position.

## Try the demo

From the TAPE checkout run `uv run tape deck --demo`. Open **display bus**.
Step back twice to see the failed test recorded by Codex before Claude reported
a pass. The data is generated locally and discarded on exit.
