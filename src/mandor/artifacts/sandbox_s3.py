"""A deliberately narrow AWS S3 sandbox content-addressed adapter.

No credential chain, discovery, listing, delete, retention override or automatic retry.
The operator chooses the expected bucket owner and the project before reading any data.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path


class StorageFailure(Exception):
    """A stable, public reason; exceptions never carry provider response bodies."""

    def __init__(self, reason: str, state: str = "denied"):
        super().__init__(reason)
        self.state = state


_LIMIT = 65536
PROBE = b"Mandor sandbox artifact acceptance v1\n"
PROBE_ID = hashlib.sha256(PROBE).hexdigest()


@dataclass(frozen=True)
class S3SandboxTarget:
    region: str
    bucket: str
    account: str
    project: str

    def __post_init__(self):
        for value, pattern in (
            (self.region, r"(us|ap|eu|sa|af|ca|me|il|mx)-[a-z]{3,12}-[1-9]"),
            (self.bucket, r"mandor-sandbox-[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?"),
            (self.account, r"[0-9]{12}"),
            (self.project, r"[a-z0-9][a-z0-9_-]{0,62}"),
        ):
            if type(value) is not str or not re.fullmatch(pattern, value, re.ASCII):
                raise StorageFailure("invalid_target")

    @property
    def host(self) -> str:
        return f"s3.{self.region}.amazonaws.com"

    def path(self, digest: str) -> str:
        if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise StorageFailure("invalid_digest")
        return f"/{self.bucket}/mandor-sandbox/{self.project}/sha256/{digest}"


def _credentials():
    try:
        from botocore.credentials import Credentials
    except ImportError:
        raise StorageFailure("install_s3_extra") from None
    fields = [
        os.environ.get("MANDOR_S3_" + key, "")
        for key in ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "SESSION_TOKEN")
    ]
    if not all(
        v and v.isascii() and v.isprintable() and not any(c.isspace() for c in v) and len(v) <= 8192
        for v in fields
    ):
        raise StorageFailure("temporary_credentials_required")
    return Credentials(*fields)


class SandboxS3:
    """Read/write only digest-addressed objects at one immutable sandbox binding."""

    def __init__(self, target: S3SandboxTarget, *, allow_create: bool = False):
        if type(target) is not S3SandboxTarget or type(allow_create) is not bool:
            raise StorageFailure("invalid_target")
        self._target = target
        self._allow_create = allow_create

    def _request(self, method: str, digest: str, content: bytes = b"") -> tuple[int, bytes, int]:
        path = self._target.path(digest)
        credentials = _credentials()
        from botocore.auth import S3SigV4Auth
        from botocore.awsrequest import AWSRequest

        headers = {"Host": self._target.host, "x-amz-expected-bucket-owner": self._target.account}
        if method == "PUT":
            headers.update(
                {
                    "If-None-Match": "*",
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(content)),
                    "x-amz-meta-sha256": digest,
                    "x-amz-checksum-sha256": base64.b64encode(bytes.fromhex(digest)).decode(
                        "ascii"
                    ),
                }
            )
        request = AWSRequest(
            method=method, url=f"https://{self._target.host}{path}", headers=headers, data=content
        )
        S3SigV4Auth(credentials, "s3", self._target.region).add_auth(request)
        # Direct TLS to the fixed AWS host. Do not follow redirects, discover
        # proxies/endpoints, use ambient AWS profiles, or retry an ambiguous PUT.
        conn = http.client.HTTPSConnection(self._target.host, timeout=5)
        try:
            conn.request(
                method,
                path,
                body=content if method == "PUT" else None,
                headers=dict(request.headers.items()),
            )
            response = conn.getresponse()
            if response.status != 200 or method == "PUT":
                return response.status, b"", 0
            lengths = response.headers.get_all("Content-Length") or []
            if (
                len(lengths) != 1
                or not re.fullmatch(r"0|[1-9][0-9]{0,4}", lengths[0])
                or int(lengths[0]) > _LIMIT
                or response.getheader("Transfer-Encoding")
                or response.headers.get_all("x-amz-meta-sha256") != [digest]
            ):
                raise StorageFailure("invalid_object_metadata")
            size = int(lengths[0])
            data = response.read(_LIMIT + 1) if method == "GET" else b""
            if method == "GET" and (
                len(data) != size or hashlib.sha256(data).hexdigest() != digest
            ):
                raise StorageFailure("invalid_object_bytes")
            return 200, data, size
        except (OSError, http.client.HTTPException):
            raise StorageFailure(
                "put_outcome_unknown" if method == "PUT" else "read_unavailable",
                "unknown" if method == "PUT" else "denied",
            ) from None
        finally:
            conn.close()

    @staticmethod
    def _check(status: int) -> None:
        if status != 200:
            if status == 404:
                raise StorageFailure("not_found")
            if status in (401, 403):
                raise StorageFailure("access_denied")
            raise StorageFailure("read_unavailable")

    def head(self, digest: str) -> int:
        status, _, size = self._request("HEAD", digest)
        self._check(status)
        return size

    def get(self, digest: str) -> bytes:
        status, data, _ = self._request("GET", digest)
        self._check(status)
        return data

    def put(self, content: bytes) -> str:
        if not self._allow_create:
            raise StorageFailure("write_not_authorized")
        if type(content) is not bytes or len(content) > _LIMIT:
            raise StorageFailure("invalid_size")
        digest = hashlib.sha256(content).hexdigest()
        status, _, _ = self._request("PUT", digest, content)
        if status not in (200, 412):
            if status in (401, 403):
                raise StorageFailure("access_denied")
            reason = "put_conflict" if status == 409 else "put_outcome_unknown"
            raise StorageFailure(reason, "unknown")
        # A precondition failure is an idempotent replay ONLY if the stored
        # bytes and metadata match, never a reason to replace the object.
        try:
            if self.head(digest) != len(content) or self.get(digest) != content:
                raise StorageFailure("object_verification_failed")
        except StorageFailure as exc:
            raise StorageFailure(
                str(exc), "created_unverified" if status == 200 else "existing_unverified"
            ) from None
        return digest


def _owner_input(name: str, digest: str) -> bytes:
    """Open every path component without following links; pin exact private regular bytes."""
    path = Path(name)
    if not path.name or ".." in path.parts:
        raise StorageFailure("invalid_private_input")
    dirs = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    try:
        base = os.open(path.anchor if path.is_absolute() else ".", dirs)
        try:
            parts = path.parts[1:] if path.is_absolute() else path.parts
            for part in parts[:-1]:
                nxt = os.open(part, dirs, dir_fd=base)
                os.close(base)
                base = nxt
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=base)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or info.st_nlink != 1
                    or not 0 < info.st_size <= _LIMIT
                ):
                    raise StorageFailure("invalid_private_input")
                content = stream.read(_LIMIT + 1)
                if len(content) != info.st_size or hashlib.sha256(content).hexdigest() != digest:
                    raise StorageFailure("artifact_digest_mismatch")
                return content
        finally:
            os.close(base)
    except (OSError, ValueError):
        raise StorageFailure("invalid_private_input") from None


def add_parser(commands):
    parser = commands.add_parser(
        "storage-sandbox", help="verify a bounded AWS S3 sandbox artifact", allow_abbrev=False
    )
    parser.add_argument("operation", choices=("plan", "put", "read"))
    parser.add_argument("--region", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--expected-owner", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument(
        "--confirm-bucket", help="type the selected sandbox bucket for network access"
    )
    parser.add_argument("--allow-create", action="store_true", help="allow one conditional PUT")
    parser.add_argument("--input", help="owner-reviewed regular private file (1–65536 bytes)")
    parser.add_argument("--sha256", help="independently reviewed digest (required for --input)")
    parser.add_argument(
        "--allow-artifact-upload",
        action="store_true",
        help="share the pinned bytes with this bucket",
    )


def run(args) -> int:
    digest = PROBE_ID
    common = {"release_authorized": False, "publish_authorized": False}
    try:
        target = S3SandboxTarget(args.region, args.bucket, args.expected_owner, args.project)
        custom = args.input is not None
        if (custom and (args.sha256 is None or args.operation == "read")) or (
            not custom and args.sha256 is not None and args.operation != "read"
        ):
            raise StorageFailure("invalid_artifact_scope")
        if args.sha256 is not None:
            target.path(args.sha256)
            digest = args.sha256
        if args.allow_artifact_upload != (custom and args.operation == "put"):
            raise StorageFailure("artifact_upload_consent_required")
        if args.operation == "plan":
            if args.allow_create or args.confirm_bucket is not None:
                raise StorageFailure("invalid_plan")
        elif args.confirm_bucket != target.bucket or args.allow_create != (args.operation == "put"):
            raise StorageFailure("confirmation_required")
        content = _owner_input(args.input, digest) if custom else PROBE
        size = len(content)
        if args.operation == "plan":
            state = "offline_plan"
        else:
            backend = SandboxS3(target, allow_create=args.allow_create)
            if args.operation == "put":
                backend.put(content)
                state = "immutable_artifact_verified" if custom else "immutable_probe_verified"
            else:
                size = backend.head(digest)
                if len(backend.get(digest)) != size:
                    raise StorageFailure("object_verification_failed")
                state = (
                    "existing_artifact_verified"
                    if args.sha256 is not None
                    else "existing_probe_verified"
                )
        print(json.dumps({"state": state, "size": size, "sha256": digest, **common}))
        return 0
    except StorageFailure as exc:
        failure = {"state": exc.state, "reason": str(exc), **common}
        if exc.state in ("unknown", "created_unverified", "existing_unverified"):
            failure.update({"next": "read_same_digest_before_any_new_put", "sha256": digest})
        print(json.dumps(failure))
        return 2
