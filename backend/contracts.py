"""Shared Pydantic contracts for Track A: Expense Claim Checker.

All three team members import these models to keep DB queries, extraction,
retrieval, LangGraph harness, FastAPI routes, and evaluation aligned.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

ClaimCategory = Literal["meal", "cab", "hotel", "train", "other"]
DecisionLabel = Literal["approve", "reject", "needs_more_info"]


class ClaimForm(BaseModel):
    """Submitted claim metadata from the employee reimbursement form."""

    claim_id: str | int | None = None
    employee_id: str = Field(..., min_length=1)
    grade: str = Field(..., min_length=1)
    trip_purpose: str = Field(..., min_length=1)
    travel_start: date
    travel_end: date
    manager_note: str | None = None


class ExtractedBill(BaseModel):
    """Structured bill fields extracted from text or PDF (with OCR fallback)."""

    vendor: str | None = None
    bill_number: str | None = None
    bill_date: date | None = None
    amount: Decimal | None = Field(default=None, ge=0)
    category: ClaimCategory = "other"
    gst_number: str | None = None
    bill_sha256: str = ""
    raw_text: str = ""
    raw_extracted: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    extraction_warnings: list[str] = Field(default_factory=list)
    ocr_used: bool = False
    prompt_injection_detected: bool = False


class SQLFlags(BaseModel):
    """Deterministic pre-check flags computed in PostgreSQL."""

    is_duplicate: bool = False
    duplicate_bill_id: int | None = None
    duplicate_source: Literal["bills", "claims_history"] | None = None
    daily_meal_total: Decimal = Field(default=Decimal("0.00"), ge=0)
    daily_meal_limit: Decimal = Field(default=Decimal("800.00"), ge=0)
    meal_cap_exceeded: bool = False
    prior_approval_present: bool = False


class PolicyRule(BaseModel):
    """Numbered reimbursement policy rule retrieved from the active version."""

    rule_id: str
    category: str
    title: str
    rule_text: str
    version: int = 1
    score: float = 0.0


class ClaimDecision(BaseModel):
    """Final verified decision output stored in decisions + audit_logs."""

    claim_id: str | int | None = None
    decision: DecisionLabel
    rule_id: str
    reason: str = Field(..., min_length=1, max_length=300)
    model_version: str
    sql_flags: SQLFlags = Field(default_factory=SQLFlags)
    retrieved_rules: list[str] = Field(default_factory=list)
    verified: bool = True
    repair_count: int = 0
    latency_ms: int = 0


class EvalRecord(BaseModel):
    """Single row for dev/sealed evaluation comparison."""

    claim_id: str
    expected_decision: DecisionLabel
    expected_rule_id: str
    predicted_decision: DecisionLabel
    predicted_rule_id: str
    reason: str
    correct: bool
