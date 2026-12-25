"""API smoke tests. A fake Services object stands in for the DB and pipeline."""
import pytest
from fastapi.testclient import TestClient

from backend.api.main import app, get_services
from backend.api.schemas import (
    ClaimDetail, EvaluateResponse, HealthResponse, PolicyIngestResponse,
)
from backend.api.services import ServiceUnavailable, UnreadableBill

FORM = {
    "employee_id": "E101", "grade": "G4", "trip_purpose": "Client visit",
    "travel_start": "2025-03-03", "travel_end": "2025-03-05",
}
PDF = b"%PDF-1.4 fake bill content"


class FakeServices:
    def __init__(self, healthy=True, fail=None):
        self.healthy = healthy
        self.fail = fail
        self.evaluated = []

    def health(self):
        if self.healthy:
            return HealthResponse(status="ok", database=True, active_policy=True)
        return HealthResponse(status="unavailable", database=False, active_policy=False,
                              detail="database unreachable")

    def ingest_policy(self, file):
        return PolicyIngestResponse(policy_version=2, sha256="ab" * 32, rule_count=17, activated=True)

    def evaluate(self, claim, bill):
        if self.fail:
            raise self.fail
        self.evaluated.append((claim, bill))
        return EvaluateResponse(claim_id=1, audit_id=7, decision="approve", rule_id="R03",
                                reason="Within the daily meal cap.", policy_version=2)

    def get_claim(self, claim_id):
        if claim_id != 1:
            return None
        return ClaimDetail(claim_id=1, claim={"employee_id": "E101"}, audit={"latency_ms": 12})


@pytest.fixture
def fake():
    return FakeServices()


@pytest.fixture
def client(fake):
    app.dependency_overrides[get_services] = lambda: fake
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def post_claim(client, form=None, files=None):
    files = files if files is not None else {"bill": ("bill.pdf", PDF, "application/pdf")}
    return client.post("/claims/evaluate", data=form if form is not None else FORM, files=files)


