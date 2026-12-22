"""Data access for stored Results and LedgerEntries. Every SQLAlchemy or
``sqlite3`` error is turned into :class:`~resultloop.errors.StorageError` here.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, bindparam, delete, func, insert, select, tuple_, update
from sqlalchemy.exc import SQLAlchemyError

from resultloop.errors import StorageError
from resultloop.service import worklist_rules
from resultloop.storage.engine import Storage
from resultloop.storage.tables import ledger_entries, results

# BR3.2: older result date first, then patient ID, then test type, then row number.
_WORKLIST_ORDER = (
    results.c.date_resulted,
    results.c.patient_id,
    results.c.test_type,
    results.c.row_number,
)

# The Add-on-top match identity (entities.md Result.identity_for_matching; BR7.3).
_MATCH_COLUMNS = (results.c.patient_id, results.c.test_type, results.c.date_ordered, results.c.lab)

# SQLite's bound-parameter limit is 999; 4 columns x 200 tuples = 800, safely
# under it (performance-design "Bulk match lookup").
_MATCH_CHUNK_SIZE = 200

MatchKey = tuple[str, str, str, str]

# BR18.2: these three marks close an item; "No response" never does (BR18.3).
CLOSING_MARKS: tuple[str, ...] = ("No Action Needed", "Booked", "Contacted")

# BR18.5: the same mark on the same item inside this window is one mark.
DOUBLE_SUBMIT_WINDOW = timedelta(seconds=2)

_closing_result_ids = select(ledger_entries.c.result_id).where(
    ledger_entries.c.source == "coordinator",
    ledger_entries.c.entry.in_(CLOSING_MARKS),
    ledger_entries.c.result_id.is_not(None),
)


@dataclass(frozen=True)
class LoadPlan:
    """Every write a load makes, decided by the classify phase before any
    write transaction opens (NFR Design Q3; BR8.6's two-phase shape).
    """

    clear: bool
    added_rows: list[dict[str, Any]] = field(default_factory=list)
    updated_rows: list[dict[str, Any]] = field(default_factory=list)
    # Result ids whose file-seeded ledger entries are replaced (BR7.5); ignored
    # when ``clear`` is set, because a clear removes every LedgerEntry anyway.
    ledger_delete_result_ids: list[str] = field(default_factory=list)
    ledger_insert_rows: list[dict[str, Any]] = field(default_factory=list)


def _chunked(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


@contextmanager
def _storage_errors(message: str) -> Iterator[None]:
    try:
        yield
    except (SQLAlchemyError, sqlite3.Error) as exc:
        raise StorageError(message) from exc


class Repository:
    def __init__(self, storage: Storage) -> None:
        self._storage = storage
        # Test hook: called inside the write transaction right after BEGIN
        # IMMEDIATE, so a test can pause a load while it holds the write lock.
        self.after_begin_hook: Callable[[], None] | None = None

    def find_matches(self, keys: Sequence[MatchKey]) -> dict[MatchKey, dict[str, Any]]:
        """The stored Result for each matching key (BR7.3), keyed by the
        4-field match identity. A bulk ``SELECT ... WHERE (...) IN (...)``,
        chunked to stay under SQLite's bound-parameter limit, inside one read
        transaction (performance-design "Bulk match lookup"; NFR6.9: bound
        parameters only, never string interpolation).
        """
        matches: dict[MatchKey, dict[str, Any]] = {}
        distinct = list(dict.fromkeys(keys))  # stable de-duplication
        if not distinct:
            return matches
        with (
            _storage_errors("Reading stored results failed."),
            self._storage.read.begin() as conn,
        ):
            key_tuple = tuple_(*_MATCH_COLUMNS)
            for chunk in _chunked(distinct, _MATCH_CHUNK_SIZE):
                query = select(results).where(key_tuple.in_(chunk))
                for row in conn.execute(query).mappings():
                    stored_key: MatchKey = (
                        row["patient_id"],
                        row["test_type"],
                        row["date_ordered"],
                        row["lab"],
                    )
                    matches[stored_key] = dict(row)
        return matches

    def apply_load(self, plan: LoadPlan) -> None:
        """Every write a load makes, in one ``BEGIN IMMEDIATE`` transaction
        (BR8.6): clear (BR7.2) when asked, then bulk-insert the added rows,
        bulk-update the matched rows, replace the stored, file-seeded ledger
        entries for every row touched (BR7.5), and insert the fresh ones.
        """
        with (
            _storage_errors("Storing the loaded results failed."),
            self._storage.write.begin() as conn,
        ):
            if self.after_begin_hook is not None:
                self.after_begin_hook()
            if plan.clear:
                conn.execute(delete(results))
                conn.execute(delete(ledger_entries))
            if plan.added_rows:
                conn.execute(insert(results), [dict(row) for row in plan.added_rows])
            if plan.updated_rows:
                self._bulk_update_results(conn, plan.updated_rows)
            if not plan.clear and plan.ledger_delete_result_ids:
                conn.execute(
                    delete(ledger_entries).where(
                        ledger_entries.c.source == "file",
                        ledger_entries.c.result_id.in_(plan.ledger_delete_result_ids),
                    )
                )
            if plan.ledger_insert_rows:
                conn.execute(insert(ledger_entries), [dict(row) for row in plan.ledger_insert_rows])

    @staticmethod
    def _bulk_update_results(conn: Connection, updated_rows: Sequence[Mapping[str, Any]]) -> None:
        # One UPDATE statement, run as one executemany (performance-design
        # "One bulk write"); the WHERE-clause bind param is named apart from
        # any column so it never collides with a column named ``result_id``.
        stmt = update(results).where(results.c.result_id == bindparam("_match_id"))
        params = [{**dict(row), "_match_id": row["result_id"]} for row in updated_rows]
        conn.execute(stmt, params)

    def count_results(self) -> int:
        with (
            _storage_errors("Counting stored results failed."),
            self._storage.read.begin() as conn,
        ):
            return self._count(conn)

    def read_open_items(self, as_of: date, clinician: str | None = None) -> list[dict[str, Any]]:
        """Every stored Result that is an open item (BR12.1-BR12.6), optionally
        narrowed to one `ordering_clinician` (BR17.1). The clinician value is
        always bound as a parameter, never concatenated into the query
        (NFR6.11); a value with no match (including one containing `'`, `;`
        or `--`) simply returns no rows.

        The open-item decision itself (BR12) and the overdue clocks it needs
        (BR13) live in `worklist_rules`, the isolated module that owns them
        (nfr-design Q2) — this method only runs the parameterised read and
        applies that one predicate per row.
        """
        with _storage_errors("Reading the worklist failed."), self._storage.read.begin() as conn:
            # BR18.2: a closing coordinator mark takes the Result off the Open tab.
            query = (
                select(results)
                .where(results.c.result_id.not_in(_closing_result_ids))
                .order_by(*_WORKLIST_ORDER)
            )
            params: dict[str, Any] = {}
            if clinician is not None and clinician != "All":
                query = query.where(results.c.ordering_clinician == bindparam("clinician_name"))
                params["clinician_name"] = clinician
            rows = (dict(row) for row in conn.execute(query, params).mappings())
            return [row for row in rows if worklist_rules.is_open_row(row, as_of)]

    def find_by_id(self, result_id: str) -> dict[str, Any] | None:
        """The stored Result for one `result_id` (BR17.3's item detail), or
        `None` when it does not exist. Bound as a parameter (NFR6.11).
        """
        with _storage_errors("Reading the result failed."), self._storage.read.begin() as conn:
            query = select(results).where(results.c.result_id == bindparam("result_id"))
            row = conn.execute(query, {"result_id": result_id}).mappings().first()
            return dict(row) if row is not None else None

    def insert_mark(self, result_id: str, mark: str, now: datetime) -> dict[str, Any] | None:
        """Record one coordinator mark (BR18.1, BR18.3), or return the existing
        one when the same mark was recorded on the same Result within
        `DOUBLE_SUBMIT_WINDOW` (BR18.5). `None` when the Result does not exist.
        The check and the insert share one `BEGIN IMMEDIATE` transaction, so two
        simultaneous taps cannot both insert. All values are bound parameters.
        """
        with _storage_errors("Saving the mark failed."), self._storage.write.begin() as conn:
            result = (
                conn.execute(
                    select(results.c.patient_id, results.c.test_type).where(
                        results.c.result_id == bindparam("result_id")
                    ),
                    {"result_id": result_id},
                )
                .mappings()
                .first()
            )
            if result is None:
                return None
            recent = (
                conn.execute(
                    select(ledger_entries)
                    .where(
                        ledger_entries.c.result_id == bindparam("result_id"),
                        ledger_entries.c.entry == bindparam("mark"),
                        ledger_entries.c.source == "coordinator",
                        ledger_entries.c.recorded_at >= bindparam("since"),
                    )
                    .order_by(ledger_entries.c.recorded_at.desc())
                    .limit(1),
                    {
                        "result_id": result_id,
                        "mark": mark,
                        "since": (now - DOUBLE_SUBMIT_WINDOW).isoformat(),
                    },
                )
                .mappings()
                .first()
            )
            if recent is not None:
                return dict(recent)
            row = {
                "entry_id": str(uuid.uuid4()),
                "patient_id": result["patient_id"],
                "result_id": result_id,
                "test_type": result["test_type"],
                "entry": mark,
                "source": "coordinator",
                "recorded_at": now.isoformat(),
            }
            conn.execute(insert(ledger_entries), row)
            return row

    def delete_mark(self, mark_id: str) -> bool:
        """Undo (BR19.2-BR19.4): delete a coordinator-sourced entry. False when
        no such entry exists, whether the id is unknown or names a file-sourced
        row (the caller answers the same 404 for both, NFR6.15).
        """
        with _storage_errors("Undoing the mark failed."), self._storage.write.begin() as conn:
            outcome = conn.execute(
                delete(ledger_entries).where(
                    ledger_entries.c.entry_id == bindparam("mark_id"),
                    ledger_entries.c.source == "coordinator",
                ),
                {"mark_id": mark_id},
            )
            return outcome.rowcount > 0

    def read_done_items(self) -> list[dict[str, Any]]:
        """Every closed Result with its newest closing mark, newest mark first
        (BR19.1). One row per Result, even if it was closed more than once.
        """
        with _storage_errors("Reading the Done list failed."), self._storage.read.begin() as conn:
            query = (
                select(
                    ledger_entries.c.entry_id.label("mark_id"),
                    ledger_entries.c.result_id,
                    ledger_entries.c.entry.label("mark"),
                    ledger_entries.c.recorded_at.label("marked_at"),
                    results.c.patient_name,
                    results.c.test_type,
                    results.c.band,
                    results.c.lab,
                    results.c.lab_range,
                    results.c.ordering_clinician,
                )
                .join(results, results.c.result_id == ledger_entries.c.result_id)
                .where(
                    ledger_entries.c.source == "coordinator",
                    ledger_entries.c.entry.in_(CLOSING_MARKS),
                )
                .order_by(ledger_entries.c.recorded_at.desc(), ledger_entries.c.entry_id)
            )
            seen: set[str] = set()
            items: list[dict[str, Any]] = []
            for row in conn.execute(query).mappings():
                if row["result_id"] not in seen:
                    seen.add(row["result_id"])
                    items.append(dict(row))
            return items

    def read_ledger(self, patient_id: str) -> list[dict[str, Any]]:
        """Every ledger entry for one patient, newest first (BR20.1); an empty
        list for an unknown patient (BR20.2).
        """
        with _storage_errors("Reading the ledger failed."), self._storage.read.begin() as conn:
            query = (
                select(ledger_entries)
                .where(ledger_entries.c.patient_id == bindparam("patient_id"))
                .order_by(ledger_entries.c.recorded_at.desc(), ledger_entries.c.entry_id)
            )
            return [dict(r) for r in conn.execute(query, {"patient_id": patient_id}).mappings()]

    def count_unanswered_contacts(self, patient_ids: Sequence[str]) -> dict[str, int]:
        """Per patient, the number of "No response" entries, coordinator or file
        sourced alike (BR20.3, BR20.4). Patients with none are absent.
        """
        counts: dict[str, int] = {}
        distinct = list(dict.fromkeys(patient_ids))
        if not distinct:
            return counts
        with (
            _storage_errors("Counting unanswered contacts failed."),
            self._storage.read.begin() as conn,
        ):
            for chunk in _chunked(distinct, _MATCH_CHUNK_SIZE):
                query = (
                    select(ledger_entries.c.patient_id, func.count().label("n"))
                    .where(
                        ledger_entries.c.entry == "No response",
                        ledger_entries.c.patient_id.in_(chunk),
                    )
                    .group_by(ledger_entries.c.patient_id)
                )
                for row in conn.execute(query):
                    counts[row.patient_id] = int(row.n)
        return counts

    @staticmethod
    def _count(conn: Connection) -> int:
        return int(conn.execute(select(func.count()).select_from(results)).scalar_one())
