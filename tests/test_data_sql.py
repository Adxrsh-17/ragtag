"""P1 tests: synthetic data properties, sealed split, policy parser, and SQL pre-checks.

DB tests need a loaded database (`python -m scripts.load_db`) and `DATABASE_URL`;
they are skipped otherwise and always roll back.
"""

from __future__ import annotations

import json
import os
import random
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

import pytest

from backend.contracts import ClaimForm, ExtractedBill
from backend.db.policy_seed import compute_policy_sha256, parse_policy_markdown
from backend.db.queries import compute_sql_flags, get_connection, has_prior_approval
from scripts.generate_data import generate_claims
from scripts.split_data import split_claims

POLICY_PATH = Path("data/policy.md")
MANIFEST_PATH = Path("data/sample/sealed_split_manifest.json")
SAMPLE_PATH = Path("data/sample/sample_claims.jsonl")


@pytest.fixture(scope="module")
def claims() -> list[dict]:
    return generate_claims(random.Random(42), total=100)


def _bill_key(claim: dict) -> tuple[str, str, str, str]:
    text = claim["bill_text"]
    field = lambda name: re.search(name + r":\s*(.*)", text).group(1)  # noqa: E731
    amount = re.search(r"Rs (\d+)", text)
    return field("Vendor"), field("Bill No"), field("Date"), amount.group(1) if amount else "unclear"


# ---- generator -------------------------------------------------------------


def test_generator_is_deterministic(claims: list[dict]) -> None:
    assert claims == generate_claims(random.Random(42), total=100)


def test_duplicate_claims_copy_an_earlier_bill_exactly(claims: list[dict]) -> None:
    dups = [c for c in claims if c["case_type"] == "duplicate_bill"]
    assert dups
    seen = Counter(_bill_key(c) for c in claims)
    assert all(seen[_bill_key(c)] == 2 for c in dups)


def test_cumulative_meal_cases_exceed_cap_only_in_aggregate(claims: list[dict]) -> None:
    totals: dict[tuple[str, str], int] = defaultdict(int)
    for c in claims:
        if c["case_type"] in ("clean_meal", "meal_cumulative_cap"):
            _, _, day, amt = _bill_key(c)
            totals[(c["employee_id"], day)] += int(amt)
    cumulative = [c for c in claims if c["case_type"] == "meal_cumulative_cap"]
    assert len(cumulative) >= 3
    for c in cumulative:
        _, _, day, amt = _bill_key(c)
        assert int(amt) <= 800 < totals[(c["employee_id"], day)]


def test_rarely_hit_rules_are_covered(claims: list[dict]) -> None:
    assert {"R07", "R08", "R09", "R10"} <= {c["expected_rule_id"] for c in claims}


# ---- sealed split ----------------------------------------------------------


def test_split_seals_at_least_30_and_is_disjoint(claims: list[dict]) -> None:
    dev, sealed = split_claims(claims)
    assert len(sealed) >= 30
    assert not {c["claim_id"] for c in dev} & {c["claim_id"] for c in sealed}
    assert len(dev) + len(sealed) == len(claims)


def test_committed_manifest_matches_regenerated_split(claims: list[dict]) -> None:
    _, sealed = split_claims(claims)
    manifest = json.loads(MANIFEST_PATH.read_text())
    assert manifest["sealed_claim_ids"] == sorted(c["claim_id"] for c in sealed)


def test_committed_sample_contains_no_sealed_claims() -> None:
    sealed = set(json.loads(MANIFEST_PATH.read_text())["sealed_claim_ids"])
    sample_ids = {json.loads(line)["claim_id"] for line in SAMPLE_PATH.read_text().splitlines() if line}
    assert sample_ids and not sample_ids & sealed


# ---- policy parser & approval helper --------------------------------------


def test_policy_parser_reads_all_numbered_rules() -> None:
    text = POLICY_PATH.read_text(encoding="utf-8")
    rules = parse_policy_markdown(text)
    assert [r.rule_id for r in rules] == [f"R{i:02d}" for i in range(1, len(rules) + 1)]
    assert all(r.rule_text and r.category for r in rules)
    assert len(compute_policy_sha256(text)) == 64


def test_policy_parser_rejects_text_without_rules() -> None:
    with pytest.raises(ValueError):
        parse_policy_markdown("# nothing numbered here")


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("Pre-approved by manager", True),
        ("Approved by Priya (manager)", True),
        ("Not approved", False),
        ("approval pending", False),
        ("Hotel not pre-approved", False),
        (None, False),
        ("", False),
    ],
)
def test_has_prior_approval(note: str | None, expected: bool) -> None:
    assert has_prior_approval(note) is expected


# ---- SQL pre-checks (need a loaded database) -------------------------------

needs_db = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="DATABASE_URL not set")


@pytest.fixture()
def conn():
    connection = get_connection()
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()


def _claim(emp: str = "EMP-T1", note: str | None = None) -> ClaimForm:
    return ClaimForm(
        employee_id=emp, grade="L2", trip_purpose="Client visit",
        travel_start="2026-11-02", travel_end="2026-11-04", manager_note=note,
    )


def _seed_meal(conn, emp: str, amount: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO claims (employee_id, grade, trip_purpose, travel_start, travel_end) "
            "VALUES (%s,'L2','Client visit','2026-11-02','2026-11-04') RETURNING id;",
            (emp,),
        )
        claim_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO bills (claim_id, vendor, bill_number, bill_date, amount, category, bill_sha256) "
            "VALUES (%s,'Cafe Mocha','T-1','2026-11-03',%s,'meal','hash-t1');",
            (claim_id, amount),
        )


