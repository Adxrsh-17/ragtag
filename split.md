# Track A — 3-Person Remote Work Split & Execution Guide

This document is the **sole working guide** for 3 people working remotely on separate laptops for **Track A: Expense Claim Checker** ([TRACK_A_PLAN.md](./TRACK_A_PLAN.md)).  
File ownership is strictly separated so Pull Requests merge into `main` cleanly, while ensuring every member has regular commits from their own GitHub account and owns their code for the face-to-face round.

---

## 1. Shared Contracts First (10:15 – 10:45)

Before writing feature code, agree on **two small shared files** and merge them to `main` first:
1. **`backend/contracts.py`** — Pydantic schemas (`ExtractedBill`, `SQLFlags`, `ClaimDecision`, `EvalRecord`) so all 3 laptops code against identical data shapes.
2. **`.env.example` & `requirements.txt`** — Pinned packages and environment variable names (`DATABASE_URL`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `MODEL_NAME`).

> **Rule:** Once `contracts.py` is merged at 10:45, do not rename fields without posting in the group chat and merging a small PR first.

---

## 2. Role-by-Role Ownership & Implementation Insights

### Person 1 — Data Layer, Policy & Synthetic Data
- **Branch:** `feat/data-and-sql`
- **Owns exclusively:**
  - `data/policy.md`, `data/sample/`
  - `backend/db/schema.sql`, `backend/db/indexes.sql`, `backend/db/partition_demo.sql`, `backend/db/queries.py`
  - `scripts/generate_data.py`, `scripts/split_data.py`, `scripts/load_db.py`
  - `DATA.md`, `docs/data-model.md`
- **Do NOT touch:** `backend/api/`, `backend/ingestion/`, `backend/retrieval/`, `backend/harness/`, `eval/`.

#### Implementation Insights
- **Policy (`data/policy.md`):** Write a crisp 2-page policy with numbered rules (`R01`–`R15+`) covering meals (e.g. ₹800/day cap), cabs (after 9 PM or airport), hotels (> ₹4,000/night needs prior approval), train travel, missing/unclear bills (`needs_more_info`), and duplicates (`reject`). Keep formatting clean so kickoff's 2–3 new rules append easily.
- **Realistic Messy Data (`scripts/generate_data.py`):** Generate ~100 synthetic claims (bill text/PDFs + claim form: `employee_id`, `grade`, `trip_purpose`, `travel_dates`). Deliberately include messy cases: missing GST, unclear totals, duplicate bills, and same-day multiple meal bills exceeding ₹800. Generate **50,000 `claims_history` rows** with a fixed random seed.
- **Seal Test Set Early (`scripts/split_data.py`):** Split off **≥30 sealed test claims** with a fixed seed and commit `split_data.py` + seed **before any tuning** (judges check git commit timestamps for leakage).
- **SQL Enforcement (`backend/db/queries.py`):**
  - **Cross-claim daily meal cap:** Compute in SQL using `SUM(amount) OVER (PARTITION BY employee_id, bill_date)` — never loop in Python.
  - **Duplicate blocking:** Enforce via `CREATE UNIQUE INDEX idx_bills_no_duplicate ON bills (vendor, bill_number, bill_date, amount) WHERE ...` and handle conflicts explicitly.
  - **ACID Commit:** Write `decisions` and `audit_logs` inside a single DB transaction.
- **Query-Plan Evidence (`docs/data-model.md`):** Run `EXPLAIN ANALYZE` on the 50,000-row `claims_history` table **before and after** adding `idx_hist_emp_date` and `idx_hist_dup`. Save both plans in `docs/data-model.md`. Remove any index not used by a real query.
- **Done Checklist:**
  - [ ] `schema.sql` + `load_db.py` run cleanly from scratch.
  - [ ] `split_data.py` committed before any model/prompt tuning.
  - [ ] `EXPLAIN ANALYZE` before/after plans documented in `docs/data-model.md`.
  - [ ] `DATA.md` documents generation method, size, fields, known gaps, and split logic.

---

