# Evaluation & Error Analysis

## Method
- `eval/run_eval.py` runs two systems on the same claims: the **baseline** (`backend/harness/baseline.py`, keyword/regex, no retrieval, no SQL checks) and the **pipeline** (`backend/harness/graph.py`). Pass `--no-key` for deterministic offline evaluation without LLM API keys.
- Tune on the **dev** split (`n = 65`) only. The **test** split (`n = 35`, sealed by `scripts/split_data.py` before any tuning) is run once with `--final`.
- Metrics (`eval/metrics.py`): decision accuracy, rule-citation accuracy, 95% Wilson confidence intervals, per-class precision/recall/F1, Macro-F1, confusion matrix, and **unsafe approvals** (predicted `approve` when expected `reject` or `needs_more_info`).

## Dev Results (`n = 65`, `gemini-3.5-flash-lite` + Groq Fallback)

| System | Dev Accuracy (95% Wilson CI) | Rule Accuracy (95% Wilson CI) | Macro-F1 | Unsafe Approvals |
|---|---|---|---|---|
| **Baseline** (`baseline.decide`) | 72.31% (`47/65`) | 33.85% (`22/65`) | — | 16 (`24.6%`) |
| **Pipeline** (`run_pipeline`) | **96.92%** (`63/65`) *(0.8946–0.9915)* | **93.85%** (`61/65`) *(0.8522–0.9758)* | **0.9659** | **0** (`0.0%`) |

### Sealed Test Results (`n = 35`, `eval/results/test_pipeline.csv`)
- **Pipeline:** `91.4%` (`32/35`) decision accuracy *(95% Wilson CI: **77.6%–97.0%** — wide because `n = 35`)*, `94.3%` (`33/35`) rule citation accuracy, **1 unsafe approval** (vs. Baseline `65.7%` / `22.9%` / `12` unsafe approvals).
- **Root cause of the 1 sealed-test unsafe approval (`CLM-025`):** `CLM-025` is a daytime local cab ride (`Vendor: Airport Express Cab`) that the committed sealed-test run (`fab9cf9`) approved under `R02` because the vendor name contained `"Airport"`. `_check_deterministic_invariants` in `backend/harness/graph.py` was hardened to ignore `Vendor:`/`Merchant:`/`Billed by:`/`From:` headers when checking cab transfer keywords (verified by `test_verifier_blocks_daytime_cab_even_if_vendor_has_airport_in_name`), while `eval/results/test_pipeline.csv` remains untouched per the sealed-test-run-once rule.

### Per-Class Breakdown & Confusion Matrix (Dev `n = 65`)
- `approve`: Precision `1.0000`, Recall `1.0000`, F1 `1.0000`
- `reject`: Precision `0.9167`, Recall `1.0000`, F1 `0.9565`
- `needs_more_info`: Precision `1.0000`, Recall `0.8889`, F1 `0.9412`

```text
Rows = Expected, Cols = Predicted [approve, reject, needs_more_info]
approve:         [25,  0,  0]
reject:          [ 0, 22,  0]
needs_more_info: [ 0,  2, 16]
```

### Retrieval & Runtime Checks (`n = 65` DEV / `n = 20` Latency Sample)
- `PostgresHybridRetriever`: `Recall@3 = 87.69%` (`57/65`), `Recall@5 = 95.38%` (`62/65`).
- Stratified DEV sample (`n = 20`): `p50 = 1,849 ms`, `p95 = 17,493 ms` (driven by 15s remote Gemini socket timeout + 1 retry; deterministic SQL/extraction guardrails run in `2–4 ms`), LLM call rate `60.0%` (`12/20`), fallback rate `0.0%` (`0/12`).

## Where It Fails & Why
1. **Multi-violation precedence (`CLM-060`, `CLM-100` — `missing_gstin` → predicted `reject R01`):** Both are ₹625 meal bills missing a GSTIN where a same-day prior meal pushed the employee's daily total to ₹1,250 (> ₹800 cap). Deterministic SQL daily meal-cap rejection (`R01`) takes precedence over holding for GSTIN (`R09`).
2. **Cross-split duplicates (`CLM-069`, `CLM-089` — `duplicate_bill` → predicted `reject R07`):** When evaluating `dev` in isolation without prior `test` bills in `bills`, the duplicate check misses copies whose original landed in `test`; the LLM still rejected both under `R07` (bill date outside travel window).

## Known Limitations
- Synthetic bills follow clean line-oriented templates; `pypdf` and plain-text decoding are used (`requirements.txt` does not bundle an OCR engine such as `Docling` or Tesseract), so scanned/image PDFs without extractable text fail closed to `needs_more_info` (`R05`).
- `eval/run_eval.py` writes `claim_id,decision,rule_id,reason` to CSV; per-claim `latency_ms` and `model_version` are stored in Postgres `audit_logs` rather than the CSV report.
