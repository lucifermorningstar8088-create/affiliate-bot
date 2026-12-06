"""Module entry point.

`python -m app` is the same as `python -m app.cli run-scheduler`, which is what
Render starts.
"""

from __future__ import annotations

import sys

from app.cli import main

if __name__ == "__main__":
    sys.exit(main(["run-scheduler"]))
