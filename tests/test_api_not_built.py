from conftest import five_row_csv, upload

NOT_BUILT = {"message": "Not implemented yet"}


def test_clear_answers_501_and_changes_nothing(client):
    upload(client, five_row_csv())
    response = client.post("/results/clear")
    assert (response.status_code, response.json()) == (501, NOT_BUILT)
    assert client.get("/worklist").json()["results_stored"] == 5
