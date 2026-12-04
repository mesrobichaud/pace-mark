#!/usr/bin/env python3
"""Run PaceMark from a copy of the code, without installing it.

    python3 grader.py --help

The startup code is in pacemark/__main__.py.
"""
import sys

if sys.version_info < (3, 8):
    sys.exit("Python 3.8 or newer is required.")

from pacemark.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
