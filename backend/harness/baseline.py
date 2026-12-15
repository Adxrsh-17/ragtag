"""Simple deterministic baseline for Track A metric comparison.

Intentionally omits cross-claim SQL checks, hybrid RAG, and LLM reasoning
so evaluation reports can quantify improvement over a naive baseline.
"""

from __future__ import annotations

from decimal import Decimal

from backend.contracts import ClaimDecision, ClaimForm, ExtractedBill


def evaluate_baseline(claim: ClaimForm, bill: ExtractedBill) -> ClaimDecision:
    """Naive single-bill threshold baseline (no SQL cross-claim or RAG)."""
    if bill.amount is None or bill.vendor is None:
        return ClaimDecision(
            claim_id=claim.claim_id,
            decision="needs_more_info",
            rule_id="R05",
            reason="Baseline: missing amount or vendor on bill.",
            model_version="baseline-regex-v1",
        )

    if bill.category == "meal" and bill.amount > Decimal("800"):
        return ClaimDecision(
            claim_id=claim.claim_id,
            decision="reject",
            rule_id="R01",
            reason="Baseline: single meal bill exceeds ₹800.",
            model_version="baseline-regex-v1",
        )

    if bill.category == "hotel" and bill.amount > Decimal("4000"):
        return ClaimDecision(
            claim_id=claim.claim_id,
            decision="needs_more_info",
            rule_id="R03",
            reason="Baseline: hotel bill exceeds ₹4,000.",
            model_version="baseline-regex-v1",
        )

    return ClaimDecision(
        claim_id=claim.claim_id,
        decision="approve",
        rule_id="R00",
        reason="Baseline: passed simple amount threshold.",
        model_version="baseline-regex-v1",
    )


def decide(
    bill: ExtractedBill,
    claim: ClaimForm,
    flags: object | None = None,
) -> ClaimDecision:
    """Adapter signature expected by `eval.run_eval`."""
    return evaluate_baseline(claim, bill)
