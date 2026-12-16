from conftest import five_row_csv, upload

NOT_BUILT = {"message": "Not implemented yet"}


def test_clear_answers_501_and_changes_nothing(client):
    upload(client, five_row_csv())
    response = client.post("/results/clear")
    assert (response.status_code, response.json()) == (501, NOT_BUILT)
    assert client.get("/worklist").json()["results_stored"] == 5


def test_mark_answers_501_even_with_a_body(client):
    for kwargs in ({"json": {"result_id": "r1", "mark": "Booked"}}, {"json": {"junk": 1}}, {}):
        response = client.post("/marks", **kwargs)
        assert (response.status_code, response.json()) == (501, NOT_BUILT)


def test_undo_answers_501(client):
    response = client.delete("/marks/some-mark-id")
    assert (response.status_code, response.json()) == (501, NOT_BUILT)


def test_ledger_answers_501(client):
    response = client.get("/patients/SYN-0001/ledger")
    assert (response.status_code, response.json()) == (501, NOT_BUILT)
