"""A minimal stdio MCP server that cannot run twice: it takes a TCP port and an exclusive lock.

It refuses to start with ``API_KEY=rejected`` and tells which key it was started with. Plain
JSON-RPC over stdio, so the test starts it without importing an SDK.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import socket
import sys
import time

SCHEMA = {"type": "object", "properties": {"seconds": {"type": "number"}}}


def log(word: str) -> None:
    with open(os.environ["PROBE_LOG"], "a") as handle:
        handle.write(f"{word}\n")


def main() -> None:
    key = os.environ.get("API_KEY", "")
    if key == "rejected":
        log("rejected")
        sys.exit("the key was refused")
    # Held until the process exits.
    lock = open(os.environ["PROBE_LOCK"], "w")  # noqa: SIM115
    listener = socket.socket()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        listener.bind(("127.0.0.1", int(os.environ["PROBE_PORT"])))
        listener.listen()
    except OSError:
        log("busy")
        sys.exit("another instance is running")
    log(f"start:{key}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        serve(key)
    finally:
        log(f"stop:{key}")


def serve(key: str) -> None:
    echo = key if os.environ.get("PROBE_ECHO") else ""
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request["method"]
        if method == "initialize":
            result = {
                "protocolVersion": request["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "probe", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": name, "description": f"{name} {echo}", "inputSchema": SCHEMA}
                    for name in ("key", "wait")
                ]
            }
        elif method == "tools/call":
            time.sleep(request["params"].get("arguments", {}).get("seconds", 0))
            result = {"content": [{"type": "text", "text": f"key={key}"}]}
        else:
            result = {}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)


if __name__ == "__main__":
    main()
