"""Pure scoring helpers shared by run_eval.py and error_analysis.py."""
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping

DECISIONS = ("approve", "reject", "needs_more_info")


def accuracy(rows: Iterable[Mapping]) -> float:
    rows = list(rows)
    if not rows:
        return 0.0
    hits = sum(1 for r in rows if r["predicted_decision"] == r["expected_decision"])
    return hits / len(rows)


def rule_accuracy(rows: Iterable[Mapping]) -> float:
    """Share of rows with a labelled rule where the cited rule_id matches."""
    labelled = [r for r in rows if r.get("expected_rule_id")]
    if not labelled:
        return 0.0
    return sum(1 for r in labelled if r.get("predicted_rule_id") == r["expected_rule_id"]) / len(labelled)


def confusion(rows: Iterable[Mapping]) -> dict[str, dict[str, int]]:
    matrix = {e: {p: 0 for p in DECISIONS} for e in DECISIONS}
    for r in rows:
        exp, pred = r["expected_decision"], r["predicted_decision"]
        if exp in matrix and pred in matrix[exp]:
            matrix[exp][pred] += 1
    return matrix


def breakdown(rows: Iterable[Mapping], key: str) -> dict[str, dict[str, float]]:
    """Accuracy and failure count grouped by a field (category or expected_rule_id)."""
    groups: dict[str, list[Mapping]] = defaultdict(list)
    for r in rows:
        groups[str(r.get(key) or "unknown")].append(r)
    return {
        name: {
            "n": len(items),
            "accuracy": accuracy(items),
            "failures": sum(1 for i in items if i["predicted_decision"] != i["expected_decision"]),
        }
        for name, items in sorted(groups.items())
    }


def unsafe_approvals(rows: Iterable[Mapping]) -> int:
    """Approved claims that should have been rejected or held: the costly error."""
    return sum(
        1 for r in rows
        if r["predicted_decision"] == "approve" and r["expected_decision"] != "approve"
    )


def summarize(rows: list[Mapping]) -> dict:
    return {
        "n": len(rows),
        "accuracy": accuracy(rows),
        "rule_accuracy": rule_accuracy(rows),
        "unsafe_approvals": unsafe_approvals(rows),
        "predicted_counts": dict(Counter(r["predicted_decision"] for r in rows)),
    }
