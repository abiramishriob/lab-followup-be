"""Engines and start-up for the SQLite database file (reliability-design).

Python's ``sqlite3`` driver starts transactions lazily and never sends
``BEGIN IMMEDIATE`` itself, so this module takes over transaction control:
two engines on the same file, a *write* engine whose transactions begin
``IMMEDIATE`` (used only by ``Repository.apply_load``) and a *read* engine whose
transactions begin deferred. A pooled connection never moves between them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.exc import SQLAlchemyError

from resultloop.errors import StorageError
from resultloop.storage.tables import LEDGER_PATIENT_INDEX_SQL, metadata

logger = logging.getLogger("resultloop.storage")

DEFAULT_BUSY_MS = 5000


def make_engine(url: str, begin_sql: str, busy_ms: int = DEFAULT_BUSY_MS) -> Engine:
    """Build an engine whose every connection carries the durability pragmas
    and whose every transaction starts with ``begin_sql``.
    """
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _record):
        dbapi_conn.isolation_level = None  # the driver stops issuing BEGIN itself
        for pragma in (
            "journal_mode=DELETE",
            "synchronous=FULL",
            f"busy_timeout={int(busy_ms)}",
            "foreign_keys=ON",
        ):
            dbapi_conn.execute(f"PRAGMA {pragma}")

    @event.listens_for(engine, "begin")
    def _on_begin(conn):
        conn.exec_driver_sql(begin_sql)

    return engine


@dataclass
class Storage:
    """The two engines on one database file."""

    path: Path
    write: Engine
    read: Engine
    busy_ms: int = DEFAULT_BUSY_MS

    def dispose(self) -> None:
        self.write.dispose()
        self.read.dispose()


def open_storage(path: str | Path, busy_ms: int = DEFAULT_BUSY_MS) -> Storage:
    """Open (and create if missing) the database at ``path``.

    Creates the parent folder, builds both engines, creates missing tables
    (idempotent), and runs a write probe. Any failure raises ``StorageError``
    naming the path, so the process never starts in a state where loads would
    fail silently.
    """
    db_path = Path(path)
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StorageError(
            f"Cannot create the database folder for RESULTLOOP_DB_PATH={db_path}"
        ) from exc

    url = f"sqlite:///{db_path}"
    write = make_engine(url, "BEGIN IMMEDIATE", busy_ms)
    read = make_engine(url, "BEGIN", busy_ms)
    try:
        metadata.create_all(write)  # create if missing; idempotent
        with write.begin() as conn:
            # U4: add the patient index to a database an earlier unit created.
            conn.exec_driver_sql(LEDGER_PATIENT_INDEX_SQL)
            # Write probe: rewriting the header's user_version needs write access.
            version = conn.exec_driver_sql("PRAGMA user_version").scalar_one()
            conn.exec_driver_sql(f"PRAGMA user_version = {int(version)}")
    except (SQLAlchemyError, OSError) as exc:
        write.dispose()
        read.dispose()
        raise StorageError(f"Cannot write the database at RESULTLOOP_DB_PATH={db_path}") from exc
    return Storage(path=db_path, write=write, read=read, busy_ms=busy_ms)
