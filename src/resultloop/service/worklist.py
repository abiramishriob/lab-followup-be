"""The worklist reader (WF2; BR3.1, BR3.2, BR3.4)."""

from __future__ import annotations

from dataclasses import dataclass

from resultloop.storage.repository import Repository

ITEM_FIELDS: tuple[str, ...] = (
    "result_id",
    "patient_id",
    "patient_name",
    "test_type",
    "value",
    "unit",
    "band",
    "date_resulted",
)


@dataclass(frozen=True)
class Worklist:
    items: list[dict[str, str | None]]
    results_stored: int


def get_worklist(repository: Repository) -> Worklist:
    """Abnormal Results only (BR3.1), in BR3.2 order, plus the stored count so
    the page can tell "nothing loaded" from "nothing abnormal" (BR3.4). Both
    reads come from one read transaction.
    """
    view = repository.read_view()
    items = [{field: row[field] for field in ITEM_FIELDS} for row in view.abnormal]
    return Worklist(items=items, results_stored=view.results_stored)
