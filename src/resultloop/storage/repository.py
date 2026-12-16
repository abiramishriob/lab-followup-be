"""Data access for stored Results. Every SQLAlchemy or ``sqlite3`` error is
turned into :class:`~resultloop.errors.StorageError` here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, delete, func, insert, select
from sqlalchemy.exc import SQLAlchemyError

from resultloop.errors import StorageError
from resultloop.storage.engine import Storage
from resultloop.storage.tables import results

# BR3.2: older result date first, then patient ID, then test type, then row number.
_WORKLIST_ORDER = (
    results.c.date_resulted,
    results.c.patient_id,
    results.c.test_type,
    results.c.row_number,
)


@dataclass(frozen=True)
class WorklistView:
    """Both worklist reads, taken in one read transaction."""

    abnormal: list[dict[str, Any]]
    results_stored: int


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

    def replace_all(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Delete every stored Result and insert ``rows``, all or nothing
        (BR1.2, BR4.2). A second load waits on the write lock (R-06).
        """
        # The error wrapper is entered first, so a failing COMMIT is caught too.
        with (
            _storage_errors("Storing the loaded results failed."),
            self._storage.write.begin() as conn,
        ):
            if self.after_begin_hook is not None:
                self.after_begin_hook()
            conn.execute(delete(results))
            if rows:
                conn.execute(insert(results), [dict(row) for row in rows])

    def read_abnormal(self) -> list[dict[str, Any]]:
        with _storage_errors("Reading the worklist failed."), self._storage.read.begin() as conn:
            return self._abnormal(conn)

    def count_results(self) -> int:
        with (
            _storage_errors("Counting stored results failed."),
            self._storage.read.begin() as conn,
        ):
            return self._count(conn)

    def read_view(self) -> WorklistView:
        """The Abnormal rows and the stored count, in one read transaction so
        they always describe the same load (functional-spec section 2).
        """
        with _storage_errors("Reading the worklist failed."), self._storage.read.begin() as conn:
            return WorklistView(abnormal=self._abnormal(conn), results_stored=self._count(conn))

    @staticmethod
    def _abnormal(conn: Connection) -> list[dict[str, Any]]:
        query = select(results).where(results.c.band == "Abnormal").order_by(*_WORKLIST_ORDER)
        return [dict(row) for row in conn.execute(query).mappings()]

    @staticmethod
    def _count(conn: Connection) -> int:
        return int(conn.execute(select(func.count()).select_from(results)).scalar_one())
