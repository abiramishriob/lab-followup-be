"""Timed budgets (performance-design; NFR2.1, NFR2.2, NFR2.4).

Each asserts ``elapsed < budget x RESULTLOOP_PERF_FACTOR``: unset (1) locally,
3 in CI, where shared runners are slower (cicd-pipeline "Timed tests in CI").
Files are generated in the test, never committed.
"""

import os
import time

from conftest import many_rows_csv, upload

FACTOR = float(os.environ.get("RESULTLOOP_PERF_FACTOR", "1"))


def _timed(call):
    started = time.perf_counter()
    result = call()
    return result, time.perf_counter() - started


def test_300_row_load_and_read(client):
    text = many_rows_csv(300)
    response, load_seconds = _timed(lambda: upload(client, text))
    assert response.status_code == 200
    assert load_seconds < 1.0 * FACTOR  # NFR2.1
    response, read_seconds = _timed(lambda: client.get("/worklist"))
    assert response.status_code == 200
    assert len(response.json()["items"]) == 75
    assert read_seconds < 0.2 * FACTOR  # NFR2.2 at 300 rows


def test_5000_row_read(client):
    assert upload(client, many_rows_csv(5000)).status_code == 200
    response, seconds = _timed(lambda: client.get("/worklist"))
    assert response.status_code == 200
    assert response.json()["results_stored"] == 5000
    assert seconds < 1.0 * FACTOR  # NFR2.2 at 5,000 rows


def test_5000_row_load(client):
    text = many_rows_csv(5000)
    response, seconds = _timed(lambda: upload(client, text))
    assert response.status_code == 200
    assert response.json()["rows_stored"] == 5000
    assert seconds < 5.0 * FACTOR  # NFR2.4
