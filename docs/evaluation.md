# Evaluation

## Method
- `eval/run_eval.py` runs two systems on the same claims: the **baseline** (`backend/harness/baseline.py`, keyword/regex, no retrieval, no SQL checks) and the **pipeline** (`backend/harness/graph.py`).
- Tune on the **dev** split only. The **test** split (≥30 claims, sealed by `scripts/split_data.py` before any tuning) is run once with `--final`; the runner refuses a second run without `--force` and prints no scores for it.
- Metrics (`eval/metrics.py`): decision accuracy, rule-citation accuracy (claims with a labelled rule), confusion matrix, **unsafe approvals** (approved when the label was reject or needs_more_info), and accuracy by category and by rule.

## Results
_Not yet run._ Fill this in from `python -m eval.run_eval --split dev` and
`python -m eval.error_analysis --split dev --system pipeline`. Do not edit numbers by hand.

| System | Dev accuracy | Rule accuracy | Unsafe approvals |
|---|---|---|---|
| Baseline | | | |
| Pipeline | | | |

## Where it fails and why
_Write this from the error-analysis output after the dev run: per-category and per-rule failures, with a cause for each cluster._

## Known limits of this evaluation
- Dev set is small (about 70 claims), so a single claim moves accuracy by more than 1 point.
- Labels come from synthetic data written by us, so they reflect our reading of the policy.
- The sealed predictions file format must match the organiser template; verify column names before submission.
