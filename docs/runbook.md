# Runbook

## Start everything
```bash
cp .env.example .env        # add GEMINI_API_KEY / GROQ_API_KEY
docker compose up --build
curl localhost:8000/health
```
Postgres (`pgvector/pgvector:pg16`) runs `backend/db/schema.sql` then `backend/db/indexes.sql`
on first boot only. To re-run them: `docker compose down -v && docker compose up --build`.

## Tests
```bash
pip install -r requirements.txt
pytest                      # unit + API smoke tests; no DB or LLM needed for tests/test_api.py and tests/test_eval.py
```

## Evaluate
```bash
python -m eval.run_eval --split dev                 # baseline + pipeline, prints metrics
python -m eval.run_eval --split dev --no-key        # deterministic offline eval without LLM API keys
python -m eval.error_analysis --split dev --system pipeline
python -m eval.run_eval --split test --final        # sealed set, once, after feature freeze
```
Both need the DB loaded (`scripts/load_db.py`) and `data/splits/{dev,test}.jsonl` from
`scripts/split_data.py`. Predictions land in `eval/results/<split>_<system>.csv`
(`claim_id,decision,rule_id,reason`).

## Integration contract with P1 and P2
`backend/api/services.py` imports these lazily. Until they exist, `/health` returns 503 and
`/claims/evaluate` returns 503 (no decision).

| Owner | Function |
|---|---|
| P2 | `backend.ingestion.bill_extractor.extract_bill(content, filename) -> ExtractedBill` (raise `ValueError` if unreadable) |
| P2 | `backend.ingestion.policy_ingest.ingest_policy(content, filename) -> dict` with `policy_version, sha256, rule_count, activated` |
| P2 | `backend.harness.graph.run_pipeline(bill, claim, flags) -> ClaimDecision` |
| P2 | `backend.harness.baseline.decide(bill, claim, flags) -> ClaimDecision` (used by eval) |
| P1 | `backend.db.queries.compute_sql_flags(claim, bill) -> SQLFlags` |
| P1 | `backend.db.queries.save_evaluation(claim, bill, flags, decision, latency_ms) -> (claim_id, audit_id)` (one transaction) |
| P1 | `backend.db.queries.get_claim_detail(claim_id) -> dict \| None` |
| P1 | `backend.db.queries.check_health() -> (database_ok, active_policy)` |
| P1 | `backend.db.queries.active_policy_version() -> int \| None` |

## Troubleshooting
- `/health` 503, `database unreachable`: `docker compose ps`; check `DATABASE_URL`.
- `/health` 503, `no active policy`: `POST /policy/ingest` with `data/policy.md`.
- `/claims/evaluate` 503: see API logs (`docker compose logs api`); a module in the table above is missing or the DB/LLM failed.
