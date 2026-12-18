import pytest
from fastapi.testclient import TestClient

from conftest import five_row_csv, upload
from resultloop.api import routes
from resultloop.errors import StorageError

ORIGIN = "http://localhost:5173"


def test_404_and_405_give_the_message_shape(client):
    missing = client.get("/no-such-page")
    assert (missing.status_code, missing.json()) == (404, {"message": "Not found."})
    wrong = client.put("/worklist")
    assert (wrong.status_code, wrong.json()) == (405, {"message": "Method not allowed."})


def test_unexpected_exception_gives_plain_500(client, monkeypatch):
    def explode(*_args, **_kwargs):
        raise RuntimeError("boom with internal detail")

    monkeypatch.setattr(client.app.state.repository, "read_open_items", explode)
    response = client.get("/worklist")
    assert response.status_code == 500
    assert response.json() == {"message": "The server could not complete the request."}
    assert "boom" not in response.text


@pytest.mark.parametrize("failure", ["storage", "unexpected"])
def test_cross_origin_500_carries_allow_origin_and_request_id(client, monkeypatch, failure):
    repository = client.app.state.repository
    if failure == "storage":

        def broken(_plan):
            raise StorageError("Storing the loaded results failed.")

        monkeypatch.setattr(repository, "apply_load", broken)
        expected = "The file could not be loaded. Nothing was changed."
    else:

        def explode(*_args):
            raise RuntimeError("unexpected")

        monkeypatch.setattr(routes.loader, "load", explode)
        expected = "The file could not be loaded. Nothing was changed."
    response = upload(client, five_row_csv(), origin=ORIGIN)
    assert response.status_code == 500
    assert response.json() == {"message": expected}
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["x-request-id"]
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()


def test_other_origin_gets_no_allow_header(client):
    response = client.get("/worklist", headers={"Origin": "https://elsewhere.example.test"})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    preflight = client.options(
        "/results/load",
        headers={
            "Origin": "https://elsewhere.example.test",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_nosniff_header_on_every_non_preflight_answer(client):
    # Browser preflight (OPTIONS) answers come from the outermost CORS layer
    # before the request middleware, by design, so they are not covered here.
    for response in (client.get("/health"), client.get("/worklist"), client.get("/nope")):
        assert response.headers["x-content-type-options"] == "nosniff"


def test_health_answers_ok(app_factory):
    with TestClient(app_factory()) as client:
        response = client.get("/health")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
