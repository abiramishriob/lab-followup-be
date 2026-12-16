import sqlite3

from fastapi.testclient import TestClient

from conftest import build_csv, five_row_csv, synthetic_row, upload
from resultloop.errors import StorageError

LOAD_FAILED = "The file could not be loaded. Nothing was changed."


def _stored_patients(client) -> list[str]:
    return [item["patient_id"] for item in client.get("/worklist").json()["items"]]


def test_load_returns_the_load_report(client):
    response = upload(client, five_row_csv())
    assert response.status_code == 200
    assert response.json() == {"rows_read": 5, "rows_stored": 5, "rows_skipped": 0}
    assert response.headers["content-type"].startswith("application/json")


def test_second_load_replaces_the_first(client):
    upload(client, five_row_csv())
    second = build_csv([synthetic_row(42, value="19.5")])
    assert upload(client, second).json() == {"rows_read": 1, "rows_stored": 1, "rows_skipped": 0}
    body = client.get("/worklist").json()
    assert body["results_stored"] == 1
    assert [i["patient_id"] for i in body["items"]] == ["SYN-0042"]


def test_file_without_patient_id_header_gets_400(client):
    upload(client, five_row_csv())
    response = upload(client, "name,value\r\nTest Patient A,8.9\r\n")
    assert response.status_code == 400
    assert response.json() == {"message": "The file has no patient_id column."}
    assert _stored_patients(client) == ["SYN-0002", "SYN-0001"]


def test_too_many_rows_gets_413_with_the_rule_sentence(client):
    rows = [synthetic_row((i % 9999) + 1) for i in range(5001)]
    response = upload(client, build_csv(rows))
    assert response.status_code == 413
    assert response.json() == {"message": "Files are limited to 5 MB and 5,000 rows"}
    assert client.get("/worklist").json()["results_stored"] == 0


def test_storage_failure_gives_the_load_sentence_and_keeps_data(client, monkeypatch):
    upload(client, five_row_csv())
    repository = client.app.state.repository

    def broken(_rows):
        raise StorageError("Storing the loaded results failed.")

    monkeypatch.setattr(repository, "replace_all", broken)
    response = upload(client, build_csv([synthetic_row(9, value="1.0")]))
    assert response.status_code == 500
    assert response.json() == {"message": LOAD_FAILED}
    monkeypatch.undo()
    assert _stored_patients(client) == ["SYN-0002", "SYN-0001"]


def test_busy_timeout_load_gives_the_load_sentence(app_factory, db_path):
    app = app_factory(busy_timeout_ms=200)
    with TestClient(app) as client:
        upload(client, five_row_csv())
        blocker = sqlite3.connect(db_path, isolation_level=None, timeout=0)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            response = upload(client, build_csv([synthetic_row(9, value="1.0")]))
            assert response.status_code == 500
            assert response.json() == {"message": LOAD_FAILED}
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()
        assert _stored_patients(client) == ["SYN-0002", "SYN-0001"]


def test_no_file_part_gets_400(client):
    response = client.post("/results/load", data={"note": "no file here"})
    assert response.status_code == 400
    assert response.json() == {"message": "Choose a CSV file to load."}
    wrong_field = upload(client, five_row_csv(), field="upload")
    assert wrong_field.status_code == 400
    assert client.post("/results/load", content=b"patient_id\r\n").status_code == 400