def _meal(amount: str, number: str = "T-2", sha: str = "") -> ExtractedBill:
    return ExtractedBill(
        vendor="Spice Garden", bill_number=number, bill_date="2026-11-03",
        amount=Decimal(amount), category="meal", bill_sha256=sha,
    )


@needs_db
def test_meal_cap_uses_same_day_total_across_claims(conn) -> None:
    _seed_meal(conn, "EMP-T1", "500.00")
    flags = compute_sql_flags(conn, _claim("EMP-T1"), _meal("400.00"))
    assert flags.daily_meal_total == Decimal("500.00")
    assert flags.meal_cap_exceeded is True


@needs_db
def test_meal_cap_not_exceeded_for_other_employee(conn) -> None:
    _seed_meal(conn, "EMP-T1", "500.00")
    flags = compute_sql_flags(conn, _claim("EMP-T2"), _meal("400.00"))
    assert flags.daily_meal_total == Decimal("0.00")
    assert flags.meal_cap_exceeded is False


@needs_db
def test_duplicate_detected_by_hash_but_empty_hash_never_matches(conn) -> None:
    _seed_meal(conn, "EMP-T1", "500.00")
    assert compute_sql_flags(conn, _claim(), _meal("90.00", "T-9", sha="hash-t1")).is_duplicate
    assert not compute_sql_flags(conn, _claim(), _meal("90.00", "T-9", sha="")).is_duplicate


@needs_db
def test_duplicate_detected_in_claims_history(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO claims_history (employee_id, bill_date, vendor, bill_number, amount, category) "
            "VALUES ('EMP-H','2026-11-03','Spice Garden','H-1',111.00,'meal');"
        )
    bill = _meal("111.00", number="H-1")
    flags = compute_sql_flags(conn, _claim("EMP-H"), bill)
    assert flags.is_duplicate and flags.duplicate_source == "claims_history"


@needs_db
def test_unique_index_blocks_duplicate_composite_key(conn) -> None:
    import psycopg

    _seed_meal(conn, "EMP-T1", "500.00")
    with pytest.raises(psycopg.errors.UniqueViolation), conn.cursor() as cur:
        cur.execute(
            "INSERT INTO bills (claim_id, vendor, bill_number, bill_date, amount, category, bill_sha256) "
            "SELECT claim_id, vendor, bill_number, bill_date, amount, category, 'other-hash' FROM bills "
            "WHERE bill_sha256='hash-t1';"
        )


@needs_db
def test_duplicate_normalized_bill_number_detected(conn) -> None:
    _seed_meal(conn, "EMP-T1", "500.00")
    variant = ExtractedBill(
        vendor="  cafe   mocha ",
        bill_number="t 1",
        bill_date="2026-11-03",
        amount=Decimal("500.00"),
        category="meal",
        bill_sha256="different-sha",
    )
    flags = compute_sql_flags(conn, _claim("EMP-T1"), variant)
    assert flags.is_duplicate is True
    assert flags.duplicate_source == "bills"


@needs_db
def test_rejected_earlier_meal_not_counted_toward_cap(conn) -> None:
    _seed_meal(conn, "EMP-REJ", "600.00")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO decisions (claim_id, decision, rule_id, reason, model_version) "
            "SELECT id, 'reject', 'R08', 'Alcohol item', 'test' FROM claims WHERE employee_id = 'EMP-REJ';"
        )
    flags = compute_sql_flags(conn, _claim("EMP-REJ"), _meal("500.00", number="T-NEW"))
    assert flags.daily_meal_total == Decimal("0.00")
    assert flags.meal_cap_exceeded is False


@needs_db
def test_concurrent_meal_cap_allows_only_one_under_lock() -> None:
    import threading
    from backend.contracts import ClaimDecision
    from backend.db.queries import evaluate_with_day_lock

    emp = "EMP-CONC-TEST"
    # Clean up any leftover rows for this test employee
    with get_connection() as c:
        with c.cursor() as cur:
            cur.execute("DELETE FROM claims WHERE employee_id = %s;", (emp,))
        c.commit()

    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker(idx: int) -> None:
        claim = ClaimForm(
            claim_id=f"CONC-{idx}",
            employee_id=emp,
            grade="L2",
            trip_purpose="Client visit",
            travel_start="2026-11-02",
            travel_end="2026-11-04",
        )
        bill = ExtractedBill(
            vendor=f"Bistro {idx}",
            bill_number=f"CONC-B-{idx}",
            bill_date="2026-11-03",
            amount=Decimal("500.00"),
            category="meal",
            gst_number="29ABCDE1234F1Z5",
            bill_sha256=f"conc-sha-{idx}",
        )
        barrier.wait(timeout=5)
        _, _, decision = evaluate_with_day_lock(
            claim,
            bill,
            decide_fn=lambda b, cl, fl: ClaimDecision(
                claim_id=cl.claim_id,
                decision="reject" if fl.meal_cap_exceeded else "approve",
                rule_id="R01",
                reason="Meal cap check",
                model_version="test",
                sql_flags=fl,
            ),
        )
        results.append(decision.decision)

    try:
        t1 = threading.Thread(target=worker, args=(1,))
        t2 = threading.Thread(target=worker, args=(2,))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert sorted(results) == ["approve", "reject"]
    finally:
        with get_connection() as c:
            with c.cursor() as cur:
                cur.execute("DELETE FROM claims WHERE employee_id = %s;", (emp,))
            c.commit()
