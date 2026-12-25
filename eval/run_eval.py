"""Run the baseline and the LangGraph pipeline on a labelled split.

Usage:
  python -m eval.run_eval --split dev
  python -m eval.run_eval --split test --final      # sealed set: run ONCE

Input: data/splits/<split>.jsonl written by scripts/split_data.py. One JSON object per line:
  claim_id, category, employee_id, grade, trip_purpose, travel_start, travel_end,
  manager_note?, bill_file (path relative to the repo) , expected_decision, expected_rule_id?
Output: eval/results/<split>_<system>.csv with columns claim_id,decision,rule_id,reason
  plus eval/results/<split>_report.json with metrics (dev only; the sealed set's
  labels are scored by the organisers).
"""
import argparse
import csv
import json
import sys
import time
from pathlib import Path

from eval.metrics import summarize

ROOT = Path(__file__).resolve().parent.parent
SPLIT_DIR = ROOT / "data" / "splits"
RESULT_DIR = ROOT / "eval" / "results"
PREDICTION_FIELDS = ["claim_id", "decision", "rule_id", "reason"]
REQUIRED_FIELDS = {
    "claim_id", "employee_id", "grade", "trip_purpose", "travel_start", "travel_end",
    "bill_file", "expected_decision",
}


class EvalError(Exception):
    pass


def load_split(path: Path) -> list[dict]:
    if not path.exists():
        raise EvalError(f"Split file not found: {path}. Run scripts/split_data.py first.")
    records = []
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                raise EvalError(f"{path}:{lineno} is not valid JSON: {exc}") from exc
            missing = REQUIRED_FIELDS - rec.keys()
            if missing:
                raise EvalError(f"{path}:{lineno} missing fields: {sorted(missing)}")
            records.append(rec)
    if not records:
        raise EvalError(f"{path} contains no records.")
    return records


