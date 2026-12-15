"""Failure breakdown by category and rule, as Markdown for docs/evaluation.md.

Usage:
  python -m eval.error_analysis --split dev --system pipeline
Needs data/splits/dev.jsonl (labels) and eval/results/dev_<system>.csv (predictions).
Only the dev split can be analysed: sealed-test labels are not used for tuning.
"""
import argparse
import csv
import sys
from pathlib import Path

from eval.metrics import DECISIONS, breakdown, confusion, summarize
from eval.run_eval import RESULT_DIR, SPLIT_DIR, EvalError, load_split


def join_rows(records: list[dict], predictions_path: Path) -> list[dict]:
    if not predictions_path.exists():
        raise EvalError(f"No predictions at {predictions_path}. Run eval.run_eval first.")
    with predictions_path.open(encoding="utf-8") as fh:
        preds = {row["claim_id"]: row for row in csv.DictReader(fh)}
    rows = []
    for rec in records:
        pred = preds.get(rec["claim_id"])
        if pred is None:
            raise EvalError(f"claim_id {rec['claim_id']} has no prediction.")
        rows.append({
            "claim_id": rec["claim_id"], "category": rec.get("category"),
            "expected_decision": rec["expected_decision"],
            "expected_rule_id": rec.get("expected_rule_id"),
            "predicted_decision": pred["decision"], "predicted_rule_id": pred["rule_id"],
            "reason": pred.get("reason", ""),
        })
    return rows


def _table(title: str, data: dict[str, dict]) -> list[str]:
    lines = [f"### {title}", "", "| Group | n | Accuracy | Failures |", "|---|---|---|---|"]
    lines += [f"| {k} | {v['n']} | {v['accuracy']:.0%} | {v['failures']} |" for k, v in data.items()]
    return lines + [""]


def render(system: str, rows: list[dict]) -> str:
    s = summarize(rows)
    lines = [
        f"## Error analysis: {system}", "",
        f"- Claims: {s['n']}", f"- Decision accuracy: {s['accuracy']:.1%}",
        f"- Rule-citation accuracy: {s['rule_accuracy']:.1%}",
        f"- Unsafe approvals (approved but should not be): {s['unsafe_approvals']}", "",
        "### Confusion matrix (rows = expected, columns = predicted)", "",
        "| expected \\ predicted | " + " | ".join(DECISIONS) + " |",
        "|---|" + "---|" * len(DECISIONS),
    ]
    matrix = confusion(rows)
    lines += [f"| {e} | " + " | ".join(str(matrix[e][p]) for p in DECISIONS) + " |" for e in DECISIONS]
    lines.append("")
    lines += _table("By category", breakdown(rows, "category"))
    lines += _table("By expected rule", breakdown(rows, "expected_rule_id"))
    misses = [r for r in rows if r["predicted_decision"] != r["expected_decision"]]
    lines += ["### Misclassified claims", "", "| claim | expected | predicted | cited rule | reason |", "|---|---|---|---|---|"]
    lines += [
        f"| {m['claim_id']} | {m['expected_decision']} ({m['expected_rule_id'] or '-'}) | "
        f"{m['predicted_decision']} | {m['predicted_rule_id']} | {m['reason'][:80]} |"
        for m in misses
    ] or ["| none | | | | |"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--split", choices=["dev"], default="dev")
    parser.add_argument("--system", choices=["baseline", "pipeline"], default="pipeline")
    args = parser.parse_args(argv)
    try:
        records = load_split(SPLIT_DIR / f"{args.split}.jsonl")
        rows = join_rows(records, RESULT_DIR / f"{args.split}_{args.system}.csv")
    except EvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(render(args.system, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
