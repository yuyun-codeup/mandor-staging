"""A single-user, literal-loopback dashboard server. No command transport is mounted."""

from __future__ import annotations

import argparse
import hmac
import json
import re
import secrets
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from mandor.dashboard.attachments import Attachments
from mandor.dashboard.model import Dashboard, Denied, InvalidQuery, Missing, Unavailable
from mandor.dashboard.pilot import SandboxDesk
from mandor.project_access import Role

_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
}
_ASSET = re.compile(r"/assets/[A-Za-z0-9_-]{1,126}\.(css|js)")
_ROUTE = re.compile(r"/api/v1/views/([a-z]{1,16})(?:/([a-f0-9]{24}))?")
_LOCAL = "127.0.0.1"


class DashboardServer(HTTPServer):
    """Own an immutable project, principal, asset directory and session for one launch."""

    def __init__(self, model: Dashboard | SandboxDesk, assets: Path, port: int = 0):
        self.model = model
        self.assets = assets.resolve(strict=True)
        if not (self.assets / "local.html").is_file():
            raise ValueError("Build the local dashboard UI before starting it")
        self.session = secrets.token_urlsafe(32)
        super().__init__((_LOCAL, port), Handler)
        self.authority = f"{_LOCAL}:{self.server_port}"
        self.origin = "http://" + self.authority

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(3)
        return request, address

    @property
    def launch_url(self) -> str:
        path = "/sandbox" if isinstance(self.model, SandboxDesk) else "/"
        return f"{self.origin}{path}#session={self.session}"


class Handler(BaseHTTPRequestHandler):
    server: DashboardServer

    def log_message(self, format, *args):
        # Neither raw request targets nor request headers belong in logs.
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        for key, value in _HEADERS.items():
            self.send_header(key, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, separators=(",", ":")).encode(), "application/json")

    def send_error(self, code, message=None, explain=None):
        self._json(code, {"error": "request_rejected"})

    def _matches(self, header: str, value: str, *, optional: bool = False) -> bool:
        fields = self.headers.get_all(header) or []
        return (not fields and optional) or fields == [value]

    def do_GET(self):
        if (
            not self._matches("Host", self.server.authority)
            or not self._matches("Origin", self.server.origin, optional=True)
            or len(self.path) > 400
            or not self.path.startswith("/")
            or self.path.startswith("//")
        ):
            self._json(403, {"error": "denied"})
            return
        try:
            parsed = urlsplit(self.path)
            if parsed.netloc or parsed.scheme or parsed.fragment or "%" in parsed.path:
                raise InvalidQuery
            if not parsed.path.startswith("/api/"):
                if parsed.query:
                    raise InvalidQuery
                self._asset(parsed.path)
                return
            keys = self.headers.get_all("X-Mandor-Session") or []
            fetch_site = self.headers.get_all("Sec-Fetch-Site") or []
            if (
                len(keys) != 1
                or not keys[0].isascii()
                or not hmac.compare_digest(self.server.session, keys[0])
                or (fetch_site and fetch_site != ["same-origin"])
            ):
                raise Denied
            pairs = parse_qsl(
                parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=3
            )
            params = dict(pairs)
            if len(pairs) != len(params):
                raise InvalidQuery
            if parsed.path == "/api/v1/overview" and not params:
                self._json(200, self.server.model.overview())
                return
            match = _ROUTE.fullmatch(parsed.path)
            if not match:
                raise Missing
            if params.keys() - {"page", "status", "parent"} or (match.group(2) and params):
                raise InvalidQuery
            page = params.get("page", "0")
            if not re.fullmatch(r"0|[1-9][0-9]{0,5}", page):
                raise InvalidQuery
            result = self.server.model.records(
                match.group(1),
                page=int(page),
                status=params.get("status", ""),
                ref=match.group(2) or "",
                parent=params.get("parent", ""),
            )
            self._json(200, result)
        except Denied:
            self._json(403, {"error": "denied"})
        except (InvalidQuery, ValueError):
            self._json(400, {"error": "invalid_request"})
        except Missing:
            self._json(404, {"error": "not_found"})
        except (Unavailable, sqlite3.Error, OSError):
            self._json(503, {"error": "source_unavailable"})

    def _asset(self, path: str):
        if path == ("/sandbox" if isinstance(self.server.model, SandboxDesk) else "/"):
            relative, kind = "local.html", "text/html; charset=utf-8"
        elif match := _ASSET.fullmatch(path):
            relative = path.lstrip("/")
            kind = "text/css" if match.group(1) == "css" else "text/javascript"
        elif path == "/licenses/reui-MIT.txt":
            relative, kind = "licenses/reui-MIT.txt", "text/plain"
        else:
            raise Missing
        candidate = self.server.assets / relative
        if (
            not candidate.is_file()
            or candidate.resolve() != candidate
            or candidate.stat().st_size > 4_000_000
        ):
            raise Missing
        self._send(200, candidate.read_bytes(), kind)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect one trusted local Mandor project (read-only)."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--database",
        type=Path,
        help="existing operator-sealed SQLite backup (rollback format; no sidecars or write bits)",
    )
    parser.add_argument("--project", required=True, help="project bound by the local OS operator")
    parser.add_argument(
        "--role",
        choices=[r.value for r in Role],
        default="operator",
        help="viewer role fixed at launch (default: operator, no audit access)",
    )
    parser.add_argument("--assets", type=Path, default=Path("ui/dashboard/reui-preview/dist-local"))
    parser.add_argument(
        "--port", type=int, default=0, help="loopback port (default: automatically assigned)"
    )
    parser.add_argument(
        "--plugin-state", type=Path, help="optional existing local plugin registry (read-only)"
    )
    parser.add_argument(
        "--specify-state",
        type=Path,
        help="optional existing Specify preview state (requires --plugin-state)",
    )
    source.add_argument("--sandbox-observation", type=Path, help="owner-selected sandbox report")
    parser.add_argument("--sandbox-config", type=Path, help="independently selected target config")
    parser.add_argument("--expected-run-id", type=int, help="run ID confirmed by the operator")
    parser.add_argument("--expected-attempt", type=int, help="attempt confirmed by the operator")
    args = parser.parse_args(argv)
    try:
        if not 0 <= args.port <= 65535:
            raise ValueError
        if args.sandbox_observation is not None:
            if (
                args.specify_state
                or args.plugin_state
                or not args.sandbox_config
                or args.expected_run_id is None
                or args.expected_attempt is None
            ):
                raise ValueError
            model = SandboxDesk.load(
                args.sandbox_config,
                args.sandbox_observation,
                args.project,
                Role(args.role),
                args.expected_run_id,
                args.expected_attempt,
            )
        else:
            if (
                args.sandbox_config
                or args.expected_run_id is not None
                or args.expected_attempt is not None
                or not args.database.is_file()
                or args.database.is_symlink()
            ):
                raise ValueError
            if (args.specify_state and not args.plugin_state) or any(
                path and (path.is_symlink() or not path.is_file())
                for path in (args.plugin_state, args.specify_state)
            ):
                raise ValueError
            model = Dashboard(
                args.database.absolute(),
                args.project,
                Role(args.role),
                secrets.token_bytes(32),
                Attachments(args.plugin_state, args.specify_state),
            )
        with DashboardServer(model, args.assets, args.port) as server:
            print("Open this private local session (do not share):", server.launch_url, flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (OSError, ValueError, Unavailable, Denied):
        print(
            "Cannot start: check source, project, role, expected target, assets and port.",
            file=sys.stderr,
        )
        return 2
    return 0
