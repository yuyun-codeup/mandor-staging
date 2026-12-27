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
from urllib.parse import urlsplit


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def invoke(
    args: list[str], cwd: Path, env: dict[str, str], expected: int = 0
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=180, check=False
    )
    if result.returncode != expected:
        private_transport = "HTTPS_PROXY" in env or "SSL_CERT_FILE" in env
        detail = ("dependency fetch/build failed; transport settings omitted" if private_transport
                  else result.stderr.strip()[-1400:])
        raise ValueError(f"{Path(args[0]).name}: expected exit {expected}, "
                         f"got {result.returncode}: {detail}")
    return result


def isolated_env(sandbox: Path) -> dict[str, str]:
    for name in ("home", "tmp"):
        (sandbox / name).mkdir(parents=True)
    # The first system uv.toml wins. Shadow /etc/uv/uv.toml while still reading
    # the candidate project configuration (unlike --no-config for uv run).
    system_config = sandbox / "system-config"
    (system_config / "uv").mkdir(parents=True)
    (system_config / "uv" / "uv.toml").write_text("", encoding="ascii")
    # Allowlist, rather than copying tokens, an active venv, PYTHONPATH, user
    # config or custom package indexes from the invoking process.
    return {
        "HOME": str(sandbox / "home"), "PATH": os.defpath,
        "LANG": "C.UTF-8", "TMPDIR": str(sandbox / "tmp"),
        "XDG_CONFIG_HOME": str(sandbox / "home" / ".config"), "XDG_CONFIG_DIRS": str(system_config),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        "PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1",
        "UV_CACHE_DIR": str(sandbox / "cache"), "UV_TOOL_DIR": str(sandbox / "tools"),
        "UV_TOOL_BIN_DIR": str(sandbox / "bin"),
        "UV_PYTHON": str(Path(sys.executable).resolve()),
        "UV_PYTHON_DOWNLOADS": "never", "UV_NO_PROGRESS": "1", "UV_NO_ENV_FILE": "1",
    }


def dependency_env(clean: dict[str, str]) -> dict[str, str]:
    """Use transport settings only to fetch build dependencies, never in the app."""
    env = clean.copy()
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        parts = urlsplit(proxy)
        require(parts.scheme in {"http", "https"} and bool(parts.hostname)
                and parts.username is None and parts.password is None
                and parts.path in {"", "/"} and not parts.query and not parts.fragment,
                "build needs a credential-free HTTPS proxy or direct public-index access")
        env["HTTPS_PROXY"] = proxy
    if os.environ.get("SSL_CERT_FILE"):
        env["SSL_CERT_FILE"] = os.environ["SSL_CERT_FILE"]
    return env


