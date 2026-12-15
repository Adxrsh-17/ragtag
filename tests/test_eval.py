"""Unit tests for the evaluation helpers (no DB or LLM needed)."""
import csv
import json

import pytest

from eval import error_analysis, run_eval
from eval.metrics import accuracy, breakdown, confusion, summarize, unsafe_approvals


def row(exp, pred, cat="meal", rule="R01", pred_rule="R01"):
    return {"expected_decision": exp, "predicted_decision": pred, "category": cat,
            "expected_rule_id": rule, "predicted_rule_id": pred_rule}


ROWS = [row("approve", "approve"), row("reject", "approve", rule="R02", pred_rule="R01"),
        row("reject", "reject", cat="cab", rule="R02", pred_rule="R02"),
        row("needs_more_info", "needs_more_info", cat="cab", rule="R05", pred_rule="R05")]


def test_accuracy_counts_matching_decisions():
    assert accuracy(ROWS) == 0.75


def test_accuracy_of_empty_set_is_zero():
    assert accuracy([]) == 0.0


def test_unsafe_approvals_counts_wrong_approvals_only():
    assert unsafe_approvals(ROWS) == 1


def test_confusion_matrix_places_counts():
    assert confusion(ROWS)["reject"]["approve"] == 1


def test_breakdown_groups_by_category():
    result = breakdown(ROWS, "category")
    assert result["meal"]["failures"] == 1
    assert result["cab"]["accuracy"] == 1.0


def test_summarize_includes_rule_accuracy():
    assert summarize(ROWS)["rule_accuracy"] == 0.75


def test_load_split_rejects_missing_file(tmp_path):
    with pytest.raises(run_eval.EvalError, match="not found"):
        run_eval.load_split(tmp_path / "nope.jsonl")


def test_load_split_rejects_record_missing_fields(tmp_path):
    p = tmp_path / "dev.jsonl"
    p.write_text(json.dumps({"claim_id": "c1"}) + "\n")
    with pytest.raises(run_eval.EvalError, match="missing fields"):
        run_eval.load_split(p)


def test_sealed_test_split_requires_final_flag():
    with pytest.raises(run_eval.EvalError, match="--final"):
        run_eval.run("test", final=False, force=False)


def test_write_predictions_uses_submission_columns(tmp_path):
    out = tmp_path / "p.csv"
    run_eval.write_predictions(out, [{"claim_id": "c1", "decision": "approve", "rule_id": "R01",
                                      "reason": "ok", "extra": "dropped"}])
    with out.open() as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["claim_id", "decision", "rule_id", "reason"]
        assert next(reader)["decision"] == "approve"


def test_error_analysis_renders_misclassified_claims(tmp_path):
    records = [{"claim_id": "c1", "category": "meal", "expected_decision": "reject", "expected_rule_id": "R02"}]
    preds = tmp_path / "preds.csv"
    preds.write_text("claim_id,decision,rule_id,reason\nc1,approve,R01,looks fine\n")
    rows = error_analysis.join_rows(records, preds)
    report = error_analysis.render("pipeline", rows)
    assert "| c1 |" in report
    assert "Unsafe approvals (approved but should not be): 1" in report


def test_error_analysis_errors_on_missing_prediction(tmp_path):
    preds = tmp_path / "preds.csv"
    preds.write_text("claim_id,decision,rule_id,reason\n")
    with pytest.raises(run_eval.EvalError, match="no prediction"):
        error_analysis.join_rows([{"claim_id": "c9", "expected_decision": "approve"}], preds)
