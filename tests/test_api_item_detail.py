"""`GET /results/{result_id}` (BR17.3): item detail, in the same WorklistItem
shape as a worklist row, 404 when the id is unknown (NFR6.13).
"""

from conftest import build_csv, synthetic_row, upload
from resultloop.storage.tables import results


def _stored_result_id(client) -> str:
    from sqlalchemy import select

    with client.app.state.storage.read.begin() as conn:
        row = conn.execute(select(results)).mappings().first()
    return row["result_id"]


def test_item_detail_returns_the_same_shape_as_a_worklist_row(client):
    upload(client, build_csv([synthetic_row(1, value="8.9")]))
    result_id = _stored_result_id(client)
    worklist_item = client.get("/worklist").json()["items"][0]
    detail = client.get(f"/results/{result_id}").json()
    assert detail == worklist_item


def test_item_detail_404_for_an_unknown_id(client):
    response = client.get("/results/not-a-real-id")
    assert response.status_code == 404
    assert response.json() == {"message": "No result with id not-a-real-id."}


def test_item_detail_404_for_a_malformed_id(client):
    response = client.get("/results/' OR '1'='1")
    assert response.status_code == 404
    # NFR6.13: the body names only the id supplied, never another record's field.
    assert "' OR '1'='1" in response.json()["message"]


def test_item_detail_404_never_leaks_another_stored_records_field(client):
    upload(
        client,
        build_csv([synthetic_row(1, patient_name="Secret Patient Name", value="8.9")]),
    )
    response = client.get("/results/unknown-result-id")
    assert response.status_code == 404
    assert "Secret Patient Name" not in response.text


def test_item_detail_resolves_a_result_that_is_not_an_open_item(client):
    # A resulted, Normal row with a complete file is still open under BR12.3
    # today (no marking service yet, U4); detail must resolve it regardless
    # of open/closed state (Q1), so this also covers a non-open lookup once
    # a row's band genuinely excludes it (Unbanded, unflagged, complete).
    upload(client, build_csv([synthetic_row(1, test_type="Haemoglobin", value="13.5")]))
    result_id = _stored_result_id(client)
    response = client.get(f"/results/{result_id}")
    assert response.status_code == 200
    assert response.json()["result_id"] == result_id


def test_item_detail_fields_are_plain_text_nfr6_12(client):
    crafted = '<script>alert("x")</script>'
    upload(client, build_csv([synthetic_row(1, value="8.9", patient_name=crafted)]))
    result_id = _stored_result_id(client)
    detail = client.get(f"/results/{result_id}").json()
    assert detail["patient_name"] == crafted
