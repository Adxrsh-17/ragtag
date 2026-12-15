"""API response models."""
from pydantic import BaseModel

from backend.contracts import ClaimDecision, ExtractedBill, SQLFlags


class EvaluateResponse(BaseModel):
    claim_id: int
    audit_id: int
    decision: str
    rule_id: str
    reason: str
    policy_version: int | None = None


class ClaimDetail(BaseModel):
    claim_id: int
    claim: dict
    bill: ExtractedBill | None = None
    decision: ClaimDecision | None = None
    audit: dict | None = None


class PolicyIngestResponse(BaseModel):
    policy_version: int
    sha256: str
    rule_count: int
    activated: bool


class HealthResponse(BaseModel):
    status: str
    database: bool
    active_policy: bool
    detail: str | None = None


class VersionResponse(BaseModel):
    git_sha: str
    model_version: str


class ErrorResponse(BaseModel):
    error: str
    message: str


__all__ = [
    "EvaluateResponse", "ClaimDetail", "PolicyIngestResponse", "HealthResponse",
    "VersionResponse", "ErrorResponse", "SQLFlags",
]
