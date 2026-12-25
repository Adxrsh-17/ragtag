# Expense Claim Checker — Track A (LLM / RAG)

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-7C3AED)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-79%20Passed-16A34A)
![CI](https://img.shields.io/badge/CI-pytest%20%2B%20ruff-2563EB)

**ValueHealth AI · AI/ML Intern Hiring Hackathon · Amrita Campus**  
**Team:** Adarsh Pradeep, Deepak

---

## Problem Statement
Employees submit expense bills (meals, cabs, hotels, and train travel) alongside a claim form (`employee_id`, `grade`, `trip_purpose`, `travel_start`, `travel_end`, `manager_note`). A finance reviewer normally checks every bill manually against a numbered reimbursement policy.

This system automates that reviewer as a production-grade, fail-closed pipeline that:
1. **Extracts** structured bill fields (`vendor`, `bill_number`, `bill_date`, `amount`, `category`, `gst_number`) from text or PDF bills without guessing missing or unclear values.
2. **Enforces cross-claim & duplicate rules in PostgreSQL** (`pg_advisory_xact_lock` per employee/day, `SUM() OVER (PARTITION BY employee_id, bill_date)` excluding rejected claims for daily meal caps, and a partial `UNIQUE` index `idx_bills_no_duplicate_norm` on normalized `(vendor_norm, bill_number_norm, bill_date, amount)`).
3. **Decides** `approve`, `reject`, or `needs_more_info` with a cited policy rule ID and one-line reason, storing every decision and audit record in a single ACID transaction.

---

## Architecture & Workflow

![Expense Claim Checker Architecture](docs/assets/architecture.png)

<details>
<summary>Interactive Mermaid Flow</summary>

```mermaid
flowchart TD
    A["Bill (Text / PDF) + ClaimForm"] --> B["1. Extract & Sanitize<br/>(pypdf / text parser + prompt-injection sanitizer)"]
    B --> C["2. PostgreSQL Pre-Checks<br/>(pg_advisory_xact_lock + idx_bills_no_duplicate_norm + SUM OVER meal cap)"]
    C --> D{"Evidence Gate"}
    D -- "Duplicate / Meal Cap Exceeded / Hotel > ₹4,000 / Missing or <= 0 Amount" --> H["Deterministic Decision<br/>(reject or needs_more_info)"]
    D -- "Needs Policy Reasoning" --> E["3. Hybrid Policy Retrieval<br/>(pgvector HNSW + Postgres tsvector FTS + RRF)"]
    E --> F["4. CRAG Self-Grader<br/>(Verify category + general rules; 1 rewrite if missing)"]
    F --> G["5. LLM Decision<br/>(Gemini gemini-3.5-flash-lite -> Groq fallback)"]
    G --> I{"6. Post-LLM Verifier<br/>(Valid rule_id + R02/R07/R08/R09/R10 invariants)"}
    I -- "Pass" --> J["7. ACID Commit<br/>(decisions + audit_logs)"]
    I -- "Fail (<= 1 repair)" --> G
    I -- "Fail (> 1 repair / LLM down)" --> K["Fail-Closed<br/>(needs_more_info)"]
    H --> J
    K --> J
```

</details>

### Key Design Choices
- **Unified PostgreSQL 16 + `pgvector`:** Enforces relational integrity, `CHECK` constraints, `JSONB` raw bill storage (`idx_bills_raw_gin`), cross-claim window functions, duplicate-bill unique indexing, and hybrid vector + full-text rule retrieval in one ACID store.
- **Fail-Closed Verification:** Missing/unclear bill fields, unverified citations, or LLM outages never produce an unverified `approve` — they route safely to `needs_more_info`.

---

## Results

### Evaluation Summary (vs. Simple Regex/Threshold Baseline)

| Split | Metric | Baseline | Our Pipeline | Improvement |
|---|---|---|---|---|
| **Dev (`n = 65`)** | **Decision Accuracy** *(95% Wilson CI)* | 72.3% (`47/65`) | **96.9% (`63/65`)** *(0.8946–0.9915)* | **+24.6 pts** |
| | **Rule Citation Accuracy** *(95% Wilson CI)* | 33.8% (`22/65`) | **93.8% (`61/65`)** *(0.8522–0.9758)* | **+60.0 pts** |
| | **Macro-F1** | — | **0.9659** | — |
| | **Unsafe Approvals** | 16 | **0** (`0.0%`) | **-100%** |
| **Sealed Test (`n = 35`)** | **Decision Accuracy** *(95% Wilson CI)* | 65.7% (`23/35`) | **91.4% (`32/35`)** *(0.776–0.970)* | **+25.7 pts** |
| | **Rule Citation Accuracy** | 22.9% (`8/35`) | **94.3% (`33/35`)** | **+71.4 pts** |
| | **Unsafe Approvals** | 12 | **1** | **-91.7%** |

### Data-Layer & Runtime Verification
- **Automated Tests & Lint:** **79 passed** in Docker (`tests/test_api.py`, `tests/test_data_sql.py`, `tests/test_eval.py`, `tests/test_rules.py`) + `ruff` lint enforced in GitHub Actions CI.
- **Retrieval (`PostgresHybridRetriever`, `n = 65` DEV):** `Recall@3 = 87.7%` (`57/65`), `Recall@5 = 95.4%` (`62/65`).
- **`EXPLAIN (ANALYZE, BUFFERS)` on 50,000-row `claims_history`:** See [docs/data-model.md](docs/data-model.md) for full before/after plans (`idx_hist_emp_date` and `idx_hist_dup`) and repeatable migration `001_norm_and_constraints.sql`.

---

## Quickstart (One-Command Setup)

```bash
cp .env.example .env     # add ADMIN_API_KEY, GEMINI_API_KEY and/or GROQ_API_KEY
docker compose up --build
```

Load synthetic data (100 claims, 50,000 history rows, sealed 35-claim split, and active policy):
```bash
docker compose exec api python -m scripts.generate_data
docker compose exec api python -m scripts.split_data
docker compose exec api python -m scripts.load_db
```

API at http://localhost:8000 · OpenAPI docs at http://localhost:8000/docs:
```bash
curl localhost:8000/health
curl localhost:8000/version
curl -X POST localhost:8000/policy/ingest -H "X-Admin-Key: $ADMIN_API_KEY" -F file=@data/policy.md
curl -X POST localhost:8000/claims/evaluate \
  -F employee_id=E101 -F grade=L2 -F trip_purpose="Client visit" \
  -F travel_start=2026-12-10 -F travel_end=2026-12-12 \
  -F bill=@path/to/bill.txt
```

## Test & Evaluate
```bash
docker compose exec api pytest -v
docker compose exec api python -m eval.run_eval --split dev
docker compose exec api python -m eval.run_eval --split dev --no-key   # offline deterministic mode
```

## Repository Layout & Docs
| Path | Contents |
|---|---|
| `backend/api/` | FastAPI routes (`/health`, `/version`, `/policy/ingest`, `/claims/evaluate`, `/claims/{id}`) |
| `backend/contracts.py` | Shared Pydantic contracts (`ClaimForm`, `ExtractedBill`, `SQLFlags`, `ClaimDecision`) |
| `backend/db/` | PostgreSQL schema, indexes, partitioning demo, and parameterized SQL queries |
| `backend/ingestion/`, `backend/retrieval/`, `backend/harness/` | Extraction/sanitization, hybrid `pgvector` + FTS retrieval, LangGraph + verifier |
| `scripts/` | Seeded synthetic data generator, sealed test splitter, and DB loader |
| `eval/` | Baseline vs. pipeline evaluation runner, error analysis, and predictions (`eval/results/`) |
| `docs/` | [Architecture](docs/architecture.md), [Data model](docs/data-model.md), [API reference](docs/api-reference.md), [Evaluation](docs/evaluation.md), [Runbook](docs/runbook.md) |
| Root Docs | [DATA.md](DATA.md), [AI_USAGE.md](AI_USAGE.md) |

## Schema, Index Rationale & Known Limitations
- **Why PostgreSQL 16 + `pgvector`:** Keeps relational constraints (`CHECK`, `UNIQUE`), `SUM() OVER` daily meal caps, `JSONB` raw bills (`idx_bills_raw_gin`), and hybrid `pgvector` HNSW + `tsvector` GIN rule retrieval in one ACID store. See [docs/data-model.md](docs/data-model.md) for `EXPLAIN (ANALYZE, BUFFERS)` before/after plans on 50,000 `claims_history` rows and the 50M-row monthly `RANGE` partitioning design.
- **Known Limitations:** No OCR engine (`Docling`/Tesseract) is bundled in `requirements.txt` (scanned/image PDFs without extractable text fail closed to `needs_more_info` under `R05`); cross-split duplicates require prior claims in Postgres `bills` when evaluating splits in isolation; with `n = 35` sealed test claims, the 95% Wilson CI for `91.4%` spans `77.6%–97.0%` (see [docs/evaluation.md](docs/evaluation.md) for the `CLM-025` unsafe-approval root cause).
- **Post-Hackathon Improvements:** Rules `R08`–`R10` were committed in `babac60` (`2026-12-14`, `data/policy.md`); post-hackathon PRs (`2026-12-25`) added `X-Admin-Key` auth, `001_norm_and_constraints.sql`, two-phase `pg_advisory_xact_lock`, rejected-meal exclusion, `bill_number`/per-night hotel/non-positive amount guards, and `--no-key` eval (see [docs/data-model.md](docs/data-model.md)).

## Team Contributions
- **Adarsh Pradeep:** Bill extraction & prompt sanitization (`backend/ingestion/`), hybrid `pgvector` + FTS retrieval (`backend/retrieval/`), LangGraph harness, Gemini/Groq fallback & post-LLM verifier (`backend/harness/`), PostgreSQL schema/queries (`backend/db/`), and `tests/test_rules.py`.
- **Deepak:** FastAPI service & validation (`backend/api/`), Docker Compose packaging (`Dockerfile`, `docker-compose.yml`), evaluation metrics & error analysis (`eval/`), and `tests/test_api.py` / `tests/test_eval.py`.
