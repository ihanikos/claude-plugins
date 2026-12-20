# SPDX-FileCopyrightText: 2026 Aarresaari
"""Load the checkout's pytest limit when running on Linux."""

import runpy
import sys
from pathlib import Path

if sys.platform == "linux":
    for _root in Path(__file__).resolve().parents:
        if (_root / ".git").exists() or (_root / ".lanes.toml").is_file():
            _policy = _root / "scripts" / "pytest_memory.py"
            runpy.run_path(str(_policy))["limit_memory"]()
            break
    else:
        _message = "Cannot locate the ai-dev pytest memory policy"
        raise RuntimeError(_message)
