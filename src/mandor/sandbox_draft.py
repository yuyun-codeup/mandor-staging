"""Prepare a human-operated GitHub draft PR proposal, never create or merge a PR."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
from pathlib import Path
from urllib.parse import quote

from mandor.sandbox_github import SandboxGitHub
from mandor.sandbox_review import digest

MAX_FILE = 256 * 1024
_SHA = re.compile(r"[0-9a-f]{40}")
_HASH = re.compile(r"[0-9a-f]{64}")
_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.(?:py|md|txt|ts|tsx|js|jsx|rs|go)")
_SCHEMA = "mandor.sandbox.draft-proposal.v1"


def _branch(value: str) -> str:
    if not (
        isinstance(value, str) and len(value) <= 120 and not value.startswith("-")
        and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", part)
                and ".." not in part and not part.endswith((".", ".lock"))
                for part in value.split("/"))
    ):
        raise ValueError("unsupported branch")
    return value


def _path(value: str) -> str:
    if not isinstance(value, str) or len(value) > 220:
        raise ValueError("unsupported path")
    if value == "README.md":
        return value
    parts = value.split("/")
    if not (
        2 <= len(parts) <= 8 and parts[0] in {"src", "tests", "docs"}
        and all(_PART.fullmatch(x) for x in parts[:-1]) and _FILE.fullmatch(parts[-1])
        and not any(re.search(r"(secret|credential|password|private.?key|token)", x, re.IGNORECASE)
                    for x in parts)
    ):
        raise ValueError("only an explicitly reviewed source or documentation file is supported")
    return value


def artifact_digest(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        meta = os.fstat(src.fileno())
        if not (
            stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and 0 < meta.st_size <= MAX_FILE
            and meta.st_uid == os.getuid() and not meta.st_mode & 0o133
        ):
            raise ValueError("invalid reviewed artifact")
        body = src.read(MAX_FILE + 1)
    return _text_hash(body)


def _text_hash(body: bytes) -> str:
    if not 0 < len(body) <= MAX_FILE or b"\0" in body or body.startswith(b"version https://git-lfs"):
        raise ValueError("unsupported artifact bytes")
    body.decode("utf-8")
    return hashlib.sha256(body).hexdigest()


class DraftGitHub(SandboxGitHub):
    """Additional fixed read-only endpoints; no URL from a provider response is followed."""

    def ref(self, branch: str, sha: str) -> None:
        if not self._verified:
            raise ValueError("unverified target")
        data = self._read("/git/ref/heads/" + quote(_branch(branch), safe="/"))
        obj = data.get("object")
        if not (data.get("ref") == f"refs/heads/{branch}" and isinstance(obj, dict)
                and obj.get("type") == "commit" and obj.get("sha") == sha):
            raise ValueError("branch drift")

    def file_at(self, commit: str, path: str) -> dict | None:
        if not self._verified or not _SHA.fullmatch(commit):
            raise ValueError("unverified commit")
        _path(path)
        root = self._read(f"/git/commits/{commit}")
        tree = root.get("tree")
        if not (root.get("sha") == commit and isinstance(tree, dict)
                and isinstance(tree.get("sha"), str) and _SHA.fullmatch(tree["sha"])):
            raise ValueError("invalid tree binding")
        listing = self._read(f"/git/trees/{tree['sha']}?recursive=1")
        nodes = listing.get("tree")
        if not (listing.get("sha") == tree["sha"] and listing.get("truncated") is False
                and isinstance(nodes, list) and len(nodes) <= 4096
                and all(isinstance(n, dict) for n in nodes)):
            raise ValueError("incomplete tree")
        matches = [n for n in nodes if n.get("path") == path]
        if not matches:
            return None
        item = matches[0]
        if not (len(matches) == 1 and item.get("mode") == "100644" and item.get("type") == "blob"
                and type(item.get("sha")) is str and _SHA.fullmatch(item["sha"])
                and type(item.get("size")) is int and 0 < item["size"] <= MAX_FILE):
            raise ValueError("not an ordinary bounded file")
        return item

    def compare_file(self, base: str, head: str, path: str, reviewed: str) -> str:
        if not self._verified or not (_SHA.fullmatch(base) and _SHA.fullmatch(head) and base != head):
            raise ValueError("invalid comparison")
        _path(path)
        summary = self._read(f"/compare/{base}...{head}?per_page=1")
        entries = summary.get("files")
        if not (summary.get("status") == "ahead" and type(summary.get("ahead_by")) is int
                and summary["ahead_by"] == 1 and type(summary.get("behind_by")) is int
                and summary["behind_by"] == 0 and isinstance(summary.get("base_commit"), dict)
                and summary["base_commit"].get("sha") == base
                and isinstance(summary.get("merge_base_commit"), dict)
                and summary["merge_base_commit"].get("sha") == base and isinstance(entries, list)
                and len(entries) == 1 and isinstance(entries[0], dict)):
            raise ValueError("not a bounded single-file change")
        commits = summary.get("commits")
        if not (type(summary.get("total_commits")) is int and summary["total_commits"] == 1
                and isinstance(commits, list) and len(commits) == 1 and isinstance(commits[0], dict)
                and commits[0].get("sha") == head and isinstance(commits[0].get("parents"), list)
                and len(commits[0]["parents"]) == 1 and isinstance(commits[0]["parents"][0], dict)
                and commits[0]["parents"][0].get("sha") == base):
            raise ValueError("one direct reviewed commit required")
        change = entries[0]
        if not (change.get("filename") == path and change.get("status") in ("added", "modified")
                and "previous_filename" not in change):
            raise ValueError("unexpected change")
        prior, candidate = self.file_at(base, path), self.file_at(head, path)
        if (prior is None) != (change["status"] == "added") or not candidate:
            raise ValueError("invalid change type")
        blob_sha = candidate["sha"]
        if change.get("sha") != blob_sha or (prior and prior["sha"] == blob_sha):
            raise ValueError("unexpected blob")
        blob = self._read(f"/git/blobs/{blob_sha}")
        if not (blob.get("sha") == blob_sha and blob.get("encoding") == "base64"
                and type(blob.get("size")) is int and blob["size"] == candidate["size"]
                and type(blob.get("content")) is str):
            raise ValueError("invalid blob")
        body = base64.b64decode("".join(blob["content"].splitlines()), validate=True)
        if len(body) != candidate["size"] or _text_hash(body) != reviewed:
            raise ValueError("reviewed artifact differs")
        return blob_sha


def prepare(client: DraftGitHub, config: dict, obs: dict, *, base: str, base_branch: str,
            path: str, reviewed: str, local_digest: str) -> dict:
    head, branch = config["head_sha"], _branch(config["branch"])
    if not (_SHA.fullmatch(base) and base != head and _branch(base_branch) != branch
            and _HASH.fullmatch(reviewed) and reviewed == local_digest and obs["state"] == "succeeded"):
        raise ValueError("invalid proposal pins or unsuccessful run")
    _path(path)
    client.ref(base_branch, base)
    client.ref(branch, head)
    blob = client.compare_file(base, head, path, reviewed)
    client.ref(base_branch, base)
    client.ref(branch, head)
    return {"schema": _SCHEMA, "project_id": config["project_id"], "repository_id": config["repository_id"],
            "config_sha256": digest(config), "observation_sha256": digest(obs),
            "run_id": obs["run_id"], "attempt": obs["run_attempt"],
            "base": base, "base_branch": base_branch, "head": head, "branch": branch,
            "path": path, "blob": blob, "artifact_sha256": reviewed,
            "review_source": "operator_attested", "status": "prepared_only",
            "draft_created": False, "publish_authorized": False, "release_authorized": False}


def compare_url(config: dict, base: str) -> str:
    return (f"https://github.com/{config['owner']}/{config['repo']}/compare/"
            f"{quote(_branch(base), safe='')}...{quote(_branch(config['branch']), safe='')}?expand=1")


def verify_draft(client: DraftGitHub, config: dict, proposal: dict, number: int) -> dict:
    if type(number) is not int or not 0 < number <= 2**53 - 1:
        raise ValueError("invalid pull request")
    pr = client.get_pull(number)
    if not (type(pr.get("number")) is int and pr["number"] == number and type(pr.get("id")) is int
            and 0 < pr["id"] <= 2**53 - 1 and pr.get("state") == "open" and pr.get("draft") is True
            and pr.get("merged") is False and type(pr.get("changed_files")) is int
            and pr["changed_files"] == 1):
        raise ValueError("not an open single-file draft")
    for side, branch, sha in (("base", proposal["base_branch"], proposal["base"]),
                              ("head", proposal["branch"], proposal["head"])):
        target = pr.get(side)
        repo = target.get("repo") if isinstance(target, dict) else None
        if not (isinstance(repo, dict) and type(repo.get("id")) is int
                and repo["id"] == config["repository_id"] and type(repo.get("full_name")) is str
                and repo["full_name"].lower() == f"{config['owner']}/{config['repo']}".lower()
                and target.get("ref") == branch and target.get("sha") == sha):
            raise ValueError("draft target drift")
        client.ref(branch, sha)
    return {"status": "matching_draft_observed", "pr_number": number, "pr_id": pr["id"],
            "proposal_sha256": digest(proposal), "draft_created_by_mandor": False,
            "publish_authorized": False, "release_authorized": False}
