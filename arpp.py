#!/usr/bin/env python3
"""autoresearch++ command line: `python3 arpp.py <command>` (same as `python3 -m arpp`).
The implementation lives in the arpp/ package; start reading at arpp/__init__.py."""
import sys

from arpp.cli import main

sys.exit(main())
