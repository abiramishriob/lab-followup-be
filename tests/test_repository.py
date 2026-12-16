import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import event

from resultloop.errors import StorageError
from resultloop.storage.engine import open_storage
from resultloop.storage.repository import Repository
from resultloop.storage.tables import TEMPLATE_COLUMNS


def result_row(row_number: int, patient: str, **fields: str) -> dict:
    row = {column: None for column in TEMPLATE_COLUMNS}
    row.update(
        result_id=str(uuid.uuid4()),
        row_number=row_number,
        patient_id=patient,
        patient_name="Test Patient A",
        test_type="Haemoglobin",
        value="8.9",
        unit="g/dL",
        date_resulted="2026-12-02",
        band="Abnormal",
    )
    row.update(fields)
    return row


@pytest.fixture
def storage(db_path: Path):
    opened = open_storage(db_path)
    yield opened
    opened.dispose()


@pytest.fixture
def repo(storage) -> Repository:
    return Repository(storage)


def _patients(rows):
    return [r["patient_id"] for r in rows]


def test_replace_stores_exactly_the_new_rows(repo: Repository):
    rows = [result_row(2, "SYN-0001"), result_row(3, "SYN-0002", band="NotAbnormal")]
    repo.replace_all(rows)
    assert repo.count_results() == 2
    abnormal = repo.read_abnormal()
    assert _patients(abnormal) == ["SYN-0001"]
    assert abnormal[0]["result_id"] == rows[0]["result_id"]


def test_second_replace_removes_first_load(repo: Repository):
    repo.replace_all([result_row(2, "SYN-0001"), result_row(3, "SYN-0002")])
    repo.replace_all([result_row(2, "SYN-0100")])
    assert repo.count_results() == 1
    assert _patients(repo.read_abnormal()) == ["SYN-0100"]


def test_failure_mid_insert_rolls_back_and_keeps_earlier_rows(repo: Repository):
    repo.replace_all([result_row(2, "SYN-0001")])
    bad = [result_row(2, "SYN-0200"), result_row(3, None)]  # NOT NULL violation on row 2
    with pytest.raises(StorageError):
        repo.replace_all(bad)
    assert _patients(repo.read_abnormal()) == ["SYN-0001"]
    assert repo.count_results() == 1


def test_order_is_total_and_stable(repo: Repository):
    rows = [
        result_row(6, "SYN-0002", date_resulted="2026-12-01", test_type="TSH"),
        result_row(5, "SYN-0001", date_resulted="2026-12-02", test_type="Potassium"),
        result_row(4, "SYN-0001", date_resulted="2026-12-02", test_type="Haemoglobin"),
        result_row(3, "SYN-0001", date_resulted="2026-12-02", test_type="Haemoglobin"),
        result_row(2, "SYN-0003", date_resulted="2026-11-30", test_type="ALT"),
    ]
    repo.replace_all(rows)
    first = [(r["patient_id"], r["test_type"], r["row_number"]) for r in repo.read_abnormal()]
    assert first == [
        ("SYN-0003", "ALT", 2),
        ("SYN-0002", "TSH", 6),
        ("SYN-0001", "Haemoglobin", 3),
        ("SYN-0001", "Haemoglobin", 4),
        ("SYN-0001", "Potassium", 5),
    ]
    second = [(r["patient_id"], r["test_type"], r["row_number"]) for r in repo.read_abnormal()]
    assert second == first


def test_count_results_on_empty_and_loaded_store(repo: Repository):
    assert repo.count_results() == 0
    view = repo.read_view()
    assert view.abnormal == [] and view.results_stored == 0
    repo.replace_all([result_row(2, "SYN-0001"), result_row(3, "SYN-0002", band="Unbanded")])
    assert repo.count_results() == 2
    view = repo.read_view()
    assert view.results_stored == 2
    assert _patients(view.abnormal) == ["SYN-0001"]


def test_data_survives_disposing_engines_and_reopening(db_path: Path):
    first = open_storage(db_path)
    Repository(first).replace_all([result_row(2, "SYN-0001"), result_row(3, "SYN-0002")])
    first.dispose()
    second = open_storage(db_path)
    try:
        assert _patients(Repository(second).read_abnormal()) == ["SYN-0001", "SYN-0002"]
    finally:
        second.dispose()


def test_read_after_load_issues_plain_begin(storage, repo: Repository):
    statements: list[str] = []

    @event.listens_for(storage.read, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, *_args):
        statements.append(statement.strip().upper())

    repo.replace_all([result_row(2, "SYN-0001")])
    repo.read_view()
    assert "BEGIN" in statements
    assert "BEGIN IMMEDIATE" not in statements


def test_second_load_waits_for_the_first(storage, repo: Repository):
    release = threading.Event()
    first_holds_lock = threading.Event()
    first_rows = [result_row(2, "SYN-0001")]
    second_rows = [result_row(2, "SYN-0002"), result_row(3, "SYN-0003")]
    errors: list[BaseException] = []

    def hook():
        if threading.current_thread().name == "first-load":
            first_holds_lock.set()
            assert release.wait(10)

    repo.after_begin_hook = hook

    def run(rows):
        try:
            repo.replace_all(rows)
        except BaseException as exc:  # recorded and asserted below
            errors.append(exc)

    first = threading.Thread(target=run, args=(first_rows,), name="first-load")
    second = threading.Thread(target=run, args=(second_rows,), name="second-load")
    first.start()
    assert first_holds_lock.wait(5)
    second.start()
    time.sleep(1.0)
    assert second.is_alive(), "the second load should be waiting on the write lock"
    assert errors == []
    release.set()
    first.join(10)
    second.join(10)
    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert _patients(repo.read_abnormal()) == ["SYN-0002", "SYN-0003"]


def test_busy_timeout_raises_storage_error_and_leaves_data(db_path: Path):
    storage = open_storage(db_path, busy_ms=200)
    repo = Repository(storage)
    repo.replace_all([result_row(2, "SYN-0001")])
    blocker = sqlite3.connect(db_path, isolation_level=None, timeout=0)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        started = time.perf_counter()
        with pytest.raises(StorageError):
            repo.replace_all([result_row(2, "SYN-0999")])
        assert time.perf_counter() - started < 3
        blocker.execute("ROLLBACK")
        assert _patients(repo.read_abnormal()) == ["SYN-0001"]
    finally:
        blocker.close()
        storage.dispose()
