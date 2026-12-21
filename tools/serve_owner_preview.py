"""Serve a verified Mandor fixture bundle on IPv4 loopback only (Python standard library)."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
ENTRIES = ("site/index.html", "site/licenses/reui-MIT.txt", "serve_owner_preview.py", "OWNER-QUICKSTART.md")
_MAX_FILES = 1000
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def bundle_hashes(root: Path) -> dict[str, str]:
    """Hash exact bundle contents, deliberately excluding the manifest itself."""
    result: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("bundle contains a symbolic link")
        if path.is_file() and path != root / "manifest.json":
            if len(result) >= _MAX_FILES:
                raise ValueError("bundle contains too many files")
            with path.open("rb") as source:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(source, "sha256").hexdigest()
        elif not path.is_dir() and not path.is_file():
            raise ValueError("bundle contains an unsupported entry")
    return result


def verify_bundle(root: Path) -> str:
    """Reject incomplete, unexpected or changed bundle contents before serving."""
    manifest = root / "manifest.json"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 500_000:
        raise ValueError("bundle manifest missing or invalid")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("scope") != "local/fake":
        raise ValueError("bundle manifest schema or scope invalid")
    source, hashes = data.get("source_sha"), data.get("files")
    if not isinstance(source, str) or not _SHA.fullmatch(source) or not isinstance(hashes, dict):
        raise ValueError("bundle manifest source or inventory invalid")
    if any(entry not in hashes for entry in ENTRIES):
        raise ValueError("bundle entry point or notice missing")
    if len(hashes) > _MAX_FILES or not all(
        isinstance(value, str) and _DIGEST.fullmatch(value) for value in hashes.values()
    ):
        raise ValueError("bundle file digests invalid")
    if hashes != bundle_hashes(root):
        raise ValueError("bundle does not match its manifest; download or rebuild it again")
    return source


class PreviewHandler(SimpleHTTPRequestHandler):
    """Read-only static asset serving; never expose directory listings."""

    def list_directory(self, path: str):
        self.send_error(404, "Directory listing disabled")
        return None

    def end_headers(self) -> None:
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "font-src 'self'; connect-src 'none'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (0 chooses a free local port)")
    parser.add_argument("--check", action="store_true", help="verify without opening a server")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    root = Path(__file__).resolve().parent
    try:
        source = verify_bundle(root)
        if args.check:
            print(f"Verified local/fake preview: {source}")
            return 0
        handler = partial(PreviewHandler, directory=str(root / "site"))
        with ThreadingHTTPServer((HOST, args.port), handler) as server:
            print(f"Mandor local/fake preview ({source})", flush=True)
            print(f"Open http://{HOST}:{server.server_port}/ · Ctrl+C to stop", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (OSError, ValueError) as error:
        print(f"Preview unavailable: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
