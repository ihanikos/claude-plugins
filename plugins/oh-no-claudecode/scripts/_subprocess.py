# SPDX-FileCopyrightText: 2026 Aarresaari
"""Audited subprocess boundary for the OpenCode hook scripts."""

import shutil
import subprocess
from pathlib import Path

TimeoutExpired = subprocess.TimeoutExpired


def find_opencode() -> str | None:
    """Find the opencode binary. Returns None if not found (graceful degradation)."""
    path = shutil.which("opencode")
    if path:
        return path
    for fallback in [
        Path.home() / ".opencode" / "bin" / "opencode",
        Path.home() / ".local" / "bin" / "opencode",
    ]:
        if fallback.exists():
            return str(fallback)
    return None


OPENCODE_BIN = find_opencode()
OPENCODE_SERVER = "http://127.0.0.1:4096"
_MAX_PORT = 65535


def query_opencode(prompt: str) -> str | None:
    """Query OpenCode via the server. Returns None if unavailable.

    Requires the OpenCode server to be running (started by SessionStart hook).
    No fallback to direct execution — the server must be running.
    """
    if not OPENCODE_BIN:
        return None

    try:
        result = subprocess.run(
            [OPENCODE_BIN, "run", "--attach", OPENCODE_SERVER, prompt],
            timeout=30,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (TimeoutExpired, FileNotFoundError):
        pass

    return None


def launch_opencode_server(binary: str, port: int) -> subprocess.Popen[bytes]:
    """Start the OpenCode server detached from the hook process."""
    if not 1 <= port <= _MAX_PORT:
        msg = f"Invalid server port: {port}"
        raise ValueError(msg)
    return subprocess.Popen(
        [binary, "serve", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
