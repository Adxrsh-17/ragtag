"""Parameterized PostgreSQL queries for Track A: cross-claim SQL, duplicates, and ACID audit saves."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from decimal import Decimal
from typing import Any, Callable

from backend.contracts import ClaimDecision, ClaimForm, ExtractedBill, PolicyRule, SQLFlags


def normalize_vendor(vendor: str | None) -> str:
    """Normalize vendor name (trimmed, lowercased, collapsed whitespace) for duplicate detection."""
    if not vendor:
        return ""
    return re.sub(r"\s+", " ", vendor.strip()).lower()


def normalize_bill_number(bill_number: str | None) -> str:
    """Normalize bill number (alphanumeric lowercase only) so INV-001 matches inv 001."""
    if not bill_number:
        return ""
    return re.sub(r"[^a-zA-Z0-9]", "", bill_number).lower()


_NEGATED_APPROVAL = re.compile(r"\b(not|un|no|without|pending)[\s-]*(pre-?)?approv", re.IGNORECASE)
_POSITIVE_APPROVAL = re.compile(r"\b(pre-?approved|approved by|prior approval (granted|obtained))\b", re.IGNORECASE)


def has_prior_approval(manager_note: str | None) -> bool:
    """True only for an affirmative approval note ("Pre-approved by manager"), not "Not approved"."""
    if not manager_note or _NEGATED_APPROVAL.search(manager_note):
        return False
    return bool(_POSITIVE_APPROVAL.search(manager_note))


def get_connection(database_url: str | None = None) -> Any:
    """Open a psycopg3 connection using DATABASE_URL."""
    import psycopg

    url = database_url or os.getenv("DATABASE_URL", "")
    if not url:
        raise ValueError("DATABASE_URL is not configured.")
    return psycopg.connect(url)


def activate_policy_version(conn: Any, policy_sha256: str, rules: list[PolicyRule]) -> int:
    """Insert and atomically activate a new policy version in a single transaction."""
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("SELECT id, version FROM policy_versions WHERE sha256 = %s;", (policy_sha256,))
            existing = cur.fetchone()
            if existing:
                version_id, _ = existing
                cur.execute("UPDATE policy_versions SET is_active = false WHERE is_active = true AND id <> %s;", (version_id,))
                cur.execute("UPDATE policy_rules SET is_active = false WHERE version_id <> %s;", (version_id,))
                cur.execute("UPDATE policy_versions SET is_active = true WHERE id = %s;", (version_id,))
                cur.execute("UPDATE policy_rules SET is_active = true WHERE version_id = %s;", (version_id,))
                return int(version_id)

            cur.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM policy_versions;")
            next_version = int(cur.fetchone()[0])

            cur.execute("UPDATE policy_versions SET is_active = false WHERE is_active = true;")
            cur.execute("UPDATE policy_rules SET is_active = false WHERE is_active = true;")

            cur.execute(
                """
                INSERT INTO policy_versions (version, sha256, is_active)
                VALUES (%s, %s, true)
                RETURNING id;
                """,
                (next_version, policy_sha256),
            )
            version_id = int(cur.fetchone()[0])

            for rule in rules:
                cur.execute(
                    """
                    INSERT INTO policy_rules (version_id, rule_id, category, title, rule_text, is_active)
                    VALUES (%s, %s, %s, %s, %s, true);
                    """,
                    (version_id, rule.rule_id, rule.category, rule.title, rule.rule_text),
                )
    return version_id


def compute_sql_flags(
    conn_or_claim: Any,
    claim_or_bill: ClaimForm | ExtractedBill,
    bill: ExtractedBill | None = None,
    daily_meal_limit: Decimal = Decimal("800.00"),
) -> SQLFlags:
    """Compute duplicate-bill and cross-claim daily meal cap flags in PostgreSQL.

    Accepts either `(conn, claim, bill)` (used by DB tests) or `(claim, bill)`
    (used by `PipelineServices` and `eval.run_eval`).
    """
    if isinstance(conn_or_claim, ClaimForm):
        claim = conn_or_claim
        actual_bill = claim_or_bill
        assert isinstance(actual_bill, ExtractedBill)
        with get_connection() as conn:
            return _compute_sql_flags_with_conn(conn, claim, actual_bill, daily_meal_limit)

    assert isinstance(claim_or_bill, ClaimForm)
    assert bill is not None
    return _compute_sql_flags_with_conn(conn_or_claim, claim_or_bill, bill, daily_meal_limit)


def _compute_sql_flags_with_conn(
    conn: Any,
    claim: ClaimForm,
    bill: ExtractedBill,
    daily_meal_limit: Decimal = Decimal("800.00"),
) -> SQLFlags:
    is_duplicate = False
    duplicate_bill_id: int | None = None
    duplicate_source: str | None = None
    daily_meal_total = Decimal("0.00")

    with conn.cursor() as cur:
        v_norm = normalize_vendor(bill.vendor)
        n_norm = normalize_bill_number(bill.bill_number)
        has_composite = (
            bool(v_norm)
            and bool(n_norm)
            and bill.bill_date is not None
            and bill.amount is not None
        )

        # 1. Duplicate check: file hash (only when present) or normalized composite key, in bills then claims_history
        cur.execute(
            """
            SELECT id
            FROM bills
            WHERE (%(sha)s <> '' AND bill_sha256 = %(sha)s)
               OR (
                   %(has_comp)s
                   AND vendor_norm = %(v_norm)s
                   AND bill_number_norm = %(n_norm)s
                   AND bill_date = %(date)s
                   AND amount = %(amount)s
               )
            LIMIT 1;
            """,
            {
                "sha": bill.bill_sha256 or "",
                "has_comp": has_composite,
                "v_norm": v_norm,
                "n_norm": n_norm,
                "date": bill.bill_date,
                "amount": bill.amount,
            },
        )
        dup_row = cur.fetchone()
        if dup_row:
            is_duplicate = True
            duplicate_bill_id = int(dup_row[0])
            duplicate_source = "bills"
        elif has_composite:
            cur.execute(
                """
                SELECT id FROM claims_history
                WHERE lower(regexp_replace(trim(vendor), '\\s+', ' ', 'g')) = %s
                  AND lower(regexp_replace(bill_number, '[^a-zA-Z0-9]', '', 'g')) = %s
                  AND bill_date = %s AND amount = %s
                LIMIT 1;
                """,
                (v_norm, n_norm, bill.bill_date, bill.amount),
            )
            hist_row = cur.fetchone()
            if hist_row:
                is_duplicate = True
                duplicate_bill_id = int(hist_row[0])
                duplicate_source = "claims_history"

        # 2. Cross-claim daily meal total via SQL window function (excluding rejected claims)
        target_date: date | None = bill.bill_date
        if bill.category == "meal" and target_date is not None:
            cur.execute(
                """
                WITH emp_meals AS (
                    SELECT c.employee_id, b.bill_date, b.amount
                    FROM bills b
                    JOIN claims c ON c.id = b.claim_id
                    WHERE b.category = 'meal'
                      AND c.employee_id = %(emp)s
                      AND b.bill_date = %(day)s
                      AND NOT EXISTS (
                          SELECT 1 FROM decisions d
                          WHERE d.claim_id = c.id AND d.decision = 'reject'
                      )
                    UNION ALL
                    SELECT h.employee_id, h.bill_date, h.amount
                    FROM claims_history h
                    WHERE h.category = 'meal' AND h.employee_id = %(emp)s AND h.bill_date = %(day)s
                )
                SELECT COALESCE(MAX(day_total), 0)
                FROM (
                    SELECT SUM(amount) OVER (PARTITION BY employee_id, bill_date) AS day_total
                    FROM emp_meals
                ) t;
                """,
                {"emp": claim.employee_id, "day": target_date},
            )
            row = cur.fetchone()
            if row and row[0] is not None:
                daily_meal_total = Decimal(str(row[0]))

    projected = daily_meal_total + (bill.amount or Decimal("0.00"))
    meal_cap_exceeded = bill.category == "meal" and projected > daily_meal_limit
    prior_approval_present = has_prior_approval(claim.manager_note)

    return SQLFlags(
        is_duplicate=is_duplicate,
        duplicate_bill_id=duplicate_bill_id,
        duplicate_source=duplicate_source,
        daily_meal_total=daily_meal_total,
        daily_meal_limit=daily_meal_limit,
        meal_cap_exceeded=meal_cap_exceeded,
        prior_approval_present=prior_approval_present,
    )


def save_claim_and_decision(
    conn: Any,
    claim: ClaimForm,
    bill: ExtractedBill,
    decision: ClaimDecision,
    raw_llm_output: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """Persist claim, bill (if non-duplicate), decision, and audit log in one ACID transaction."""
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO claims (external_id, employee_id, grade, trip_purpose, travel_start, travel_end, manager_note)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (external_id) DO UPDATE SET manager_note = EXCLUDED.manager_note
                RETURNING id;
                """,
                (
                    str(claim.claim_id) if claim.claim_id is not None else None,
                    claim.employee_id,
                    claim.grade,
                    claim.trip_purpose,
                    claim.travel_start,
                    claim.travel_end,
                    claim.manager_note,
                ),
            )
            claim_db_id = int(cur.fetchone()[0])

            if not decision.sql_flags.is_duplicate:
                cur.execute(
                    """
                    INSERT INTO bills (claim_id, vendor, bill_number, bill_date, amount, category, gst_number, bill_sha256, raw_extracted)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT DO NOTHING;
                    """,
                    (
                        claim_db_id,
                        bill.vendor,
                        bill.bill_number,
                        bill.bill_date,
                        bill.amount,
                        bill.category,
                        bill.gst_number,
                        bill.bill_sha256,
                        json.dumps(bill.raw_extracted),
                    ),
                )

            cur.execute(
                """
                INSERT INTO decisions (claim_id, decision, rule_id, reason, model_version)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (
                    claim_db_id,
                    decision.decision,
                    decision.rule_id,
                    decision.reason,
                    decision.model_version,
                ),
            )
            decision_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO audit_logs (decision_id, sql_flags, retrieved_rules, raw_llm_output, latency_ms)
                VALUES (%s, %s::jsonb, %s, %s::jsonb, %s);
                """,
                (
                    decision_id,
                    decision.sql_flags.model_dump_json(),
                    decision.retrieved_rules,
                    json.dumps(raw_llm_output or {}),
                    decision.latency_ms,
                ),
            )
    return claim_db_id, decision_id


