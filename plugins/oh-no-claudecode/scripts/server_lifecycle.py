# SPDX-FileCopyrightText: 2026 Aarresaari
"""OpenCode server lifecycle management with reference counting.

Used by SessionStart/SessionEnd hooks to start/stop the OpenCode server.
Multiple Claude Code sessions share one server via reference counting.

CLI usage (called from hooks):
    echo '{"session_id": "..."}' | python3 server_lifecycle.py --acquire
    echo '{"session_id": "..."}' | python3 server_lifecycle.py --release
"""

import argparse
import fcntl
import json
import os
import signal
import socket
import stat
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

from _subprocess import TimeoutExpired, find_opencode, launch_opencode_server

# Every plugin version sharing port 4096 must use the original /tmp store.
_STATE_DIR = Path("/", "tmp")
_LOCK_NAME = "opencode-server.lock"
OPENCODE_SERVER_PORT = 4096


def log(msg: str) -> None:
    """Log to stderr."""
    sys.stderr.write(f"[server_lifecycle] {msg}" + "\n")
    sys.stderr.flush()


def is_server_running(pid: int | None) -> bool:
    """Check if server process is still running."""
    if pid is None:
        return False
    if pid == -1:
        return is_server_available()
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False
    return True


def is_server_available() -> bool:
    """Check if OpenCode server is listening on the port.

    Uses a TCP connection check rather than an LLM query — fast and reliable
    for determining if the server process is up and accepting connections.
    """
    try:
        with socket.create_connection(("127.0.0.1", OPENCODE_SERVER_PORT), timeout=2):
            return True
    except (ConnectionRefusedError, OSError, TimeoutError):
        return False


def start_opencode_server() -> int | None:
    """Start OpenCode server and return PID. Returns -1 if server already exists."""
    opencode_bin = find_opencode()
    if not opencode_bin:
        return None

    if is_server_available():
        return -1

    proc = launch_opencode_server(opencode_bin, OPENCODE_SERVER_PORT)

    for _ in range(30):
        if is_server_available():
            return proc.pid
        time.sleep(0.5)

    # Server started but never became available — kill it and report failure
    log(f"Server process {proc.pid} started but never responded, killing it")
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except (OSError, TimeoutExpired):
        proc.kill()
    return None


def stop_opencode_server(pid: int) -> None:
    """Stop OpenCode server by PID. Does nothing if pid is -1 (external server)."""
    if pid == -1:
        return
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(10):
            if not is_server_running(pid):
                return
            time.sleep(0.2)
        os.kill(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


class LifecycleStateError(Exception):
    """The shared server state cannot be accessed safely."""


@contextmanager
def _state_file(name: str) -> Iterator[TextIO]:
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(_STATE_DIR / name, flags, 0o600)
    except OSError as exc:
        msg = f"Cannot safely open OpenCode state: {name}"
        raise LifecycleStateError(msg) from exc
    with os.fdopen(fd, "r+", encoding="utf-8") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or info.st_mode & 0o002
        ):
            msg = f"Unsafe OpenCode lifecycle file: {name}"
            raise LifecycleStateError(msg)
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
        yield stream


def load_refs() -> dict:
    """Load reference count data while holding the shared lock."""
    with _state_file("opencode-server.refs") as stream:
        data = stream.read()
    try:
        return json.loads(data)
    except json.JSONDecodeError:
        return {"count": 0, "pid": None}


def save_refs(refs: dict) -> None:
    """Save reference count data."""
    with _state_file("opencode-server.refs") as stream:
        json.dump(refs, stream)
        stream.truncate()


def opencode_acquire() -> bool:
    """Acquire OpenCode server (start if needed). Returns True if available."""
    opencode_bin = find_opencode()
    if not opencode_bin:
        return False

    with _state_file(_LOCK_NAME) as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            refs = load_refs()

            if refs["pid"] and not is_server_running(refs["pid"]):
                refs["count"] = 0
                refs["pid"] = None

            if refs["count"] == 0:
                pid = start_opencode_server()
                if pid is None:
                    return False
                refs["pid"] = pid

            refs["count"] += 1
            save_refs(refs)
            return True
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def opencode_release() -> None:
    """Release OpenCode server (stop if last user)."""
    if not (_STATE_DIR / _LOCK_NAME).exists():
        return

    with _state_file(_LOCK_NAME) as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            refs = load_refs()
            refs["count"] = max(0, refs["count"] - 1)

            if refs["count"] == 0 and refs["pid"]:
                stop_opencode_server(refs["pid"])
                refs["pid"] = None

            save_refs(refs)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def main() -> None:
    """CLI entrypoint for hook invocation."""
    parser = argparse.ArgumentParser(description="OpenCode server lifecycle management")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--acquire", action="store_true", help="Start/attach to server")
    group.add_argument(
        "--release", action="store_true", help="Release server reference"
    )
    args = parser.parse_args()

    # Read hook JSON from stdin (Claude Code passes hook context)
    try:
        hook_input = json.load(sys.stdin)
    except (json.JSONDecodeError, EOFError):
        hook_input = {}

    session_id = hook_input.get("session_id", "unknown")

    try:
        _run_action(session_id, acquire=args.acquire)
    except LifecycleStateError as exc:
        log(str(exc))
        sys.stdout.write(json.dumps({"systemMessage": f"⚠️ {exc}"}) + "\n")
        sys.exit(1)


def _run_action(session_id: str, *, acquire: bool) -> None:
    if acquire:
        log(f"Acquiring server for session {session_id}")
        ok = opencode_acquire()
        if ok:
            log("Server acquired successfully")
        else:
            error_msg = (
                "oh-no-claudecode: Could not start OpenCode server. "
                "Is the 'opencode' binary installed and on PATH?"
            )
            log(error_msg)
            sys.stdout.write(json.dumps({"systemMessage": f"⚠️ {error_msg}"}) + "\n")
    else:
        log(f"Releasing server for session {session_id}")
        opencode_release()
        log("Server released")


if __name__ == "__main__":
    main()
