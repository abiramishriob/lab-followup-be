"""U4: marks, undo, Done list and patient ledger (BR18-BR20)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import insert, select

from conftest import build_csv, synthetic_row, upload
from resultloop.storage.tables import ledger_entries, results

T0 = datetime(2026, 12, 20, 9, 0, 0, tzinfo=UTC)


def _ids(client) -> list[str]:
    with client.app.state.storage.read.begin() as conn:
        return [
            r["result_id"]
            for r in conn.execute(select(results).order_by(results.c.row_number)).mappings()
        ]


def _load(client, *rows) -> list[str]:
    upload(client, build_csv(list(rows)))
    return _ids(client)


def _clock(client, moment):
    client.app.state.now = lambda: moment


def _mark(client, result_id, mark):
    return client.post("/marks", json={"result_id": result_id, "mark": mark})


def _open_ids(client) -> set[str]:
    return {i["result_id"] for i in client.get("/worklist").json()["items"]}


def test_mark_returns_201_and_a_closing_mark_leaves_the_open_list(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    _clock(client, T0)
    assert rid in _open_ids(client)
    response = _mark(client, rid, "Booked")
    assert response.status_code == 201
    body = response.json()
    assert (body["result_id"], body["mark"]) == (rid, "Booked")
    assert body["mark_id"]
    assert rid not in _open_ids(client)  # BR18.2


def test_every_closing_mark_closes_and_any_band_is_accepted(client):
    rids = _load(
        client,
        synthetic_row(1, value="8.9"),
        synthetic_row(2, value="13.5"),
        synthetic_row(3, value="8.9"),
    )
    _clock(client, T0)
    for rid, mark in zip(rids, ["No Action Needed", "Booked", "Contacted"], strict=True):
        assert _mark(client, rid, mark).status_code == 201
    assert not (set(rids) & _open_ids(client))


def test_no_response_does_not_close_and_raises_the_score(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    _clock(client, T0)
    before = client.get(f"/results/{rid}").json()
    assert before["unanswered_contacts"] is None
    assert _mark(client, rid, "No response").status_code == 201
    assert rid in _open_ids(client)  # BR18.3
    after = client.get(f"/results/{rid}").json()
    assert after["unanswered_contacts"] == 1
    assert after["score"] == before["score"] + 2  # BR14.7 now fed by BR20.4


def test_double_tap_within_two_seconds_is_one_mark(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    _clock(client, T0)
    first = _mark(client, rid, "No response").json()
    _clock(client, T0 + timedelta(seconds=1))
    second = _mark(client, rid, "No response").json()
    assert second["mark_id"] == first["mark_id"]  # BR18.5
    assert len(client.get("/patients/SYN-0001/ledger").json()["entries"]) == 1
    _clock(client, T0 + timedelta(seconds=3))
    third = _mark(client, rid, "No response").json()
    assert third["mark_id"] != first["mark_id"]
    # A different mark inside the window is not a duplicate.
    other = _mark(client, rid, "Booked").json()
    assert other["mark_id"] not in (first["mark_id"], third["mark_id"])


def test_mark_404_for_an_unknown_result_and_400_for_a_bad_mark(client):
    response = _mark(client, "nope", "Booked")
    assert (response.status_code, response.json()) == (404, {"message": "No result with id nope."})
    (rid,) = _load(client, synthetic_row(1))
    assert _mark(client, rid, "Not a mark").status_code == 400
    assert client.post("/marks", json={"junk": 1}).status_code == 400


def test_undo_a_closing_mark_reopens_the_item(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    _clock(client, T0)
    mark_id = _mark(client, rid, "Contacted").json()["mark_id"]
    assert rid not in _open_ids(client)
    response = client.delete(f"/marks/{mark_id}")
    assert (response.status_code, response.json()) == (200, {"undone": True})
    assert rid in _open_ids(client)  # BR19.2


def test_undo_no_response_removes_its_two_points(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    _clock(client, T0)
    base = client.get(f"/results/{rid}").json()["score"]
    mark_id = _mark(client, rid, "No response").json()["mark_id"]
    client.delete(f"/marks/{mark_id}")
    assert client.get(f"/results/{rid}").json()["score"] == base  # BR19.3


def test_undo_404_for_unknown_and_for_file_sourced_ids_alike(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    with client.app.state.storage.write.begin() as conn:
        conn.execute(
            insert(ledger_entries),
            {
                "entry_id": "file-entry-1",
                "patient_id": "SYN-0001",
                "result_id": rid,
                "test_type": "Haemoglobin",
                "entry": "No response",
                "source": "file",
                "recorded_at": T0.isoformat(),
            },
        )
    unknown = client.delete("/marks/does-not-exist")
    file_row = client.delete("/marks/file-entry-1")
    assert unknown.status_code == file_row.status_code == 404  # BR19.4
    assert unknown.json()["message"].replace("does-not-exist", "X") == file_row.json()[
        "message"
    ].replace("file-entry-1", "X")
    assert len(client.get("/patients/SYN-0001/ledger").json()["entries"]) == 1


def test_done_lists_closed_items_newest_first_and_never_no_response(client):
    r1, r2, r3 = _load(
        client, synthetic_row(1, value="8.9"), synthetic_row(2), synthetic_row(3, value="8.9")
    )
    _clock(client, T0)
    _mark(client, r1, "Booked")
    _clock(client, T0 + timedelta(minutes=5))
    _mark(client, r2, "No Action Needed")
    _clock(client, T0 + timedelta(minutes=9))
    _mark(client, r3, "No response")
    items = client.get("/done").json()["items"]
    assert [i["result_id"] for i in items] == [r2, r1]  # BR19.1
    assert items[0]["mark"] == "No Action Needed"
    assert items[0]["band"] == "Normal"
    assert "score" not in items[0]


def test_done_is_empty_before_any_mark(client):
    assert client.get("/done").json() == {"items": []}


def test_ledger_lists_newest_first_and_unknown_patient_is_empty(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    _clock(client, T0)
    _mark(client, rid, "No response")
    _clock(client, T0 + timedelta(minutes=1))
    _mark(client, rid, "Booked")
    body = client.get("/patients/SYN-0001/ledger").json()
    assert body["patient_id"] == "SYN-0001"
    assert [e["entry"] for e in body["entries"]] == ["Booked", "No response"]  # BR20.1
    assert client.get("/patients/SYN-9999/ledger").json() == {
        "patient_id": "SYN-9999",
        "entries": [],
    }  # BR20.2


def test_file_seeded_no_response_counts_like_a_coordinator_one(client):
    rows = [synthetic_row(1, value="8.9", contact_attempts="1", contact_outcome="no response")]
    (rid,) = _load(client, *rows)
    item = client.get(f"/results/{rid}").json()
    assert item["unanswered_contacts"] == 1  # BR20.3
    entries = client.get("/patients/SYN-0001/ledger").json()["entries"]
    assert [e["source"] for e in entries] == ["file"]


def test_hostile_ids_match_nothing_and_leave_the_data_intact(client):
    (rid,) = _load(client, synthetic_row(1, value="8.9"))
    assert client.get("/patients/' OR '1'='1/ledger").json()["entries"] == []
    assert client.delete("/marks/' OR '1'='1").status_code == 404
    assert rid in _open_ids(client)
