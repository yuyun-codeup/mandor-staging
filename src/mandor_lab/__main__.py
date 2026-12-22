"""Support the same CLI through `python -m mandor_lab`."""

from mandor_lab.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
