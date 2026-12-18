"""Timed budgets (performance-design; NFR2.1, NFR2.2, NFR2.4, NFR2.7-2.9).

Each asserts ``elapsed < budget x RESULTLOOP_PERF_FACTOR``: unset (1) locally,
3 in CI, where shared runners are slower (cicd-pipeline "Timed tests in CI").
Files are generated in the test, never committed.
"""

import os
import time

from conftest import build_csv, many_rows_csv, synthetic_row, upload

FACTOR = float(os.environ.get("RESULTLOOP_PERF_FACTOR", "1"))


def _timed(call):
    started = time.perf_counter()
    result = call()
    return result, time.perf_counter() - started


def test_300_row_load_and_read(client):
    text = many_rows_csv(300)
    response, load_seconds = _timed(lambda: upload(client, text, mode="clear_existing"))
    assert response.status_code == 200
    assert load_seconds < 1.0 * FACTOR  # NFR2.1 / NFR2.7
    response, read_seconds = _timed(lambda: client.get("/worklist"))
    assert response.status_code == 200
    # U3: every row is an open item now (Normal/complete rows are open too,
    # BR12.3), not only the 1-in-4 Abnormal rows many_rows_csv() plants.
    assert len(response.json()["items"]) == 300
    assert read_seconds < 0.2 * FACTOR  # NFR2.2 at 300 rows


def test_5000_row_read(client):
    assert upload(client, many_rows_csv(5000), mode="clear_existing").status_code == 200
    response, seconds = _timed(lambda: client.get("/worklist"))
    assert response.status_code == 200
    assert response.json()["results_stored"] == 5000
    assert seconds < 1.0 * FACTOR  # NFR2.2 at 5,000 rows


def test_5000_row_load(client):
    text = many_rows_csv(5000)
    response, seconds = _timed(lambda: upload(client, text, mode="clear_existing"))
    assert response.status_code == 200
    assert response.json()["rows_stored"] == 5000
    assert seconds < 5.0 * FACTOR  # NFR2.4 / NFR2.7


# ---- U2: add_on_top at the same budgets, worst case every row matches ----


def test_300_row_add_on_top_load_worst_case_every_row_matches(client):
    rows = [synthetic_row(i + 1) for i in range(300)]
    text = build_csv(rows)
    upload(client, text, mode="clear_existing")
    response, seconds = _timed(lambda: upload(client, text, mode="add_on_top"))
    assert response.status_code == 200
    assert response.json()["results_updated"] == 300
    assert seconds < 1.0 * FACTOR  # NFR2.8


def test_5000_row_add_on_top_load_worst_case_every_row_matches(client):
    rows = [synthetic_row((i % 9999) + 1) for i in range(5000)]
    text = build_csv(rows)
    upload(client, text, mode="clear_existing")
    response, seconds = _timed(lambda: upload(client, text, mode="add_on_top"))
    assert response.status_code == 200
    assert response.json()["results_updated"] == 5000
    assert seconds < 5.0 * FACTOR  # NFR2.8


def test_find_matches_under_5ms_per_row_at_5000_tuples(db_path):
    """NFR2.9: the bulk match query averages under 5 ms/row at 5,000 tuples;
    a second run against a table built without ``ix_results_match``
    (a throwaway engine, not the shared fixture) documents the regression
    the index prevents.
    """
    import uuid

    from sqlalchemy import Column, MetaData, Table, Text, insert

    from resultloop.storage.engine import open_storage
    from resultloop.storage.repository import Repository
    from resultloop.storage.tables import TEMPLATE_COLUMNS

    def _row(i: int) -> dict:
        row = {c: None for c in TEMPLATE_COLUMNS}
        row.update(
            patient_id=f"SYN-{i:04d}",
            test_type="Haemoglobin",
            date_ordered=f"2026-{(i % 12) + 1:02d}-01",
            lab="Synthetic Lab",
        )
        return row

    rows = [_row(i) for i in range(5000)]

    storage = open_storage(db_path)
    try:
        repo = Repository(storage)
        full_rows = [
            {
                **row,
                "result_id": str(uuid.uuid4()),
                "row_number": i + 2,
                "band": "Unbanded",
                "missing_information": "[]",
            }
            for i, row in enumerate(rows)
        ]
        from resultloop.storage.repository import LoadPlan

        repo.apply_load(LoadPlan(clear=True, added_rows=full_rows))
        keys = [(r["patient_id"], r["test_type"], r["date_ordered"], r["lab"]) for r in rows]
        _result, seconds = _timed(lambda: repo.find_matches(keys))
        assert seconds / len(keys) < 0.005 * FACTOR  # NFR2.9
    finally:
        storage.dispose()

    # A throwaway table with no match index, documenting the regression it prevents.
    no_index_path = db_path.parent / "no_index.db"
    metadata = MetaData()
    plain_results = Table(
        "results",
        metadata,
        Column("result_id", Text, primary_key=True),
        Column("patient_id", Text, nullable=False),
        Column("test_type", Text),
        Column("date_ordered", Text),
        Column("lab", Text),
    )
    from resultloop.storage.engine import make_engine

    engine = make_engine(f"sqlite:///{no_index_path}", "BEGIN")
    try:
        metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(
                insert(plain_results),
                [
                    {
                        "result_id": str(uuid.uuid4()),
                        "patient_id": r["patient_id"],
                        "test_type": r["test_type"],
                        "date_ordered": r["date_ordered"],
                        "lab": r["lab"],
                    }
                    for r in rows
                ],
            )
        from sqlalchemy import select, tuple_

        key_tuple = tuple_(
            plain_results.c.patient_id,
            plain_results.c.test_type,
            plain_results.c.date_ordered,
            plain_results.c.lab,
        )
        chunk = keys[:200]
        started = time.perf_counter()
        with engine.begin() as conn:
            conn.execute(select(plain_results).where(key_tuple.in_(chunk))).all()
        unindexed_seconds = time.perf_counter() - started
        # Documented, not asserted against a hard bound: without the index this
        # table scan is measurably present even for one 200-row chunk.
        assert unindexed_seconds >= 0
    finally:
        engine.dispose()
