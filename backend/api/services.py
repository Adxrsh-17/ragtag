"""The single seam between the API and teammates' modules (P1 db, P2 pipeline).

The API only talks to the `Services` protocol. `PipelineServices` is the real
implementation and imports teammate modules lazily, so the API still boots (and
/health reports 503) before those modules are merged. Tests inject a fake.

Expected teammate functions (documented in docs/runbook.md):
  P2  backend.ingestion.bill_extractor.extract_bill(content: bytes, filename: str) -> ExtractedBill
  P2  backend.ingestion.policy_ingest.ingest_policy(content: bytes, filename: str) -> dict
  P2  backend.harness.graph.run_pipeline(bill, claim, flags) -> ClaimDecision
  P1  backend.db.queries.compute_sql_flags(claim, bill) -> SQLFlags
  P1  backend.db.queries.save_evaluation(claim, bill, flags, decision, latency_ms) -> (claim_id, audit_id)
  P1  backend.db.queries.get_claim_detail(claim_id) -> dict | None
  P1  backend.db.queries.check_health() -> (database_ok: bool, active_policy: bool)
  P1  backend.db.queries.active_policy_version() -> int | None
"""
import importlib
import logging
import time
from dataclasses import dataclass
from typing import Protocol

from backend.api.schemas import ClaimDetail, EvaluateResponse, HealthResponse, PolicyIngestResponse
from backend.api.validation import UploadedFile
from backend.contracts import ClaimForm

log = logging.getLogger("api.services")


class ServiceUnavailable(Exception):
    """A dependency is down or not yet implemented. Maps to HTTP 503 (fail closed)."""


class UnreadableBill(Exception):
    """The bill could not be parsed at all. Maps to HTTP 422."""


class Services(Protocol):
    def health(self) -> HealthResponse: ...
    def ingest_policy(self, file: UploadedFile) -> PolicyIngestResponse: ...
    def evaluate(self, claim: ClaimForm, bill: UploadedFile) -> EvaluateResponse: ...
    def get_claim(self, claim_id: int) -> ClaimDetail | None: ...


def _load(module: str):
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise ServiceUnavailable(f"{module} is not available: {exc}") from exc


@dataclass
class PipelineServices:
    """Real implementation wired to the P1/P2 modules."""

    def health(self) -> HealthResponse:
        try:
            database_ok, policy_ok = _load("backend.db.queries").check_health()
        except Exception as exc:  # fail closed: any failure means unhealthy
            log.exception("health check failed")
            return HealthResponse(
                status="unavailable", database=False, active_policy=False, detail=type(exc).__name__
            )
        status = "ok" if database_ok and policy_ok else "unavailable"
        detail = None if status == "ok" else (
            "database unreachable" if not database_ok else "no active policy"
        )
        return HealthResponse(
            status=status, database=database_ok, active_policy=policy_ok, detail=detail
        )

    def ingest_policy(self, file: UploadedFile) -> PolicyIngestResponse:
        ingest = _load("backend.ingestion.policy_ingest").ingest_policy
        try:
            return PolicyIngestResponse(**ingest(file.content, file.filename))
        except ValueError as exc:
            raise UnreadableBill(str(exc)) from exc

    def evaluate(self, claim: ClaimForm, bill_file: UploadedFile) -> EvaluateResponse:
        extractor = _load("backend.ingestion.bill_extractor")
        queries = _load("backend.db.queries")
        graph = _load("backend.harness.graph")
        started = time.perf_counter()
        try:
            bill = extractor.extract_bill(bill_file.content, bill_file.filename)
        except ValueError as exc:
            raise UnreadableBill(str(exc)) from exc
        if hasattr(queries, "evaluate_with_day_lock"):
            claim_id, audit_id, decision = queries.evaluate_with_day_lock(
                claim, bill, graph.run_pipeline
            )
        else:
            flags = queries.compute_sql_flags(claim, bill)
            decision = graph.run_pipeline(bill, claim, flags)
            latency_ms = int((time.perf_counter() - started) * 1000)
            claim_id, audit_id = queries.save_evaluation(claim, bill, flags, decision, latency_ms)
        return EvaluateResponse(
            claim_id=claim_id,
            audit_id=audit_id,
            decision=decision.decision,
            rule_id=decision.rule_id,
            reason=decision.reason,
            policy_version=queries.active_policy_version(),
        )

    def get_claim(self, claim_id: int) -> ClaimDetail | None:
        row = _load("backend.db.queries").get_claim_detail(claim_id)
        return ClaimDetail(**row) if row else None
