from codejudge.isolate.protocol import ProtocolError, encode_frame, read_frame
from codejudge.isolate.supervisor import call_isolated


class _Buf:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def readline(self) -> bytes:
        end = self._data.find(b"\n", self._pos)
        chunk = self._data[self._pos :] if end < 0 else self._data[self._pos : end + 1]
        self._pos += len(chunk)
        return chunk

    def read(self, size: int) -> bytes:
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk


def test_frames_round_trip():
    raw = encode_frame({"source": "def candidate(x):\n    return x + 1\n", "args": [2]})
    assert read_frame(_Buf(raw))["args"] == [2]


def test_truncated_frame_is_rejected():
    try:
        read_frame(_Buf(b"20\n{}"))
    except ProtocolError as exc:
        assert "truncated" in str(exc)
    else:
        raise AssertionError("truncated frame was accepted")


def test_child_does_not_see_the_parent_namespace():
    secret = "hidden-suite-line-should-not-leak"
    result = call_isolated("def candidate():\n    return secret\n", [], timeout=10)
    assert result.ok is False
    assert secret not in (result.error or "")


def test_child_returns_the_value_and_times_out():
    ok = call_isolated("def candidate(a, b):\n    return a + b\n", [2, 3], timeout=10)
    assert ok.ok and ok.value == 5
    slow = call_isolated("def candidate():\n    while True:\n        pass\n", [], timeout=0.4)
    assert slow.timed_out
