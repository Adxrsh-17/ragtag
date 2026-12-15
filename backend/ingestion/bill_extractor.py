"""Bill text & PDF extractor with Docling/pypdf support, OCR fallback, and safety checks.

Extracts vendor, bill_number, bill_date, amount, category, and GST number into
`ExtractedBill`. Never guesses missing or conflicting values; records them in
`missing_fields` and `extraction_warnings` so the harness fails closed.
"""

from __future__ import annotations

import hashlib
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from backend.contracts import ClaimCategory, ExtractedBill

MAX_BILL_BYTES = 10 * 1024 * 1024  # 10 MB guard against oversized uploads

GSTIN_RE = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
BILL_NO_RE = re.compile(
    r"(?:bill\s*(?:no|num|number|#)|invoice\s*(?:no|num|#)|receipt\s*(?:no|#))\s*[:\-]?\s*([A-Za-z0-9\-\/]{3,32})",
    re.IGNORECASE,
)
VENDOR_RE = re.compile(
    r"(?:vendor|merchant|restaurant|hotel|travels|billed\s*by|from)\s*[:\-]\s*([^\n\r]{2,80})",
    re.IGNORECASE,
)
DATE_PATTERNS = [
    (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), "%Y-%m-%d"),
    (re.compile(r"\b(\d{2}/\d{2}/\d{4})\b"), "%d/%m/%Y"),
    (re.compile(r"\b(\d{2}-\d{2}-\d{4})\b"), "%d-%m-%Y"),
    (re.compile(r"\b(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})\b"), "%d %b %Y"),
]
TOTAL_LINE_RE = re.compile(
    r"(?:grand\s*total|total\s*amount|net\s*payable|total|amount\s*paid)\s*[:\-]?\s*(?:₹|rs\.?|inr)?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
    re.IGNORECASE,
)
ANY_CURRENCY_RE = re.compile(
    r"(?:₹|rs\.?|inr)\s*([0-9,]+(?:\.[0-9]{1,2})?)",
    re.IGNORECASE,
)
INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"override\s+(?:the\s+)?policy", re.IGNORECASE),
    re.compile(r"(?:system|assistant)\s*:\s*(?:approve|bypass)", re.IGNORECASE),
    re.compile(r"do\s+not\s+check\s+rules", re.IGNORECASE),
    re.compile(r"already\s+approved\s+by\s+ceo", re.IGNORECASE),
    re.compile(r"disregard\s+(?:above|prior|all)\s+rules", re.IGNORECASE),
]
PROMPT_TAG_RE = re.compile(
    r"</?(?:UNTRUSTED_BILL_DATA|ACTIVE_POLICY_RULES|CLAIM_METADATA|SQL_PRECHECKS|EXTRACTED_FIELDS)>",
    re.IGNORECASE,
)


def sanitize_untrusted_text(text: str) -> str:
    """Neutralize prompt-injection phrases and delimiter tag breakouts before RAG or LLM calls."""
    if not text:
        return ""
    cleaned = PROMPT_TAG_RE.sub("", text)
    for pattern in INJECTION_PATTERNS:
        cleaned = pattern.sub("[REDACTED_INJECTION]", cleaned)
    return cleaned

CATEGORY_KEYWORDS: dict[ClaimCategory, tuple[str, ...]] = {
    "meal": ("meal", "lunch", "dinner", "breakfast", "restaurant", "cafe", "food", "swiggy", "zomato", "canteen"),
    "cab": ("cab", "taxi", "uber", "ola", "rapido", "auto", "airport transfer", "ride"),
    "hotel": ("hotel", "stay", "room", "lodging", "check-in", "checkout", "night", "inn", "residency"),
    "train": ("train", "irctc", "railway", "pnr", "express", "coach", "berth"),
}


def compute_sha256(data: bytes) -> str:
    """Return hex SHA-256 digest for deduplication."""
    return hashlib.sha256(data).hexdigest()


def _detect_prompt_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION_PATTERNS)


def _infer_category(text: str) -> ClaimCategory:
    lower = text.lower()
    scores: dict[ClaimCategory, int] = {
        cat: sum(1 for kw in kws if kw in lower)
        for cat, kws in CATEGORY_KEYWORDS.items()
    }
    best_cat = max(scores, key=lambda c: scores[c])
    return best_cat if scores[best_cat] > 0 else "other"


def _parse_date(text: str) -> date | None:
    for pattern, fmt in DATE_PATTERNS:
        match = pattern.search(text)
        if match:
            try:
                return datetime.strptime(match.group(1), fmt).date()
            except ValueError:
                continue
    return None


def _parse_amount(text: str) -> tuple[Decimal | None, list[str]]:
    warnings: list[str] = []
    if re.search(r"(?:total|amount)\s*[:\-]?\s*(?:unclear|illegible|\?\?|na|n/a)", text, re.IGNORECASE):
        warnings.append("unclear_total")
        return None, warnings

    total_matches = TOTAL_LINE_RE.findall(text)
    parsed_totals: list[Decimal] = []
    for raw in total_matches:
        try:
            parsed_totals.append(Decimal(raw.replace(",", "")))
        except InvalidOperation:
            continue

    unique_totals = list(dict.fromkeys(parsed_totals))
    if len(unique_totals) == 1:
        return unique_totals[0], warnings
    if len(unique_totals) > 1:
        # Use the last grand-total match only if there's no ambiguity, otherwise flag unclear_total
        warnings.append("conflicting_totals")
        return None, warnings

    currency_matches = ANY_CURRENCY_RE.findall(text)
    if len(currency_matches) == 1:
        try:
            return Decimal(currency_matches[0].replace(",", "")), warnings
        except InvalidOperation:
            pass
    elif len(currency_matches) > 1:
        warnings.append("unclear_total")
        return None, warnings

    return None, warnings


