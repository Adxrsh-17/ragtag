# Architecture — Track A: Expense Claim Checker

## 1. End-to-End Pipeline

1. **Ingestion (`backend/ingestion/`):**
   - `bill_extractor.py` parses uploaded text or PDF bills (using `pypdf` for text PDFs and UTF-8/latin-1 text decoding; no OCR engine is bundled) into `ExtractedBill`.
   - Missing or conflicting fields (e.g., `unclear_total`, `conflicting_totals`, missing `vendor`/`bill_date`/`amount`/`gst_number`) are explicitly recorded in `missing_fields` and `extraction_warnings` rather than guessed.
   - Prompt-injection patterns inside bill text set `prompt_injection_detected = True`, and all bill text is framed strictly as untrusted data.
   - `policy_parser.py` parses numbered markdown rules (`R01`, `R02`, ...) and computes a canonical `SHA-256` hash for atomic version activation.

2. **Hybrid Policy Retrieval (`backend/retrieval/`):**
   - `PostgresHybridRetriever` queries only active rules (`WHERE is_active = true`), combining **`pgvector` HNSW cosine similarity** (with `hnsw.iterative_scan = relaxed_order`) and **PostgreSQL Full-Text Search (`tsvector` + GIN)** via **Reciprocal Rank Fusion (RRF)**.
   - `InMemoryHybridRetriever` mirrors the same RRF ranking for offline unit tests.

3. **Bounded Decision Harness (`backend/harness/`):**
   - `ClaimHarness` runs a bounded state machine (compiled as a `LangGraph StateGraph` when `langgraph` is installed):
     1. **`evidence_gate`:** Enforces deterministic SQL pre-checks (`SQLFlags.is_duplicate`, `pg_advisory_xact_lock` + `SUM() OVER` daily meal cap excluding rejected claims, hotel prior-approval threshold) and fails closed to `needs_more_info` on missing, unreadable, or non-positive (`<= 0`) critical fields.
     2. **`retrieve_rules`:** Runs hybrid retrieval (with 1 broader query rewrite if empty).
     3. **`generate_decision`:** Calls `LLMClient` (hosted Gemini primary with 1 retry, then Groq fallback) using strict JSON output.
     4. **`verify_decision`:** Verifies `decision`, non-empty `reason`, and that `rule_id` exists in active retrieved rules. Allows **at most 1 repair pass**, then routes to `fail_closed` (`needs_more_info`, `verified=False`).
   - `baseline.py` provides a naive single-bill threshold baseline for evaluation comparison.

## 2. Shared Contracts
All modules exchange typed Pydantic models defined in `backend/contracts.py`:
`ClaimForm`, `ExtractedBill`, `SQLFlags`, `PolicyRule`, `ClaimDecision`, and `EvalRecord`.
