"""Read-only, operator-selected GitHub sandbox boundary. No API calls at import time."""

from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import time
from typing import Protocol

_HOST = "api.github.com"
_MAX_BYTES = 1_048_576
_MAX_READS = 32
_TIMEOUT = 8
_MAX_ID = 2**63 - 1
_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{40}")
_TOKEN = re.compile(r"ghs_[A-Za-z0-9_.=-]{1,4092}")


class SandboxGitHubError(RuntimeError):
    """A stable reason only: do not include inputs, credentials or upstream output."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ReadTransport(Protocol):
    """Trusted transport seam. Path is a relative route built by SandboxGitHub."""

    def get(self, path: str, *, token: str) -> tuple[int, bytes]: ...


class _DirectHttps:
    """Direct TLS to a fixed host. Never use proxies, redirects, retries or netrc."""

    def get(self, path: str, *, token: str) -> tuple[int, bytes]:
        deadline = time.monotonic() + 20
        conn = http.client.HTTPSConnection(
            _HOST, timeout=_TIMEOUT, context=ssl.create_default_context()
        )
        try:
            conn.request("GET", path, headers={
                "Accept": "application/vnd.github+json",
                "Accept-Encoding": "identity",
                "Authorization": f"Bearer {token}",
                "User-Agent": "mandor-sandbox",
                "X-GitHub-Api-Version": "2022-11-28",
            })
            with conn.getresponse() as response:
                if response.status != 200:
                    # In particular, never fetch a Location or print a response body.
                    return response.status, b""
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise SandboxGitHubError("response_encoding")
                body = bytearray()
                while len(body) <= _MAX_BYTES:
                    if time.monotonic() >= deadline:
                        raise SandboxGitHubError("transport_timeout")
                    chunk = response.read1(min(65536, _MAX_BYTES + 1 - len(body)))
                    if not chunk:
                        return 200, bytes(body)
                    body.extend(chunk)
                raise SandboxGitHubError("response_too_large")
        finally:
            conn.close()


def _id(value: object) -> bool:
    return type(value) is int and 1 <= value <= _MAX_ID


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class SandboxGitHub:
    """One explicit GitHub.com repo, immutable commit and bounded synchronous session."""

    def __init__(
        self, owner: str, repo: str, repo_id: int, head_sha: str, *,
        token: str | None = None, transport: ReadTransport | None = None,
    ) -> None:
        if not (
            _matches(_OWNER, owner) and _matches(_REPO, repo) and repo not in {".", ".."}
            and _id(repo_id) and _matches(_SHA, head_sha)
        ):
            raise SandboxGitHubError("invalid_target")
        credential = os.environ.get("MANDOR_GITHUB_TOKEN") if token is None else token
        if not _matches(_TOKEN, credential):
            raise SandboxGitHubError("invalid_installation_token")
        self._token = credential
        self._transport = _DirectHttps() if transport is None else transport
        self._name = f"{owner}/{repo}"
        self._repo_id = repo_id
        self._head = head_sha
        self._verified = False
        self._remaining = _MAX_READS

    def _payload(self, suffix: str) -> object:
        if self._remaining <= 0:
            raise SandboxGitHubError("request_limit")
        self._remaining -= 1
        try:
            status, payload = self._transport.get(f"/repos/{self._name}{suffix}", token=self._token)
        except SandboxGitHubError:
            raise
        except TimeoutError:
            raise SandboxGitHubError("transport_timeout") from None
        except (OSError, http.client.HTTPException):
            raise SandboxGitHubError("transport_error") from None
        if status != 200:
            if status in {401, 403}:
                raise SandboxGitHubError("access_denied")
            if status == 404:
                raise SandboxGitHubError("not_found")
            if status == 429:
                raise SandboxGitHubError("rate_limited")
            if 300 <= status < 400:
                raise SandboxGitHubError("redirect_denied")
            raise SandboxGitHubError("provider_error")
        if len(payload) > _MAX_BYTES:
            raise SandboxGitHubError("response_too_large")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError):
            raise SandboxGitHubError("invalid_response") from None
        return data

    def _read(self, suffix: str) -> dict[str, object]:
        data = self._payload(suffix)
        if not isinstance(data, dict):
            raise SandboxGitHubError("invalid_response")
        return data

    def verify_target(self) -> None:
        """Verify repository name AND numeric identity before accepting an exact commit."""
        self._verified = False
        info = self._read("")
        name, repo_id = info.get("full_name"), info.get("id")
        if not (
            _id(repo_id) and repo_id == self._repo_id and isinstance(name, str)
            and name.isascii() and name.lower() == self._name.lower()
        ):
            raise SandboxGitHubError("repository_mismatch")
        if self._read(f"/git/commits/{self._head}").get("sha") != self._head:
            raise SandboxGitHubError("commit_mismatch")
        self._verified = True

    def get_run(self, run_id: int) -> dict[str, object]:
        """Get metadata only. The caller must verify run, repository, workflow and SHA."""
        if not self._verified or not _id(run_id):
            raise SandboxGitHubError("unverified_run")
        return self._read(f"/actions/runs/{run_id}")

    def get_jobs(self, run_id: int, attempt: int) -> dict[str, object]:
        """Get a bounded single page for an exact attempt. Never download logs."""
        if not self._verified or not (_id(run_id) and _id(attempt)):
            raise SandboxGitHubError("unverified_attempt")
        data = self._read(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        jobs, total = data.get("jobs"), data.get("total_count")
        if not (
            isinstance(jobs, list) and type(total) is int and len(jobs) == total <= 100
        ):
            raise SandboxGitHubError("incomplete_jobs")
        return data

    def get_issue(self, number: int) -> dict[str, object]:
        """Fetch a single pinned issue; the caller must reject pull requests."""
        if not self._verified or not _id(number):
            raise SandboxGitHubError("unverified_issue")
        return self._read(f"/issues/{number}")

    def get_pull(self, number: int) -> dict[str, object]:
        """Fetch one pull request, never its diff or files."""
        if not self._verified or not _id(number):
            raise SandboxGitHubError("unverified_pull")
        return self._read(f"/pulls/{number}")

    def get_reviews(self, number: int) -> list[object]:
        """One non-full chronological page; never assume a truncated page is complete."""
        if not self._verified or not _id(number):
            raise SandboxGitHubError("unverified_pull")
        rows = self._payload(f"/pulls/{number}/reviews?per_page=100")
        if not isinstance(rows, list) or len(rows) >= 100:
            raise SandboxGitHubError("incomplete_reviews")
        return rows
