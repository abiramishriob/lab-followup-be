import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import event, inspect, text

from resultloop.errors import StorageError
from resultloop.storage.engine import make_engine, open_storage


def _record_statements(engine):
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, *_args):
        statements.append(statement.strip().upper())

    return statements


def test_pragmas_set_on_every_new_connection(tmp_path: Path):
    engine = make_engine(f"sqlite:///{tmp_path / 'p.db'}", "BEGIN", busy_ms=1234)
    try:
        for _ in range(2):  # two separate pooled connections
            with engine.connect() as conn:
                raw = conn.connection.dbapi_connection
                assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
                assert raw.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
                assert raw.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
                assert raw.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            engine.dispose()
    finally:
        engine.dispose()


def test_write_engine_issues_begin_immediate(db_path: Path):
    storage = open_storage(db_path)
    try:
        statements = _record_statements(storage.write)
        with storage.write.begin() as conn:
            conn.execute(text("SELECT 1"))
        assert statements[0] == "BEGIN IMMEDIATE"
    finally:
        storage.dispose()


def test_read_engine_issues_plain_begin(db_path: Path):
    storage = open_storage(db_path)
    try:
        statements = _record_statements(storage.read)
        with storage.read.begin() as conn:
            conn.execute(text("SELECT 1"))
        assert statements[0] == "BEGIN"
        assert "BEGIN IMMEDIATE" not in statements
    finally:
        storage.dispose()


def test_tables_and_index_created(db_path: Path):
    storage = open_storage(db_path)
    try:
        inspector = inspect(storage.read)
        assert set(inspector.get_table_names()) == {"results", "ledger_entries"}
        columns = {c["name"]: c for c in inspector.get_columns("results")}
        # result_id, row_number, 16 template columns, band, missing_information (U2).
        assert len(columns) == 20
        assert columns["patient_id"]["nullable"] is False
        assert columns["band"]["nullable"] is False
        assert columns["patient_name"]["nullable"] is True
        assert columns["missing_information"]["nullable"] is False
        indexes = {ix["name"]: ix["column_names"] for ix in inspector.get_indexes("results")}
        assert indexes["ix_results_worklist"] == [
            "band",
            "date_resulted",
            "patient_id",
            "test_type",
            "row_number",
        ]
        assert indexes["ix_results_match"] == ["patient_id", "test_type", "date_ordered", "lab"]
    finally:
        storage.dispose()


def test_ledger_entries_table_and_index_created(db_path: Path):
    storage = open_storage(db_path)
    try:
        inspector = inspect(storage.read)
        columns = {c["name"]: c for c in inspector.get_columns("ledger_entries")}
        assert set(columns) == {
            "entry_id",
            "patient_id",
            "result_id",
            "test_type",
            "entry",
            "source",
            "recorded_at",
        }
        assert columns["patient_id"]["nullable"] is False
        assert columns["result_id"]["nullable"] is True
        assert columns["source"]["nullable"] is False
        indexes = {ix["name"]: ix["column_names"] for ix in inspector.get_indexes("ledger_entries")}
        assert indexes["ix_ledger_result_source"] == ["result_id", "source"]
    finally:
        storage.dispose()


def test_reopening_a_u1_shaped_database_creates_ledger_entries(db_path: Path, tmp_path: Path):
    """Idempotent ``create_all`` on a pre-existing U1-shaped file (no
    ``ledger_entries`` table and no ``missing_information`` column yet) still
    succeeds and creates the missing table.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(db_path)
    try:
        raw.execute(
            "CREATE TABLE results (result_id TEXT PRIMARY KEY, row_number INTEGER NOT NULL, "
            "patient_id TEXT NOT NULL, band TEXT NOT NULL)"
        )
        raw.commit()
    finally:
        raw.close()
    storage = open_storage(db_path)
    try:
        inspector = inspect(storage.read)
        assert "ledger_entries" in inspector.get_table_names()
        assert "results" in inspector.get_table_names()
    finally:
        storage.dispose()


def test_create_is_idempotent(db_path: Path):
    first = open_storage(db_path)
    with first.write.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO results (result_id, row_number, patient_id, band) "
                "VALUES ('r1', 2, 'SYN-0001', 'Unbanded')"
            )
        )
    first.dispose()
    second = open_storage(db_path)
    try:
        with second.read.begin() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM results")).scalar_one() == 1
    finally:
        second.dispose()


def test_missing_folder_is_created(tmp_path: Path):
    path = tmp_path / "a" / "b" / "c" / "resultloop.db"
    assert not path.parent.exists()
    storage = open_storage(path)
    try:
        assert path.exists()
    finally:
        storage.dispose()


def test_unwritable_path_fails_start_up_naming_the_path(tmp_path: Path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a plain file where a folder should be")
    path = blocker / "resultloop.db"
    with pytest.raises(StorageError) as excinfo:
        open_storage(path)
    assert str(path) in str(excinfo.value)
    assert "RESULTLOOP_DB_PATH" in str(excinfo.value)


def test_start_adds_the_patient_index_to_a_database_that_lacks_it(tmp_path: Path):
    """U4: `create_all` skips existing tables, so start-up adds ix_ledger_patient itself."""
    path = tmp_path / "old.db"
    storage = open_storage(path)
    with storage.write.begin() as conn:
        conn.exec_driver_sql("DROP INDEX ix_ledger_patient")
    storage.write.dispose()
    storage.read.dispose()

    reopened = open_storage(path)  # twice is fine: the statement is idempotent
    try:
        names = {i["name"] for i in inspect(reopened.read).get_indexes("ledger_entries")}
        assert "ix_ledger_patient" in names
    finally:
        reopened.write.dispose()
        reopened.read.dispose()
