# Expense Claim Checker (Track A)

Checks an expense bill against a numbered reimbursement policy and returns
`approve`, `reject` or `needs_more_info` with a cited rule ID and a one-line reason.
When evidence is weak or a dependency fails, it returns `needs_more_info` or a 503. It never returns an unverified approval.

## Run
```bash
cp .env.example .env     # add GEMINI_API_KEY and GROQ_API_KEY
docker compose up --build
```
API at http://localhost:8000, OpenAPI docs at http://localhost:8000/docs.

```bash
curl localhost:8000/health
curl localhost:8000/version
curl -X POST localhost:8000/policy/ingest -F file=@data/policy.md
curl -X POST localhost:8000/claims/evaluate \
  -F employee_id=E101 -F grade=G4 -F trip_purpose="Client visit" \
  -F travel_start=2025-03-03 -F travel_end=2025-03-05 \
  -F bill=@path/to/bill.pdf
```

## Test and evaluate
```bash
pytest
python -m eval.run_eval --split dev
```
See [docs/runbook.md](docs/runbook.md) and [docs/evaluation.md](docs/evaluation.md).

## Layout
| Path | Contents |
|---|---|
| `backend/api/` | FastAPI app, upload validation, service seam |
| `backend/contracts.py` | Shared Pydantic models |
| `backend/db/`, `scripts/`, `data/` | Schema, SQL checks, synthetic data, policy |
| `backend/ingestion/`, `backend/retrieval/`, `backend/harness/` | Extraction, hybrid retrieval, decision graph |
| `eval/` | Baseline vs pipeline evaluation and error analysis |
| `docs/` | API reference, runbook, evaluation, architecture, data model |

Further reading: [API reference](docs/api-reference.md), [AI usage](AI_USAGE.md).
