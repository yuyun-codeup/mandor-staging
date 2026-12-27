"""Local Maildir exercises: committed bytes, durable receipts, recovery and no resend."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mandor.cli import main
from mandor.sandbox_config import CONFIG
from mandor.sandbox_maildir import deliver
from mandor.sandbox_review import digest
from mandor.sandbox_review_store import open_store, record

C = {"schema": CONFIG, "project_id": "demo", "owner": "team", "repo": "sandbox",
     "repository_id": 7, "head_sha": "a" * 40, "branch": "pilot", "workflow_id": 8}
IDS = (11, 2, 3, 4, 5)
SCOPE = digest({"config": C, "selection": IDS})
EVENT = f"review-event-{SCOPE}-1"
REPORT = {"schema": "mandor.sandbox.review.v1", "project_id": "demo", "repository_id": 7,
          "head_sha": "a" * 40, "workflow_id": 8, "run_id": 11, "run_attempt": 2,
          "run_state": "succeeded", "observation_canonical_sha256": "c" * 64,
          "issue_number": 3, "issue_id": 100, "issue_state": "open", "pr_number": 4,
          "pr_id": 102, "pr_author_id": 10, "reviewer_id": 5, "review_id": 45,
          "decision": "approval_observed", "association": "operator_bound",
          "publish_authorized": False, "release_authorized": False}


@pytest.fixture
def enrolled(tmp_path):
    store_dir, maildir, conf = (tmp_path / name for name in ("review", "mailbox", "config"))
    with open_store(store_dir) as store:
        record(store, SCOPE, 0, REPORT)
    conf.write_text(json.dumps(C))
    common = ["--config", str(conf), "--store-dir", str(store_dir), "--maildir", str(maildir)]
    assert main(["sandbox", "notify-init", *common, "--confirm-local-maildir"]) == 0
    return store_dir, maildir, conf, common


def test_cli_delivery_redacted_and_not_repeated(enrolled, capsys):
    directory, maildir, _, common = enrolled
    cmd = ["sandbox", "notify", *common, "--event-id", EVENT]
    capsys.readouterr()
    assert main(cmd) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {"delivery": "delivered", "channel": "local_maildir",
                      "external_delivery": False, "publish_authorized": False}
    message, = (maildir / "new").iterdir()
    raw = message.read_bytes()
    assert b"Decision: approval_observed" in raw and b"Artifact-SHA256: " in raw
    assert b"reviewer_id" not in raw and b"token" not in raw and b"/repos/" not in raw
    assert message.stat().st_mode & 0o077 == 0
    message.unlink()  # A reader consumed the message after durable delivery.
    assert main(cmd) == 0
    assert json.loads(capsys.readouterr().out)["delivery"] == "already_delivered"
    assert not list((maildir / "new").iterdir())
    with open_store(directory) as store, store.transaction() as con:
        assert con.execute("SELECT count(*) FROM outbox_deliveries").fetchone()[0] == 1


@pytest.mark.parametrize("missing", [True, False])
def test_visibility_recovery_without_redelivery(enrolled, missing):
    directory, maildir, _, _ = enrolled
    with open_store(directory) as store:
        with store.transaction() as con:
            con.execute("CREATE TRIGGER interrupt BEFORE INSERT ON outbox_deliveries BEGIN "
                        "SELECT RAISE(ABORT,'simulated crash'); END")
        import sqlite3

        with pytest.raises(sqlite3.IntegrityError):
            deliver(store, "demo", EVENT, maildir)
        with store.transaction() as con:
            con.execute("DROP TRIGGER interrupt")
    file, = (maildir / "new").iterdir()
    if missing:
        file.unlink()
    else:
        file.rename(maildir / "cur" / (file.name + ":2,S"))
    with open_store(directory) as store:
        assert deliver(store, "demo", EVENT, maildir) == ("unknown" if missing else "reconciled")
        assert deliver(store, "demo", EVENT, maildir) == (
            "unknown" if missing else "already_delivered"
        )
    assert not list((maildir / "new").iterdir())


def test_previsibility_retries_bounded(enrolled, monkeypatch):
    directory, maildir, _, _ = enrolled
    original = os.open

    def fail_temp(path, flags, *args, **kwargs):
        if isinstance(path, str) and path.startswith("mandor-") and flags & os.O_EXCL:
            raise OSError("disk unavailable")
        return original(path, flags, *args, **kwargs)

    with open_store(directory) as store:
        monkeypatch.setattr("mandor.sandbox_maildir.os.open", fail_temp)
        assert [deliver(store, "demo", EVENT, maildir) for _ in range(4)] == [
            "retryable", "retryable", "dead_letter", "dead_letter"]
        with store.transaction() as con:
            assert con.execute("SELECT reason FROM dead_letters").fetchone()[0] == "maildir_retry_exhausted"
            assert con.execute("SELECT count(*) FROM outbox_deliveries").fetchone()[0] == 0
    assert not list((maildir / "new").iterdir())


@pytest.mark.parametrize("mutation", ["scope", "marker", "subdir", "event", "bytes"])
def test_wrong_binding_does_not_deliver(enrolled, mutation):
    directory, maildir, conf, common = enrolled
    if mutation == "scope":
        conf.write_text(json.dumps({**C, "repo": "elsewhere"}))
    if mutation == "marker":
        (maildir / ".mandor-destination").write_text("0" * 64)
    if mutation == "subdir":
        (maildir / "cur").rename(maildir / "old-cur")
        (maildir / "cur").symlink_to(maildir / "old-cur")
    if mutation == "bytes":
        with open_store(directory) as store, store.transaction() as con:
            con.execute("UPDATE sandbox_review_bytes SET content=X'7b7d'")
    cmd = ["sandbox", "notify", *common, "--event-id", EVENT if mutation != "event" else EVENT + "0"]
    assert main(cmd) != 0
    assert not list((maildir / "new").iterdir())


def test_init_rejects_foreign_or_existing(enrolled, tmp_path):
    _, _, _, common = enrolled
    other = tmp_path / "other"
    with pytest.raises(FileNotFoundError):
        Path(other).stat()
    assert main(["sandbox", "notify-init", *common[:-1], str(other), "--confirm-local-maildir"]) != 0
    assert not other.exists()


def test_parallel_reconciler_cannot_publish_twice(enrolled, monkeypatch):
    directory, maildir, _, _ = enrolled
    entered, resume = threading.Event(), threading.Event()
    original_link = os.link

    def pause_after_visibility(*args, **kwargs):
        original_link(*args, **kwargs)
        entered.set()
        assert resume.wait(10)

    monkeypatch.setattr("mandor.sandbox_maildir.os.link", pause_after_visibility)

    def publish():
        with open_store(directory) as store:
            return deliver(store, "demo", EVENT, maildir)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(publish)
        try:
            assert entered.wait(10)
            with pytest.raises(BlockingIOError):
                publish()
        finally:
            resume.set()
        assert pending.result(10) == "delivered"
    assert publish() == "already_delivered"
    assert len(list((maildir / "new").iterdir())) == 1
