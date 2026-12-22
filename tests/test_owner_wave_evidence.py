"""Negative provenance checks for the integrated owner pack; no browser or provider here."""

import hashlib
import importlib
import json
import struct
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
DIGEST = "b" * 64
WHEEL = "mandor-0.1.0-py3-none-any.whl"


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("owner_feature_integrations")


def test_fixed_named_witnesses_reject_extra_node(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    pack = importlib.import_module("run_owner_feature_tests")
    item = pack.Feature((168,), ("suite",), (("suite", "test_needed"),), named_only=True)
    assert pack._pytest_targets(item) == ["tests/suite.py::test_needed"]
    xml = tmp_path / "result.xml"
    xml.write_text(
        '<testsuite><testcase classname="suite" name="test_needed"/>'
        '<testcase classname="suite" name="test_other"/></testsuite>'
    )
    with pytest.raises(pack.PackFailure, match="unexpected_witness"):
        pack.check_junit(xml, item)


def test_action_identity_is_not_a_local_package_run_id(proof):
    assert proof.action_ids({"GITHUB_RUN_ID": "82"}) == (None, None)
    assert proof.action_ids(
        {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "82", "GITHUB_RUN_ATTEMPT": "2"}
    ) == ("82", "2")
    with pytest.raises(proof.WitnessError, match="action_id_invalid"):
        proof.action_ids(
            {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "2/fake", "GITHUB_RUN_ATTEMPT": "1"}
        )


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png(width, height):
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b"\x00" * ((width + 1) * height)))
        + _chunk(b"IEND", b"")
    )


def _manifest(proof, folder):
    folder.mkdir()
    shots = []
    for filename, (role, width, height) in proof.SCREENSHOTS.items():
        image = _png(width, height)
        (folder / filename).write_bytes(image)
        shots.append(
            {
                "file": filename,
                "role": role,
                "viewport": [width, height],
                "sha256": hashlib.sha256(image).hexdigest(),
            }
        )
    return {
        "evidence": proof.SCOPE,
        "release_authorized": False,
        "source_sha": SHA,
        "run": "42",
        "browser": "141.0.7300.1",
        "checks": list(proof.CHECKS),
        "screenshots": shots,
    }


@pytest.mark.parametrize(
    "mistake",
    [
        "sha",
        "run",
        "role",
        "name",
        "duplicate",
        "missing",
        "digest",
        "crc",
        "symlink",
        "dimensions",
        "authority",
    ],
)
def test_desk_fail_closed_before_export(proof, tmp_path, mistake):
    produced, outside = tmp_path / "produced", tmp_path / "outside"
    outside.mkdir()
    manifest = _manifest(proof, produced)
    shot = manifest["screenshots"][0]
    filename = produced / shot["file"]
    if mistake == "sha":
        manifest["source_sha"] = "e" * 40
    elif mistake == "run":
        manifest["run"] = "41"
    elif mistake == "role":
        shot["role"] = "worker"
    elif mistake == "name":
        shot["file"] = "../elsewhere.png"
    elif mistake == "duplicate":
        manifest["screenshots"][-1] = shot
    elif mistake == "missing":
        manifest["checks"].remove("worker audit denied with no rows")
    elif mistake == "digest":
        shot["sha256"] = DIGEST
    elif mistake in {"crc", "dimensions"}:
        image = filename.read_bytes()[:-4] + b"\x00" * 4 if mistake == "crc" else _png(16, 16)
        filename.write_bytes(image)
        shot["sha256"] = hashlib.sha256(image).hexdigest()
    elif mistake == "symlink":
        target = filename.rename(outside / "private.png")
        filename.symlink_to(target)
    else:
        manifest["release_authorized"] = True
    (produced / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(proof.WitnessError):
        proof.verify_desk(produced, SHA, "42", "1", outside)
    assert not (outside / "local-operator-desk").exists()


def test_desk_exports_exactly_four_pngs_and_a_scoped_receipt(proof, tmp_path):
    produced, outside = tmp_path / "produced", tmp_path / "outside"
    outside.mkdir()
    manifest = _manifest(proof, produced)
    (produced / "manifest.json").write_text(json.dumps(manifest))
    (produced / "unrelated.txt").write_text("not an export")
    observed = proof.verify_desk(produced, SHA, "42", "2", outside)
    assert observed["github_run_attempt"] == "2" and observed["source_sha"] == SHA
    assert observed["release_authorized"] is False and len(observed["screenshots"]) == 4
    files = outside / "local-operator-desk"
    assert {item.name for item in files.iterdir()} == {"manifest.json", *proof.SCREENSHOTS}
    assert json.loads((files / "manifest.json").read_text()) == observed


def _dist():
    statuses = {
        "sqlite_rollback_smoke": 0,
        "plugin_catalog": 0,
        "plugin_install": 0,
        "plugin_enable": 0,
        "plugin_use": 0,
        "plugin_audit": 0,
        "orca_workspace_fixture": 0,
        "invalid_subcommand": 2,
    }
    return {
        "scope": "distribution-fixture-only",
        "source_sha": SHA,
        "wheel_sha256": DIGEST,
        "wheel": WHEEL,
        "locked_checkout": {"exit_codes": dict(statuses)},
        "isolated_wheel": {"exit_codes": dict(statuses)},
        "legacy_absent": True,
        "wheel_import_verified": True,
        "consumer_cwd_empty": True,
        "release_decision": "HOLD",
        "publish_authorized": False,
    }


def _spec():
    return {
        "wheel_sha256": DIGEST,
        "wheel": WHEEL,
        "source_wheel_equal": True,
        "registry_lifecycle": True,
        "export_reimport_reopen": True,
        "external_steps_denied": True,
        "states": ["PAUSED", "COMPLETED", "REJECTED"],
        "release_decision": "HOLD",
        "publish_authorized": False,
    }


def test_distribution_is_bound_to_same_wheel_and_observed_modes(proof):
    receipt = proof.verify_distribution(_dist(), _spec(), SHA)
    assert receipt["wheel_sha256"] == DIGEST and receipt["source_sha"] == SHA
    assert receipt["checkout_and_wheel_verified"] and receipt["release_decision"] == "HOLD"
    for key, value in (
        ("wheel", "../other.whl"),
        ("wheel_sha256", "c" * 64),
        ("states", ["COMPLETED"]),
        ("source_wheel_equal", 1),
        ("publish_authorized", 0),
    ):
        with pytest.raises(proof.WitnessError):
            proof.verify_distribution(_dist(), _spec() | {key: value}, SHA)
    for mode in ("locked_checkout", "isolated_wheel"):
        dist = _dist()
        dist[mode]["exit_codes"]["orca_workspace_fixture"] = False
        with pytest.raises(proof.WitnessError, match="distribution_cli_missing"):
            proof.verify_distribution(dist, _spec(), SHA)


def test_evidence_directory_must_be_new_and_outside_checkout(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    pack = importlib.import_module("run_owner_feature_tests")
    inside = tmp_path / "inside"
    result = pack.run_pack(tmp_path, {"local-operator-desk"}, inside)
    assert result["setup_error"] == "unsafe_evidence_directory" and not inside.exists()
    assert not result["selected_checks_passed"] and not result["implemented_fixture_pack_complete"]
    assert not result["publish_authorized"] and not result["merge_authorized"]
