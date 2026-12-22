"""Exercise the owner CLI from a clean locked project and its exact built wheel."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def invoke(
    args: list[str], cwd: Path, env: dict[str, str], expected: int = 0
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=180, check=False
    )
    require(result.returncode == expected,
            f"{Path(args[0]).name}: expected exit {expected}, got {result.returncode}: "
            f"{result.stderr.strip()[-1400:]}")
    return result


def isolated_env(sandbox: Path) -> dict[str, str]:
    for name in ("home", "tmp"):
        (sandbox / name).mkdir(parents=True)
    # Allowlist, rather than copying tokens, an active venv, PYTHONPATH, user
    # config or custom package indexes from the invoking process.
    return {
        "HOME": str(sandbox / "home"), "PATH": os.defpath,
        "LANG": "C.UTF-8", "TMPDIR": str(sandbox / "tmp"),
        "PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1",
        "UV_CACHE_DIR": str(sandbox / "cache"), "UV_TOOL_DIR": str(sandbox / "tools"),
        "UV_TOOL_BIN_DIR": str(sandbox / "bin"),
        "UV_PYTHON": str(Path(sys.executable).resolve()),
        "UV_PYTHON_DOWNLOADS": "never", "UV_NO_PROGRESS": "1", "UV_NO_ENV_FILE": "1",
    }


def executable(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise ValueError(f"{name} is not installed; install the repository's pinned uv")
    # uvx can be a symlink; preserve its name rather than resolving to uv.
    return os.path.abspath(path)


def check_smoke(output: str) -> None:
    observed = json.loads(output)
    expected = {
        "evidence": "synthetic-only", "release_decision": "HOLD", "publish_authorized": False,
        "rollback_persisted": True, "prior_run_pin_preserved": True, "rollback_audit_records": 1,
    }
    require(isinstance(observed, dict), "smoke did not return a JSON object")
    for key, value in expected.items():
        actual = observed.get(key)
        require(type(actual) is type(value) and actual == value, f"invalid smoke field: {key}")


def check_cli(prefix: list[str], cwd: Path, env: dict[str, str], version: str) -> dict[str, int]:
    help_text = invoke([*prefix, "--help"], cwd, env).stdout
    require("mandor" in help_text.lower() and "smoke" in help_text, "invalid help")
    require("smoke" in invoke(prefix, cwd, env).stdout, "missing default help")
    require(invoke([*prefix, "--version"], cwd, env).stdout.strip() == f"mandor {version}",
            "installed distribution version differs from project metadata")
    check_smoke(invoke([*prefix, "smoke"], cwd, env).stdout)
    invalid = invoke([*prefix, "not-a-mandor-command"], cwd, env, expected=2)
    diagnostics = (invalid.stderr + invalid.stdout).strip()
    require(not invalid.stdout and "usage:" in diagnostics.lower()
            and "traceback" not in diagnostics.lower() and "not-a-mandor-command" not in diagnostics,
            "invalid command did not produce a clean usage error")
    return {"default_help": 0, "help": 0, "version": 0, "sqlite_rollback_smoke": 0, "invalid_subcommand": 2}


def inspect_wheel(tool: list[str], cwd: Path, env: dict[str, str]) -> None:
    probe = (
        "import json,sys; from pathlib import Path; from importlib.metadata import distribution; "
        "import mandor_lab.cli as cli; d = distribution('mandor-lab'); "
        "print(json.dumps([sys.prefix, cli.__file__, str(d.locate_file('mandor_lab/cli.py')), "
        "[p.value for p in d.entry_points.select(group='console_scripts', name='mandor')]]))"
    )
    prefix, imported, installed, entrypoints = json.loads(
        invoke([*tool, "python", "-I", "-c", probe], cwd, env).stdout
    )
    root, module = Path(prefix).resolve(), Path(imported).resolve()
    require(root.is_relative_to(cwd.parent) and root != cwd.parent, "uvx venv was not isolated")
    require(module == Path(installed).resolve() and module.is_relative_to(root),
            "module was not imported from the installed wheel")
    require(entrypoints == ["mandor_lab.cli:main"], "unexpected installed CLI entry point")


def run(repo: Path, work: Path) -> dict:
    uv, uvx, git = map(executable, ("uv", "uvx", "git"))
    require(not work.is_relative_to(repo), "select a temporary directory outside the repository")
    require(shutil.which("mandor", path=os.defpath) is None, "unexpected global mandor on PATH")
    with tempfile.TemporaryDirectory(dir=work, prefix="checkout-") as folder:
        prep = Path(folder)
        env = isolated_env(prep)
        sha = invoke([git, "rev-parse", "HEAD"], repo, env).stdout.strip()
        require(re.fullmatch(r"[0-9a-f]{40}", sha) is not None, "expected a Git commit SHA")
        source = prep / "repo"
        invoke([git, "clone", "--quiet", "--no-checkout", "--no-hardlinks", str(repo), str(source)],
               prep, env)
        invoke([git, "checkout", "--quiet", "--detach", sha], source, env)
        require(invoke([git, "rev-parse", "HEAD"], source, env).stdout.strip() == sha
                and not invoke([git, "status", "--porcelain"], source, env).stdout,
                "candidate checkout is not clean")
        config = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
        pin = re.fullmatch(r"==(\d+\.\d+\.\d+)", config["tool"]["uv"]["required-version"])
        require(pin is not None, "pyproject must pin exactly one uv version")
        uv_version = pin[1]
        version = config["project"]["version"]
        for binary, name in ((uv, "uv"), (uvx, "uvx")):
            output = invoke([binary, "--version"], source, env).stdout.split()
            require(output[:2] == [name, uv_version], f"{name} does not match the exact project pin")
        require((source / "uv.lock").is_file(), "a committed uv.lock is required")
        env["UV_PROJECT_ENVIRONMENT"] = str(prep / "venv")
        invoke([uv, "sync", "--locked"], source, env)
        invoke([uv, "build", "--wheel", "--out-dir", str(work / "dist")], source, env)
        project_checks = check_cli([uv, "run", "--locked", "mandor"], source,
                                   {**env, "UV_OFFLINE": "1"}, version)
        require(not invoke([git, "status", "--porcelain", "--untracked-files=no"], source, env).stdout,
                "checkout or lockfile changed while testing")

    # The candidate checkout AND its project venv no longer exist here.
    wheels = list((work / "dist").glob("*.whl"))
    require(len(wheels) == 1 and wheels[0].name.startswith(f"mandor_lab-{version}-"),
            "expected exactly one wheel for the tested version")
    wheel = wheels[0].absolute()
    consumer = work / "consumer"
    env = {**isolated_env(consumer), "UV_OFFLINE": "1"}
    cwd = consumer / "empty"
    cwd.mkdir()
    tool = [uvx, "--offline", "--from", str(wheel)]
    wheel_checks = check_cli([*tool, "mandor"], cwd, env, version)
    inspect_wheel(tool, cwd, env)
    return {
        "schema_version": 1, "scope": "distribution-fixture-only", "source_sha": sha,
        "python": platform.python_version(), "uv": uv_version, "package_version": version,
        "wheel": wheel.name, "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "locked_checkout": project_checks, "isolated_wheel": wheel_checks,
        "wheel_import_verified": True, "release_decision": "HOLD", "publish_authorized": False,
    }


def main() -> int:
    try:
        with tempfile.TemporaryDirectory(prefix="mandor-uv-e2e-") as folder:
            report = run(Path(__file__).resolve().parents[1], Path(folder).resolve())
        print(json.dumps(report, sort_keys=True, indent=2))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"uv distribution check failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
