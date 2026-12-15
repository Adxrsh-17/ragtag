# AI Usage Log

## Tools & Agents Used
- **Antigravity / Gemini coding agent** for architecture planning, Python module scaffolding, PostgreSQL schema/queries, FastAPI routes, evaluation scripts, and unit test authoring.

## 3 Concrete Places the AI Was Wrong & How We Caught It

### 1. Uncaught Corrupt PDF Exception (`backend/ingestion/bill_extractor.py`)
- **What the AI wrote:** Caught `ImportError` when `docling` was absent and fell back to `_extract_pdf_with_pypdf(data)`, but left `_extract_pdf_with_pypdf(data)` outside any `try/except Exception` block.
- **How we caught it:** During the extraction audit, testing `extract_bill_from_bytes(b"not-a-real-pdf", "corrupt.pdf")` raised an unhandled `pypdf.errors.PdfStreamError` instead of a clean `ValueError`. Wrapped `_extract_pdf_with_pypdf` in `try/except Exception` raising `ValueError`.

### 2. `psycopg3` Indeterminate Parameter Type (`backend/retrieval/hybrid_retriever.py`)
- **What the AI wrote:** Wrote `AND (%s IS NULL OR pr.category IN (%s, ...))` in `PostgresHybridRetriever._search_fts` and `_search_vector`.
- **How we caught it:** Running a live `POST /claims/evaluate` request inside Docker failed with `psycopg.errors.IndeterminateDatatype: could not determine data type of parameter $3` (and HTTP 503). Cast both parameters explicitly to `%s::text` and re-verified live in Docker.

### 3. Vendor Name False-Positive Transfer Check (`backend/harness/graph.py`)
- **What the AI wrote:** `_check_unsafe_approval` searched the entire `bill.raw_text` for `"airport"` / `"station"` keywords, so a daytime local ride from `Vendor: Airport Express Cab` (`14:30 office to mall`) passed the cab eligibility check.
- **How we caught it:** DEV-set error analysis flagged `CLM-015` as an unsafe approval (`approve R02` instead of `reject R02`). Excluded `Vendor:` / `Merchant:` / `Billed by:` / `From:` header lines before checking transfer keywords and added a regression test in `tests/test_rules.py`.
