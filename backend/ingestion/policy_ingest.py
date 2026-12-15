"""Policy ingestion entrypoint expected by `backend.api.services` (`POST /policy/ingest`)."""

from __future__ import annotations

from pathlib import Path

from backend.db.queries import activate_policy_version, get_connection
from backend.ingestion.embedder import populate_rule_embeddings
from backend.ingestion.policy_parser import compute_policy_sha256, parse_policy_markdown


def ingest_policy(content: bytes, filename: str = "policy.md") -> dict:
    """Validate, parse, hash, atomically activate, and embed a policy markdown file."""
    if not content or not content.strip():
        raise ValueError("Empty policy file.")
    ext = Path(filename).suffix.lower()
    if ext not in {".md", ".txt", ""}:
        raise ValueError(f"Unsupported policy file type: {ext}")

    text = content.decode("utf-8", errors="replace")
    sha256 = compute_policy_sha256(text)
    rules = parse_policy_markdown(text)

    with get_connection() as conn:
        version_id = activate_policy_version(conn, sha256, rules)
        populate_rule_embeddings(conn, version_id=version_id)

    return {
        "policy_version": version_id,
        "sha256": sha256,
        "rule_count": len(rules),
        "activated": True,
    }
