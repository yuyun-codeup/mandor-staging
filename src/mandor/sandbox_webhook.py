"""One bound GitHub Actions wake-up. Signed content is never a completion authority."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mandor.github.provider import SecretRef, WebhookGuard
from mandor.sandbox_config import WORKFLOW, _pairs, validate_config
from mandor.sandbox_review_store import open_store

MAX_BODY = 256 * 1024
SECRET = "MANDOR_GITHUB_WEBHOOK_SECRET"
MODES = {"operator_capture", "loopback_received"}
REFERENCE = SecretRef("sandbox-webhook")
RECEIPT = "mandor.sandbox.webhook.v1"


class HookVerifier:
    """Implement the provider verifier protocol with GitHub's unmodified request bytes."""

    def __init__(self, secret: bytes) -> None:
        self._secret = secret

    def verify(self, payload: bytes, signature: str, secret_ref: SecretRef) -> bool:
        if secret_ref != REFERENCE or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
            return False
        expected = "sha256=" + hmac.digest(self._secret, payload, "sha256").hex()
        return hmac.compare_digest(expected, signature)


def verifier() -> HookVerifier:
    key = os.environ.get(SECRET, "").encode("utf-8")
    if not 32 <= len(key) <= 256 or any(c < 32 or c == 127 for c in key):
        raise ValueError("missing or invalid webhook secret")
    return HookVerifier(key)


def private_bytes(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        s = os.fstat(source.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid()
                or s.st_nlink != 1 or not 0 < s.st_size <= limit):
            raise ValueError("private regular capture required")
        data = source.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("invalid capture size")
    return data


def binding(config: dict, run_id: int, attempt: int) -> str:
    validate_config(config)
    if not all(type(x) is int and 0 < x < 2**53 for x in (run_id, attempt)):
        raise ValueError("invalid run binding")
    return hashlib.sha256(json.dumps(
        [config, run_id, attempt], sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def _payload(raw: bytes, headers: dict, config: dict, run_id: int, attempt: int,
             signer: HookVerifier, now: datetime) -> tuple[str, str]:
    if not 0 < len(raw) <= MAX_BODY or type(headers) is not dict or headers.keys() != {
        "x-github-event", "x-github-delivery", "x-hub-signature-256"
    } or not all(type(v) is str for v in headers.values()):
        raise ValueError("invalid delivery")
    delivery, sig = headers["x-github-delivery"], headers["x-hub-signature-256"]
    if (not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", delivery)
            or delivery == "00000000-0000-0000-0000-000000000000"
            or headers["x-github-event"] != "workflow_run" or not signer.verify(raw, sig, REFERENCE)):
        raise ValueError("invalid delivery")
    parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    if type(parsed) is not dict or parsed.get("action") != "completed":
        raise ValueError("unrecognized signed action")
    run = parsed.get("workflow_run")
    if type(run) is not dict:
        raise ValueError("missing signed run")
    repos = [parsed.get("repository"), run.get("repository"), run.get("head_repository")]
    name = config["owner"] + "/" + config["repo"]
    if any(type(r) is not dict or type(r.get("id")) is not int or r["id"] != config["repository_id"]
           or not isinstance(r.get("full_name"), str) or r["full_name"].lower() != name.lower()
           for r in repos):
        raise ValueError("repository mismatch")
    workflow = parsed.get("workflow")
    if (type(workflow) is not dict or type(workflow.get("id")) is not int
            or workflow["id"] != config["workflow_id"] or workflow.get("path") != WORKFLOW):
        raise ValueError("workflow mismatch")
    ids = {"id": run_id, "run_attempt": attempt, "workflow_id": config["workflow_id"]}
    branch = config["branch"]
    paths = {WORKFLOW, f"{WORKFLOW}@{branch}", f"{WORKFLOW}@refs/heads/{branch}"}
    if (any(type(run.get(k)) is not int or run[k] != v for k, v in ids.items())
            or run.get("head_sha") != config["head_sha"] or run.get("head_branch") != branch
            or ("path" in run and run["path"] not in paths) or run.get("event") != "workflow_dispatch"
            or run.get("status") != "completed"):
        raise ValueError("run mismatch")
    stamp = run.get("updated_at")
    if type(stamp) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp):
        raise ValueError("missing signed update time")
    issued = datetime.fromisoformat(stamp)
    if issued > now + timedelta(seconds=30):
        raise ValueError("future signed update time")
    # Shared guard enforces the ten-minute signed update window and provider verifier.
    # Its in-memory ID cache is not our durable anti-replay boundary.
    WebhookGuard(signer).accept(delivery_id=delivery, project_id=config["project_id"],
                                attempt_id=f"{run_id}:{attempt}", payload=raw, signature=sig,
                                secret_ref=REFERENCE, issued_at=issued, now=now)
    return delivery, hashlib.sha256(raw).hexdigest()


def receive(config: dict, run_id: int, attempt: int, directory: Path, mode: str, raw: bytes,
            headers: dict, signer: HookVerifier, now: datetime | None = None) -> dict:
    scope = binding(config, run_id, attempt)
    if mode not in MODES:
        raise ValueError("invalid receipt mode")
    input_mode = mode
    delivery, digest = _payload(raw, headers, config, run_id, attempt, signer,
                                now or datetime.now(UTC))
    with open_store(directory) as store, store.transaction(immediate=True) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS sandbox_webhook_receipt (
            scope TEXT PRIMARY KEY, delivery TEXT NOT NULL UNIQUE, digest TEXT NOT NULL UNIQUE,
            mode TEXT NOT NULL)""")
        rows = con.execute("""SELECT scope,delivery,digest,mode FROM sandbox_webhook_receipt
            WHERE scope=? OR delivery=? OR digest=?""", (scope, delivery, digest)).fetchall()
        if rows:
            if len(rows) != 1 or tuple(rows[0])[:3] != (scope, delivery, digest):
                raise ValueError("delivery identity conflict")
            mode = rows[0][3]  # A replay never upgrades the recorded capture provenance.
        else:
            con.execute("INSERT INTO sandbox_webhook_receipt VALUES(?,?,?,?)",
                        (scope, delivery, digest, mode))
    return {**receipt(scope, delivery, digest, mode, bool(rows)), "input_mode": input_mode}


def receipt(scope: str, delivery: str, checksum: str, mode: str, replay: bool) -> dict:
    if (mode not in MODES or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
            or not isinstance(delivery, str)
            or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", delivery)):
        raise ValueError("invalid stored provenance")
    return {"schema": RECEIPT, "scope_sha256": scope, "delivery_id": delivery,
            "body_sha256": checksum, "mode": mode, "input_mode": mode, "duplicate": replay, "wake_up_only": True,
            "provider_state_verified": False, "publish_authorized": False, "release_authorized": False}


def existing(config: dict, run_id: int, attempt: int, directory: Path) -> dict:
    scope = binding(config, run_id, attempt)
    if not directory.is_dir() or not (directory / "mandor-review.sqlite").is_file():
        raise ValueError("missing event receipt")
    with open_store(directory) as store, store.transaction() as con:
        row = con.execute("""SELECT delivery,digest,mode FROM sandbox_webhook_receipt
                             WHERE scope=?""", (scope,)).fetchone()
    if row is None:
        raise ValueError("missing event receipt")
    return receipt(scope, *row, False)
