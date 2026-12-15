# Track A: Expense Claim Checker — Concrete Architecture & Tech Stack Design

**Hackathon:** ValueHealth AI · AI/ML Intern Hiring Hackathon · Amrita Campus  
**Track:** Track A — Expense Claim Checker (LLM / RAG)  
**Target:** Production-grade Expense Claim Checker (`approve`, `reject`, `needs_more_info` + cited rule ID & one-line reason)  
**Timeline:** 1 Day (Repo setup by **10:15**, Code Freeze **18:00**)

---

## 1. System Architecture

This design adapts the grounded-RAG & fail-closed harness architecture to Track A's structured claim verification, cross-claim SQL rules, and 1-day build constraints.

### 1.1 Policy Ingestion Pipeline
```text
Policy Doc (Markdown / PDF)
  └─► Validate file ─► SHA-256 Hash + Version ─► Parse numbered rules (Docling / MD)
        └─► Generate embeddings + tsvector ─► Single-transaction activation (is_active = true)
```
- **Versioned Policy:** Every policy update (including the 2–3 new rules announced at kickoff) is ingested as a new `policy_version`, indexed completely, and activated in a single ACID transaction via a partial unique index (`WHERE is_active`).

### 1.2 Claim Processing & Hybrid Retrieval Pipeline
```text
Bill (Text / PDF) + Claim Form (employee_id, grade, trip_purpose, travel_dates)
  └─► [1. Parse & Extract] Docling (+ OCR if scanned) ─► Structured JSON + raw JSONB
        └─► [2. SQL Pre-Checks]
              ├─► Duplicate check: UNIQUE (vendor, bill_number, bill_date, amount) + bill SHA-256
              └─► Cross-claim check: SUM(amount) OVER (PARTITION BY employee_id, bill_date)
        └─► [3. Filtered Hybrid Search] Active policy_rules only:
              pgvector (HNSW cosine) + Postgres FTS (tsvector GIN) ─► Reciprocal Rank Fusion (+ optional reranker)
```

### 1.3 LangGraph Harness Loop (`StateGraph` + Postgres Checkpointer)
```text
Evidence Gate (SQL flags + retrieved rules)
  └─► Generate Decision (approve / reject / needs_more_info + rule_id + reason)
        └─► Verify Rule Citation & Required Fields
              └─► ACID Commit (decisions + audit_logs)
```
- **Loop & Guardrail Rules:**
  - Weak rule evidence allows **at most 1 query rewrite**, then routes to `needs_more_info` (fail-closed).
  - Failed citation/format verification allows **at most 1 repair pass**, then routes to `needs_more_info`.
  - Hard caps on model calls, total latency, and graph recursion.
  - All bill text and claim notes are treated strictly as **data**; the LLM has **no action tools** (prevents prompt injection).

---

## 2. Concrete Tech Stack

| Layer | Concrete Choice | Track A Rationale |
|---|---|---|
| **Orchestration** | **LangGraph** (`StateGraph` + `PostgresSaver` checkpointer) | Deterministic state transitions, bounded retries/repairs, resumable audit state in Postgres. |
| **Parsing & Extraction** | **Docling** (with OCR fallback for scanned PDFs) + structured LLM/regex extractor | Handles messy/scanned bills cleanly; extracts `vendor`, `bill_number`, `bill_date`, `amount`, `category`, `gst_number`. |
| **Database** | **PostgreSQL 16 + `pgvector` (0.8+)** | Single ACID store for relational claims/bills, `CHECK` constraints, `JSONB` raw bills, `tsvector` FTS, vector search, and `EXPLAIN ANALYZE` query-plan proof. |
| **Retrieval** | **`pgvector` (HNSW cosine)** + **Postgres FTS (`tsvector` + GIN)** + Rank Fusion (`bge-reranker-v2-m3` optional) | Hybrid semantic + exact keyword/rule matching; `bge-reranker-v2-m3` is optional if local memory/latency budget allows. |
| **LLM** | **Hosted Gemini** (primary) + **Groq** (configured fallback) | Fast, free-tier compatible, automatic fallback on rate limits or timeouts; zero heavy local LLM weights. |
| **API & UI** | **FastAPI** (OpenAPI `/docs`, `/health`, `/version`) + **Streamlit** (optional lightweight UI) | FastAPI provides production endpoints and automated testing; Streamlit gives an instant review UI without frontend overhead. |
| **Quality & Eval** | Custom Python eval runner (`eval/run_eval.py`) + Postgres `audit_logs` (Langfuse optional) | Measures decision accuracy vs. simple baseline on dev & sealed test sets; full traceability per claim. |
| **Deployment** | **Docker Compose** (`pgvector/pgvector:pg16` + FastAPI app) + GitHub Actions | One-command reproducible setup on a fresh clone (`docker compose up --build`). |

