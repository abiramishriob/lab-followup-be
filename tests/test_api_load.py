import sqlite3

from fastapi.testclient import TestClient

from conftest import build_csv, five_row_csv, matching_row, synthetic_row, upload
from resultloop.errors import MODE_MESSAGE, StorageError

LOAD_FAILED = "The file could not be loaded. Nothing was changed."


def test_load_returns_the_load_report(client):
    response = upload(client, five_row_csv(), mode="clear_existing")
    assert response.status_code == 200
    assert response.json() == {
        "rows_read": 5,
        "rows_stored": 5,
        "rows_skipped": 0,
        "results_added": 5,
        "results_updated": 0,
        "rows_rejected": [],
        "rows_flagged": 0,
    }
    assert response.headers["content-type"].startswith("application/json")


def test_clear_existing_still_replaces_everything(client):
    upload(client, five_row_csv(), mode="clear_existing")
    second = build_csv([synthetic_row(42, value="19.5")])
    report = upload(client, second, mode="clear_existing").json()
    assert (report["rows_read"], report["rows_stored"], report["rows_skipped"]) == (1, 1, 0)
    assert report["results_added"] == 1
    body = client.get("/worklist").json()
    assert body["results_stored"] == 1
    assert [i["patient_id"] for i in body["items"]] == ["SYN-0042"]


def test_file_without_patient_id_header_gets_400(client):
    upload(client, five_row_csv(), mode="clear_existing")
    response = upload(client, "name,value\r\nTest Patient A,8.9\r\n", mode="clear_existing")
    assert response.status_code == 400
    assert response.json() == {
        "message": "The file is missing its header row or the patient_id column."
    }
    assert client.get("/worklist").json()["results_stored"] == 5


def test_empty_file_gets_400(client):
    upload(client, five_row_csv(), mode="clear_existing")
    response = upload(client, "", mode="clear_existing")
    assert response.status_code == 400
    assert response.json() == {"message": "The file is empty."}
    assert client.get("/worklist").json()["results_stored"] == 5


def test_too_many_rows_gets_413_with_the_rule_sentence(client):
    rows = [synthetic_row((i % 9999) + 1) for i in range(5001)]
    response = upload(client, build_csv(rows), mode="clear_existing")
    assert response.status_code == 413
    assert response.json() == {"message": "Files are limited to 5 MB and 5,000 rows"}
    assert client.get("/worklist").json()["results_stored"] == 0


def test_storage_failure_gives_the_load_sentence_and_keeps_data(client, monkeypatch):
    upload(client, five_row_csv(), mode="clear_existing")
    repository = client.app.state.repository

    def broken(_plan):
        raise StorageError("Storing the loaded results failed.")

    monkeypatch.setattr(repository, "apply_load", broken)
    response = upload(client, build_csv([synthetic_row(9, value="1.0")]), mode="clear_existing")
    assert response.status_code == 500
    assert response.json() == {"message": LOAD_FAILED}
    monkeypatch.undo()
    assert client.get("/worklist").json()["results_stored"] == 5


def test_busy_timeout_load_gives_the_load_sentence(app_factory, db_path):
    app = app_factory(busy_timeout_ms=200)
    with TestClient(app) as client:
        upload(client, five_row_csv(), mode="clear_existing")
        blocker = sqlite3.connect(db_path, isolation_level=None, timeout=0)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            response = upload(client, build_csv([synthetic_row(9, value="1.0")]), mode="add_on_top")
            assert response.status_code == 500
            assert response.json() == {"message": LOAD_FAILED}
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()
        assert client.get("/worklist").json()["results_stored"] == 5


def test_no_file_part_gets_400(client):
    response = client.post("/results/load", data={"note": "no file here"})
    assert response.status_code == 400
    assert response.json() == {"message": "Choose a CSV file to load."}
    wrong_field = upload(client, five_row_csv(), field="upload")
    assert wrong_field.status_code == 400
    assert client.post("/results/load", content=b"patient_id\r\n").status_code == 400


# ---- U2: mode and the fuller LoadReport (BR7.1, BR10.2) ----


def test_mode_missing_or_invalid_gets_400_and_stores_nothing(client):
    for bad_mode in (None, "replace_all"):
        response = upload(client, five_row_csv(), mode=bad_mode)
        assert response.status_code == 400
        assert response.json() == {"message": MODE_MESSAGE}
    assert client.get("/worklist").json()["results_stored"] == 0


def test_mixed_add_on_top_load_reports_the_full_shape(client):
    upload(client, build_csv([synthetic_row(1, value="13.5", unit="g/dL")]), mode="clear_existing")
    rows = [
        matching_row(1, value="8.9"),  # updated, now Abnormal
        synthetic_row(2),  # added
        synthetic_row(3, patient_id=""),  # rejected
        synthetic_row(4, test_type="Unknown Test"),  # added, flagged
    ]
    report = upload(client, build_csv(rows), mode="add_on_top").json()
    assert report["results_added"] == 2
    assert report["results_updated"] == 1
    assert report["rows_rejected"] == [{"row_number": 4, "reason": "No patient ID"}]
    assert report["rows_flagged"] == 1
    assert report["rows_read"] == report["results_added"] + report["results_updated"] + len(
        report["rows_rejected"]
    )


def test_second_add_on_top_load_matching_the_first_updates_not_duplicates(client):
    upload(client, build_csv([synthetic_row(1, value="13.5")]), mode="clear_existing")
    report = upload(client, build_csv([matching_row(1, value="9.0")]), mode="add_on_top").json()
    assert (report["results_added"], report["results_updated"]) == (0, 1)
    assert client.get("/worklist").json()["results_stored"] == 1


# ---- Integration: the write-transaction boundary (reliability-design) ----


def test_a_rejected_row_never_rolls_back_a_load_with_good_rows(client):
    rows = [synthetic_row(1), synthetic_row(2, patient_id=""), synthetic_row(3)]
    response = upload(client, build_csv(rows), mode="clear_existing")
    report = response.json()
    assert response.status_code == 200
    assert report["rows_rejected"] == [{"row_number": 3, "reason": "No patient ID"}]
    assert report["results_added"] == 2
    assert client.get("/worklist").json()["results_stored"] == 2


def test_openapi_declares_mode_as_a_required_form_field(client):
    schema = client.app.openapi()
    body = schema["paths"]["/results/load"]["post"]["requestBody"]
    form = body["content"]["multipart/form-data"]["schema"]
    assert form["required"] == ["file", "mode"]
    assert form["properties"]["mode"]["enum"] == ["clear_existing", "add_on_top"]
