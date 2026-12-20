from mandor_lab import __version__


def test_package_bootstrap() -> None:
    assert __version__ == "0.1.0"
