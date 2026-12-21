from pathlib import Path

DASHBOARD_ROOT = Path(__file__).parents[1] / "ui" / "dashboard"


def test_dashboard_assets_are_local_and_present():
    index = (DASHBOARD_ROOT / "index.html").read_text(encoding="utf-8")
    styles = (DASHBOARD_ROOT / "styles.css").read_text(encoding="utf-8")
    script = (DASHBOARD_ROOT / "app.js").read_text(encoding="utf-8")

    assert 'rel="stylesheet" href="./styles.css"' in index
    assert '<script src="./app.js"></script>' in index
    assert 'id="fixture-state"' in index
    assert '$("#fixture-state").addEventListener("change"' in script
    assert "--reui-brand" in styles
    assert "UNKNOWN" in index
    assert "No provider access" in index


def test_dashboard_has_no_live_dependency():
    for path in DASHBOARD_ROOT.iterdir():
        if path.is_file():
            content = path.read_text(encoding="utf-8")
            assert "http://" not in content
            assert "https://" not in content
            assert "fetch(" not in content
            assert "XMLHttpRequest" not in content