def executable(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise ValueError(f"{name} is not installed; install the repository's pinned uv")
    # uvx can be a symlink; preserve its name rather than resolving to uv.
    return os.path.abspath(path)


def check_smoke(output: str) -> dict:
    observed = json.loads(output)
    expected = {
        "evidence": "synthetic-only", "release_decision": "HOLD", "publish_authorized": False,
        "rollback_persisted": True, "prior_run_pin_preserved": True, "rollback_audit_records": 1,
    }
    require(isinstance(observed, dict), "smoke did not return a JSON object")
    for key, value in expected.items():
        actual = observed.get(key)
        require(type(actual) is type(value) and actual == value, f"invalid smoke field: {key}")
    return {key: observed[key] for key in expected}


def check_cli(prefix: list[str], cwd: Path, env: dict[str, str], version: str) -> dict:
    statuses: dict[str, int] = {}

    def execute(case: str, *args: str, expected: int = 0) -> subprocess.CompletedProcess[str]:
        process = invoke([*prefix, *args], cwd, env, expected)
        statuses[case] = process.returncode
        return process

    help_text = execute("help", "--help").stdout
    require("mandor" in help_text.lower() and "smoke" in help_text, "invalid help")
    require("smoke" in execute("default_help").stdout, "missing default help")
    require(execute("version", "--version").stdout.strip() == f"mandor {version}",
            "installed distribution version differs from project metadata")
    orca = json.loads(execute("orca_workspace_fixture", "orca", "demo").stdout)
    require(
        orca.get("source") == "synthetic_fixture" and orca.get("desktop_contacted") is False
        and orca.get("publish_authorized") is False and len(orca.get("worktrees", [])) == 1
        and orca["worktrees"][0].get("primary") is True
        and orca["worktrees"][0].get("status") == "in-review",
        "installed Orca observer did not project its scoped synthetic fixture",
    )
    smoke = check_smoke(execute("sqlite_rollback_smoke", "smoke").stdout)
    with tempfile.TemporaryDirectory(dir=env["TMPDIR"], prefix="managed-") as folder:
        source = Path(folder) / "reviewed.txt"
        source.write_bytes(b"public reviewed package witness")
        managed_args = [
            "managed-process", "--state-dir", str(Path(folder) / "state"),
            "--key", "acceptance", "--project", "local", "--input", str(source),
            "--sha256", hashlib.sha256(source.read_bytes()).hexdigest(),
        ]
        receipt = json.loads(execute("managed_process", *managed_args).stdout)
        require(receipt["state"] == "succeeded" and receipt["child_pid"] > 0
                and receipt["exit_code"] == 0 and receipt["provider_live"] is False
                and receipt["publish_authorized"] is False, "invalid local child receipt")
        replay = json.loads(execute("managed_process_replay", *managed_args).stdout)
        require(replay == {**receipt, "replayed": True}, "local child receipt was not reused")
    # Exercise the installed plugin facade using its own disposable operator store.
    with tempfile.TemporaryDirectory(dir=env["TMPDIR"], prefix="plugins-") as folder:
        args = ["plugins", "--db", str(Path(folder) / "plugins.db"), "--project", "fixture"]
        catalog = json.loads(execute("plugin_catalog", "plugins", "catalog").stdout)
        require(any(item["id"] == "fake-tracker" for item in catalog), "missing bundled tracker")
        installed = json.loads(execute(
            "plugin_install", *args, "install", "fake-tracker",
            "--ref", "fixture_ref=fixture://tracker/ready",
        ).stdout)
        require(installed["enabled"] is False and installed["revision"] == 1,
                "plugin was not installed disabled")
        execute("plugin_enable", *args, "enable", "fake-tracker", "--expected", "1")
        queried = json.loads(execute("plugin_use", *args, "use", "fake-tracker", "query").stdout)
        require(queried["source"] == "local_fixture" and queried["project_id"] == "fixture"
                and queried["tasks"] == [{"task_id": "demo-task", "state": "ready"}],
                "bundled tracker did not query its scoped fixture")
        audit = json.loads(execute("plugin_audit", *args, "audit").stdout)
        require([(item["action"], item["revision"]) for item in audit] == [("install", 1), ("enable", 2)]
                and all(item["project_id"] == "fixture" for item in audit),
                "bundled plugin lifecycle audit is missing")
    invalid = execute("invalid_subcommand", "not-a-mandor-command", expected=2)
    diagnostics = invalid.stderr.strip().lower()
    require(not invalid.stdout and "usage:" in diagnostics
            and "traceback" not in diagnostics and "not-a-mandor-command" not in diagnostics,
            "invalid command did not produce a clean usage error")
    return {"exit_codes": statuses, "smoke": smoke}


def inspect_wheel(tool: list[str], cwd: Path, env: dict[str, str]) -> None:
    probe = (
        "import json,platform,sys; from pathlib import Path; "
        "from importlib.util import find_spec; from importlib.metadata import distribution, distributions; "
        "import mandor.cli as cli; d = distribution('mandor'); m = Path(cli.__file__).resolve(); "
        "owned = any(Path(d.locate_file(p)).resolve() == m for p in (d.files or ())); "
        "legacy = find_spec('mandor_lab') is not None or "
        "any(item.metadata['Name'].lower().replace('_', '-') == 'mandor-lab' for item in distributions()); "
        "print(json.dumps([platform.python_version(), sys.prefix, str(m), owned, legacy, "
        "[p.value for p in d.entry_points.select(group='console_scripts', name='mandor')]]))"
    )
    py_version, prefix, imported, owned, legacy, entrypoints = json.loads(
        invoke([*tool, "python", "-I", "-c", probe], cwd, env).stdout
    )
    require(py_version == platform.python_version(), "wheel interpreter does not match test baseline")
    root, module = Path(prefix).resolve(), Path(imported).resolve()
    require(root.is_relative_to(cwd.parent) and root != cwd.parent, "uvx venv was not isolated")
    require(owned is True and module.is_relative_to(root),
            "module was not imported from the installed wheel")
    require(legacy is False, "legacy module or distribution is present in the clean installation")
    require(entrypoints == ["mandor.cli:main"], "unexpected installed CLI entry point")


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
        network = dependency_env(env)
        invoke([uv, "sync", "--locked"], source, network)
        invoke([uv, "build", "--wheel", "--out-dir", str(work / "dist")], source, network)
        project_checks = check_cli([uv, "run", "--locked", "mandor"], source,
                                   {**env, "UV_OFFLINE": "1"}, version)
        module_run = invoke([uv, "run", "--locked", "python", "-m", "mandor", "smoke"], source,
                            {**env, "UV_OFFLINE": "1"})
        module_smoke = check_smoke(module_run.stdout)
        require(module_smoke == project_checks["smoke"], "module and script smoke witnesses differ")
        require(not invoke([git, "status", "--porcelain", "--untracked-files=no"], source, env).stdout,
                "checkout or lockfile changed while testing")

    # The candidate checkout AND its project venv no longer exist here.
    wheels = list((work / "dist").glob("*.whl"))
    require(len(wheels) == 1 and wheels[0].name.startswith(f"mandor-{version}-"),
            "expected exactly one wheel for the tested version")
    wheel = wheels[0].absolute()
    consumer = work / "consumer"
    env = {**isolated_env(consumer), "UV_NO_CONFIG": "1", "UV_OFFLINE": "1"}
    cwd = consumer / "empty"
    cwd.mkdir()
    tool = [uvx, "--offline", "--from", str(wheel)]
    wheel_checks = check_cli([*tool, "mandor"], cwd, env, version)
    inspect_wheel(tool, cwd, env)
    require(not any(cwd.iterdir()), "wheel invocation left files in the consumer directory")
    return {
        "schema_version": 1, "scope": "distribution-fixture-only", "source_sha": sha,
        "python": platform.python_version(), "uv": uv_version, "package_version": version,
        "wheel": wheel.name, "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "locked_checkout": project_checks, "module_smoke": module_smoke, "isolated_wheel": wheel_checks,
        "legacy_absent": True, "wheel_import_verified": True, "consumer_cwd_empty": True,
        "release_decision": "HOLD", "publish_authorized": False,
    }


def main() -> int:
    try:
        with tempfile.TemporaryDirectory(prefix="mandor-uv-e2e-") as folder:
            report = run(Path(__file__).resolve().parents[1], Path(folder).resolve())
        if os.environ.get("GITHUB_ACTIONS") == "true":
            for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
                value = os.environ.get(key, "")
                require(re.fullmatch(r"[1-9][0-9]*", value) is not None, f"invalid {key}")
                report[key.lower()] = value
        print(json.dumps(report, sort_keys=True, indent=2))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"uv distribution check failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