---

## 3. Edge Cases & Failure Handling

### 3.1 Bill & Document Edge Cases
| Case | Concrete Design Response |
|---|---|
| Empty, corrupt, oversized, or unsupported bill | Reject at input validation with clear 4xx error; never crash or insert partial rows. |
| Scanned / image-only PDF bill | Run Docling OCR; if extracted text is unreadable or total is unclear, classify as `needs_more_info`. |
| Duplicate bill submitted twice | Caught by bill `sha256` and composite `UNIQUE (vendor, bill_number, bill_date, amount)`; handle conflict explicitly (`reject` citing duplicate rule). |
| Missing required fields (e.g., no GST, missing date) | Never guess or hallucinate values; flag missing fields in `raw_extracted` and route to `needs_more_info`. |
| Policy updated (kickoff twist: +2–3 rules) | Ingest new version completely, then flip `is_active` in one transaction (`one_active_policy` partial unique index). |
| Prompt injection hidden in bill/claim note | Flag suspicious patterns, wrap bill text as untrusted data, give LLM zero execution tools. |

### 3.2 Decision & RAG Edge Cases
| Case | Concrete Design Response |
|---|---|
| Cross-claim rule violated (e.g., daily meal cap > ₹800) | Computed deterministically in PostgreSQL via `SUM(amount) OVER (PARTITION BY employee_id, bill_date)` and passed as a hard SQL flag to the Evidence Gate. |
| Weak or no matching policy rule | 1 query rewrite; if still weak, fail-closed to `needs_more_info`. |
| Invented `rule_id` or unsupported reason | Deterministic verifier rejects output; 1 repair attempt, then fail-closed to `needs_more_info`. |
| Conflicting / outdated policy rules | Search `WHERE is_active = true` only; always cite active `rule_id` and `policy_version`. |

### 3.3 System Failure Edge Cases
| Failure | Concrete Design Response |
|---|---|
| LLM timeout or rate limit | Exponential backoff retry once -> switch to fallback provider (Groq/Gemini) -> return clean 503/error log. |
| Reranker unavailable | Fall back to Reciprocal Rank Fusion (RRF) + deterministic verifier. |
| Verifier or Database unavailable | **Fail-closed:** never return an unverified approval; `/health` returns 503. |
| Filtered vector search returns too few rows | Enable `pgvector` iterative index scans (`hnsw.iterative_scan = relaxed_order` on pgvector 0.8+) and fall back to FTS. |

---

## 4. PostgreSQL Data Layer (`schema.sql`)

### 4.1 Why PostgreSQL (and not NoSQL)?
- **Cross-claim SQL & Constraints:** Daily meal caps (`SUM() OVER`) and duplicate-bill prevention (`UNIQUE` composite index) are enforced natively in the DB rather than patched in Python.
- **One Unified Store:** Relational tables (`claims`, `bills`, `decisions`), semi-structured raw extractions (`JSONB` + GIN), full-text search (`tsvector` + GIN), and vector search (`pgvector` HNSW) live in one ACID database.
- **Atomic Auditability:** `decisions` and `audit_logs` are written in a single transaction.

