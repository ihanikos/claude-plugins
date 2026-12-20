# SPDX-FileCopyrightText: 2026 Aarresaari
# Copyright 2026 Aarresaari
"""Load the checkout's pytest limit when running on Linux."""

import runpy
import sys
from pathlib import Path

_LIMIT = Path(__file__).resolve().parents[1] / "scripts" / "pytest_memory.py"
if sys.platform == "linux" and _LIMIT.is_file():
    runpy.run_path(str(_LIMIT))
