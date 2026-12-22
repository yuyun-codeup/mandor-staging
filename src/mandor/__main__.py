"""Support the same CLI through `python -m mandor`."""

from mandor.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
