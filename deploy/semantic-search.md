# Semantic note search with OpenAI

Apply migration 0023 and set `OPENAI_SEMANTIC_SEARCH=true` in the deployment env file. Custom Compose stacks pass this setting to the API, Celery worker and Celery beat. The feature reuses a key from Settings → AI. A vault
OpenAI key takes precedence over its account OpenAI key.

Indexing sends note titles and passages to the official OpenAI API. Searching
by meaning sends the query there. Both use `text-embedding-3-small` with 384
dimensions. PostgreSQL stores the resulting vectors. Vaults without an
applicable OpenAI key use full-text search.

Celery indexes existing and edited notes in batches. Workspace search and MCP
`search_notes` combine passage similarity and full-text matches. Quoted phrases,
exclusions and explicit `OR` use full-text syntax. Path, filename, tag and date
filters apply in both modes. Search falls back to full text if OpenAI is unavailable.
