---
title: MCP — use Nodum from any AI client
section: Extending
order: 4
summary: Connect an MCP client to Nodum with OAuth or a manual token to work with notes, links, search, imports and exports.
where: Settings → MCP for the server URL and active connections
---

## Sign in with OAuth

Choose **OAuth** under **Settings → MCP → Authentication**. Add your Nodum
server URL to your MCP client and follow its sign-in prompt. Nodum opens its standard sign-in screen
and asks you to approve the connection. An approved client can act on your
vaults through the MCP. Revoke a connection in **Settings → MCP**.

Self-hosters should apply migration `0025` and set `FRONTEND_BASE_URL` to
the public HTTPS origin. A custom reverse proxy must
route `/.well-known/oauth-protected-resource*` and
`/.well-known/oauth-authorization-server/*` to the API as well as `/api/*`.
OAuth uses the control-plane Redis for client registrations and credentials.
Use persistent storage for that Redis to preserve connections across restarts.

The selected mode applies to your account. Switching modes pauses the other
mode’s credentials until you switch back. Public API keys in
**Settings → API keys** work in either mode.

## What it is

The [Model Context Protocol](https://modelcontextprotocol.io) is how AI tools call other programs. Nodum speaks it: any MCP client — Claude Code, Claude Desktop, Cursor, and the rest — can connect and use **36 tools** that do what the app does. Ask your assistant to *"make a vault for the thesis, import these notes, link the chapters, colour the Sources folder blue"* and it does exactly that, through the same rules and the same ownership checks the app applies.

The AI chat inside Nodum (see [AI chat](/docs/ai)) is the other direction — Nodum calling a model with your key. MCP is your model calling Nodum.

## Set up a manual token

1. Settings → **MCP**. Copy the **server URL** — it is this site's address plus `/api/v1/mcp`.
2. **Create a token**, named after where it will live. It is shown once; copy it.
3. Paste the ready-made config for your client. Each one is generated with your URL and token filled in.

![Settings → MCP: the server URL, a token, and the client configs.](/docs/settings-mcp.png)

A token is a password for one program: it can do anything your account can, so treat it like one. Revoke it on this screen when the machine goes; the client stops working on its next call. Changing or resetting your password revokes every token too — mint new ones afterwards.

## Client configuration with a manual token

**Claude Code** — one command:

```
claude mcp add --transport http nodum https://your-nodum/api/v1/mcp --header "Authorization: Bearer nodum_mcp_…"
```

**Cursor** — in `~/.cursor/mcp.json`:

```json
{ "mcpServers": { "nodum": { "url": "https://your-nodum/api/v1/mcp", "headers": { "Authorization": "Bearer nodum_mcp_…" } } } }
```

**Claude Desktop** speaks stdio, so `mcp-remote` bridges it — in `claude_desktop_config.json` (the token rides in `env`: on Windows an `args` entry with a space in it gets split):

```json
{ "mcpServers": { "nodum": { "command": "npx", "args": ["-y", "mcp-remote", "https://your-nodum/api/v1/mcp", "--header", "Authorization:${AUTH_HEADER}"], "env": { "AUTH_HEADER": "Bearer nodum_mcp_…" } } } }
```

Anything else that supports Streamable HTTP with a bearer header works the same way. For a client that can only launch a **stdio** server, the repository ships a small bridge, `packages/nodum-mcp` (`node packages/nodum-mcp/bin/nodum-mcp.js` with `NODUM_URL` and `NODUM_TOKEN` in the environment) — it mirrors every tool and forwards each call to the HTTP endpoint, so the token never appears in an argument list.

Long tools report **progress**: an import of many files shows *Imported 10 notes…*, *Resolving links and tags…* in clients that display it (Claude Code does).

## What the tools are

| Area | Tools |
| --- | --- |
| Vaults | `list_vaults` `create_vault` `rename_vault` `delete_vault` |
| Folders | `get_tree` `create_folder` `rename_folder` `move_folder` `delete_folder` |
| Notes | `list_notes` `search_notes` `read_note` `create_note` `update_note` (replace / append / prepend) `rename_note` `move_note` `delete_note` `set_note_tags` |
| Links & graph | `link_notes` `get_backlinks` `get_outgoing_links` `get_graph` `list_tags` |
| Colours | `set_item_color` `list_item_colors` `set_graph_groups` |
| In & out | `import_markdown` (many files at once) `import_attachment` (an image or file, base64 → an embed) `list_attachments` `export_vault` (files, or a zip) |
| Also | `list_canvases` `create_canvas` `list_bookmarks` `bookmark_note` `daily_note` `list_templates` |

Notes are addressed by id, path (`Projects/Alpha`) or title, so a model can say what it means. Deleting a vault or a folder needs `confirm: true` — a model has to mean it — and the last vault cannot be deleted at all.

## An example session

> *You:* Make a vault called Reading, put a note in it for each of these three books with a line about why I want to read it, link them from a note called Shelf, and colour the vault's Books folder green.
>
> *The assistant* calls `create_vault`, `create_note` ×4 (three books plus *Shelf* with `[[…]]` links to each), and `set_item_color` — then tells you it is done, and it is. Open the vault: four notes, a backlink from *Shelf* on each book, a green folder, and the graph already drawn.

## What it cannot do

Nothing outside your account: the token resolves to you, and every tool goes through the same ownership check as the app. There is no way to reach another user's vault, and no way to change your password or delete your account through MCP.