def check_health() -> tuple[bool, bool]:
    """Return `(database_ok, active_policy)` for `GET /health`."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.execute("SELECT EXISTS (SELECT 1 FROM policy_versions WHERE is_active = true);")
                policy_ok = bool(cur.fetchone()[0])
        return True, policy_ok
    except Exception:
        return False, False


def active_policy_version() -> int | None:
    """Return the active policy version number, or None if unavailable."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version FROM policy_versions WHERE is_active = true LIMIT 1;")
                row = cur.fetchone()
                return int(row[0]) if row else None
    except Exception:
        return None


def save_evaluation(
    claim: ClaimForm,
    bill: ExtractedBill,
    flags: SQLFlags,
    decision: ClaimDecision,
    latency_ms: int,
) -> tuple[int, int]:
    """Adapter expected by `backend.api.services` (`POST /claims/evaluate`)."""
    enriched = decision.model_copy(update={"sql_flags": flags, "latency_ms": latency_ms})
    with get_connection() as conn:
        return save_claim_and_decision(conn, claim, bill, enriched)


def _save_in_open_tx(
    cur: Any,
    claim: ClaimForm,
    bill: ExtractedBill,
    decision: ClaimDecision,
) -> tuple[int, int]:
    cur.execute(
        """
        INSERT INTO claims (external_id, employee_id, grade, trip_purpose, travel_start, travel_end, manager_note)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (external_id) DO UPDATE SET manager_note = EXCLUDED.manager_note
        RETURNING id;
        """,
        (
            str(claim.claim_id) if claim.claim_id is not None else None,
            claim.employee_id,
            claim.grade,
            claim.trip_purpose,
            claim.travel_start,
            claim.travel_end,
            claim.manager_note,
        ),
    )
    claim_db_id = int(cur.fetchone()[0])

    if not decision.sql_flags.is_duplicate:
        cur.execute(
            """
            INSERT INTO bills (claim_id, vendor, bill_number, bill_date, amount, category, gst_number, bill_sha256, raw_extracted)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT DO NOTHING;
            """,
            (
                claim_db_id,
                bill.vendor,
                bill.bill_number,
                bill.bill_date,
                bill.amount,
                bill.category,
                bill.gst_number,
                bill.bill_sha256,
                json.dumps(bill.raw_extracted),
            ),
        )

    cur.execute(
        """
        INSERT INTO decisions (claim_id, decision, rule_id, reason, model_version)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id;
        """,
        (
            claim_db_id,
            decision.decision,
            decision.rule_id,
            decision.reason,
            decision.model_version,
        ),
    )
    decision_id = int(cur.fetchone()[0])

    cur.execute(
        """
        INSERT INTO audit_logs (decision_id, sql_flags, retrieved_rules, raw_llm_output, latency_ms)
        VALUES (%s, %s::jsonb, %s, %s::jsonb, %s);
        """,
        (
            decision_id,
            decision.sql_flags.model_dump_json(),
            decision.retrieved_rules,
            json.dumps({}),
            decision.latency_ms,
        ),
    )
    return claim_db_id, decision_id


