"""FastAPI app: /policy/ingest, /claims/evaluate, /claims/{id}, /health, /version."""
import logging
import secrets
from datetime import date

from fastapi import Depends, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.api import config
from backend.api.schemas import (
    ClaimDetail, EvaluateResponse, HealthResponse, PolicyIngestResponse, VersionResponse,
)
from backend.api.services import (
    PipelineServices, ServiceUnavailable, Services, UnreadableBill,
)
from backend.api.validation import (
    BILL_EXTENSIONS, POLICY_EXTENSIONS, ApiError, read_upload,
)
from backend.contracts import ClaimForm

log = logging.getLogger("api")

app = FastAPI(
    title="Expense Claim Checker",
    version="1.0.0",
    description="Approve / reject / needs_more_info decisions with cited policy rule IDs.",
)


def get_services() -> Services:
    return PipelineServices()


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code, "message": message})


@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
    return _error(exc.status_code, exc.code, exc.message)


@app.exception_handler(UnreadableBill)
async def _unreadable(_: Request, exc: UnreadableBill) -> JSONResponse:
    return _error(422, "unreadable_document", str(exc))


@app.exception_handler(ServiceUnavailable)
async def _unavailable(_: Request, exc: ServiceUnavailable) -> JSONResponse:
    log.error("service unavailable: %s", exc)
    return _error(503, "service_unavailable", "A required dependency is unavailable. No decision was made.")


@app.exception_handler(RequestValidationError)
async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
    return _error(422, "invalid_request", f"{where}: {first.get('msg', 'invalid input')}")


@app.exception_handler(Exception)
async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
    # Never leak a stack trace; and never return a decision when the pipeline failed (fail closed).
    log.exception("unhandled error")
    return _error(503, "pipeline_error", "The claim could not be evaluated. No decision was made.")


@app.get("/health", response_model=HealthResponse)
def health(services: Services = Depends(get_services)) -> JSONResponse:
    result = services.health()
    return JSONResponse(status_code=200 if result.status == "ok" else 503, content=result.model_dump())


@app.get("/version", response_model=VersionResponse)
def version() -> VersionResponse:
    return VersionResponse(git_sha=config.git_sha(), model_version=config.model_name())


def require_admin(x_admin_key: str = Header(default="")) -> None:
    """Protect policy ingestion with a constant-time admin key check (fail closed if unset)."""
    expected = config.admin_api_key()
    if not expected or not secrets.compare_digest(x_admin_key.encode(), expected.encode()):
        raise ApiError(401, "admin_key_required", "Valid X-Admin-Key header is required.")


@app.post(
    "/policy/ingest",
    response_model=PolicyIngestResponse,
    status_code=201,
    dependencies=[Depends(require_admin)],
)
async def ingest_policy(
    file: UploadFile | None = File(default=None),
    services: Services = Depends(get_services),
) -> PolicyIngestResponse:
    upload = await read_upload(file, POLICY_EXTENSIONS)
    return services.ingest_policy(upload)


@app.post("/claims/evaluate", response_model=EvaluateResponse)
async def evaluate_claim(
    employee_id: str = Form(...),
    grade: str = Form(...),
    trip_purpose: str = Form(...),
    travel_start: date = Form(...),
    travel_end: date = Form(...),
    manager_note: str | None = Form(default=None),
    bill: UploadFile | None = File(default=None),
    services: Services = Depends(get_services),
) -> EvaluateResponse:
    try:
        claim = ClaimForm(
            employee_id=employee_id.strip(), grade=grade.strip(), trip_purpose=trip_purpose.strip(),
            travel_start=travel_start, travel_end=travel_end, manager_note=manager_note,
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        raise ApiError(422, "invalid_claim", f"{first['loc'][0]}: {first['msg']}") from exc
    if claim.travel_end < claim.travel_start:
        raise ApiError(422, "invalid_claim", "travel_end must not be before travel_start.")
    upload = await read_upload(bill, BILL_EXTENSIONS)
    return services.evaluate(claim, upload)


@app.get("/claims/{claim_id}", response_model=ClaimDetail)
def get_claim(claim_id: int, services: Services = Depends(get_services)) -> ClaimDetail:
    detail = services.get_claim(claim_id)
    if detail is None:
        raise ApiError(404, "claim_not_found", f"No claim with id {claim_id}.")
    return detail