### Person 2 — Extraction, Hybrid RAG & LangGraph Harness
- **Branch:** `feat/rag-and-harness`
- **Owns exclusively:**
  - `backend/ingestion/` (Docling + OCR bill extractor, policy parser/embedder)
  - `backend/retrieval/` (`pgvector` HNSW + Postgres FTS + RRF + optional reranker)
  - `backend/harness/` (`baseline.py`, `graph.py`, `llm.py`)
  - `tests/test_rules.py`, `docs/architecture.md`
- **Do NOT touch:** `backend/api/`, `backend/db/schema.sql`, `scripts/`, `eval/`, `docker-compose.yml`.

#### Implementation Insights
- **Bill Extraction (`backend/ingestion/`):** Use **Docling** (with OCR fallback for scanned/image PDFs) + structured extraction into `ExtractedBill` (`vendor`, `bill_number`, `bill_date`, `amount`, `category`, `gst_number`, `raw_extracted`). If a field is missing or unreadable, leave it `None` and record it in `missing_fields` — never guess or crash.
- **Simple Baseline (`backend/harness/baseline.py`):** Build a fast, deterministic keyword/regex baseline (no RAG, no cross-claim SQL). Judges score your pipeline's improvement *over this baseline*.
- **Hybrid Policy Retrieval (`backend/retrieval/`):**
  - Filter strictly to active policy rules (`WHERE is_active = true`).
  - Combine **`pgvector` HNSW cosine** + **Postgres FTS (`tsvector` + GIN)** using **Reciprocal Rank Fusion (RRF)**. Only add `bge-reranker-v2-m3` if memory and latency stay comfortable.
- **LangGraph Harness (`backend/harness/graph.py` & `llm.py`):**
  - Use `StateGraph` with `PostgresSaver` checkpointer: `EvidenceGate -> GenerateDecision -> VerifyCitation -> Repair (max 1) -> FailClosed (needs_more_info)`.
  - Pass SQL flags (duplicate conflict, daily meal total) as hard facts into `EvidenceGate`.
  - **LLM & Fallback (`llm.py`):** Hosted **Gemini** (primary) + **Groq** (fallback) with 1 retry/backoff on timeout or rate limit.
  - **Prompt-Injection Defense:** Wrap all bill/claim text strictly as untrusted data; give the model zero action tools.
  - **Deterministic Verifier:** Confirm `rule_id` exists in active `policy_rules` and missing-field bills map to `needs_more_info`. If repair fails once, fail-closed to `needs_more_info`.
- **Unit Tests (`tests/test_rules.py`):** Write at least 1 test per policy rule and edge case (missing GST, duplicate bill, daily meal cap exceeded, invented `rule_id` blocked, prompt injection ignored).
- **Done Checklist:**
  - [ ] Baseline and LangGraph pipeline both return `ClaimDecision` matching `contracts.py`.
  - [ ] Fail-closed behaviour verified when LLM fails or rule evidence is weak.
  - [ ] `pytest tests/test_rules.py` passes cleanly.
  - [ ] `docs/architecture.md` matches the actual implemented graph and retrieval flow.

---

### Person 3 — FastAPI, Docker, Evaluation & Docs
- **Branch:** `feat/api-eval-infra`
- **Owns exclusively:**
  - `docker-compose.yml`, `Dockerfile`, `.env.example`, `requirements.txt`
  - `backend/api/` (`main.py`, routes, validation)
  - `eval/run_eval.py`, `eval/error_analysis.py`
  - `tests/test_api.py`
  - `docs/api-reference.md`, `docs/evaluation.md`, `docs/runbook.md`, `README.md`
- **Do NOT touch:** `backend/db/queries.py`, `backend/ingestion/`, `backend/retrieval/`, `backend/harness/`, `scripts/`.

#### Implementation Insights
- **Docker & Environment (`docker-compose.yml`):** Use `pgvector/pgvector:pg16` with a healthcheck + FastAPI app service. Ensure a fresh clone runs with one command (`docker compose up --build`). Keep `.env` out of git; commit `.env.example` with all required keys.
- **FastAPI Endpoints (`backend/api/`):**
  - `POST /policy/ingest` — triggers policy ingestion & atomic activation.
  - `POST /claims/evaluate` — runs Extract -> SQL Pre-checks -> LangGraph Harness -> ACID Save.
  - `GET /claims/{id}` — returns claim, extracted bill, decision, and audit log.
  - `GET /health` — checks Postgres connectivity and active policy (returns `503` if down).
  - `GET /version` — returns current git commit `SHA` and `model_version`.
  - Validate all inputs with Pydantic; return clean `4xx` errors on corrupt/unsupported files (never 500 stack traces).
