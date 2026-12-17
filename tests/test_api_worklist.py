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
    "lab",
    "lab_range",
    "ordering_clinician",
    "date_ordered",
    "days_overdue",
    "score",
    "score_parts",
    "reason",
    "next_step",
    "unanswered_contacts",
}


def test_empty_store_returns_no_items_and_zero_stored(client):
    response = client.get("/worklist")
    assert response.status_code == 200
    assert response.json() == {"items": [], "results_stored": 0}


def test_every_open_item_is_listed_not_only_abnormal_ones(client):
    # five_row_rows(): 2 Abnormal, 1 Normal (HbA1c 5.2), 1 Normal (Creatinine
    # 0.9), 1 Normal (Chest CT "No finding") — all open under BR12 (BR12.1,
    # BR12.3), so all 5 appear, not only the 2 Abnormal ones (U1's old rule).
    upload(client, five_row_csv())
    body = client.get("/worklist").json()
    assert body["results_stored"] == 5
    assert len(body["items"]) == 5
    assert {i["band"] for i in body["items"]} == {"Abnormal", "Normal"}


def test_items_are_ranked_by_score_then_date_then_patient_id_br15_1(client):
    hb = {"test_type": "Haemoglobin", "unit": "g/dL"}
    rows = [
        synthetic_row(2, value="13.5", date_resulted="2026-12-01", **hb),  # Normal, score 0
        synthetic_row(1, value="8.9", date_resulted="2026-12-05", **hb),  # Abnormal, higher score
        synthetic_row(3, value="9.0", date_resulted="2026-12-01", **hb),  # Abnormal, same date
    ]
    upload(client, build_csv(rows))
    items = client.get("/worklist").json()["items"]
    assert [i["patient_id"] for i in items] == ["SYN-0003", "SYN-0001", "SYN-0002"]
    assert items[0]["score"] >= items[1]["score"] >= items[2]["score"]


def test_clinician_filter_narrows_the_list_br17_1(client):
    rows = [
        synthetic_row(1, ordering_clinician="Dr Example"),
        synthetic_row(2, ordering_clinician="Dr Other"),
    ]
    upload(client, build_csv(rows))
    filtered = client.get("/worklist", params={"clinician": "Dr Example"}).json()
    assert [i["patient_id"] for i in filtered["items"]] == ["SYN-0001"]
    assert filtered["results_stored"] == 2  # unaffected by the filter

    every_clinician = client.get("/worklist", params={"clinician": "All"}).json()
    assert {i["patient_id"] for i in every_clinician["items"]} == {"SYN-0001", "SYN-0002"}

    unfiltered = client.get("/worklist").json()
    assert {i["patient_id"] for i in unfiltered["items"]} == {"SYN-0001", "SYN-0002"}


def test_clinician_filter_with_sql_metacharacters_matches_nothing_never_errors(client):
    upload(client, build_csv([synthetic_row(1, ordering_clinician="Dr Example")]))
    for crafted in ("' OR '1'='1", "Dr Example'; DROP TABLE results; --"):
        response = client.get("/worklist", params={"clinician": crafted})
        assert response.status_code == 200
        assert response.json()["items"] == []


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


def test_a_flagged_unknown_test_type_item_has_no_band_but_is_still_open(client):
    rows = [synthetic_row(1, test_type="Not A Real Test")]
    upload(client, build_csv(rows))
    body = client.get("/worklist").json()
    assert body["items"][0]["band"] is None
    assert "Missing information" in body["items"][0]["reason"]
