---
title: Search and the quick switcher
section: Finding things
order: 1
summary: The quick switcher opens a note by name in two keystrokes; search finds text inside notes with operators for path, file and tag.
where: Ribbon → magnifier (⌘O). Search: left sidebar → second tab
---

## Quick switcher — `⌘O`

Type a few letters of a name; the best matches appear as you type. `Enter` opens the top one, `⌘Enter` opens it in a background tab, `⇧Enter` creates a new note with the name you typed. It forgives typos and matches on aliases too.

![The quick switcher after typing three letters.](/docs/switcher.png)

## Search — the left sidebar's second tab

Full-text search across every note, ranked, with the matching passage shown under each result. Sort by relevance, modified, created or title.

![Search results for a word.](/docs/search.png)

Operators narrow it:

| Operator | Finds |
| --- | --- |
| `path:Projects` | notes whose path contains `Projects` (case-insensitive) |
| `file:Weekly` | notes whose name contains `Weekly` |
| `tag:#book` | notes tagged `#book` (nested tags match) |
| `"exact phrase"` | that phrase |

They combine: `tag:#book path:Books stoicism`.

## Semantic search

On a server that supports semantic search, open **Settings → Vault** and enable
it for the current vault. Configure an OpenAI key under **Settings → AI**. Nodum
sends note titles, passages, and search queries to OpenAI for embedding. The
interface and MCP can then find notes by meaning as well as by keyword.
Try a question in natural language. Keyword search remains available when
semantic search is off or unavailable.

## From the editor

Select a word in a note, right-click → *Search for “…”* — the sidebar opens with that search run.

## Related notes

The Backlinks panel also lists *Related notes*, between the linked and unlinked mentions: notes whose text overlaps with this one (or, when the server is configured with an embeddings provider, notes that are about similar things). Useful for finding the note you forgot to link.
