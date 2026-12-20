# SPDX-FileCopyrightText: 2026 Aarresaari
"""Load the checkout's pytest limit when running on Linux."""

import runpy
import sys
from pathlib import Path

# The sync workflow exports this directory as a standalone repository.
if sys.platform == "linux":
    _policy = Path(__file__).with_name("_pytest_memory.py")
    runpy.run_path(str(_policy))["limit_memory"]()