### 4.2 Core Schema
```sql
CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Versioned Policy & Rules
CREATE TABLE policy_versions (
    id          BIGSERIAL PRIMARY KEY,
    version     INT NOT NULL CHECK (version > 0),
    sha256      TEXT NOT NULL UNIQUE,
    is_active   BOOLEAN NOT NULL DEFAULT false,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX one_active_policy ON policy_versions (is_active) WHERE is_active;

CREATE TABLE policy_rules (
    id          BIGSERIAL PRIMARY KEY,
    version_id  BIGINT NOT NULL REFERENCES policy_versions(id) ON DELETE CASCADE,
    rule_id     TEXT NOT NULL,          -- e.g., 'R01', 'R02'
    category    TEXT NOT NULL,          -- 'meal', 'cab', 'hotel', 'train', 'general'
    title       TEXT NOT NULL,
    rule_text   TEXT NOT NULL,
    is_active   BOOLEAN NOT NULL DEFAULT false,
    embedding   vector(768),            -- matches hosted embedding dim (e.g. Gemini text-embedding)
    tsv         tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || rule_text)) STORED,
    UNIQUE (version_id, rule_id)
);
CREATE INDEX idx_rules_hnsw ON policy_rules USING hnsw (embedding vector_cosine_ops);
CREATE INDEX idx_rules_gin  ON policy_rules USING gin (tsv);

-- 2. Claims & Bills
CREATE TABLE claims (
    id           BIGSERIAL PRIMARY KEY,
    employee_id  TEXT NOT NULL,
    grade        TEXT NOT NULL,
    trip_purpose TEXT NOT NULL,
    travel_start DATE NOT NULL,
    travel_end   DATE NOT NULL,
    manager_note TEXT,                  -- extensible for kickoff rules (e.g., weekend claims)
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE bills (
    id            BIGSERIAL PRIMARY KEY,
    claim_id      BIGINT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    vendor        TEXT,
    bill_number   TEXT,
    bill_date     DATE,
    amount        NUMERIC(12,2) CHECK (amount >= 0),
    category      TEXT CHECK (category IN ('meal', 'cab', 'hotel', 'train', 'other')),
    gst_number    TEXT,
    bill_sha256   TEXT NOT NULL,
    raw_extracted JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Duplicate bill enforcement (partial unique when key fields are present)
CREATE UNIQUE INDEX idx_bills_no_duplicate
    ON bills (vendor, bill_number, bill_date, amount)
    WHERE vendor IS NOT NULL AND bill_number IS NOT NULL AND bill_date IS NOT NULL AND amount IS NOT NULL;
CREATE INDEX idx_bills_raw_gin ON bills USING gin (raw_extracted);

-- 3. Decisions & Audit Logs (written in 1 ACID transaction)
CREATE TABLE decisions (
    id            BIGSERIAL PRIMARY KEY,
    claim_id      BIGINT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    decision      TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'needs_more_info')),
    rule_id       TEXT NOT NULL,
    reason        TEXT NOT NULL,
    model_version TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_logs (
    id              BIGSERIAL PRIMARY KEY,
    decision_id     BIGINT NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    sql_flags       JSONB NOT NULL DEFAULT '{}'::jsonb,
    retrieved_rules TEXT[] NOT NULL DEFAULT '{}',
    raw_llm_output  JSONB NOT NULL DEFAULT '{}'::jsonb,
    latency_ms      INT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 4. 50,000-Row History Table (for EXPLAIN ANALYZE indexing & partitioning proof)
CREATE TABLE claims_history (
    id          BIGSERIAL PRIMARY KEY,
    employee_id TEXT NOT NULL,
    bill_date   DATE NOT NULL,
    vendor      TEXT NOT NULL,
    bill_number TEXT NOT NULL,
    amount      NUMERIC(12,2) NOT NULL CHECK (amount >= 0),
    category    TEXT NOT NULL
);
```

### 4.3 Indexing & Partitioning Strategy (Backed by `EXPLAIN ANALYZE`)
- **Core Indexes on `claims_history` (50,000 rows):**
  1. `CREATE INDEX idx_hist_emp_date ON claims_history (employee_id, bill_date);` — speeds up employee date-range lookups and daily meal cap window queries.
  2. `CREATE INDEX idx_hist_dup ON claims_history (vendor, bill_number, bill_date, amount);` — speeds up historical duplicate-bill checks.
  3. Capture `EXPLAIN ANALYZE` **before and after** creating each index in `docs/data-model.md`. Drop any index not used by a real query.
- **Stretch Partitioning (50M-row design + Postgres demo):**
  - Range-partition `claims_history` by `bill_date` (monthly) for cheap archiving and fast date-range pruning, or hash-partition by `employee_id` for per-employee cap checks. Show partition pruning via `EXPLAIN ANALYZE`.

---

## 5. API Contract

