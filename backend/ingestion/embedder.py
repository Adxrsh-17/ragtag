"""Policy rule and query embedder (768-dim) for pgvector HNSW retrieval.

Uses hosted Gemini `text-embedding-004` when `GEMINI_API_KEY` is set, and falls
back to a deterministic L2-normalized feature-hashing vector (768 dims) so
`policy_rules.embedding` and `PostgresHybridRetriever` work without local ML weights.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from typing import Any

EMBED_DIM = 768
TOKEN_RE = re.compile(r"[a-z0-9]+")


def _hash_embed(text: str, dim: int = EMBED_DIM) -> list[float]:
    vec = [0.0] * dim
    tokens = TOKEN_RE.findall(text.lower())
    if not tokens:
        return vec
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def embed_text(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Return a 768-dim embedding for a policy rule or search query."""
    api_key = os.getenv("GEMINI_API_KEY", "")
    if api_key and dim == 768:
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"text-embedding-004:embedContent?key={api_key}"
            )
            payload = json.dumps({"content": {"parts": [{"text": text[:2000]}]}}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            values = body["embedding"]["values"]
            if len(values) == dim:
                return [float(v) for v in values]
        except Exception:
            pass
    return _hash_embed(text, dim=dim)


def populate_rule_embeddings(conn: Any, version_id: int | None = None) -> int:
    """Fill `policy_rules.embedding` for active rules where embedding IS NULL."""
    updated = 0
    with conn.transaction():
        with conn.cursor() as cur:
            if version_id is not None:
                cur.execute(
                    "SELECT id, title, rule_text FROM policy_rules WHERE version_id = %s AND embedding IS NULL;",
                    (version_id,),
                )
            else:
                cur.execute(
                    "SELECT id, title, rule_text FROM policy_rules WHERE is_active = true AND embedding IS NULL;"
                )
            rows = cur.fetchall()
            for row_id, title, rule_text in rows:
                vec = embed_text(f"{title} {rule_text}")
                vec_literal = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                cur.execute(
                    "UPDATE policy_rules SET embedding = %s::vector WHERE id = %s;",
                    (vec_literal, row_id),
                )
                updated += 1
    return updated
