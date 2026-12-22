"""Evidence adapters for existing owner entry points; never contact a live service."""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import zlib
from pathlib import Path

SCREENSHOTS = {
    "overview-desktop.png": ("auditor", 1366, 900),
    "attempt-tablet.png": ("operator", 820, 1180),
    "restricted-mobile.png": ("worker", 390, 844),
    "keyboard-small.png": ("worker", 320, 800),
}
CHECKS = (
    "persisted detail",
    "actual attached registry",
    "worker audit denied with no rows",
    "320px keyboard navigation and reflow",
)
SCOPE = "synthetic SQLite observed through the local read-only launcher"


class WitnessError(Exception):
    """Only bounded, static evidence error codes are public."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise WitnessError(reason)


def _read(path: Path, maximum: int) -> bytes:
    _require(path.is_file() and not path.is_symlink(), "witness_file_missing")
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    _require(0 < len(data) <= maximum, "witness_file_size")
    return data


def action_ids(env) -> tuple[str | None, str | None]:
    if env.get("GITHUB_ACTIONS") != "true":
        return None, None
    run, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    _require(all(re.fullmatch(r"[1-9][0-9]{0,19}", s) for s in (run, attempt)), "action_id_invalid")
    return run, attempt


def _png_matches(data: bytes, width: int, height: int) -> bool:
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 33:
        return False
    offset, seen_header, seen_pixels = 8, False, False
    while offset + 12 <= len(data):
        size, kind = struct.unpack(">I4s", data[offset : offset + 8])
        end = offset + size + 12
        if end > len(data):
            return False
        content = data[offset + 8 : end - 4]
        if zlib.crc32(kind + content) != int.from_bytes(data[end - 4 : end], "big"):
            return False
        if kind == b"IHDR":
            if (
                seen_header
                or offset != 8
                or size != 13
                or struct.unpack(">II", content[:8]) != (width, height)
            ):
                return False
            seen_header = True
        elif not seen_header:
            return False
        elif kind == b"IDAT":
            seen_pixels |= size > 0
        elif kind == b"IEND":
            return size == 0 and end == len(data) and seen_pixels
        offset = end
    return False


def verify_desk(
    output: Path,
    sha: str,
    run: str | None,
    attempt: str | None,
    artifacts: Path | None,
) -> dict:
    """Read only named synthetic PNGs; never export arbitrary files from a build."""
    manifest = json.loads(_read(output / "manifest.json", 16_384))
    _require(
        isinstance(manifest, dict)
        and manifest.get("source_sha") == sha
        and manifest.get("run") == run
        and manifest.get("release_authorized") is False
        and manifest.get("evidence") == SCOPE
        and isinstance(manifest.get("checks"), list)
        and all(check in manifest["checks"] for check in CHECKS)
        and isinstance(manifest.get("browser"), str)
        and re.fullmatch(r"\d+(?:\.\d+){1,4}", manifest["browser"]) is not None,
        "desk_manifest_identity",
    )
    entries = manifest.get("screenshots")
    _require(isinstance(entries, list) and len(entries) == len(SCREENSHOTS), "desk_screenshot_set")
    raw_pngs = {}
    observed = {}
    for entry in entries:
        _require(
            isinstance(entry, dict) and isinstance(entry.get("file"), str), "desk_screenshot_set"
        )
        name = entry["file"]
        _require(name in SCREENSHOTS and name not in observed, "desk_screenshot_set")
        role, width, height = SCREENSHOTS[name]
        _require(
            entry.get("role") == role and entry.get("viewport") == [width, height],
            "desk_screenshot_scope",
        )
        data = _read(output / name, 4 * 1024 * 1024)
        digest = sha256(data)
        _require(
            _png_matches(data, width, height) and entry.get("sha256") == digest,
            "desk_screenshot_content",
        )
        observed[name] = {"file": name, "role": role, "viewport": [width, height], "sha256": digest}
        raw_pngs[name] = data
    proof = {
        "source_sha": sha,
        "github_run_id": run,
        "github_run_attempt": attempt,
        "scope": SCOPE,
        "release_authorized": False,
        "browser": manifest["browser"],
        "checks": list(CHECKS),
        "screenshots": [observed[k] for k in SCREENSHOTS],
    }
    if artifacts is not None:
        dest = artifacts / "local-operator-desk"
        dest.mkdir()
        for name, data in raw_pngs.items():
            (dest / name).write_bytes(data)
        (dest / "manifest.json").write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    return proof


def desk_witness(
    root: Path, sha: str, local: Path, artifacts: Path | None, run_cmd, git_env, build_env
) -> dict:
    from check_uv_distribution import dependency_env

    clone = local / "desk-checkout"
    # The component's official launcher records its own Git HEAD; an archive
    # lacking .git or an arbitrary working directory cannot satisfy this gate.
    if run_cmd(
        ["git", "clone", "--quiet", "--no-checkout", "--no-hardlinks", "--", str(root), str(clone)],
        local,
        git_env(),
        40,
    ) or run_cmd(["git", "checkout", "--quiet", "--detach", sha], clone, git_env(), 20):
        raise WitnessError("desk_checkout_failed")
    env = build_env(clone, local)
    ui = clone / "ui/dashboard/reui-preview"
    if run_cmd(
        ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], ui, dependency_env(env), 180
    ):
        raise WitnessError("desk_prerequisites_failed")
    if run_cmd(
        ["npm", "exec", "--offline", "--", "vite", "build", "--config", "vite.local.config.mjs"],
        ui,
        env,
        120,
    ):
        raise WitnessError("desk_build_failed")
    output = local / "desk-evidence"
    run, attempt = action_ids(os.environ)
    if run is not None:
        env["GITHUB_RUN_ID"] = run
    if run_cmd(
        [sys.executable, "tools/check_local_operator_desk.py", "--output", str(output)],
        clone,
        env,
        150,
    ):
        raise WitnessError("desk_browser_failed")
    try:
        return verify_desk(output, sha, run, attempt, artifacts)
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise WitnessError("desk_manifest_invalid") from error


def verify_distribution(dist: dict, specify: dict, sha: str) -> dict:
    """Only claim dispatches actually recorded by both CLI consumption modes."""
    _require(
        dist.get("source_sha") == sha
        and dist.get("scope") == "distribution-fixture-only"
        and dist.get("release_decision") == specify.get("release_decision") == "HOLD"
        and dist.get("publish_authorized") is False
        and specify.get("publish_authorized") is False,
        "distribution_identity",
    )
    sha_wheel = dist.get("wheel_sha256")
    wheel = dist.get("wheel")
    _require(
        isinstance(sha_wheel, str)
        and re.fullmatch(r"[0-9a-f]{64}", sha_wheel) is not None
        and isinstance(wheel, str)
        and re.fullmatch(r"mandor-[a-zA-Z0-9_.+-]+\.whl", wheel) is not None
        and specify.get("wheel_sha256") == sha_wheel
        and specify.get("wheel") == wheel,
        "distribution_wheel_mismatch",
    )
    _require(
        all(
            dist.get(k) is True
            for k in ("legacy_absent", "wheel_import_verified", "consumer_cwd_empty")
        )
        and all(
            specify.get(k) is True
            for k in (
                "source_wheel_equal",
                "registry_lifecycle",
                "export_reimport_reopen",
                "external_steps_denied",
            )
        )
        and specify.get("states") == ["PAUSED", "COMPLETED", "REJECTED"],
        "distribution_entrypoint_missing",
    )
    expected = {
        "sqlite_rollback_smoke": 0,
        "plugin_catalog": 0,
        "plugin_install": 0,
        "plugin_enable": 0,
        "plugin_use": 0,
        "plugin_audit": 0,
        "orca_workspace_fixture": 0,
        "invalid_subcommand": 2,
    }
    for mode in ("locked_checkout", "isolated_wheel"):
        codes = dist.get(mode, {}).get("exit_codes", {})
        _require(
            isinstance(codes, dict)
            and all(type(codes.get(k)) is int and codes[k] == v for k, v in expected.items()),
            "distribution_cli_missing",
        )
    return {
        "source_sha": sha,
        "wheel": wheel,
        "wheel_sha256": sha_wheel,
        "scope": "locked checkout and cold offline wheel outside checkout",
        "legacy_absent": True,
        "checkout_and_wheel_verified": True,
        "both_cli_exit_codes": expected,
        "specify_states": specify["states"],
        "specify_fixture_equal": True,
        "publish_authorized": False,
        "release_decision": "HOLD",
    }


def distribution_witness(root: Path, sha: str, local: Path) -> dict:
    from check_uv_distribution import dependency_env, executable, invoke, isolated_env, run

    try:
        # Use the already maintained E2Es, not another synthetic implementation.
        # The first builds exactly one wheel; the second must exercise that SAME byte stream.
        dist = run(root, local)
        wheels = list((local / "dist").glob("*.whl"))
        _require(len(wheels) == 1, "distribution_wheel_mismatch")
        # The Specify checker requires a previously synced checkout. Keep its
        # project .venv, source and package cache away from the owner's working tree.
        uv, uvx, git = map(executable, ("uv", "uvx", "git"))
        prep, source = local / "spec-check", local / "spec-check" / "repo"
        prep.mkdir()
        env = isolated_env(prep)
        env["PATH"] = os.pathsep.join(
            dict.fromkeys((str(Path(uv).parent), str(Path(uvx).parent), os.defpath))
        )
        invoke(
            [
                git,
                "clone",
                "--quiet",
                "--no-checkout",
                "--no-hardlinks",
                "--",
                str(root),
                str(source),
            ],
            prep,
            env,
        )
        invoke([git, "checkout", "--quiet", "--detach", sha], source, env)
        _require(
            invoke([git, "rev-parse", "HEAD"], source, env).stdout.strip() == sha,
            "distribution_identity",
        )
        invoke([uv, "sync", "--locked"], source, dependency_env(env))
        raw = invoke(
            [sys.executable, "tools/check_specify_e2e.py", str(wheels[0])], source, env
        ).stdout
        specify = json.loads(raw)
        return verify_distribution(dist, specify, sha)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        raise WitnessError("distribution_witness_failed") from error