| Endpoint | Purpose |
|---|---|
| `POST /policy/ingest` | Validate, hash, parse, embed, and atomically activate a new policy version. |
| `POST /claims/evaluate` | Run Extract -> SQL Pre-checks -> LangGraph Harness -> ACID Save; returns `decision`, `rule_id`, `reason`, `audit_id`. |
| `GET /claims/{id}` | Retrieve claim, extracted bill, decision, and audit trail. |
| `GET /health` | Verifies PostgreSQL connectivity and active policy presence (fails closed if DB down). |
| `GET /version` | Returns git commit `SHA` and active `model_version`. |

---

## 6. Repository Structure

```text
repo/
├── backend/
│   ├── api/            # FastAPI app, routes, validation, /health, /version
│   ├── ingestion/      # Policy parser/hasher + Docling bill extractor
│   ├── retrieval/      # pgvector HNSW + Postgres FTS + RRF fusion
│   ├── harness/        # LangGraph StateGraph, PostgresSaver, verifier, LLM fallback
│   └── db/             # schema.sql, indexes.sql, queries.py (SQL window functions)
├── scripts/
│   ├── generate_data.py # Seeded: ~100 messy claims + 50k claims_history
│   ├── split_data.py    # Seeded: seals >=30 test claims BEFORE any tuning
│   └── load_db.py       # One-command schema + data loader
├── eval/
│   ├── run_eval.py      # Simple baseline vs. LangGraph pipeline + sealed predictions file
│   └── error_analysis.py
├── tests/
│   ├── test_rules.py    # Policy rule, SQL window, duplicate constraint, & edge-case tests
│   └── test_api.py      # FastAPI smoke tests
├── data/
│   ├── policy.md        # 2-page numbered reimbursement policy
│   └── sample/
├── docs/
│   ├── architecture.md
│   ├── data-model.md    # Schema, index rationale, EXPLAIN ANALYZE before/after, partitioning
│   ├── api-reference.md
│   ├── evaluation.md
│   └── runbook.md
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── requirements.txt     # Pinned dependencies
├── DATA.md
├── AI_USAGE.md          # Tools used + 3 concrete AI mistakes and how caught
└── README.md
```

---

## 7. Build Order & Scope-Cut Priority

### Build Order (10:15 – 18:00)
1. **10:15 – 11:30 (Foundation & Sealed Split):** Create repo from template, read kickoff twist (2–3 new rules + 1 data-layer change), finalize `policy.md`, `schema.sql`, `generate_data.py`, and **commit `split_data.py` + seed (`>=30` sealed test claims) before any tuning**.
2. **11:30 – 13:30 (Core Pipeline — Levels 1 & 2):** Bill extraction (`Docling` + structured JSON), SQL pre-checks (duplicate `UNIQUE` index + `SUM() OVER` meal cap), simple baseline, Postgres FTS/pgvector retrieval, LangGraph harness + Gemini/Groq fallback + verifier.
3. **13:30 – 15:30 (API, Tuning & Benchmarks — Level 3):** FastAPI endpoints (`/claims/evaluate`, `/health`, `/version`), `EXPLAIN ANALYZE` before/after on 50k `claims_history`, tune on **dev set only**.
4. **15:30 – 17:15 (Tests, Sealed Eval & Docs):** Run `pytest` (policy rules + API smoke tests), run `eval/run_eval.py` once on sealed test set to generate predictions file, write `docs/`, `DATA.md`, `AI_USAGE.md`, and `README.md`.
5. **17:15 – 18:00 (Freeze Verification):** Fresh `git clone` -> `docker compose up --build` -> `pytest` -> verify predictions file -> final push to `main` before **18:00**.

### Cut Order If Time Runs Short
Cut in this exact order:
1. Cloud deployment / Streamlit UI
2. Langfuse tracing & GitHub Actions CI
3. `bge-reranker-v2-m3` (rely on RRF fusion)
4. Declarative partitioning demo (keep 50M-row design in `docs/data-model.md`)

**Never cut:** Sealed test split before tuning, SQL cross-claim & duplicate constraints, `EXPLAIN ANALYZE` query plans, Evidence Gate + rule citation verifier, fail-closed `needs_more_info` behaviour, `pytest` suite, and `AI_USAGE.md`.