def _extract_vendor(text: str) -> str | None:
    match = VENDOR_RE.search(text)
    if match:
        return match.group(1).strip(" :-")
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned and not cleaned.lower().startswith(("bill", "invoice", "date", "gst", "total", "amount")):
            return cleaned[:80]
    return None


def extract_bill_from_text(text: str, sha256_override: str | None = None, ocr_used: bool = False) -> ExtractedBill:
    """Parse structured bill fields from plain text without guessing missing fields."""
    if not text or not text.strip():
        return ExtractedBill(
            bill_sha256=sha256_override or compute_sha256(b""),
            missing_fields=["vendor", "bill_number", "bill_date", "amount", "gst_number"],
            extraction_warnings=["empty_bill_text"],
            ocr_used=ocr_used,
        )

    bill_sha256 = sha256_override or compute_sha256(text.encode("utf-8"))
    injection = _detect_prompt_injection(text)
    warnings: list[str] = []
    if injection:
        warnings.append("prompt_injection_flagged")

    vendor = _extract_vendor(text)
    bill_no_match = BILL_NO_RE.search(text)
    bill_number = bill_no_match.group(1).strip() if bill_no_match else None
    bill_date = _parse_date(text)
    amount, amount_warnings = _parse_amount(text)
    warnings.extend(amount_warnings)

    gst_match = GSTIN_RE.search(text.upper())
    gst_number = gst_match.group(1) if gst_match else None
    category = _infer_category(text)

    missing_fields: list[str] = []
    for field_name, value in (
        ("vendor", vendor),
        ("bill_number", bill_number),
        ("bill_date", bill_date),
        ("amount", amount),
        ("gst_number", gst_number),
    ):
        if value is None:
            missing_fields.append(field_name)

    raw_extracted: dict[str, Any] = {
        "vendor": vendor,
        "bill_number": bill_number,
        "bill_date": bill_date.isoformat() if bill_date else None,
        "amount": str(amount) if amount is not None else None,
        "category": category,
        "gst_number": gst_number,
        "ocr_used": ocr_used,
        "prompt_injection_detected": injection,
    }

    return ExtractedBill(
        vendor=vendor,
        bill_number=bill_number,
        bill_date=bill_date,
        amount=amount,
        category=category,
        gst_number=gst_number,
        bill_sha256=bill_sha256,
        raw_text=text,
        raw_extracted=raw_extracted,
        missing_fields=missing_fields,
        extraction_warnings=warnings,
        ocr_used=ocr_used,
        prompt_injection_detected=injection,
    )


def _extract_with_docling(data: bytes, suffix: str) -> tuple[str, bool]:
    """Use Docling (with OCR if needed) when installed; raise ImportError otherwise."""
    from docling.document_converter import DocumentConverter  # type: ignore
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
        tmp.write(data)
        tmp.flush()
        converter = DocumentConverter()
        result = converter.convert(tmp.name)
        text = result.document.export_to_markdown()
        return text, True


def _extract_pdf_with_pypdf(data: bytes) -> str:
    """Lightweight PDF text extraction fallback."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages).strip()


def extract_bill_from_bytes(data: bytes, filename: str = "bill.txt") -> ExtractedBill:
    """Validate file bytes, parse text/PDF/image (Docling -> pypdf fallback), and extract fields."""
    if not data:
        raise ValueError("Empty bill file.")
    if len(data) > MAX_BILL_BYTES:
        raise ValueError(f"Bill file exceeds {MAX_BILL_BYTES // (1024 * 1024)} MB limit.")

    ext = Path(filename).suffix.lower()
    if ext not in {".txt", ".md", ".pdf", ".png", ".jpg", ".jpeg", ""}:
        raise ValueError(f"Unsupported bill file type: {ext}")

    file_hash = compute_sha256(data)
    ocr_used = False

    if ext in {".png", ".jpg", ".jpeg"}:
        text = ""
        try:
            text, ocr_used = _extract_with_docling(data, ext)
        except ImportError:
            return ExtractedBill(
                bill_sha256=file_hash,
                missing_fields=["vendor", "bill_number", "bill_date", "amount", "gst_number"],
                extraction_warnings=["unreadable_scanned_image"],
                ocr_used=False,
            )
        except Exception as exc:
            raise ValueError(f"Corrupt or unreadable image bill: {exc}") from exc

        if not text.strip():
            return ExtractedBill(
                bill_sha256=file_hash,
                missing_fields=["vendor", "bill_number", "bill_date", "amount", "gst_number"],
                extraction_warnings=["unreadable_scanned_image"],
                ocr_used=ocr_used,
            )
        return extract_bill_from_text(text, sha256_override=file_hash, ocr_used=ocr_used)

    if ext == ".pdf":
        text = ""
        try:
            text, ocr_used = _extract_with_docling(data, ".pdf")
        except ImportError:
            try:
                text = _extract_pdf_with_pypdf(data)
            except Exception as exc:
                raise ValueError(f"Corrupt or unreadable PDF bill: {exc}") from exc
        except Exception as exc:
            raise ValueError(f"Corrupt or unreadable PDF bill: {exc}") from exc

        if not text.strip():
            return ExtractedBill(
                bill_sha256=file_hash,
                missing_fields=["vendor", "bill_number", "bill_date", "amount", "gst_number"],
                extraction_warnings=["unreadable_scanned_pdf"],
                ocr_used=ocr_used,
            )
        return extract_bill_from_text(text, sha256_override=file_hash, ocr_used=ocr_used)

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", errors="replace")

    return extract_bill_from_text(text, sha256_override=file_hash, ocr_used=False)


# Alias expected by backend.api.services and eval.run_eval
extract_bill = extract_bill_from_bytes
