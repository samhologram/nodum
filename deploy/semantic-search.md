# Semantic note search with OpenAI

Semantic search is off by default. Set `OPENAI_SEMANTIC_SEARCH=true` in the
deployment environment file and apply migrations through 0024. Custom Compose
stacks pass the flag to the API, Celery worker and Celery beat.

In **Settings → Vault**, enable **Semantic search** for each vault you want to
index. A vault needs an OpenAI key in **Settings → AI**. A vault-specific
OpenAI key takes precedence over its account OpenAI key.

Indexing sends note titles and passages to the official OpenAI API. Searching
by meaning sends the query there. Both use `text-embedding-3-small` with 384
dimensions. PostgreSQL stores the vectors and their search passages. Celery
indexes existing and edited notes in batches and retries a failing vault after
a delay.

The workspace search pane and MCP `search_notes` combine semantic and keyword
results. Quoted phrases, exclusions and explicit `OR` use full-text syntax.
Path, filename, tag and date filters apply in both modes.

Keyword search remains available when the server or vault setting is off, an
applicable key is missing, OpenAI is unavailable, or the vector scan times out.
Turning the vault setting off stops new semantic requests for it and ignores
previously indexed passages. A request already in flight can finish. The stored
passages can be reused if the vault is enabled again. Edits and deletions
invalidate them even while the feature is off.
