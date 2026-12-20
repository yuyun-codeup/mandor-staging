"""Static safety guards for the QA-1 foundation boundary."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest


@pytest.mark.parametrize("package", ["domain", "storage"])
def test_core_import_boundary_has_no_provider_or_transport_sdk(package: str) -> None:
    root = Path(__file__).parents[1] / "src" / "mandor_lab" / package
    forbidden = (
        "boto3",
        "github",
        "httpx",
        "requests",
        "socket",
        "urllib",
    )
    for source_path in root.glob("*.py"):
        tree = ast.parse(source_path.read_text(), filename=str(source_path))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                imported.append(node.module)
        assert not any(
            module == item or module.startswith(f"{item}.")
            for module in imported
            for item in forbidden
        ), source_path
