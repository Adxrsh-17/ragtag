"""Bounded verification harness (LangGraph StateGraph when installed, identical state machine otherwise).

Pipeline:
  1. EvidenceGate: evaluate hard SQL flags (duplicate, daily meal cap) & missing fields.
  2. Retrieve: hybrid search over active policy_rules.
  3. GenerateDecision: LLM decision (Gemini -> Groq fallback).
  4. VerifyCitation: confirm rule_id exists in retrieved/active rules and decision is valid.
  5. RepairOnce -> FailClosed: max 1 repair pass, then fail-closed to `needs_more_info`.
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Protocol, TypedDict, cast

from backend.contracts import ClaimDecision, ClaimForm, ExtractedBill, PolicyRule, SQLFlags
from backend.harness.llm import LLMClient, LLMUnavailableError, build_decision_prompt
from backend.ingestion.bill_extractor import sanitize_untrusted_text


class RuleRetriever(Protocol):
    def search(self, query: str, category: str | None = None, top_k: int = 5) -> list[PolicyRule]: ...


def create_postgres_checkpointer(database_url: str) -> Any:
    """Create and set up a LangGraph `PostgresSaver` checkpointer for production runs."""
    from langgraph.checkpoint.postgres import PostgresSaver  # type: ignore

    cm = PostgresSaver.from_conn_string(database_url)
    checkpointer = cm.__enter__()
    checkpointer.setup()
    return checkpointer, cm


class HarnessState(TypedDict, total=False):
    claim: ClaimForm
    bill: ExtractedBill
    sql_flags: SQLFlags
    rules: list[PolicyRule]
    draft: dict[str, Any]
    model_used: str
    verified: bool
    repair_count: int
    repair_feedback: str | None
    final_decision: ClaimDecision


class ClaimHarness:
    """Fail-closed claim evaluation harness with deterministic guardrails."""

    def __init__(
        self,
        retriever: RuleRetriever,
        llm_client: LLMClient | None = None,
        active_rule_ids: set[str] | None = None,
        checkpointer: Any | None = None,
        duplicate_rule_id: str = "R06",
        missing_info_rule_id: str = "R05",
        meal_cap_rule_id: str = "R01",
        hotel_approval_rule_id: str = "R03",
    ) -> None:
        self.retriever = retriever
        self.llm_client = llm_client or LLMClient()
        self.active_rule_ids = active_rule_ids
        self.checkpointer = checkpointer
        self.duplicate_rule_id = duplicate_rule_id
        self.missing_info_rule_id = missing_info_rule_id
        self.meal_cap_rule_id = meal_cap_rule_id
        self.hotel_approval_rule_id = hotel_approval_rule_id
        self._compiled_graph = self._try_build_langgraph()

    def _try_build_langgraph(self) -> Any | None:
        """Build a LangGraph StateGraph (with optional PostgresSaver) if `langgraph` is installed."""
        try:
            from langgraph.graph import END, StateGraph  # type: ignore
        except ImportError:
            return None

        builder = StateGraph(HarnessState)
        builder.add_node("evidence_gate", self._node_evidence_gate)
        builder.add_node("retrieve_rules", self._node_retrieve_rules)
        builder.add_node("generate_decision", self._node_generate_decision)
        builder.add_node("verify_decision", self._node_verify_decision)
        builder.add_node("fail_closed", self._node_fail_closed)

        builder.set_entry_point("evidence_gate")
        builder.add_conditional_edges(
            "evidence_gate",
            lambda s: "done" if s.get("final_decision") is not None else "retrieve",
            {"done": END, "retrieve": "retrieve_rules"},
        )
        builder.add_edge("retrieve_rules", "generate_decision")
        builder.add_edge("generate_decision", "verify_decision")
        builder.add_conditional_edges(
            "verify_decision",
            self._route_after_verify,
            {"done": END, "repair": "generate_decision", "fail_closed": "fail_closed"},
        )
        builder.add_edge("fail_closed", END)
        return builder.compile(checkpointer=self.checkpointer)

    def evaluate(self, claim: ClaimForm, bill: ExtractedBill, sql_flags: SQLFlags) -> ClaimDecision:
        """Run the full bounded harness and return a verified `ClaimDecision`."""
        start = time.perf_counter()
        state: HarnessState = {
            "claim": claim,
            "bill": bill,
            "sql_flags": sql_flags,
            "rules": [],
            "repair_count": 0,
            "repair_feedback": None,
            "verified": False,
        }

        if self._compiled_graph is not None:
            thread_id = str(claim.claim_id or f"{claim.employee_id}-{bill.bill_sha256[:12]}")
            result = self._compiled_graph.invoke(
                state,
                config={"configurable": {"thread_id": thread_id}},
            )
        else:
            result = self._run_state_machine(state)

        decision = result["final_decision"]
        latency_ms = int((time.perf_counter() - start) * 1000)
        return decision.model_copy(update={"latency_ms": latency_ms})

    def _run_state_machine(self, state: HarnessState) -> HarnessState:
        merged = dict(state)
        merged.update(self._node_evidence_gate(cast(HarnessState, merged)))
        if merged.get("final_decision") is not None:
            return cast(HarnessState, merged)
        merged.update(self._node_retrieve_rules(cast(HarnessState, merged)))
        while True:
            merged.update(self._node_generate_decision(cast(HarnessState, merged)))
            merged.update(self._node_verify_decision(cast(HarnessState, merged)))
            route = self._route_after_verify(cast(HarnessState, merged))
            if route == "done":
                return cast(HarnessState, merged)
            if route == "fail_closed":
                merged.update(self._node_fail_closed(cast(HarnessState, merged)))
                return cast(HarnessState, merged)

    def _node_evidence_gate(self, state: HarnessState) -> dict[str, Any]:
        claim = state["claim"]
        bill = state["bill"]
        sql_flags = state["sql_flags"]

        # 1. Duplicate bill enforced by SQL unique index / hash check
        if sql_flags.is_duplicate:
            return {
                "final_decision": ClaimDecision(
                    claim_id=claim.claim_id,
                    decision="reject",
                    rule_id=self.duplicate_rule_id,
                    reason="Duplicate bill detected matching an existing claim.",
                    model_version="sql-guardrail",
                    sql_flags=sql_flags,
                    retrieved_rules=[self.duplicate_rule_id],
                    verified=True,
                )
            }

        # 2. Missing or unreadable critical bill fields -> fail closed to needs_more_info
        critical_missing = [f for f in ("vendor", "bill_date", "amount") if f in bill.missing_fields]
        unreadable_warnings = [
            w for w in ("unclear_total", "conflicting_totals", "unreadable_scanned_pdf", "empty_bill_text")
            if w in bill.extraction_warnings
        ]
        if critical_missing or unreadable_warnings:
            details = ", ".join(critical_missing + unreadable_warnings)
            return {
                "final_decision": ClaimDecision(
                    claim_id=claim.claim_id,
                    decision="needs_more_info",
                    rule_id=self.missing_info_rule_id,
                    reason=f"Cannot verify bill due to missing or unclear fields: {details}.",
                    model_version="extraction-guardrail",
                    sql_flags=sql_flags,
                    retrieved_rules=[self.missing_info_rule_id],
                    verified=True,
                )
            }

        # 3. Cross-claim daily meal cap computed in PostgreSQL
        if bill.category == "meal" and (
            sql_flags.meal_cap_exceeded
            or (bill.amount is not None and (sql_flags.daily_meal_total + bill.amount) > sql_flags.daily_meal_limit)
        ):
            projected = sql_flags.daily_meal_total + (bill.amount or Decimal("0.00"))
            return {
                "final_decision": ClaimDecision(
                    claim_id=claim.claim_id,
                    decision="reject",
                    rule_id=self.meal_cap_rule_id,
                    reason=f"Daily meal total (₹{projected}) exceeds the ₹{sql_flags.daily_meal_limit} daily cap.",
                    model_version="sql-guardrail",
                    sql_flags=sql_flags,
                    retrieved_rules=[self.meal_cap_rule_id],
                    verified=True,
                )
            }

        # 4. Hotel > ₹4,000 without prior approval
        if (
            bill.category == "hotel"
            and bill.amount is not None
            and bill.amount > Decimal("4000")
            and not sql_flags.prior_approval_present
        ):
            return {
                "final_decision": ClaimDecision(
                    claim_id=claim.claim_id,
                    decision="needs_more_info",
                    rule_id=self.hotel_approval_rule_id,
                    reason="Hotel claim exceeds ₹4,000 per night and lacks prior approval.",
                    model_version="sql-guardrail",
                    sql_flags=sql_flags,
                    retrieved_rules=[self.hotel_approval_rule_id],
                    verified=True,
                )
            }

        return {}

    def _node_retrieve_rules(self, state: HarnessState) -> dict[str, Any]:
        claim = state["claim"]
        bill = state["bill"]
        safe_purpose = sanitize_untrusted_text(claim.trip_purpose)
        safe_note = sanitize_untrusted_text(claim.manager_note or "")
        safe_bill_text = sanitize_untrusted_text(bill.raw_text[:300])
        query = (
            f"{bill.category} {safe_purpose} {claim.grade} "
            f"amount {bill.amount} {safe_note} {safe_bill_text}"
        )
        rules = self.retriever.search(query=query, category=bill.category, top_k=8)
        if not rules:
            # 1 query rewrite with broader category-only query
            rules = self.retriever.search(query=f"{bill.category} reimbursement policy", category=None, top_k=8)
        return {"rules": rules}

    def _node_generate_decision(self, state: HarnessState) -> dict[str, Any]:
        rules = state.get("rules", [])
        if not rules:
            return {
                "draft": {},
                "model_used": "no-evidence",
                "repair_feedback": "No active policy rules retrieved.",
            }

        prompt = build_decision_prompt(
            claim=state["claim"],
            bill=state["bill"],
            sql_flags=state["sql_flags"],
            rules=rules,
            repair_feedback=state.get("repair_feedback"),
        )
        try:
            draft, model_used = self.llm_client.generate_decision(prompt)
            return {"draft": draft, "model_used": model_used}
        except LLMUnavailableError as exc:
            return {
                "draft": {},
                "model_used": "llm-unavailable",
                "repair_feedback": str(exc),
            }

    def _node_verify_decision(self, state: HarnessState) -> dict[str, Any]:
        draft = state.get("draft") or {}
        rules = state.get("rules", [])
        valid_ids = self.active_rule_ids or {r.rule_id for r in rules}

        decision_val = draft.get("decision")
        rule_id = str(draft.get("rule_id", "")).strip().upper()
        reason = str(draft.get("reason", "")).strip()

        if decision_val not in ("approve", "reject", "needs_more_info"):
            return {
                "verified": False,
                "repair_count": state.get("repair_count", 0) + 1,
                "repair_feedback": f"Invalid decision '{decision_val}'.",
            }
        if rule_id not in valid_ids:
            return {
                "verified": False,
                "repair_count": state.get("repair_count", 0) + 1,
                "repair_feedback": f"Cited rule_id '{rule_id}' does not exist in active policy rules {sorted(valid_ids)}.",
            }
        if not reason:
            return {
                "verified": False,
                "repair_count": state.get("repair_count", 0) + 1,
                "repair_feedback": "Reason must be a non-empty one-line explanation.",
            }

        return {
            "verified": True,
            "final_decision": ClaimDecision(
                claim_id=state["claim"].claim_id,
                decision=decision_val,
                rule_id=rule_id,
                reason=reason[:300],
                model_version=state.get("model_used", self.llm_client.active_model_version),
                sql_flags=state["sql_flags"],
                retrieved_rules=[r.rule_id for r in rules],
                verified=True,
                repair_count=state.get("repair_count", 0),
            ),
        }

    def _route_after_verify(self, state: HarnessState) -> str:
        if state.get("verified"):
            return "done"
        if state.get("model_used") in ("llm-unavailable", "no-evidence"):
            return "fail_closed"
        if state.get("repair_count", 0) <= 1:
            return "repair"
        return "fail_closed"

    def _node_fail_closed(self, state: HarnessState) -> dict[str, Any]:
        return {
            "final_decision": ClaimDecision(
                claim_id=state["claim"].claim_id,
                decision="needs_more_info",
                rule_id=self.missing_info_rule_id,
                reason="Fail-closed: could not verify policy compliance automatically; routed for human review.",
                model_version=state.get("model_used", "fail-closed"),
                sql_flags=state["sql_flags"],
                retrieved_rules=[r.rule_id for r in state.get("rules", [])],
                verified=False,
                repair_count=state.get("repair_count", 0),
            )
        }


def run_pipeline(bill: ExtractedBill, claim: ClaimForm, flags: SQLFlags) -> ClaimDecision:
    """Entrypoint expected by `backend.api.services` and `eval.run_eval`."""
    import os
    from pathlib import Path
    from backend.db.queries import get_connection
    from backend.ingestion.embedder import embed_text
    from backend.ingestion.policy_parser import parse_policy_markdown
    from backend.retrieval.hybrid_retriever import InMemoryHybridRetriever, PostgresHybridRetriever

    db_url = os.getenv("DATABASE_URL", "")
    retriever: RuleRetriever
    if db_url:
        try:
            with get_connection(db_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1;")
            retriever = PostgresHybridRetriever(
                conn_factory=lambda: get_connection(db_url),
                embed_fn=embed_text,
            )
        except Exception:
            rules = parse_policy_markdown(Path("data/policy.md").read_text(encoding="utf-8"))
            retriever = InMemoryHybridRetriever(rules)
    else:
        rules = parse_policy_markdown(Path("data/policy.md").read_text(encoding="utf-8"))
        retriever = InMemoryHybridRetriever(rules)

    harness = ClaimHarness(retriever=retriever)
    return harness.evaluate(claim, bill, flags)
