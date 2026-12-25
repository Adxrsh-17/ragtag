# API Reference

Base URL: `http://localhost:8000`. Interactive OpenAPI docs: `/docs`.

All errors share one shape and never include a stack trace:

```json
{"error": "file_too_large", "message": "File exceeds the 5242880-byte limit."}
```

| Endpoint | Purpose |
|---|---|
| `GET /health` | `200` when Postgres is reachable and a policy is active, else `503`. |
| `GET /version` | Git commit SHA and the configured model name. |
| `POST /policy/ingest` | Upload a policy file; ingest and activate it as a new version. |
| `POST /claims/evaluate` | Upload a bill plus claim form; returns a decision. |
| `GET /claims/{id}` | Claim, extracted bill, decision and audit record. |

## `GET /health`
`200 {"status":"ok","database":true,"active_policy":true,"detail":null}`
`503 {"status":"unavailable","database":false,"active_policy":false,"detail":"database unreachable"}`

## `GET /version`
`200 {"git_sha":"<sha or 'unknown'>","model_version":"<MODEL_NAME>"}`
The SHA comes from the `GIT_SHA` env var (set as a build arg in Docker) or `git rev-parse HEAD`.

## `POST /policy/ingest`
Requires `X-Admin-Key` header matching `ADMIN_API_KEY` (returns `401 admin_key_required` if missing, invalid, or unset).
`multipart/form-data` with `file` (`.md`, `.txt` or `.pdf`, within `MAX_BILL_BYTES`).
`201 {"policy_version":2,"sha256":"…","rule_count":17,"activated":true}`

## `POST /claims/evaluate`
`multipart/form-data`:

| Field | Type | Notes |
|---|---|---|
| `employee_id`, `grade`, `trip_purpose` | text | required, non-blank |
| `travel_start`, `travel_end` | date `YYYY-MM-DD` | `travel_end` must not precede `travel_start` |
| `manager_note` | text | optional; treated as untrusted data |
| `bill` | file | `.pdf`, `.txt`, `.png`, `.jpg`, `.jpeg`; default max 5 MiB |

`200`:
```json
{"claim_id":1,"audit_id":7,"decision":"approve","rule_id":"R03",
 "reason":"Within the daily meal cap.","policy_version":2}
```
`decision` is one of `approve`, `reject`, `needs_more_info`.

## `GET /claims/{id}`
`200` with `claim_id`, `claim`, `bill`, `decision`, `audit`. `404 claim_not_found` if absent.

## Error codes

| Status | `error` | Cause |
|---|---|---|
| 413 | `file_too_large` | Upload over `MAX_BILL_BYTES` |
| 415 | `unsupported_file_type` | Extension not allowed |
| 422 | `file_missing`, `file_empty`, `file_corrupt` | No file, blank file, or bytes that do not match the extension (e.g. a `.pdf` without a `%PDF-` header) |
| 422 | `invalid_request`, `invalid_claim` | Missing or malformed form fields, inverted dates |
| 422 | `unreadable_document` | The extractor could not parse the bill |
| 404 | `claim_not_found` | Unknown claim id |
| 503 | `service_unavailable`, `pipeline_error` | Database, pipeline or verifier failed. **No decision is returned** (fail closed). |
