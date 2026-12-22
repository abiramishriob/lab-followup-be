"""Request and response shapes of the shared contract (functional-spec section 2).

Every field name is snake_case and the front end uses it unchanged (BR5.1).
Load and worklist are the U1 subset: later units only add fields (BR5.2).
Clear, mark, undo and ledger are declared with their final shapes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

MarkValue = Literal["No Action Needed", "Booked", "Contacted", "No response"]


class _Shape(BaseModel):
    """Base for every contract shape. Extra fields are not forbidden, because
    later units add fields to load and worklist without breaking U1 (BR5.2).
    """


class Health(_Shape):
    status: Literal["ok"] = Field(description="Always `ok` while the back end runs (BR5.3).")


class RejectedRow(_Shape):
    """One data row that could not be stored at all (BR8.5; U2)."""

    row_number: int = Field(
        ge=2, description="The row's line in the file, header counted as row 1."
    )
    reason: str = Field(description='U2\'s only rejection reason: "No patient ID".')


class LoadReport(_Shape):
    """BR10.2: rows_read = results_added + results_updated + len(rows_rejected)."""

    rows_read: int = Field(ge=0, description="Data rows in the file, header excluded.")
    rows_stored: int = Field(
        ge=0, description="Rows kept and stored (results_added + results_updated)."
    )
    rows_skipped: int = Field(ge=0, description="Rows skipped because patient_id was blank.")
    results_added: int = Field(
        ge=0, description="Rows stored as a new Result, no match found (U2)."
    )
    results_updated: int = Field(
        ge=0, description="Rows matched to a stored Result and merged into it (U2)."
    )
    rows_rejected: list[RejectedRow] = Field(
        default_factory=list, description="Rows not stored at all, with their reason (U2)."
    )
    rows_flagged: int = Field(
        ge=0,
        description="Stored rows (added or updated) with a non-empty missing_information (U2).",
    )


class ScorePartSchema(_Shape):
    """One line of a priority score's breakdown (entities.md ScorePart; FR8.3,
    "Why this rank"). A part with 0 points is never included (BR14.1).
    """

    part: Literal[
        "Test weight",
        "Band",
        "Retest ordered",
        "Days overdue",
        "Missing information",
        "Unanswered contacts",
    ]
    points: int = Field(ge=0)


class WorklistItem(_Shape):
    """One open Result (U1's Abnormal-only shape, grown by U3 to every open
    item: BR12, fully scored (BR14), reasoned and ordered (BR15, BR16)). The
    same shape serves both the worklist list and item detail (BR17.3, Q1);
    recomputed fresh on every read, never persisted (logical-components.md).
    """

    result_id: str
    patient_id: str
    patient_name: str | None
    test_type: str
    value: str = Field(description="Exactly as read from the file.")
    unit: str | None
    band: Literal["Normal", "Borderline", "Abnormal"] | None = Field(
        default=None,
        description=(
            "Omitted/null for an Unbanded item that is open only because it is "
            "flagged for missing information (BR12.4, entities.md)."
        ),
    )
    lab: str | None = Field(default=None, description="The lab's own name.")
    lab_range: str | None = Field(
        default=None,
        description="The lab's own printed range, for information only; never bands (BR11.2).",
    )
    ordering_clinician: str | None = None
    date_ordered: str | None = Field(
        default=None, description="Year-month-day, exactly as read from the file."
    )
    days_overdue: int | None = Field(
        default=None,
        ge=0,
        description="Present only when overdue by either clock (BR13.1-BR13.3).",
    )
    score: int = Field(
        ge=0,
        description="Sum of score_parts' points (BR14.1); 0 for a Normal, complete, "
        "on-time item (BR14.8).",
    )
    score_parts: list[ScorePartSchema] = Field(
        default_factory=list, description="Only the parts with points > 0 (BR14.1)."
    )
    reason: str = Field(description="FR9 phrases joined by '; ', in FR9's table order (BR16.1).")
    next_step: str = Field(
        description="The FR9 step of the first matching condition, or the unanswered-calls "
        "override (BR16.2)."
    )
    unanswered_contacts: int | None = Field(
        default=None,
        ge=0,
        description="The patient's unanswered-contact count (BR14.7); omitted/null while "
        "0 (always 0 until U4 ships).",
    )


class WorklistResponse(_Shape):
    items: list[WorklistItem] = Field(description="In BR15.1 order.")
    results_stored: int = Field(
        ge=0, description="How many Results are stored, so an empty list can say why (BR17.2)."
    )


class ErrorBody(_Shape):
    message: str = Field(description="A plain sentence the front end shows as it is (BR5.6).")


class MarkRequest(_Shape):
    result_id: str
    mark: MarkValue


class Mark(_Shape):
    mark_id: str
    result_id: str
    mark: MarkValue
    marked_at: datetime


ClosingMarkValue = Literal["No Action Needed", "Booked", "Contacted"]


class DoneItem(_Shape):
    """One row of the Done tab (BR19.1): a closed item with its closing mark.
    Not ranked, so it has no score, reason or next step.
    """

    result_id: str
    mark_id: str = Field(description="Send this to DELETE /marks/{mark_id} to undo.")
    mark: ClosingMarkValue
    marked_at: datetime
    patient_name: str | None = None
    test_type: str | None = None
    band: Literal["Normal", "Borderline", "Abnormal", "Unbanded"]
    lab: str | None = None
    lab_range: str | None = None
    ordering_clinician: str | None = None


class DoneResponse(_Shape):
    items: list[DoneItem] = Field(description="Newest closing mark first (BR19.1).")


class LedgerEntry(_Shape):
    entry_id: str
    patient_id: str
    result_id: str | None
    test_type: str | None
    entry: MarkValue
    source: Literal["coordinator", "file"]
    recorded_at: datetime


class LedgerResponse(_Shape):
    patient_id: str
    entries: list[LedgerEntry]


class ClearResponse(_Shape):
    cleared: Literal[True]


class UndoResponse(_Shape):
    undone: Literal[True]
