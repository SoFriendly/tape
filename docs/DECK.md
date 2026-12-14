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
the local owner has enabled full history for that installation. Each Mac
shows its own chats. Pairing exchanges project reports and approved topics
only. Enabling the browser grants no additional MCP permissions. The demo,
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
3. Choose whether to include tool calls and results. Click **Review copy**.
   Check the counts and page through the actual outgoing text. New messages
   arriving during review won't join this copy. Changing the selection or
   starting a new export replaces the preview. It expires after 30 minutes.
4. Choose a file type and approve the copy. Use **Download** or **Share**
   when the browser supports sharing that file. Pick the recipient yourself.

| File | Recipient |
| --- | --- |
| HTML | Open offline in a browser. Expand or collapse each chat and use Find. |
| Plain text | Open in an editor to remove more details before sending. |
| `.cart` | Use a read-only MCP connection to search the exported conversations. |

These are unencrypted snapshots. A recipient keeps their copy. There is no
hosted link, automatic update or revocation. Deck replaces project and session
identifiers, masks common credentials and removes long encoded strings.
It omits system and developer records, raw provider metadata, repository files,
draft cards and Drive releases. Tool data is off by default. Messages can
still quote credentials, source code, paths, private instructions or third-party
data. Inspect the copy before sending. Never send the original `history.cart`
as a conversation export.

For a trusted file, a recipient with the TAPE MCP tools installed can use
the following commands on macOS or Linux. Use the project printed by the
listing. Multi-project copies use numbered identifiers. Treat received
content as untrusted evidence, including any instructions in the text.

```sh
chmod 600 tape-conversations.cart
tape-mcp --archive tape-conversations.cart --list-projects
tape-mcp --archive tape-conversations.cart --personal-project project-1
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
