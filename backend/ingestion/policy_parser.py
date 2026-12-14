"""Numbered reimbursement policy parser and SHA-256 versioner."""

from __future__ import annotations

import hashlib
import re

from backend.contracts import PolicyRule

# Matches headings or lines like:
#   ## R01: Daily Meal Cap [meal]
#   R01 [meal] Daily Meal Cap: Meals are capped at ₹800 per day.
#   - R01 (meal) Daily Meal Cap: ...
RULE_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*|-\s*)?(R\d{1,3})\s*(?:\[(?P<cat>[a-zA-Z_]+)\])?\s*[:\-]\s*(?P<title>.+)$"
)


def compute_policy_sha256(policy_text: str) -> str:
    """Return canonical SHA-256 hash for a policy document."""
    normalized = "\n".join(line.rstrip() for line in policy_text.strip().splitlines())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _infer_rule_category(title: str, body: str) -> str:
    text = f"{title} {body}".lower()
    for cat in ("meal", "cab", "hotel", "train", "duplicate", "documentation"):
        if cat in text:
            return cat
    return "general"


def parse_policy_markdown(policy_text: str, version: int = 1) -> list[PolicyRule]:
    """Parse numbered policy rules (R01, R02, ...) into structured `PolicyRule` records."""
    if not policy_text or not policy_text.strip():
        raise ValueError("Policy document is empty.")

    rules: list[PolicyRule] = []
    current_id: str | None = None
    current_cat: str | None = None
    current_title: str = ""
    body_lines: list[str] = []

    def _flush() -> None:
        if current_id is not None:
            body = " ".join(line.strip() for line in body_lines if line.strip()).strip()
            if not body:
                body = current_title
            category = (current_cat or _infer_rule_category(current_title, body)).lower()
            rules.append(
                PolicyRule(
                    rule_id=current_id.upper(),
                    category=category,
                    title=current_title.strip(),
                    rule_text=body,
                    version=version,
                )
            )

    for raw_line in policy_text.splitlines():
        line = raw_line.strip()
        match = RULE_HEADER_RE.match(line)
        if match:
            _flush()
            current_id = match.group(1)
            current_cat = match.group("cat")
            current_title = match.group("title").strip()
            body_lines = []
        elif current_id is not None and line:
            body_lines.append(line)

    _flush()

    if not rules:
        raise ValueError("No numbered rules (e.g., R01: ...) found in policy document.")
    return rules