def evaluate_with_day_lock(
    claim: ClaimForm,
    bill: ExtractedBill,
    decide_fn: Callable[[ExtractedBill, ClaimForm, SQLFlags], ClaimDecision],
    daily_meal_limit: Decimal = Decimal("800.00"),
) -> tuple[int, int, ClaimDecision]:
    """Evaluate LLM/pipeline outside any DB lock, then serialize meal cap + write.

    Phase 1 reads SQL flags and runs `decide_fn` (which may call slow remote LLMs)
    with no transaction or advisory lock held. Phase 2 acquires
    `pg_advisory_xact_lock` only for the millisecond re-check and ACID insert.
    """
    import time

    started = time.perf_counter()
    lock_day = bill.bill_date.isoformat() if bill.bill_date is not None else "no-date"

    # Phase 1: Read initial flags and run pipeline/LLM with no lock held.
    initial_flags = compute_sql_flags(claim, bill, daily_meal_limit=daily_meal_limit)
    decision = decide_fn(bill, claim, initial_flags)

    # Phase 2: Short advisory lock for final duplicate/meal-cap verification + ACID insert.
    with get_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s || '|' || %s, 0));",
                    (claim.employee_id, lock_day),
                )
            fresh_flags = _compute_sql_flags_with_conn(conn, claim, bill, daily_meal_limit)
            if fresh_flags.is_duplicate and decision.decision != "reject":
                decision = decision.model_copy(
                    update={
                        "decision": "reject",
                        "rule_id": "R06",
                        "reason": "Duplicate bill detected matching an existing claim.",
                        "model_version": "sql-guardrail",
                        "verified": True,
                    }
                )
            elif (
                bill.category == "meal"
                and fresh_flags.meal_cap_exceeded
                and decision.decision == "approve"
            ):
                projected = fresh_flags.daily_meal_total + (bill.amount or Decimal("0.00"))
                decision = decision.model_copy(
                    update={
                        "decision": "reject",
                        "rule_id": "R01",
                        "reason": (
                            f"Daily meal total (₹{projected}) exceeds the "
                            f"₹{fresh_flags.daily_meal_limit} daily cap."
                        ),
                        "model_version": "sql-guardrail",
                        "verified": True,
                    }
                )
            latency_ms = int((time.perf_counter() - started) * 1000)
            enriched = decision.model_copy(update={"sql_flags": fresh_flags, "latency_ms": latency_ms})
            with conn.cursor() as cur:
                claim_db_id, decision_id = _save_in_open_tx(cur, claim, bill, enriched)
            return claim_db_id, decision_id, enriched


