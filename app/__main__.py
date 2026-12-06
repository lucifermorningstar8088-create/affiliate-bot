"""`python -m app` starts the scheduler, the same entry point Render runs."""

from __future__ import annotations

import sys

from app.cli import main

if __name__ == "__main__":
    sys.exit(main(["run-scheduler"]))
