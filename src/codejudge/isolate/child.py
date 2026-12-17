"""Child entrypoint. Trusted code. The candidate function is exec'd in a fresh namespace.

Run as ``python -m codejudge.isolate.child``. One request, one response, then exit.
"""

from __future__ import annotations

import sys
import traceback

from codejudge.isolate.protocol import ProtocolError, encode_frame, read_frame


def main() -> int:
    try:
        request = read_frame(sys.stdin.buffer)
        source = request.get("source")
        args = request.get("args", [])
        if not isinstance(source, str) or not isinstance(args, list):
            response = {"ok": False, "error": "request needs source and args"}
        else:
            namespace: dict[str, object] = {}
            exec(compile(source, "<candidate>", "exec"), namespace, namespace)
            fn = namespace.get("candidate")
            if not callable(fn):
                response = {"ok": False, "error": "candidate source must define candidate(*args)"}
            else:
                value = fn(*args)
                response = {"ok": True, "value": value}
    except ProtocolError as exc:
        response = {"ok": False, "error": str(exc)}
    except Exception as exc:
        response = {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(limit=8),
        }
    sys.stdout.buffer.write(encode_frame(response))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
