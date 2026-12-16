"""Routes. HTTP only: shapes and status codes; no SQL and no rules."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from resultloop.api.schemas import (
    ClearResponse,
    ErrorBody,
    Health,
    LedgerResponse,
    LoadReport,
    Mark,
    UndoResponse,
    WorklistItem,
    WorklistResponse,
)
from resultloop.errors import NOT_IMPLEMENTED_MESSAGE, LoadRefused, error_body
from resultloop.service import loader
from resultloop.service.upload_reader import read_csv_upload
from resultloop.service.worklist import get_worklist

router = APIRouter()


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    descriptions = {
        400: "Refused: the request or file could not be used.",
        413: "Refused: files are limited to 5 MB and 5,000 rows (BR1.6).",
        500: "Unexpected failure; nothing stored changed.",
        501: "Not implemented yet (BR5.2).",
    }
    return {code: {"model": ErrorBody, "description": descriptions[code]} for code in codes}


def _not_built() -> JSONResponse:
    """BR5.2: an endpoint not built yet answers 501 and changes nothing."""
    return error_body(501, NOT_IMPLEMENTED_MESSAGE)


@router.get(
    "/health",
    response_model=Health,
    summary="Health check",
    description='Answers 200 `{status: "ok"}` while the back end runs. '
    "Does not touch the database (BR5.3).",
    responses=_errors(500),
)
def health() -> Health:
    return Health(status="ok")


_CSV_UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": "The CSV results file (synthetic data only).",
                        }
                    },
                    "required": ["file"],
                }
            }
        },
    }
}


@router.post(
    "/results/load",
    response_model=LoadReport,
    summary="Load results",
    description=(
        "Loads a CSV results file with a `patient_id` header and replaces every stored "
        "Result (BR1.1, BR1.2). Rows with a blank `patient_id` are skipped and counted "
        "(BR1.3). Files over 5 MB or 5,000 data rows are refused (BR1.6). A failed load "
        "changes nothing (BR4.2). U2 adds the `mode` parameter and more report fields."
    ),
    responses=_errors(400, 413, 500),
    openapi_extra=_CSV_UPLOAD_BODY,
)
async def load_results(request: Request) -> LoadReport:
    # The body is streamed, never spooled to disk (security-design, NFR6.2).
    request_id = request.state.request_id
    try:
        body = await read_csv_upload(request.stream(), request.headers.get("content-type"))
    except LoadRefused as exc:
        loader.log_load(request_id, "refused", message=exc.message)
        raise
    repository = request.app.state.repository
    report = await run_in_threadpool(loader.load, body, repository, request_id)
    return LoadReport(
        rows_read=report.rows_read,
        rows_stored=report.rows_stored,
        rows_skipped=report.rows_skipped,
    )


@router.get(
    "/worklist",
    response_model=WorklistResponse,
    summary="Worklist",
    description=(
        "Stored Results the team catalogue labels Abnormal (BR3.1), ordered by result "
        "date, patient ID, test type and row number (BR3.2), plus `results_stored` so an "
        "empty list can say why (BR3.4). U2-U4 add item fields and a `clinician` filter."
    ),
    responses=_errors(500),
)
def worklist(request: Request) -> WorklistResponse:
    result = get_worklist(request.app.state.repository)
    return WorklistResponse(
        items=[WorklistItem(**item) for item in result.items],
        results_stored=result.results_stored,
    )


# ---- Declared with their final shapes; answer 501 until built (BR5.2) ----


@router.post(
    "/results/clear",
    status_code=200,
    response_model=None,
    summary="Clear all results (built in U2)",
    description="Removes all results, marks and ledgers. Answers 501 until U2 builds it.",
    responses={200: {"model": ClearResponse, "description": "Cleared."}, **_errors(500, 501)},
)
def clear_results() -> JSONResponse:
    return _not_built()


@router.post(
    "/marks",
    status_code=201,
    response_model=None,
    summary="Mark a result (built in U4)",
    description="Records a coordinator's mark on a Result. Answers 501 until U4 builds it.",
    responses={201: {"model": Mark, "description": "Marked."}, **_errors(500, 501)},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/MarkRequest"}}
            },
        }
    },
)
def create_mark() -> JSONResponse:
    # Takes no validated parameters, so it always answers 501, never a 400.
    return _not_built()


@router.delete(
    "/marks/{mark_id}",
    status_code=200,
    response_model=None,
    summary="Undo a mark (built in U4)",
    description="Undoes a mark. Answers 501 until U4 builds it.",
    responses={200: {"model": UndoResponse, "description": "Undone."}, **_errors(500, 501)},
)
def undo_mark(mark_id: str) -> JSONResponse:
    return _not_built()


@router.get(
    "/patients/{patient_id}/ledger",
    status_code=200,
    response_model=None,
    summary="Patient ledger (built in U4)",
    description="A patient's ledger entries. Answers 501 until U4 builds it.",
    responses={200: {"model": LedgerResponse, "description": "The ledger."}, **_errors(500, 501)},
)
def patient_ledger(patient_id: str) -> JSONResponse:
    return _not_built()
