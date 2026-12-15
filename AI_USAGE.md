# AI Usage Log

## Tools & Agents Used
- Antigravity / Gemini coding agent for architecture planning, Python module scaffolding, and unit test authoring.

## 3 Concrete Places the AI Was Wrong & How We Caught It

### 1. Person 2 — Corrupt PDF Handling (`bill_extractor.py`)
- **What the AI wrote:** Caught `ImportError` when `docling` was missing and fell back to `_extract_pdf_with_pypdf(data)`, but left the `pypdf` call outside any `try/except Exception` block.
- **How we caught it:** During the audit, we tested `extract_bill_from_bytes(b"not-a-real-pdf", "corrupt.pdf")` and saw an unhandled `pypdf.errors.PdfStreamError` crash instead of a clean `ValueError`. Wrapped `_extract_pdf_with_pypdf` in `try/except Exception` raising `ValueError`.

### 2. Person 1 — *(To be added during implementation)*

### 3. Person 3 — *(To be added during implementation)*
