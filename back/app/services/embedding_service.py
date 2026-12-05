"""Pluggable note embeddings for semantic similarity.

Providers (EMBEDDINGS_PROVIDER):
    hash    (default) — deterministic hashed bag-of-words, 384 dims, zero
            dependencies, runs in microseconds. Cosine similarity over it is
            classic tf-hashing similarity: solid "related notes" without any
            model. Works fully offline.
    openai  — text-embedding-3-small with dimensions=384 (needs
            OPENAI_API_KEY); drop-in upgrade, same column.

The vector column is dimension-fixed at 384 for both providers.
"""

import hashlib
import math
import re

import httpx

from app.core.logging import get_logger
from app.settings import get_settings

logger = get_logger("embeddings")

EMBEDDING_DIM = 384

_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


def _hash_embed(text: str) -> list[float]:
    """Hashing-trick tf vector, l2-normalized."""
    vector = [0.0] * EMBEDDING_DIM
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return vector
    for token in tokens:
        digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "little") % EMBEDDING_DIM
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(v * v for v in vector))
    if norm > 0:
        vector = [v / norm for v in vector]
    return vector


OPENAI_EMBEDDINGS_ENDPOINT = "https://api.openai.com/v1"


async def openai_embeddings(client: httpx.AsyncClient, api_key: str, inputs: list[str]) -> list[list[float]]:
    response = await client.post(
        f"{OPENAI_EMBEDDINGS_ENDPOINT}/embeddings",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "text-embedding-3-small", "input": inputs, "dimensions": EMBEDDING_DIM},
    )
    response.raise_for_status()
    data = sorted(response.json()["data"], key=lambda row: row["index"])
    vectors = [row["embedding"] for row in data]
    if [row["index"] for row in data] != list(range(len(inputs))) or any(
        len(vector) != EMBEDDING_DIM or not any(vector) or not all(math.isfinite(value) for value in vector)
        for vector in vectors
    ):
        raise ValueError("Invalid OpenAI embedding response")
    return vectors


async def _openai_embed(text: str) -> list[float] | None:
    api_key = get_settings().OPENAI_API_KEY
    if not api_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            (vector,) = await openai_embeddings(client, api_key, [text[:8000]])
            return vector
    except Exception:
        logger.warning("openai_embedding_failed_falling_back_to_hash")
        return None


async def embed_text(text: str) -> list[float]:
    """Embed a note's text with the configured provider (hash fallback always works)."""
    settings = get_settings()
    provider = getattr(settings, "EMBEDDINGS_PROVIDER", "hash") or "hash"
    if provider == "openai":
        result = await _openai_embed(text)
        if result is not None:
            return result
    return _hash_embed(text)
