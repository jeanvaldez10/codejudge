"""Length-prefixed JSON frames for a trusted parent and an untrusted child.

The child runs candidate code. The parent sends only the function source and
the arguments. The test module is not imported in the child, so a candidate
cannot read the test's locals.
"""

from __future__ import annotations

import json
from typing import Any, BinaryIO


class ProtocolError(ValueError):
    """A frame was truncated or was not a JSON object."""


def encode_frame(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(body) > 1_000_000:
        raise ProtocolError("frame exceeds 1 MiB")
    return f"{len(body)}\n".encode("ascii") + body


def read_frame(stream: BinaryIO, *, limit: int = 1_000_000) -> dict[str, Any]:
    line = stream.readline()
    if not line:
        raise ProtocolError("connection closed before a frame header")
    try:
        size = int(line.strip())
    except ValueError as exc:
        raise ProtocolError("frame header is not an integer length") from exc
    if size < 2 or size > limit:
        raise ProtocolError(f"frame length {size} is outside 2..{limit}")
    body = stream.read(size)
    if len(body) != size:
        raise ProtocolError("frame body was truncated")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProtocolError("frame body is not JSON") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("frame body must be an object")
    return payload
