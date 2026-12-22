"""Routes. HTTP only: shapes and status codes; no SQL and no rules."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from resultloop.api.schemas import (
    ClearResponse,
    DoneItem,
    DoneResponse,
    ErrorBody,
    Health,
    LedgerEntry,
    LedgerResponse,
    LoadReport,
    Mark,
    MarkRequest,
    RejectedRow,
    UndoResponse,
    WorklistItem,
    WorklistResponse,
)
from resultloop.errors import NOT_IMPLEMENTED_MESSAGE, LoadRefused, error_body
from resultloop.service import loader, worklist_rules
from resultloop.service.upload_reader import read_csv_upload

router = APIRouter()

# BR17.3/NFR6.13: the 404 names only the id the client itself supplied; this
# handler never calls build_worklist_item, so no other record's field can
# leak into the error body.
_RESULT_NOT_FOUND = "No result with id {result_id}."
_MARK_NOT_FOUND = "No mark with id {mark_id}."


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
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["clear_existing", "add_on_top"],
                            "description": (
                                "clear_existing removes all stored Results, Marks and "
                                "LedgerEntries before the file's rows are stored (BR7.2); "
                                "add_on_top keeps everything stored and matches duplicates "
                                "(BR7.3)."
                            ),
                        },
                    },
                    "required": ["file", "mode"],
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
        "Loads a CSV results file with a `patient_id` header and a `mode` "
        "(`clear_existing` or `add_on_top`, BR7.1). `clear_existing` replaces every "
        "stored Result (BR7.2); `add_on_top` matches each row to a stored Result by "
        "patient_id, test_type, date_ordered and lab and merges non-blank fields onto it "
        "(BR7.3, BR7.4). A row with a blank `patient_id` is rejected and the load "
        "continues (BR8.5). Files over 5 MB or 5,000 data rows are refused (BR8.4). A "
        "failed load changes nothing (BR8.6)."
    ),
    responses=_errors(400, 413, 500),
    openapi_extra=_CSV_UPLOAD_BODY,
)
async def load_results(request: Request) -> LoadReport:
    # The body is streamed, never spooled to disk (security-design, NFR6.2).
    request_id = request.state.request_id
    try:
        body, mode = await read_csv_upload(request.stream(), request.headers.get("content-type"))
    except LoadRefused as exc:
        loader.log_load(request_id, "refused", message=exc.message)
        raise
    repository = request.app.state.repository
    report = await run_in_threadpool(loader.load, body, repository, mode, request_id)
    return LoadReport(
        rows_read=report.rows_read,
        rows_stored=report.rows_stored,
        rows_skipped=report.rows_skipped,
        results_added=report.results_added,
        results_updated=report.results_updated,
        rows_rejected=[
            RejectedRow(row_number=r.row_number, reason=r.reason) for r in report.rows_rejected
        ],
        rows_flagged=report.rows_flagged,
    )


@router.get(
    "/worklist",
    response_model=WorklistResponse,
    summary="Worklist",
    description=(
        "Every open Result (BR12.1-BR12.6), banded (BR11.1), scored and reasoned "
        "(BR14, BR16), in BR15.1 order, plus `results_stored` so an empty list can say "
        "why (BR17.2). An optional `clinician` query parameter narrows the list to one "
        "ordering_clinician, keeping the ranked order (BR17.1); omitted or `All` returns "
        "every clinician's items."
    ),
    responses=_errors(500),
)
def worklist(request: Request, clinician: str | None = None) -> WorklistResponse:
    repository = request.app.state.repository
    as_of = date.today()
    rows = repository.read_open_items(as_of, clinician)
    counts = repository.count_unanswered_contacts([row["patient_id"] for row in rows])
    items = [
        worklist_rules.build_worklist_item(row, as_of, counts.get(row["patient_id"], 0))
        for row in rows
    ]
    items = worklist_rules.sort_items(items)
    return WorklistResponse(
        items=[WorklistItem(**item) for item in items],
        results_stored=repository.count_results(),
    )


# ---- Declared with their final shapes; answer 501 until built (BR5.2) ----


@router.post(
    "/results/clear",
    status_code=200,
    response_model=None,
    summary="Clear all results (reserved; not built)",
    description=(
        "Reserved for a future unit that needs clearing as its own call. U2 builds Clear "
        "existing as `mode=clear_existing` on `POST /results/load` instead (BR7.1, BR7.2), "
        "so this endpoint still answers 501 and changes nothing."
    ),
    responses={200: {"model": ClearResponse, "description": "Cleared."}, **_errors(500, 501)},
)
def clear_results() -> JSONResponse:
    return _not_built()


@router.get(
    "/results/{result_id}",
    response_model=WorklistItem,
    summary="Item detail",
    description=(
        "One Result by id, in the same WorklistItem shape as a worklist row (BR17.3), "
        "open or not (Q1). 404 when the id does not name a stored Result."
    ),
    responses={
        404: {"model": ErrorBody, "description": "No stored Result has that id."},
        **_errors(500),
    },
)
def result_detail(request: Request, result_id: str) -> WorklistItem | JSONResponse:
    row = request.app.state.repository.find_by_id(result_id)
    if row is None:
        return error_body(404, _RESULT_NOT_FOUND.format(result_id=result_id))
    as_of = date.today()
    counts = request.app.state.repository.count_unanswered_contacts([row["patient_id"]])
    item = worklist_rules.build_worklist_item(row, as_of, counts.get(row["patient_id"], 0))
    return WorklistItem(**item)


@router.post(
    "/marks",
    status_code=201,
    response_model=Mark,
    summary="Mark a result",
    description=(
        "Records one coordinator mark on a Result (BR18.1). No Action Needed, Booked and "
        "Contacted close the item (BR18.2); No response never does (BR18.3). Any mark is "
        "accepted whatever the band (BR18.4). The same mark on the same Result within 2 "
        "seconds returns the existing mark and stores nothing new (BR18.5)."
    ),
    responses={
        404: {"model": ErrorBody, "description": "No stored Result has that id."},
        **_errors(400, 500),
    },
)
def create_mark(request: Request, body: MarkRequest) -> Mark | JSONResponse:
    saved = request.app.state.repository.insert_mark(
        body.result_id, body.mark, request.app.state.now()
    )
    if saved is None:
        return error_body(404, _RESULT_NOT_FOUND.format(result_id=body.result_id))
    return Mark(
        mark_id=saved["entry_id"],
        result_id=saved["result_id"],
        mark=saved["entry"],
        marked_at=saved["recorded_at"],
    )


@router.delete(
    "/marks/{mark_id}",
    status_code=200,
    response_model=UndoResponse,
    summary="Undo a mark",
    description=(
        "Deletes a coordinator-made mark (BR19.2, BR19.3). The item reopens or the unanswered "
        "count drops on the next read. 404 for an unknown id or a file-sourced entry, with the "
        "same wording for both (BR19.4)."
    ),
    responses={
        404: {"model": ErrorBody, "description": "No coordinator mark has that id."},
        **_errors(500),
    },
)
def undo_mark(request: Request, mark_id: str) -> UndoResponse | JSONResponse:
    if not request.app.state.repository.delete_mark(mark_id):
        return error_body(404, _MARK_NOT_FOUND.format(mark_id=mark_id))
    return UndoResponse(undone=True)


@router.get(
    "/done",
    response_model=DoneResponse,
    summary="Done list",
    description="Every closed item with its closing mark, newest first (BR19.1).",
    responses=_errors(500),
)
def done(request: Request) -> DoneResponse:
    rows = request.app.state.repository.read_done_items()
    return DoneResponse(items=[DoneItem(**row) for row in rows])


@router.get(
    "/patients/{patient_id}/ledger",
    status_code=200,
    response_model=LedgerResponse,
    summary="Patient ledger",
    description=(
        "Every mark and unanswered contact for a patient, coordinator and file entries alike, "
        "newest first (BR20.1). An unknown patient gets 200 with an empty list (BR20.2)."
    ),
    responses=_errors(500),
)
def patient_ledger(request: Request, patient_id: str) -> LedgerResponse:
    entries = request.app.state.repository.read_ledger(patient_id)
    return LedgerResponse(patient_id=patient_id, entries=[LedgerEntry(**e) for e in entries])
