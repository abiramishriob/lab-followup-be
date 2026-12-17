import json
import logging
from pathlib import Path

import pytest

from conftest import build_csv, five_row_csv, matching_row, synthetic_row
from resultloop.errors import MODE_MESSAGE, LoadRefused
from resultloop.service.loader import load
from resultloop.storage.engine import open_storage
from resultloop.storage.repository import Repository


@pytest.fixture
def repo(db_path: Path):
    storage = open_storage(db_path)
    yield Repository(storage)
    storage.dispose()


def _stored_rows(repo: Repository) -> list[dict]:
    from sqlalchemy import select

    from resultloop.storage.tables import results

    with repo._storage.read.begin() as conn:
        return [dict(r) for r in conn.execute(select(results)).mappings()]


def _abnormal(repo: Repository) -> list[dict]:
    """The stored rows the catalogue bands Abnormal, oldest result first."""
    rows = [r for r in _stored_rows(repo) if r["band"] == "Abnormal"]
    return sorted(rows, key=lambda r: (r["date_resulted"] or "", r["row_number"]))


def test_five_row_fixture_gives_two_abnormal_rows(repo: Repository):
    report = load(five_row_csv().encode(), repo, "clear_existing")
    assert (report.rows_read, report.rows_stored, report.rows_skipped) == (5, 5, 0)
    abnormal = _abnormal(repo)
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
    report = load(build_csv(rows).encode(), repo, "clear_existing")
    assert (report.rows_read, report.rows_stored, report.rows_skipped) == (4, 2, 2)
    assert repo.count_results() == 2


def test_quoted_commas_quotes_and_line_breaks_kept_unchanged(repo: Repository):
    note = 'Call back, then "confirm"\nsecond line'
    rows = [synthetic_row(1, value="8.9", followup_note=note, patient_name="  Test Patient A ")]
    load(build_csv(rows).encode(), repo, "clear_existing")
    stored = _stored_rows(repo)[0]
    assert stored["followup_note"] == note
    assert stored["patient_name"] == "  Test Patient A "  # never trimmed (BR8.7)


def test_rows_read_equals_stored_plus_skipped(repo: Repository):
    rows = [synthetic_row(i, patient_id="" if i % 3 == 0 else f"SYN-{i:04d}") for i in range(1, 31)]
    report = load(build_csv(rows).encode(), repo, "clear_existing")
    assert report.rows_read == 30
    assert report.rows_read == report.rows_stored + report.rows_skipped
    assert report.rows_skipped == 10


def test_file_without_patient_id_header_is_refused(repo: Repository, caplog):
    load(five_row_csv().encode(), repo, "clear_existing")
    caplog.set_level(logging.INFO, logger="resultloop.load")
    with pytest.raises(LoadRefused) as excinfo:
        load(b"name,value\r\nTest Patient A,8.9\r\n", repo, "clear_existing", request_id="req-1")
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == "The file is missing its header row or the patient_id column."
    assert repo.count_results() == 5  # unchanged
    assert any(getattr(r, "log_fields", {}).get("outcome") == "refused" for r in caplog.records)


def test_empty_file_is_refused(repo: Repository, caplog):
    load(five_row_csv().encode(), repo, "clear_existing")
    caplog.set_level(logging.INFO, logger="resultloop.load")
    for body in (b"", b"   \r\n  \n"):
        with pytest.raises(LoadRefused) as excinfo:
            load(body, repo, "clear_existing", request_id="req-2")
        assert excinfo.value.status_code == 400
        assert excinfo.value.message == "The file is empty."
    assert repo.count_results() == 5  # unchanged
    assert any(getattr(r, "log_fields", {}).get("outcome") == "refused" for r in caplog.records)


def test_non_utf8_bytes_are_refused(repo: Repository):
    with pytest.raises(LoadRefused) as excinfo:
        load(
            "patient_id,patient_name\r\nSYN-0001,Test Pätient\r\n".encode("latin-1"),
            repo,
            "clear_existing",
        )
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == "The file is not a valid CSV file."


def test_csv_error_field_is_refused(repo: Repository):
    huge_field = "x" * 200_000  # past the csv module's field limit
    body = f'patient_id,followup_note\r\nSYN-0001,"{huge_field}"\r\n'.encode()
    with pytest.raises(LoadRefused) as excinfo:
        load(body, repo, "clear_existing")
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == "The file is not a valid CSV file."


def test_5001_rows_refused_with_nothing_stored(repo: Repository):
    load(five_row_csv().encode(), repo, "clear_existing")
    body = build_csv([synthetic_row((i % 9999) + 1) for i in range(5001)]).encode()
    with pytest.raises(LoadRefused) as excinfo:
        load(body, repo, "clear_existing")
    assert excinfo.value.status_code == 413
    assert excinfo.value.message == "Files are limited to 5 MB and 5,000 rows"
    assert repo.count_results() == 5
    # Exactly 5,000 rows is still accepted.
    report = load(
        build_csv([synthetic_row((i % 9999) + 1) for i in range(5000)]).encode(),
        repo,
        "clear_existing",
    )
    assert report.rows_read == 5000


# ---- U2: mode validation (BR7.1, NFR6.8) ----


