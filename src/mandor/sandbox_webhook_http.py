"""One-shot loopback receiver behind an independently managed HTTPS webhook proxy."""

from __future__ import annotations

import re
import socket
import time
from collections.abc import Callable

from mandor.sandbox_webhook import MAX_BODY

PATH = "/mandor/github/webhook"
_MAX_HEADER = 8192


def _request(conn: socket.socket, port: int, deadline: float) -> tuple[dict, bytes]:
    def read(size: int) -> bytes:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("request timed out")
        conn.settimeout(left)
        data = conn.recv(size)
        if not data:
            raise ValueError("incomplete frame")
        return data

    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) >= _MAX_HEADER:
            raise ValueError("oversize headers")
        buf += read(min(_MAX_HEADER - len(buf), 4096))
    head, payload = buf.split(b"\r\n\r\n", 1)
    lines = head.split(b"\r\n")
    if lines[0] != f"POST {PATH} HTTP/1.1".encode() or len(lines) > 41:
        raise ValueError("invalid request target")
    headers = {}
    for line in lines[1:]:
        key, sep, value = line.partition(b":")
        if (not sep or not re.fullmatch(rb"[a-zA-Z0-9-]{1,64}", key)
                or not re.fullmatch(rb"[\x20-\x7e]{0,1024}", value)):
            raise ValueError("invalid header")
        name = key.decode("ascii").lower()
        if name in headers:
            raise ValueError("duplicate header")
        headers[name] = value.strip(b" ").decode("ascii")
    if (headers.get("host") != f"127.0.0.1:{port}" or "transfer-encoding" in headers
            or "content-encoding" in headers or "expect" in headers
            or headers.get("content-type", "").lower() != "application/json"
            or not re.fullmatch(r"[1-9][0-9]{0,5}", headers.get("content-length", ""))):
        raise ValueError("invalid request frame")
    length = int(headers["content-length"])
    if not len(payload) <= length <= MAX_BODY:
        raise ValueError("invalid body size")
    data = bytearray(payload)
    while len(data) < length:
        data.extend(read(min(16384, length - len(data))))
    keys = ("x-github-event", "x-github-delivery", "x-hub-signature-256")
    if not all(k in headers for k in keys):
        raise ValueError("missing delivery identity")
    return {k: headers[k] for k in keys}, bytes(data)


def listen(port: int, timeout: int, callback: Callable[[dict, bytes], dict],
           ready: Callable[[int], None]) -> dict:
    if (type(port) is not int or (port != 0 and not 1024 <= port <= 65535)
            or type(timeout) is not int or not 1 <= timeout <= 300):
        raise ValueError("invalid listener options")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", port))
        port = server.getsockname()[1]
        server.listen(1)
        ready(port)
        server.settimeout(timeout)
        conn, _ = server.accept()
        with conn:
            try:
                headers, body = _request(conn, port, time.monotonic() + 5)
                result = callback(headers, body)
            except Exception:
                try:
                    conn.settimeout(1)
                    conn.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass
                raise
            try:
                conn.settimeout(1)
                conn.sendall(b"HTTP/1.1 202 Accepted\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass  # Receipt is already committed; re-observe by bound scope.
            return result
