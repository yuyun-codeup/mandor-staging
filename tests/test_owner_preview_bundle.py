import hashlib
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERIFY = runpy.run_path(str(ROOT / "tools/serve_owner_preview.py"))["verify_bundle"]


def make_bundle(root):
    entries = ("site/index.html", "site/licenses/reui-MIT.txt", "serve_owner_preview.py", "OWNER-QUICKSTART.md")
    files = {}
    for name in entries:
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(name.encode())
        files[name] = hashlib.sha256(name.encode()).hexdigest()
    doc = {"schema_version": 1, "scope": "local/fake", "source_sha": "b" * 40, "files": files}
    (root / "manifest.json").write_text(json.dumps(doc), encoding="utf-8")


def test_changed_unexpected_and_missing_bundle_files_fail_closed(tmp_path):
    make_bundle(tmp_path)
    assert VERIFY(tmp_path) == "b" * 40
    extra = tmp_path / "site/unexpected"
    extra.write_text("new", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        VERIFY(tmp_path)
    extra.unlink()
    (tmp_path / "site/index.html").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        VERIFY(tmp_path)
    (tmp_path / "manifest.json").unlink()
    with pytest.raises(ValueError, match="manifest missing"):
        VERIFY(tmp_path)


def test_invalid_setup_refuses_existing_output_without_touching_its_contents(tmp_path):
    keep = tmp_path / "keep.txt"
    keep.write_text("keep this", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/build_owner_preview.py"), "--output", str(tmp_path)],
        check=False, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2
    assert "output already exists" in result.stderr
    assert list(tmp_path.iterdir()) == [keep]
    assert keep.read_text(encoding="utf-8") == "keep this"