def test_mode_missing_or_invalid_is_refused_before_any_row_is_read(repo: Repository):
    for bad_mode in (None, "", "replace_all", "ADD_ON_TOP"):
        with pytest.raises(LoadRefused) as excinfo:
            load(five_row_csv().encode(), repo, bad_mode)
        assert excinfo.value.status_code == 400
        assert excinfo.value.message == MODE_MESSAGE
    assert repo.count_results() == 0  # nothing was ever read or stored


# ---- U2: add_on_top matching and merge (BR7.3, BR7.4) ----


def test_add_on_top_with_no_match_adds_a_new_row(repo: Repository):
    load(build_csv([synthetic_row(1)]).encode(), repo, "clear_existing")
    report = load(build_csv([synthetic_row(2)]).encode(), repo, "add_on_top")
    assert (report.results_added, report.results_updated) == (1, 0)
    assert repo.count_results() == 2


def test_add_on_top_with_a_match_updates_in_place_and_keeps_blank_fields(repo: Repository):
    load(build_csv([synthetic_row(1, value="13.5", unit="g/dL")]).encode(), repo, "clear_existing")
    stored_before = repo.count_results()
    # matching_row(1, ...) shares patient_id/test_type/date_ordered/lab with
    # synthetic_row(1); every other field is blank except `value`.
    second = matching_row(1, value="8.9")
    report = load(build_csv([second]).encode(), repo, "add_on_top")
    assert (report.results_added, report.results_updated) == (0, 1)
    assert repo.count_results() == stored_before  # no new row, same count
    stored = _stored_rows(repo)[0]
    assert stored["value"] == "8.9"  # overwritten (non-blank incoming)
    assert stored["unit"] == "g/dL"  # kept (blank incoming)


def test_matched_updates_result_id_unchanged_and_flags_recomputed(repo: Repository):
    load(build_csv([synthetic_row(1, value="13.5", unit="g/dL")]).encode(), repo, "clear_existing")
    original_id = _stored_rows(repo)[0]["result_id"]
    second = matching_row(1, value="8.9")  # now Abnormal; previously Normal
    load(build_csv([second]).encode(), repo, "add_on_top")
    after = _stored_rows(repo)
    assert len(after) == 1
    assert after[0]["result_id"] == original_id  # the id persisted (merge, not replace)
    assert after[0]["band"] == "Abnormal"  # recomputed from the merged row
    assert json.loads(after[0]["missing_information"]) == []  # recomputed from the merged row


def test_clear_existing_wipes_everything_first(repo: Repository):
    load(build_csv([synthetic_row(1), synthetic_row(2)]).encode(), repo, "clear_existing")
    report = load(build_csv([synthetic_row(3)]).encode(), repo, "clear_existing")
    assert report.results_added == 1
    assert repo.count_results() == 1
    assert _abnormal(repo) == []


def test_blank_patient_id_row_is_rejected_and_the_load_continues(repo: Repository):
    rows = [synthetic_row(1), synthetic_row(2, patient_id="   "), synthetic_row(3)]
    report = load(build_csv(rows).encode(), repo, "clear_existing")
    assert report.results_added == 2
    assert [r.reason for r in report.rows_rejected] == ["No patient ID"]
    assert report.rows_rejected[0].row_number == 3  # header=row1, so row 2's data is row 3
    assert repo.count_results() == 2


def test_flagged_row_is_still_stored_and_counted(repo: Repository):
    rows = [synthetic_row(1, test_type="Unknown Test", date_ordered="2026-12-01")]
    report = load(build_csv(rows).encode(), repo, "clear_existing")
    assert report.results_added == 1
    assert report.rows_flagged == 1
    assert repo.count_results() == 1


def test_rows_read_equals_added_plus_updated_plus_rejected(repo: Repository):
    load(build_csv([synthetic_row(1)]).encode(), repo, "clear_existing")
    rows = [
        matching_row(1, value="9.0"),  # update
        synthetic_row(2),  # add
        synthetic_row(3, patient_id=""),  # reject
    ]
    report = load(build_csv(rows).encode(), repo, "add_on_top")
    assert report.rows_read == 3
    assert report.rows_read == report.results_added + report.results_updated + len(
        report.rows_rejected
    )


def test_file_seeded_ledger_entries_are_replaced_not_accumulated(repo: Repository):
    row_one = synthetic_row(1, contact_attempts="2", contact_outcome="No response")
    load(build_csv([row_one]).encode(), repo, "clear_existing")
    second = matching_row(1, contact_attempts="1", contact_outcome="no response")
    load(build_csv([second]).encode(), repo, "add_on_top")
    from sqlalchemy import select

    from resultloop.storage.tables import ledger_entries

    with repo._storage.read.begin() as conn:
        rows = list(conn.execute(select(ledger_entries)).mappings())
    assert len(rows) == 1  # replaced, not accumulated (2 + 1 would be 3)


def test_bad_contact_attempts_or_outcome_seeds_no_ledger_entry(repo: Repository):
    from sqlalchemy import func, select

    from resultloop.storage.tables import ledger_entries

    for attempts, outcome in (("0", "no response"), ("two", "no response"), ("2", "contacted")):
        row = synthetic_row(1, contact_attempts=attempts, contact_outcome=outcome)
        load(build_csv([row]).encode(), repo, "clear_existing")
        with repo._storage.read.begin() as conn:
            count = conn.execute(select(func.count()).select_from(ledger_entries)).scalar_one()
        assert count == 0, (attempts, outcome)
