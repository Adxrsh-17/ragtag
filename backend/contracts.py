"""Shared data shapes. PROVISIONAL: agreed at Sync 1; rename fields only via a small PR."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

Decision = Literal["approve", "reject", "needs_more_info"]
BillCategory = Literal["meal", "cab", "hotel", "train", "other"]


class ClaimForm(BaseModel):
    employee_id: str = Field(min_length=1, max_length=64)
    grade: str = Field(min_length=1, max_length=32)
    trip_purpose: str = Field(min_length=1, max_length=500)
    travel_start: date
    travel_end: date
    manager_note: str | None = Field(default=None, max_length=2000)


class ExtractedBill(BaseModel):
    vendor: str | None = None
    bill_number: str | None = None
    bill_date: date | None = None
    amount: Decimal | None = Field(default=None, ge=0)
    category: BillCategory | None = None
    gst_number: str | None = None
    bill_sha256: str
    missing_fields: list[str] = Field(default_factory=list)
    raw_extracted: dict = Field(default_factory=dict)


class SQLFlags(BaseModel):
    is_duplicate: bool = False
    duplicate_of_bill_id: int | None = None
    daily_meal_total: Decimal | None = None
    daily_meal_cap_exceeded: bool = False


class ClaimDecision(BaseModel):
    decision: Decision
    rule_id: str
    reason: str
    model_version: str
    retrieved_rules: list[str] = Field(default_factory=list)


class EvalRecord(BaseModel):
    claim_id: str
    category: str | None = None
    expected_decision: Decision
    expected_rule_id: str | None = None
    predicted_decision: Decision | None = None
    predicted_rule_id: str | None = None
    reason: str | None = None
