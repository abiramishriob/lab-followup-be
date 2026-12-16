import logging
from pathlib import Path

import pytest

from conftest import build_csv, five_row_csv, synthetic_row
from resultloop.errors import LoadRefused
from resultloop.service.loader import load
from resultloop.storage.engine import open_storage
from resultloop.storage.repository import Repository


@pytest.fixture
def repo(db_path: Path):
    storage = open_storage(db_path)
    yield Repository(storage)
    storage.dispose()


def test_five_row_fixture_gives_two_abnormal_rows(repo: Repository):
    report = load(five_row_csv().encode(), repo)
    assert (report.rows_read, report.rows_stored, report.rows_skipped) == (5, 5, 0)
    abnormal = repo.read_abnormal()
    # BR3.2: older result date first.
    assert [(r["patient_id"], r["test_type"], r["value"]) for r in abnormal] == [
        ("SYN-0002", "Potassium", "6.1"),
        ("SYN-0001", "Haemoglobin", "8.9"),
    ]
    assert [r["row_number"] for r in abnormal] == [3, 2]


def test_blank_patient_id_rows_are_skipped_and_counted(repo: Repository):
    rows = [
        synthetic_row(1),
        synthetic_row(2, patient_id=""),
        synthetic_row(3, patient_id="   "),
        synthetic_row(4),
    ]
    report = load(build_csv(rows).encode(), repo)
    assert (report.rows_read, report.rows_stored, report.rows_skipped) == (4, 2, 2)
    assert repo.count_results() == 2


def test_quoted_commas_quotes_and_line_breaks_kept_unchanged(repo: Repository):
    note = 'Call back, then "confirm"\nsecond line'
    rows = [synthetic_row(1, value="8.9", followup_note=note, patient_name="  Test Patient A ")]
    load(build_csv(rows).encode(), repo)
    stored = repo.read_abnormal()[0]
    assert stored["followup_note"] == note
    assert stored["patient_name"] == "  Test Patient A "  # never trimmed (BR1.4)


def test_rows_read_equals_stored_plus_skipped(repo: Repository):
    rows = [synthetic_row(i, patient_id="" if i % 3 == 0 else f"SYN-{i:04d}") for i in range(1, 31)]
    report = load(build_csv(rows).encode(), repo)
    assert report.rows_read == 30
    assert report.rows_read == report.rows_stored + report.rows_skipped
    assert report.rows_skipped == 10


def test_file_without_patient_id_header_is_refused(repo: Repository, caplog):
    load(five_row_csv().encode(), repo)
    caplog.set_level(logging.INFO, logger="resultloop.load")
    for body in (b"", b"name,value\r\nTest Patient A,8.9\r\n"):
        with pytest.raises(LoadRefused) as excinfo:
            load(body, repo, request_id="req-1")
        assert excinfo.value.status_code == 400
        assert excinfo.value.message == "The file has no patient_id column."
    assert repo.count_results() == 5  # unchanged
    assert any(getattr(r, "log_fields", {}).get("outcome") == "refused" for r in caplog.records)


def test_non_utf8_bytes_are_refused(repo: Repository):
    with pytest.raises(LoadRefused) as excinfo:
        load("patient_id,patient_name\r\nSYN-0001,Test Pätient\r\n".encode("latin-1"), repo)
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == "The file could not be read as CSV text."


def test_csv_error_field_is_refused(repo: Repository):
    huge_field = "x" * 200_000  # past the csv module's field limit
    body = f'patient_id,followup_note\r\nSYN-0001,"{huge_field}"\r\n'.encode()
    with pytest.raises(LoadRefused) as excinfo:
        load(body, repo)
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == "The file could not be read as CSV text."


def test_5001_rows_refused_with_nothing_stored(repo: Repository):
    load(five_row_csv().encode(), repo)
    body = build_csv([synthetic_row((i % 9999) + 1) for i in range(5001)]).encode()
    with pytest.raises(LoadRefused) as excinfo:
        load(body, repo)
    assert excinfo.value.status_code == 413
    assert excinfo.value.message == "Files are limited to 5 MB and 5,000 rows"
    assert repo.count_results() == 5
    # Exactly 5,000 rows is still accepted.
    report = load(build_csv([synthetic_row((i % 9999) + 1) for i in range(5000)]).encode(), repo)
    assert report.rows_read == 5000
