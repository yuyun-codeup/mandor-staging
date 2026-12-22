"""Run existing Mandor synthetic feature tests from a disposable copy of tracked HEAD."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

# Do not create a tools/__pycache__ entry in the source checkout.
sys.dont_write_bytecode = True
from owner_feature_integrations import WitnessError, action_ids, desk_witness, distribution_witness
from owner_feature_matrix import FEATURES, PENDING, Feature

ROOT = Path(__file__).resolve().parents[1]
MAX_REPORT_BYTES = 512_000
MAX_CASES_PER_FEATURE = 512
PYTEST_TIMEOUT = 90
BUILD_TIMEOUT = 240
PREVIEW_TIMEOUT = 90
_GIT = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false"]
_XML_ENCODING = re.compile(r"""^\ufeff?<\?xml\b[^?]*?\bencoding\s*=\s*["\']([^"\']+)["\']""", re.IGNORECASE)


class PackFailure(Exception):
    """Only fixed, safe reason codes are emitted in the report."""


def _git_env() -> dict[str, str]:
    # Never inherit GIT_DIR/GIT_WORK_TREE, credential prompts or configured external monitors.
    return {
        **{key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ},
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _git(root: Path, *arguments: str) -> str:
    try:
        result = subprocess.run(
            [*_GIT, *arguments], cwd=root, env=_git_env(), check=True,
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise PackFailure("checkout_unavailable") from error
    return result.stdout.strip()


def _bounded_read(path: Path) -> bytes:
    try:
        with path.open("rb") as source:
            data = source.read(MAX_REPORT_BYTES + 1)
    except OSError as error:
        raise PackFailure("evidence_missing") from error
    if len(data) > MAX_REPORT_BYTES:
        raise PackFailure("evidence_too_large")
    return data


def check_junit(path: Path, feature: Feature) -> int:
    """Do not infer coverage from exit 0: require executed witnesses, no skips or duplicates."""
    raw = _bounded_read(path)
    try:
        document = raw.decode("utf-8")
        encoding = _XML_ENCODING.match(document)
        if ("\x00" in document or "<!DOCTYPE" in document or "<!ENTITY" in document
                or (encoding and encoding[1].lower() != "utf-8")):
            raise PackFailure("evidence_malformed")
        root = ET.fromstring(document)
    except (UnicodeDecodeError, ET.ParseError) as error:
        raise PackFailure("evidence_malformed") from error
    if root.tag not in {"testsuite", "testsuites"}:
        raise PackFailure("evidence_malformed")
    cases = list(root.iter("testcase"))
    if not cases or len(cases) > MAX_CASES_PER_FEATURE:
        raise PackFailure("test_inventory_missing_or_unbounded")
    exact_names = set()
    functions = set()
    files = set()
    for case in cases:
        filename = case.attrib.get("classname", "").rsplit(".", 1)[-1]
        name = case.attrib.get("name", "")
        if not filename or not name or (filename, name) in exact_names:
            raise PackFailure("evidence_malformed")
        if case.find("skipped") is not None:
            raise PackFailure("required_test_skipped")
        if case.find("failure") is not None or case.find("error") is not None:
            raise PackFailure("required_test_failed")
        exact_names.add((filename, name))
        functions.add((filename, name.split("[", 1)[0]))
        files.add(filename)
    if set(feature.files) != files or not set(feature.witnesses) <= functions:
        raise PackFailure("required_evidence_missing")
    if feature.named_only and functions != set(feature.witnesses):
        raise PackFailure("unexpected_witness")
    if feature.single_case is not None:
        module, _ = feature.single_case
        if {case for case in exact_names if case[0] == module} != {feature.single_case}:
            raise PackFailure("required_single_case_not_exact")
    return len(cases)


def _pytest_targets(feature: Feature) -> list[str]:
    if feature.named_only:
        return [f"tests/{module}.py::{name}" for module, name in feature.witnesses]
    module, name = feature.single_case or ("", "")
    if module and module not in feature.files:
        raise PackFailure("required_suite_missing")
    return [
        f"tests/{file}.py::{name}" if file == module else f"tests/{file}.py"
        for file in feature.files
    ]


def _env(snapshot: Path, scratch: Path) -> dict[str, str]:
    """Pass only local tool/locale settings; never export ambient auth or pytest plugins."""
    env = _git_env()
    cache = (
        Path.home() / "Library/Caches" if sys.platform == "darwin"
        else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    )
    env.update({
        "HOME": str(scratch),
        "USERPROFILE": str(scratch),
        "TMP": str(scratch),
        "TEMP": str(scratch),
        "TMPDIR": str(scratch),
        "PYTHONPATH": str(snapshot / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PLAYWRIGHT_BROWSERS_PATH": os.environ.get("PLAYWRIGHT_BROWSERS_PATH", str(cache / "ms-playwright")),
    })
    return env


def _run(arguments: list[str], cwd: Path, env: dict[str, str], timeout: int) -> int:
    """Keep subprocess output out of reports; stop the owned POSIX process group on interruption."""
    try:
        with subprocess.Popen(
            arguments, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as child:
            try:
                return child.wait(timeout=timeout)
            except BaseException:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
                raise
    except subprocess.TimeoutExpired as error:
        raise PackFailure("scenario_timeout") from error
    except OSError as error:
        raise PackFailure("tool_unavailable") from error


def _snapshot(root: Path, sha: str, session: Path) -> Path:
    snapshot, archive = session / "checkout", session / "source.zip"
    if _run([*_GIT, "archive", "--format=zip", f"--output={archive}", sha], root, _git_env(), 20):
        raise PackFailure("checkout_snapshot_failed")
    with ZipFile(archive) as tracked:
        tracked.extractall(snapshot)
    return snapshot


def _preview(root: Path, snapshot: Path, temp: Path, env: dict[str, str], sha: str) -> None:
    bundle, output = temp / "preview-bundle", temp / "preview-evidence"
    if _run(
        [sys.executable, str(root / "tools/build_owner_preview.py"), "--output", str(bundle)],
        root, env, BUILD_TIMEOUT,
    ):
        raise PackFailure("preview_build_failed")
    if _run(
        [sys.executable, "tools/check_owner_preview.py", "--bundle", str(bundle), "--output", str(output)],
        snapshot, env, PREVIEW_TIMEOUT,
    ):
        raise PackFailure("preview_smoke_failed")
    try:
        proof = json.loads(_bounded_read(output / "smoke-manifest.json"))
        pngs = (
            "desktop-overview-incident.png", "narrow-overview-incident.png",
            "desktop-review-incident.png", "narrow-review-incident.png",
        )
        if (
            proof["source_sha"] != sha
            or set(proof["viewports"]) != {"desktop", "narrow"}
            or not all((output / name).is_file() and (output / name).stat().st_size > 0 for name in pngs)
        ):
            raise PackFailure("preview_evidence_mismatch")
    except (TypeError, ValueError, KeyError, OSError) as error:
        raise PackFailure("evidence_malformed") from error


def _feature(
    root: Path, snapshot: Path, session: Path, sha: str, key: str, feature: Feature, artifacts: Path | None,
) -> dict[str, object]:
    result: dict[str, object] = {"feature": key, "issues": list(feature.issues), "cases": 0}
    local = session / key
    local.mkdir()
    env = _env(snapshot, local)
    files = [f"tests/{name}.py" for name in feature.files]
    report = local / "pytest.xml"
    try:
        if not all((snapshot / path).is_file() for path in files):
            raise PackFailure("required_suite_missing")
        command = [
            sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--maxfail=0",
            "--basetemp", str(local / "pytest-temp"), "--junitxml", str(report), *_pytest_targets(feature),
        ]
        if _run(command, snapshot, env, PYTEST_TIMEOUT):
            raise PackFailure("pytest_failed_or_unavailable")
        result["cases"] = check_junit(report, feature)
        if feature.preview:
            _preview(root, snapshot, local, env, sha)
        if feature.named_only:
            result["named_witnesses"] = _pytest_targets(feature)
        if key == "mandor-distribution":
            result["receipt"] = distribution_witness(root, sha, local)
        elif key == "local-operator-desk":
            result["receipt"] = desk_witness(root, sha, local, artifacts, _run, _git_env, _env)
    except (PackFailure, WitnessError) as error:
        return result | {"status": "failed", "reason": str(error)}
    return result | {"status": "passed"}


def run_pack(root: Path, selected: set[str], artifacts: Path | None = None) -> dict[str, object]:
    """Bind the report to clean tracked source; do not mutate the original checkout."""
    report: dict[str, object] = {
        "schema_version": 1,
        "evidence": "synthetic-only",
        "run_id": uuid4().hex,
        "source_sha": None,
        "release_decision": "HOLD",
        "merge_authorized": False,
        "publish_authorized": False,
        "results": [],
        "pending": [
            {"feature": name, "issues": list(issues), "status": "pending", "reason": reason}
            for name, issues, reason in PENDING
        ],
    }
    try:
        run_id, run_attempt = action_ids(os.environ)
        report.update({"github_run_id": run_id, "github_run_attempt": run_attempt})
        if artifacts is not None:
            # Outputs must be fresh, outside the tested checkout. Never overwrite.
            if artifacts.is_symlink() or artifacts.resolve().is_relative_to(root.resolve()):
                raise PackFailure("unsafe_evidence_directory")
            artifacts.mkdir(exist_ok=False)
        if os.name != "posix":
            raise PackFailure("unsupported_host_requires_posix")
        sha = _git(root, "rev-parse", "HEAD")
        if re.fullmatch(r"[a-f0-9]{40}", sha) is None:
            raise PackFailure("checkout_unavailable")
        report["source_sha"] = sha
        if _git(root, "status", "--porcelain", "--untracked-files=all"):
            raise PackFailure("checkout_not_clean")
        with tempfile.TemporaryDirectory(prefix="mandor-owner-feature-tests-") as temporary:
            session = Path(temporary)
            snapshot = _snapshot(root, sha, session)
            results = []
            for key, feature in FEATURES.items():
                if key in selected:
                    results.append(_feature(root, snapshot, session, sha, key, feature, artifacts))
                else:
                    results.append({
                        "feature": key, "issues": list(feature.issues),
                        "cases": 0, "status": "skipped", "reason": "not_selected",
                    })
        if _git(root, "rev-parse", "HEAD") != sha or _git(root, "status", "--porcelain", "--untracked-files=all"):
            raise PackFailure("checkout_changed")
    except (PackFailure, WitnessError, OSError, BadZipFile) as error:
        results = [
            {"feature": key, "issues": list(feature.issues), "cases": 0, "status": "skipped",
             "reason": "setup_failed" if key in selected else "not_selected"}
            for key, feature in FEATURES.items()
        ]
        report["setup_error"] = str(error) if isinstance(error, (PackFailure, WitnessError)) else "scratch_unavailable"
    counts = Counter(item["status"] for item in results)
    checks_passed = bool(selected) and not report.get("setup_error") and counts["passed"] == len(selected)
    report.update({
        "results": results,
        "summary": {status: counts[status] for status in ("passed", "failed", "skipped")},
        "selected_checks_passed": checks_passed,
        "implemented_fixture_pack_complete": checks_passed and selected == set(FEATURES),
    })
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feature", choices=FEATURES, action="append", help="run only this fixed group (repeatable)")
    parser.add_argument("--report", type=Path, help="save JSON to a new path, without overwriting")
    parser.add_argument("--evidence-dir", type=Path, help="save verified browser evidence to a new directory outside the checkout")
    args = parser.parse_args()
    if args.feature and len(args.feature) != len(set(args.feature)):
        parser.error("feature selection must not contain duplicates")
    if args.report is not None and (
        args.report.exists() or args.report.is_symlink() or not args.report.parent.is_dir()
    ):
        parser.error("report path must be new and its parent must exist")
    report = run_pack(ROOT, set(args.feature or FEATURES), args.evidence_dir)
    raw = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report is not None:
        try:
            with args.report.open("x", encoding="utf-8") as output:
                output.write(raw)
        except OSError:
            print("Local report could not be saved.", file=sys.stderr)
            return 2
    print(raw, end="")
    return 0 if report["selected_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
