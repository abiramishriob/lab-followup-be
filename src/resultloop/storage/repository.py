"""Data access for stored Results and LedgerEntries. Every SQLAlchemy or
``sqlite3`` error is turned into :class:`~resultloop.errors.StorageError` here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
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
            query = select(results).order_by(*_WORKLIST_ORDER)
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

    @staticmethod
    def _count(conn: Connection) -> int:
        return int(conn.execute(select(func.count()).select_from(results)).scalar_one())