def test_health_returns_200_when_db_and_policy_present(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_health_returns_503_when_database_down(fake, client):
    fake.healthy = False
    r = client.get("/health")
    assert r.status_code == 503
    assert r.json()["database"] is False


def test_version_reports_sha_and_model(client, monkeypatch):
    monkeypatch.setenv("GIT_SHA", "abc1234")
    monkeypatch.setenv("MODEL_NAME", "test-model")
    r = client.get("/version")
    assert r.status_code == 200
    assert r.json() == {"git_sha": "abc1234", "model_version": "test-model"}


def test_evaluate_returns_decision_rule_reason_and_audit_id(client, fake):
    r = post_claim(client)
    assert r.status_code == 200
    body = r.json()
    assert body["decision"] == "approve"
    assert body["rule_id"] == "R03"
    assert body["reason"]
    assert body["audit_id"] == 7
    assert fake.evaluated[0][0].employee_id == "E101"


def test_evaluate_rejects_missing_bill_file(client):
    r = post_claim(client, files={"x": ("x.txt", b"hi", "text/plain")})
    assert r.status_code == 422
    assert r.json()["error"] == "file_missing"


def test_evaluate_rejects_unsupported_extension(client):
    r = post_claim(client, files={"bill": ("bill.exe", b"MZ....", "application/octet-stream")})
    assert r.status_code == 415
    assert r.json()["error"] == "unsupported_file_type"


def test_evaluate_rejects_empty_file(client):
    r = post_claim(client, files={"bill": ("bill.txt", b"   \n", "text/plain")})
    assert r.status_code == 422
    assert r.json()["error"] == "file_empty"


def test_evaluate_rejects_corrupt_pdf(client):
    r = post_claim(client, files={"bill": ("bill.pdf", b"not a pdf at all", "application/pdf")})
    assert r.status_code == 422
    assert r.json()["error"] == "file_corrupt"


def test_evaluate_rejects_oversized_file(client, monkeypatch):
    monkeypatch.setenv("MAX_BILL_BYTES", "100")
    r = post_claim(client, files={"bill": ("bill.txt", b"a" * 500, "text/plain")})
    assert r.status_code == 413
    assert r.json()["error"] == "file_too_large"


def test_evaluate_rejects_missing_form_field(client):
    form = {k: v for k, v in FORM.items() if k != "employee_id"}
    r = post_claim(client, form=form)
    assert r.status_code == 422
    assert r.json()["error"] == "invalid_request"


def test_evaluate_rejects_inverted_travel_dates(client):
    r = post_claim(client, form={**FORM, "travel_start": "2025-03-06"})
    assert r.status_code == 422
    assert r.json()["error"] == "invalid_claim"


def test_evaluate_rejects_blank_employee_id(client):
    r = post_claim(client, form={**FORM, "employee_id": "   "})
    assert r.status_code == 422


def test_evaluate_unreadable_bill_maps_to_422(fake, client):
    fake.fail = UnreadableBill("could not read PDF")
    r = post_claim(client)
    assert r.status_code == 422
    assert r.json()["error"] == "unreadable_document"


def test_evaluate_fails_closed_with_503_when_dependency_down(fake, client):
    fake.fail = ServiceUnavailable("db down")
    r = post_claim(client)
    assert r.status_code == 503
    assert "decision" not in r.json()


def test_evaluate_unexpected_error_returns_503_without_stack_trace(fake, client):
    fake.fail = RuntimeError("secret internal detail")
    r = post_claim(client)
    assert r.status_code == 503
    assert "secret internal detail" not in r.text
    assert "Traceback" not in r.text


def test_get_claim_returns_detail(client):
    r = client.get("/claims/1")
    assert r.status_code == 200
    assert r.json()["claim_id"] == 1


def test_get_claim_404_for_unknown_id(client):
    r = client.get("/claims/999")
    assert r.status_code == 404
    assert r.json()["error"] == "claim_not_found"


def test_get_claim_non_integer_id_is_422(client):
    assert client.get("/claims/abc").status_code == 422


def test_policy_ingest_accepts_markdown(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    r = client.post(
        "/policy/ingest",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("policy.md", b"# Policy\nR01 ...", "text/markdown")},
    )
    assert r.status_code == 201
    assert r.json()["policy_version"] == 2


def test_policy_ingest_rejects_unsupported_type(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    r = client.post(
        "/policy/ingest",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("policy.docx", b"PK..", "application/zip")},
    )
    assert r.status_code == 415


def test_policy_ingest_requires_admin_key(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "secret-admin")
    r_missing = client.post("/policy/ingest", files={"file": ("policy.md", b"# Policy\nR01 ...", "text/markdown")})
    assert r_missing.status_code == 401
    r_wrong = client.post(
        "/policy/ingest",
        headers={"X-Admin-Key": "wrong"},
        files={"file": ("policy.md", b"# Policy\nR01 ...", "text/markdown")},
    )
    assert r_wrong.status_code == 401

    monkeypatch.delenv("ADMIN_API_KEY", raising=False)
    r_unset = client.post(
        "/policy/ingest",
        headers={"X-Admin-Key": "secret-admin"},
        files={"file": ("policy.md", b"# Policy\nR01 ...", "text/markdown")},
    )
    assert r_unset.status_code == 401


def test_version_prefers_configured_gemini_or_groq_model(client, monkeypatch):
    monkeypatch.delenv("MODEL_NAME", raising=False)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    r = client.get("/version")
    assert r.status_code == 200
    assert r.json()["model_version"] == "gemini-3.5-flash-lite"


def test_default_services_fail_closed_before_teammate_modules_exist(monkeypatch):
    """Real PipelineServices must never raise from /health; it reports unavailable."""
    from backend.api.services import PipelineServices
    monkeypatch.setenv("DATABASE_URL", "")
    result = PipelineServices().health()
    assert result.status == "unavailable"


def test_meal_lock_not_held_during_llm_call(monkeypatch):
    """evaluate_with_day_lock must run decide_fn before acquiring pg_advisory_xact_lock."""
    from contextlib import nullcontext
    from datetime import date
    from decimal import Decimal

    from backend.contracts import ClaimDecision, ClaimForm, ExtractedBill, SQLFlags
    from backend.db import queries

    events: list[str] = []

    class _FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock" in sql:
                events.append("lock_acquired")

        def fetchone(self):
            return (1,)

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def transaction(self):
            events.append("tx_enter")
            return nullcontext()

        def cursor(self):
            return _FakeCursor()

    monkeypatch.setattr(queries, "get_connection", lambda *a, **kw: _FakeConn())
    monkeypatch.setattr(queries, "compute_sql_flags", lambda *a, **kw: SQLFlags())
    monkeypatch.setattr(queries, "_compute_sql_flags_with_conn", lambda *a, **kw: SQLFlags())
    monkeypatch.setattr(queries, "_save_in_open_tx", lambda *a, **kw: (10, 20))

    def _slow_decide(bill, claim, flags):
        events.append("decide_fn")
        return ClaimDecision(
            decision="approve",
            rule_id="R01",
            reason="Within cap.",
            model_version="test",
            sql_flags=flags,
        )

    claim = ClaimForm(
        employee_id="E1",
        grade="L2",
        trip_purpose="Client visit",
        travel_start=date(2026, 12, 10),
        travel_end=date(2026, 12, 11),
    )
    bill = ExtractedBill(
        vendor="Cafe",
        bill_number="B-1",
        bill_date=date(2026, 12, 10),
        amount=Decimal("200"),
        category="meal",
    )
    queries.evaluate_with_day_lock(claim, bill, _slow_decide)
    assert events.index("decide_fn") < events.index("tx_enter") < events.index("lock_acquired")
