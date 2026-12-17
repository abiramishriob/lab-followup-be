"""Read the upload without buffering it to disk (security-design, NFR6.2).

The load route does not declare an ``UploadFile`` parameter: Starlette would
parse and spool the whole multipart body before the route runs, with no total
size cap. Instead the raw body stream feeds ``python-multipart``'s streaming
``MultipartParser`` while two byte counts enforce the limits (BR1.6):

* whole body: 5 MB + 64 KB (room for the multipart headers)
* the ``file`` part alone: 5 MB

Past either cap the reader keeps reading and discarding the rest of the body
up to a 50 MB ceiling, then refuses with 413, so the browser finishes sending
and actually sees the message (R-11). Past 50 MB it stops reading at once and
asks the server to close the connection. Nothing is ever written to disk.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header

from resultloop.errors import LoadRefused

MB = 1024 * 1024
FILE_CAP_BYTES = 5 * MB
BODY_CAP_BYTES = FILE_CAP_BYTES + 64 * 1024
DRAIN_CEILING_BYTES = 50 * MB

# BR1.6: both 413 refusals (size and rows) use the rule's own sentence.
LIMIT_MESSAGE = "Files are limited to 5 MB and 5,000 rows"
NO_FILE_MESSAGE = "Choose a CSV file to load."


class _TooLarge(Exception):
    pass


_OTHER_FIELD_CAP_BYTES = 256  # plenty for a short enum value such as `mode`


class _FilePartCollector:
    """Parser callbacks that keep the bytes of the ``file`` part and, for U2,
    the raw text of any other named form field small enough to matter (the
    ``mode`` field, BR7.1), since the whole body is read exactly once.
    """

    def __init__(self) -> None:
        self.file_parts = 0
        self.file_complete = False
        self.data = bytearray()
        self.other_fields: dict[str, bytearray] = {}
        self._in_file = False
        self._part_name: bytes | None = None
        self._header_field = bytearray()
        self._header_value = bytearray()
        self._disposition: bytes | None = None

    def callbacks(self) -> dict:
        return {
            "on_part_begin": self._on_part_begin,
            "on_header_field": self._on_header_field,
            "on_header_value": self._on_header_value,
            "on_header_end": self._on_header_end,
            "on_headers_finished": self._on_headers_finished,
            "on_part_data": self._on_part_data,
            "on_part_end": self._on_part_end,
        }

    def _on_part_begin(self) -> None:
        self._in_file = False
        self._part_name = None
        self._disposition = None
        self._header_field.clear()
        self._header_value.clear()

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_field += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def _on_header_end(self) -> None:
        if bytes(self._header_field).strip().lower() == b"content-disposition":
            self._disposition = bytes(self._header_value)
        self._header_field.clear()
        self._header_value.clear()

    def _on_headers_finished(self) -> None:
        _kind, options = parse_options_header(self._disposition)
        name = options.get(b"name")
        if name == b"file":
            self.file_parts += 1
            self._in_file = self.file_parts == 1
        elif name is not None:
            self._part_name = name

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._in_file:
            self.data += data[start:end]
            if len(self.data) > FILE_CAP_BYTES:
                raise _TooLarge
            return
        if self._part_name is None:
            return  # an unnamed part is counted in the body cap and dropped
        name = self._part_name.decode("utf-8", errors="replace")
        buffer = self.other_fields.setdefault(name, bytearray())
        if len(buffer) < _OTHER_FIELD_CAP_BYTES:
            buffer += data[start:end]

    def _on_part_end(self) -> None:
        if self._in_file:
            self.file_complete = True
        self._in_file = False
        self._part_name = None


def _boundary(content_type: str | None) -> bytes:
    kind, options = parse_options_header(content_type)
    boundary = options.get(b"boundary")
    if kind != b"multipart/form-data" or not boundary:
        raise LoadRefused(400, NO_FILE_MESSAGE)
    return boundary


async def _drain(chunks: AsyncIterator[bytes], already_read: int) -> None:
    """Discard the rest of the body up to the 50 MB ceiling, then refuse (R-11)."""
    total = already_read
    async for chunk in chunks:
        total += len(chunk)
        if total > DRAIN_CEILING_BYTES:
            raise LoadRefused(413, LIMIT_MESSAGE, close_connection=True)
    raise LoadRefused(413, LIMIT_MESSAGE)


async def read_csv_upload(
    chunks: AsyncIterator[bytes], content_type: str | None
) -> tuple[bytes, str | None]:
    """Return the bytes of the single ``file`` part and the raw ``mode``
    field (if any), or raise ``LoadRefused``. ``mode`` is returned exactly as
    read, untrimmed and unvalidated (BR7.1 validation is the loader's job).
    """
    boundary = _boundary(content_type)
    collector = _FilePartCollector()
    try:
        parser = MultipartParser(boundary, collector.callbacks())
    except FormParserError as exc:
        raise LoadRefused(400, NO_FILE_MESSAGE) from exc

    total = 0
    async for chunk in chunks:
        total += len(chunk)
        if total > BODY_CAP_BYTES:
            await _drain(chunks, total)
        try:
            parser.write(chunk)
        except _TooLarge:
            await _drain(chunks, total)
        except FormParserError as exc:
            raise LoadRefused(400, NO_FILE_MESSAGE) from exc
    try:
        parser.finalize()
    except FormParserError as exc:
        raise LoadRefused(400, NO_FILE_MESSAGE) from exc

    if collector.file_parts != 1 or not collector.file_complete:
        raise LoadRefused(400, NO_FILE_MESSAGE)
    mode_bytes = collector.other_fields.get("mode")
    mode = mode_bytes.decode("utf-8", errors="replace") if mode_bytes is not None else None
    return bytes(collector.data), mode
