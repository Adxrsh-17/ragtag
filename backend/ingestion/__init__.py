"""Ingestion package: bill extraction (Docling/PDF/OCR) and policy parsing."""

from backend.ingestion.bill_extractor import extract_bill_from_bytes, extract_bill_from_text
from backend.ingestion.policy_parser import compute_policy_sha256, parse_policy_markdown

__all__ = [
    "extract_bill_from_bytes",
    "extract_bill_from_text",
    "compute_policy_sha256",
    "parse_policy_markdown",
]