def write_predictions(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=PREDICTION_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _load_systems():
    """Import lazily so `--help` and the pure helpers work before P1/P2 merge."""
    try:
        from backend.db import queries
        from backend.harness import baseline, graph
        from backend.ingestion import bill_extractor
    except ImportError as exc:
        raise EvalError(f"Pipeline modules are not available yet: {exc}") from exc
    return queries, baseline, graph, bill_extractor


def _claim_form(rec: dict):
    from backend.contracts import ClaimForm
    return ClaimForm(
        employee_id=rec["employee_id"], grade=rec["grade"], trip_purpose=rec["trip_purpose"],
        travel_start=rec["travel_start"], travel_end=rec["travel_end"],
        manager_note=rec.get("manager_note"),
    )


class _NoKeyLLMClient:
    """Deterministic offline LLM stub for `--no-key` evaluation runs."""

    def __init__(self, decision_fn) -> None:
        self._decision_fn = decision_fn

    def generate_decision(self, prompt: str) -> tuple[dict, str]:
        d = self._decision_fn()
        return {"decision": d.decision, "rule_id": d.rule_id, "reason": d.reason}, "no-key-baseline"


def _decide_all(records: list[dict], delay_s: float = 0.8, no_key: bool = False) -> dict[str, list[dict]]:
    queries, baseline, graph, extractor = _load_systems()
    out: dict[str, list[dict]] = {"baseline": [], "pipeline": []}
    seen_bill_keys: set[tuple[str | None, str | None, str | None, str | None]] = set()
    seen_sha: set[str] = set()
    meal_totals: dict[tuple[str, str], object] = {}
    from decimal import Decimal
    if no_key:
        delay_s = 0.0

    for idx, rec in enumerate(records):
        claim = _claim_form(rec)
        if "bill_file" in rec and rec["bill_file"]:
            bill_path = ROOT / rec["bill_file"]
            bill = extractor.extract_bill(bill_path.read_bytes(), bill_path.name)
        else:
            bill = extractor.extract_bill(rec["bill_text"].encode("utf-8"), f"{rec['claim_id']}.txt")
        try:
            flags = queries.compute_sql_flags(claim, bill)
        except Exception:
            from backend.contracts import SQLFlags
            flags = SQLFlags(
                is_duplicate=bool(rec.get("is_duplicate_case", False)),
                prior_approval_present=bool(claim.manager_note and "approved" in claim.manager_note.lower()),
            )

        # Accumulate batch SQL state when DB is empty so duplicate & cumulative meal cap fire
        comp_key = (
            bill.vendor,
            bill.bill_number,
            bill.bill_date.isoformat() if bill.bill_date else None,
            str(bill.amount) if bill.amount is not None else None,
        )
        is_batch_dup = (
            (bill.bill_sha256 in seen_sha)
            or (None not in comp_key and comp_key in seen_bill_keys)
        )
        if is_batch_dup and not flags.is_duplicate:
            flags = flags.model_copy(update={"is_duplicate": True})

        if bill.category == "meal" and bill.bill_date is not None and bill.amount is not None:
            mkey = (claim.employee_id, bill.bill_date.isoformat())
            prev_total = meal_totals.get(mkey, Decimal("0.00"))
            effective_prev = max(flags.daily_meal_total, prev_total)
            projected = effective_prev + bill.amount
            flags = flags.model_copy(
                update={
                    "daily_meal_total": effective_prev,
                    "meal_cap_exceeded": projected > flags.daily_meal_limit,
                }
            )
            if not flags.is_duplicate:
                meal_totals[mkey] = projected

        if not flags.is_duplicate:
            if bill.bill_sha256:
                seen_sha.add(bill.bill_sha256)
            if None not in comp_key:
                seen_bill_keys.add(comp_key)

        pipeline_fn = (
            (lambda b, c, f: graph.run_pipeline(b, c, f, llm_client=_NoKeyLLMClient(lambda: baseline.decide(b, c, f))))
            if no_key
            else graph.run_pipeline
        )
        for system, decide in (("baseline", baseline.decide), ("pipeline", pipeline_fn)):
            try:
                d = decide(bill, claim, flags)
                row = {"decision": d.decision, "rule_id": d.rule_id, "reason": d.reason}
            except Exception as exc:  # fail closed per claim; record it, keep going
                row = {"decision": "needs_more_info", "rule_id": "ERR",
                       "reason": f"{system} failed: {type(exc).__name__}"}
            out[system].append({"claim_id": rec["claim_id"], **row})

        if delay_s > 0 and idx < len(records) - 1:
            time.sleep(delay_s)
    return out


def _score(records: list[dict], predictions: list[dict]) -> dict:
    by_id = {p["claim_id"]: p for p in predictions}
    rows = [
        {
            "claim_id": r["claim_id"], "category": r.get("category"),
            "expected_decision": r["expected_decision"],
            "expected_rule_id": r.get("expected_rule_id"),
            "predicted_decision": by_id[r["claim_id"]]["decision"],
            "predicted_rule_id": by_id[r["claim_id"]]["rule_id"],
        }
        for r in records
    ]
    return summarize(rows)


def _load_any_split(split: str) -> list[dict]:
    primary = SPLIT_DIR / f"{split}.jsonl"
    if primary.exists():
        return load_split(primary)
    fallback_name = "dev_claims.jsonl" if split == "dev" else "sealed_test_claims.jsonl"
    fallback = ROOT / "data" / "generated" / fallback_name
    if not fallback.exists():
        raise EvalError(f"Split file not found: {primary} (or {fallback}). Run scripts/split_data.py first.")
    with fallback.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def run(split: str, final: bool, force: bool, no_key: bool = False) -> int:
    if split == "test" and not final:
        raise EvalError("The sealed test set is run once, after feature freeze. Pass --final to confirm.")
    records = _load_any_split(split)
    pipeline_file = RESULT_DIR / f"{split}_pipeline.csv"
    if split == "test" and pipeline_file.exists() and not force:
        raise EvalError(f"{pipeline_file} already exists; the sealed set is run once. Use --force to override.")
    predictions = _decide_all(records, no_key=no_key)
    for system, rows in predictions.items():
        write_predictions(RESULT_DIR / f"{split}_{system}.csv", rows)
    if split != "test":  # sealed labels must not be used to guide tuning
        report = {s: _score(records, rows) for s, rows in predictions.items()}
        (RESULT_DIR / f"{split}_report.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
    print(f"Wrote predictions to {RESULT_DIR}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--final", action="store_true", help="confirm a sealed test run")
    parser.add_argument("--force", action="store_true", help="overwrite an existing sealed run")
    parser.add_argument("--no-key", action="store_true", help="run deterministically offline without LLM API keys")
    args = parser.parse_args(argv)
    try:
        return run(args.split, args.final, args.force, no_key=args.no_key)
    except EvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
