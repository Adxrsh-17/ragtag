"""Hybrid policy rule retriever: pgvector (HNSW) + Postgres FTS + Reciprocal Rank Fusion.

Supports both live PostgreSQL (`PostgresHybridRetriever`) and an in-memory
counterpart (`InMemoryHybridRetriever`) for fast unit tests and offline evaluation.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Callable, Sequence

from backend.contracts import PolicyRule

TOKEN_RE = re.compile(r"[a-z0-9]+")


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[PolicyRule]],
    k: int = 60,
    top_n: int = 5,
) -> list[PolicyRule]:
    """Fuse multiple ranked rule lists using Reciprocal Rank Fusion (RRF)."""
    scores: dict[str, float] = {}
    best_rule: dict[str, PolicyRule] = {}

    for rule_list in ranked_lists:
        for rank, rule in enumerate(rule_list, start=1):
            scores[rule.rule_id] = scores.get(rule.rule_id, 0.0) + 1.0 / (k + rank)
            if rule.rule_id not in best_rule:
                best_rule[rule.rule_id] = rule

    ordered_ids = sorted(scores, key=lambda rid: scores[rid], reverse=True)[:top_n]
    fused: list[PolicyRule] = []
    for rid in ordered_ids:
        r = best_rule[rid].model_copy(update={"score": round(scores[rid], 6)})
        fused.append(r)
    return fused


def _tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


def _cosine_text_similarity(a: str, b: str) -> float:
    ca = Counter(_tokenize(a))
    cb = Counter(_tokenize(b))
    if not ca or not cb:
        return 0.0
    dot = sum(ca[t] * cb[t] for t in ca if t in cb)
    norm_a = math.sqrt(sum(v * v for v in ca.values()))
    norm_b = math.sqrt(sum(v * v for v in cb.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class InMemoryHybridRetriever:
    """Offline/test retriever mimicking FTS + vector rank fusion over active PolicyRules."""

    def __init__(self, rules: Sequence[PolicyRule]) -> None:
        self.rules = list(rules)

    def search(self, query: str, category: str | None = None, top_k: int = 5) -> list[PolicyRule]:
        if not query.strip():
            return []

        candidates = [
            r for r in self.rules
            if not category or r.category in (category, "general", "duplicate", "documentation")
        ]
        if not candidates:
            candidates = list(self.rules)

        q_tokens = set(_tokenize(query))

        # 1. Keyword/FTS-like ranking
        fts_scored: list[tuple[float, PolicyRule]] = []
        for rule in candidates:
            r_tokens = _tokenize(f"{rule.title} {rule.rule_text} {rule.category}")
            overlap = sum(1 for t in r_tokens if t in q_tokens)
            if overlap > 0:
                fts_scored.append((float(overlap), rule))
        fts_scored.sort(key=lambda x: x[0], reverse=True)
        fts_list = [r for _, r in fts_scored[: top_k * 2]]

        # 2. Vector-like cosine similarity ranking
        vec_scored: list[tuple[float, PolicyRule]] = []
        for rule in candidates:
            sim = _cosine_text_similarity(query, f"{rule.title} {rule.rule_text}")
            if sim > 0:
                vec_scored.append((sim, rule))
        vec_scored.sort(key=lambda x: x[0], reverse=True)
        vec_list = [r for _, r in vec_scored[: top_k * 2]]

        if not fts_list and not vec_list:
            return candidates[:top_k]

        return reciprocal_rank_fusion([fts_list, vec_list], top_n=top_k)


class PostgresHybridRetriever:
    """Production retriever using pgvector HNSW + Postgres tsvector FTS + RRF."""

    def __init__(
        self,
        conn_factory: Callable[[], Any],
        embed_fn: Callable[[str], list[float]] | None = None,
        enable_iterative_scan: bool = True,
    ) -> None:
        self._conn_factory = conn_factory
        self._embed_fn = embed_fn
        self._enable_iterative_scan = enable_iterative_scan

    def search(self, query: str, category: str | None = None, top_k: int = 5) -> list[PolicyRule]:
        if not query.strip():
            return []

        fts_rows = self._search_fts(query, category=category, limit=top_k * 2)
        vec_rows: list[PolicyRule] = []
        if self._embed_fn is not None:
            embedding = self._embed_fn(query)
            vec_rows = self._search_vector(embedding, category=category, limit=top_k * 2)

        if not fts_rows and not vec_rows:
            return self._fallback_general_rules(limit=top_k)
        if not vec_rows:
            return fts_rows[:top_k]
        if not fts_rows:
            return vec_rows[:top_k]
        return reciprocal_rank_fusion([fts_rows, vec_rows], top_n=top_k)

    def _search_fts(self, query: str, category: str | None, limit: int) -> list[PolicyRule]:
        sql = """
            SELECT pr.rule_id, pr.category, pr.title, pr.rule_text, pv.version,
                   ts_rank_cd(pr.tsv, plainto_tsquery('english', %s)) AS score
            FROM policy_rules pr
            JOIN policy_versions pv ON pv.id = pr.version_id
            WHERE pr.is_active = true
              AND pr.tsv @@ plainto_tsquery('english', %s)
              AND (%s::text IS NULL OR pr.category IN (%s::text, 'general', 'duplicate', 'documentation'))
            ORDER BY score DESC
            LIMIT %s;
        """
        with self._conn_factory() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (query, query, category, category, limit))
                rows = cur.fetchall()
        return [
            PolicyRule(
                rule_id=r[0],
                category=r[1],
                title=r[2],
                rule_text=r[3],
                version=r[4],
                score=float(r[5]),
            )
            for r in rows
        ]

    def _search_vector(self, embedding: list[float], category: str | None, limit: int) -> list[PolicyRule]:
        vec_literal = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
        sql = """
            SELECT pr.rule_id, pr.category, pr.title, pr.rule_text, pv.version,
                   1 - (pr.embedding <=> %s::vector) AS score
            FROM policy_rules pr
            JOIN policy_versions pv ON pv.id = pr.version_id
            WHERE pr.is_active = true
              AND pr.embedding IS NOT NULL
              AND (%s::text IS NULL OR pr.category IN (%s::text, 'general', 'duplicate', 'documentation'))
            ORDER BY pr.embedding <=> %s::vector
            LIMIT %s;
        """
        with self._conn_factory() as conn:
            with conn.cursor() as cur:
                if self._enable_iterative_scan:
                    cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order;")
                cur.execute(sql, (vec_literal, category, category, vec_literal, limit))
                rows = cur.fetchall()
        return [
            PolicyRule(
                rule_id=r[0],
                category=r[1],
                title=r[2],
                rule_text=r[3],
                version=r[4],
                score=float(r[5]),
            )
            for r in rows
        ]

    def _fallback_general_rules(self, limit: int) -> list[PolicyRule]:
        sql = """
            SELECT pr.rule_id, pr.category, pr.title, pr.rule_text, pv.version
            FROM policy_rules pr
            JOIN policy_versions pv ON pv.id = pr.version_id
            WHERE pr.is_active = true
            ORDER BY pr.rule_id
            LIMIT %s;
        """
        with self._conn_factory() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (limit,))
                rows = cur.fetchall()
        return [
            PolicyRule(rule_id=r[0], category=r[1], title=r[2], rule_text=r[3], version=r[4], score=0.0)
            for r in rows
        ]
