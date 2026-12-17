"""Run one candidate call in a child process and read the result from a pipe.

The child is a fresh interpreter. It does not import the test file. Timeout
kills the process. This is the control the shared-interpreter limit was
missing. It is not a sandbox: the child can still read the filesystem the
OS account can read. The sandbox backend remains responsible for that.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from typing import Any

from codejudge.isolate.protocol import ProtocolError, encode_frame, read_frame


@dataclass(frozen=True)
class IsolatedCall:
    ok: bool
    value: Any = None
    error: str | None = None
    timed_out: bool = False


def call_isolated(source: str, args: list[Any], *, timeout: float) -> IsolatedCall:
    """Execute ``candidate(*args)`` defined by ``source`` in a child interpreter."""
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    request = encode_frame({"source": source, "args": args})
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "codejudge.isolate.child"],
            input=request,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return IsolatedCall(ok=False, error="timed out", timed_out=True)
    if proc.returncode != 0 and not proc.stdout:
        err = proc.stderr.decode("utf-8", errors="replace")[:2000]
        return IsolatedCall(ok=False, error=err or f"child exit {proc.returncode}")
    try:
        payload = read_frame(_Bytes(proc.stdout))
    except ProtocolError as exc:
        return IsolatedCall(ok=False, error=str(exc))
    if payload.get("ok") is True:
        return IsolatedCall(ok=True, value=payload.get("value"))
    return IsolatedCall(ok=False, error=str(payload.get("error") or "candidate call failed"))


class _Bytes:
    """A tiny readable so ``read_frame`` can consume a captured stdout buffer."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def readline(self) -> bytes:
        end = self._data.find(b"\n", self._pos)
        if end < 0:
            chunk = self._data[self._pos :]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos : end + 1]
        self._pos = end + 1
        return chunk

    def read(self, size: int) -> bytes:
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk
