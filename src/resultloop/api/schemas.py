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


class LoadReport(_Shape):
    """BR1.5: rows_read = rows_stored + rows_skipped."""

    rows_read: int = Field(ge=0, description="Data rows in the file, header excluded.")
    rows_stored: int = Field(ge=0, description="Rows kept and stored.")
    rows_skipped: int = Field(ge=0, description="Rows skipped because patient_id was blank.")


class WorklistItem(_Shape):
    """One stored Result the team catalogue labels Abnormal (BR3.1, BR3.3)."""

    result_id: str
    patient_id: str
    patient_name: str | None
    test_type: str
    value: str = Field(description="Exactly as read from the file.")
    unit: str | None
    band: Literal["Abnormal"]
    date_resulted: str = Field(description="Year-month-day, exactly as read from the file.")


class WorklistResponse(_Shape):
    items: list[WorklistItem] = Field(description="In BR3.2 order.")
    results_stored: int = Field(
        ge=0, description="How many Results are stored, so an empty list can say why (BR3.4)."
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
