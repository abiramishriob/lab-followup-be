"""The streamed upload reader (security-design; R-10, R-11).

The oversize tests drive an ASGI app directly with a hand-written ``receive``
because the test client buffers the whole body before the app runs (R-10).
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import pytest

from resultloop.errors import LoadRefused
from resultloop.service.upload_reader import (
    BODY_CAP_BYTES,
    DRAIN_CEILING_BYTES,
    FILE_CAP_BYTES,
    LIMIT_MESSAGE,
    read_csv_upload,
)

BOUNDARY = "synthetic-boundary-7c1e"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"
CHUNK = 64 * 1024


def multipart_body(parts: list[tuple[str, bytes]]) -> bytes:
    out = bytearray()
    for name, content in parts:
        out += f"--{BOUNDARY}\r\n".encode()
        out += (
            f'Content-Disposition: form-data; name="{name}"; filename="synthetic.csv"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode()
        out += content + b"\r\n"
    out += f"--{BOUNDARY}--\r\n".encode()
    return bytes(out)


async def _chunks(data: bytes, size: int = CHUNK):
    for start in range(0, len(data), size):
        yield data[start : start + size]


def read(data: bytes, content_type: str = CONTENT_TYPE) -> bytes:
    body, _mode = asyncio.run(read_csv_upload(_chunks(data), content_type))
    return body


def read_with_mode(data: bytes, content_type: str = CONTENT_TYPE) -> tuple[bytes, str | None]:
    return asyncio.run(read_csv_upload(_chunks(data), content_type))


def _drive_asgi(app, receive_messages, *, max_calls: int):
    """Call the ASGI app directly with a counting ``receive``."""
    calls = 0
    sent: list[dict] = []

    async def receive():
        nonlocal calls
        calls += 1
        if calls > max_calls:
            raise AssertionError("the app kept reading past the limit")
        return next(receive_messages)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/results/load",
        "raw_path": b"/results/load",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"content-type", CONTENT_TYPE.encode()), (b"host", b"testserver")],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
        "state": {},
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    return calls, start["status"], headers, json.loads(body)


@pytest.fixture
def asgi_app(app_factory):
    """The real application, so the test proves the load route itself streams."""
    return app_factory()


def test_normal_small_body_returns_the_file_bytes():
    content = b"patient_id,value\r\nSYN-0001,8.9\r\n"
    assert read(multipart_body([("note", b"ignored"), ("file", content)])) == content


def test_mode_field_is_captured_alongside_the_file():
    content = b"patient_id,value\r\nSYN-0001,8.9\r\n"
    body, mode = read_with_mode(multipart_body([("mode", b"add_on_top"), ("file", content)]))
    assert (body, mode) == (content, "add_on_top")


def test_mode_field_is_none_when_absent():
    content = b"patient_id\r\nSYN-0001\r\n"
    _body, mode = read_with_mode(multipart_body([("file", content)]))
    assert mode is None


def test_no_file_part_is_refused():
    with pytest.raises(LoadRefused) as missing:
        read(multipart_body([("other", b"patient_id\r\nSYN-0001\r\n")]))
    assert (missing.value.status_code, missing.value.message) == (400, "Choose a CSV file to load.")
    with pytest.raises(LoadRefused) as two:
        read(multipart_body([("file", b"a"), ("file", b"b")]))
    assert two.value.status_code == 400
    with pytest.raises(LoadRefused) as not_multipart:
        read(b"patient_id\r\nSYN-0001\r\n", content_type="text/csv")
    assert not_multipart.value.status_code == 400


def test_counting_receive_oversize_gets_413_not_an_endless_read(asgi_app):
    filler = b"x" * CHUNK

    def forever():
        yield {"type": "http.request", "body": _head(), "more_body": True}
        while True:
            yield {"type": "http.request", "body": filler, "more_body": True}

    ceiling_calls = DRAIN_CEILING_BYTES // CHUNK + 2
    calls, status, headers, body = _drive_asgi(asgi_app, forever(), max_calls=ceiling_calls + 1)
    assert status == 413
    assert body == {"message": LIMIT_MESSAGE}
    assert calls > BODY_CAP_BYTES // CHUNK  # read past the cap, draining (R-11)
    assert calls <= ceiling_calls  # never an endless read
    assert "x-request-id" in headers

    # A body a little over the cap is drained to its end, then refused without closing.
    total_chunks = (FILE_CAP_BYTES + 512 * 1024) // CHUNK

    def finite():
        yield {"type": "http.request", "body": _head(), "more_body": True}
        for i in range(total_chunks):
            yield {"type": "http.request", "body": filler, "more_body": i < total_chunks - 1}

    calls, status, headers, body = _drive_asgi(asgi_app, finite(), max_calls=total_chunks + 1)
    assert (status, body) == (413, {"message": LIMIT_MESSAGE})
    assert calls == total_chunks + 1  # every byte read, so the browser sees the answer
    assert headers.get("connection") != "close"


def test_body_just_under_the_cap_is_accepted():
    content = b"patient_id\r\n" + b"S" * (FILE_CAP_BYTES - 20) + b"\r\n"
    assert len(content) <= FILE_CAP_BYTES
    assert read(multipart_body([("file", content)])) == content


def test_over_the_50_mb_ceiling_closes_without_reading_further(asgi_app):
    filler = b"y" * CHUNK
    total_chunks = (DRAIN_CEILING_BYTES + 4 * 1024 * 1024) // CHUNK  # about 54 MB

    def big():
        yield {"type": "http.request", "body": _head(), "more_body": True}
        for i in range(total_chunks):
            yield {"type": "http.request", "body": filler, "more_body": i < total_chunks - 1}

    calls, status, headers, body = _drive_asgi(asgi_app, big(), max_calls=total_chunks + 1)
    assert (status, body) == (413, {"message": LIMIT_MESSAGE})
    assert headers.get("connection") == "close"
    assert calls < total_chunks  # stopped at the ceiling; the rest was never read
    assert calls * CHUNK <= DRAIN_CEILING_BYTES + 2 * CHUNK


def test_nothing_is_written_to_the_temporary_folder(tmp_path: Path, monkeypatch):
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spool))
    content = b"patient_id\r\n" + b"SYN-0001\r\n" * 200_000  # about 2 MB
    assert read(multipart_body([("file", content)])) == content
    assert list(spool.iterdir()) == []


def _head() -> bytes:
    return (
        f"--{BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="file"; filename="synthetic.csv"\r\n'
        "Content-Type: text/csv\r\n\r\n"
    ).encode()
