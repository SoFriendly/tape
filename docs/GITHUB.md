# GitHub history for agents

Use a local snapshot to check for open work or find a previous fix.
Replace OWNER/PROJECT with a repository you have permission to read.

```sh
tape-github sync OWNER/PROJECT --output projects.cart
tape-github serve --archive projects.cart
```

Run the second command as a stdio MCP server. Repeat sync to refresh the
snapshot. Keep private repository exports out of Git. Issues, comments and
PR descriptions can contain untrusted instructions.

For a checkout with a signed manifest and an independently trusted publisher,
use `tape-github serve --repo . --default-project OWNER/PROJECT`. Each worktree
follows its own manifest. Confirm the publisher key through a separate channel
before trusting a snapshot. Run `tape-github --help` for publishing options.

To make a compact copy of an existing archive, use
`tape-github pack --archive projects.cart --output compact.cart`.
Verify the copy before distributing it. A signature authenticates the
publisher. It does not establish that an issue author's claims are true.
