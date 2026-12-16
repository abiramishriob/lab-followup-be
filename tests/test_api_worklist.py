from fastapi.testclient import TestClient

from conftest import build_csv, five_row_csv, synthetic_row, upload

ITEM_FIELDS = {
    "result_id",
    "patient_id",
    "patient_name",
    "test_type",
    "value",
    "unit",
    "band",
    "date_resulted",
}


def test_empty_store_returns_no_items_and_zero_stored(client):
    response = client.get("/worklist")
    assert response.status_code == 200
    assert response.json() == {"items": [], "results_stored": 0}


def test_only_abnormal_rows_are_listed(client):
    upload(client, five_row_csv())
    body = client.get("/worklist").json()
    assert body["results_stored"] == 5
    assert {i["band"] for i in body["items"]} == {"Abnormal"}
    assert [(i["test_type"], i["value"]) for i in body["items"]] == [
        ("Potassium", "6.1"),
        ("Haemoglobin", "8.9"),
    ]


def test_items_follow_the_br32_order(client):
    hb = {"test_type": "Haemoglobin", "unit": "g/dL"}
    k = {"test_type": "Potassium", "unit": "mmol/L"}
    rows = [
        synthetic_row(3, value="8.0", date_resulted="2026-12-05", **hb),
        synthetic_row(1, value="7.0", date_resulted="2026-12-05", **hb),
        synthetic_row(2, value="2.0", date_resulted="2026-12-01", **k),
        synthetic_row(1, value="2.5", date_resulted="2026-12-05", **k),
        synthetic_row(1, value="6.9", date_resulted="2026-12-05", **hb),
    ]
    upload(client, build_csv(rows))
    items = client.get("/worklist").json()["items"]
    assert [(i["date_resulted"], i["patient_id"], i["test_type"], i["value"]) for i in items] == [
        ("2026-12-01", "SYN-0002", "Potassium", "2.0"),
        ("2026-12-05", "SYN-0001", "Haemoglobin", "7.0"),
        ("2026-12-05", "SYN-0001", "Haemoglobin", "6.9"),
        ("2026-12-05", "SYN-0001", "Potassium", "2.5"),
        ("2026-12-05", "SYN-0003", "Haemoglobin", "8.0"),
    ]


def test_text_is_returned_unchanged(client):
    name = '<script>alert("x")</script> =HYPERLINK("x")'
    upload(client, build_csv([synthetic_row(1, value="8.9", patient_name=name)]))
    item = client.get("/worklist").json()["items"][0]
    assert item["patient_name"] == name


def test_list_survives_an_app_restart(app_factory):
    first = app_factory()
    with TestClient(first) as client:
        upload(client, five_row_csv())
        before = client.get("/worklist").json()
    first.state.storage.dispose()
    second = app_factory()
    with TestClient(second) as client:
        assert client.get("/worklist").json() == before


def test_fields_are_snake_case_and_complete(client):
    upload(client, five_row_csv())
    body = client.get("/worklist").json()
    assert set(body) == {"items", "results_stored"}
    for item in body["items"]:
        assert set(item) == ITEM_FIELDS