def get_claim_detail(claim_id: int) -> dict | None:
    """Return claim, extracted bill, decision, and audit log for `GET /claims/{id}`."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.id, c.employee_id, c.grade, c.trip_purpose,
                       c.travel_start, c.travel_end, c.manager_note, c.submitted_at,
                       b.vendor, b.bill_number, b.bill_date, b.amount, b.category,
                       b.gst_number, b.bill_sha256, b.raw_extracted,
                       d.decision, d.rule_id, d.reason, d.model_version,
                       a.sql_flags, a.retrieved_rules, a.latency_ms
                FROM claims c
                LEFT JOIN bills b ON b.claim_id = c.id
                LEFT JOIN decisions d ON d.claim_id = c.id
                LEFT JOIN audit_logs a ON a.decision_id = d.id
                WHERE c.id = %s
                ORDER BY d.id DESC
                LIMIT 1;
                """,
                (claim_id,),
            )
            row = cur.fetchone()
    if not row:
        return None

    bill_obj = None
    if row[14] is not None or row[8] is not None:
        bill_obj = ExtractedBill(
            vendor=row[8],
            bill_number=row[9],
            bill_date=row[10],
            amount=row[11],
            category=row[12] or "other",
            gst_number=row[13],
            bill_sha256=row[14] or "",
            raw_extracted=row[15] or {},
        )

    decision_obj = None
    if row[16] is not None:
        decision_obj = ClaimDecision(
            claim_id=row[0],
            decision=row[16],
            rule_id=row[17],
            reason=row[18],
            model_version=row[19],
            retrieved_rules=row[21] or [],
            latency_ms=row[22] or 0,
        )

    return {
        "claim_id": int(row[0]),
        "claim": {
            "employee_id": row[1],
            "grade": row[2],
            "trip_purpose": row[3],
            "travel_start": row[4].isoformat(),
            "travel_end": row[5].isoformat(),
            "manager_note": row[6],
            "submitted_at": row[7].isoformat() if row[7] else None,
        },
        "bill": bill_obj,
        "decision": decision_obj,
        "audit": {"sql_flags": row[20] or {}, "retrieved_rules": row[21] or [], "latency_ms": row[22]},
    }