- **Evaluation & Predictions (`eval/run_eval.py`, `eval/error_analysis.py`):**
  - Run both **baseline** and **LangGraph pipeline** on the **dev set** during tuning.
  - Run **once** on the **sealed test set** after feature freeze to generate the predictions file in the exact submission template format.
  - Generate failure breakdown by category and rule in `docs/evaluation.md` (honest account of where it fails and why).
- **Smoke Tests & Docs (`tests/test_api.py`, `README.md`, `docs/`):**
  - `test_api.py` tests `/health`, `/version`, and `/claims/evaluate` end-to-end.
  - Verify every endpoint, command, and metric in `README.md` and `docs/` matches the actual code (judges mark down docs describing things not in the repo).
- **Done Checklist:**
  - [ ] `docker compose up --build` starts Postgres + FastAPI cleanly.
  - [ ] `pytest` runs all unit + API smoke tests in one command.
  - [ ] Predictions file for sealed test set committed in exact template format.
  - [ ] `README.md` + `docs/` match the codebase 100%.

---

### Shared File (Append-Only)
- **`AI_USAGE.md`**: Each person adds **1 concrete AI mistake** they caught during the day under their own heading (total = 3), plus the AI tools/agents used.

---

## 3. Remote Sync & PR Merge Schedule (10:15 – 18:00)

Merge small, working PRs at these 4 checkpoints and have everyone run `git pull origin main` right after:

| Checkpoint | Who Merges to `main` | What Gets Merged | Purpose |
|---|---|---|---|
| **10:45 — Sync 1** *(Foundation)* | **P3** then **P1** | `docker-compose.yml`, `.env.example`, `requirements.txt`, `contracts.py`, `schema.sql`, `policy.md` | Everyone boots the exact same Postgres+pgvector container and imports `contracts.py`. |
| **12:00 — Sync 2** *(Sealed Data)* | **P1** | `generate_data.py`, `split_data.py` (**seals ≥30 test claims!**), `load_db.py`, `queries.py` | Locks test split in Git history before tuning; P2 & P3 test against real DB rows. |
| **14:30 — Sync 3** *(Core Pipeline)* | **P2** then **P1** | **P2:** `ingestion/`, `retrieval/`, `harness/`. **P1:** kickoff twist rules + `EXPLAIN ANALYZE` plans. | P3 wires `/claims/evaluate` to the real pipeline and runs dev-set evaluation. |
| **16:30 — Sync 4** *(Feature Freeze)* | **P3**, **P2**, **P1** | **P3:** API + `eval/` + sealed predictions + `README.md`. **P2:** `test_rules.py` + `architecture.md`. **P1:** `DATA.md` + `data-model.md`. | Leaves 45 minutes for integration fixes, `AI_USAGE.md`, and fresh-clone testing. |
| **17:15 – 18:00** *(Freeze Check)* | **All 3** | Fresh `git clone` -> `docker compose up --build` -> `pytest` -> verify predictions file -> final push before **18:00**. | Guarantees a clean, reproducible repo for judges. |

---

## 4. Git & PR Rules for Remote Work

1. **Never push directly to `main`** after 10:45 — always use feature branches and Pull Requests.
2. **Sync `main` before every PR:**
   ```bash
   git checkout main
   git pull origin main
   git checkout <your-branch>
   git merge main
   ```
3. **Commit from your own GitHub account** (`git config user.name` / `user.email` verified on all 3 laptops at 10:15).
4. **Never commit secrets or large generated files:** `.env` and large generated CSV/PDF dumps stay in `.gitignore`; `scripts/generate_data.py` recreates them.
5. **Fast PR review:** A teammate skims the diff (30 seconds) to confirm tests pass and no out-of-scope files were edited, then merges.
