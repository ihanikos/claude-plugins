# SPDX-FileCopyrightText: 2026 Aarresaari
"""E2E tests for OpenCode server lifecycle management.

Tests the server_lifecycle.py script's CLI interface (--acquire/--release)
and reference counting logic. These tests mock the opencode binary to avoid
requiring a real OpenCode installation.
"""

import json
import os
import socket
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests._subprocess import (
    run_lifecycle_hook,
)

PLUGIN_DIR = (
    Path(__file__).resolve().parent.parent.parent.parent / "plugins/oh-no-claudecode"
)
LIFECYCLE_SCRIPT = str(PLUGIN_DIR / "scripts/server_lifecycle.py")


def run_lifecycle(
    action: str,
    session_id: str = "test-session",
    env_extra: dict | None = None,
    timeout: int = 15,
) -> tuple[int, str, str]:
    """Run server_lifecycle.py with --acquire or --release."""
    hook_input = json.dumps({"session_id": session_id})

    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)

    result = run_lifecycle_hook(
        hook_input,
        action=action,
        env=env,
        timeout=timeout,
    )
    return result.returncode, result.stdout, result.stderr


@pytest.fixture
def fake_opencode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, Path]]:
    """Create a fake opencode binary that simulates server behavior.

    The fake binary:
    - `serve --port PORT`: creates a marker file and sleeps (backgroundable)
    - `run --attach URL ...`: exits 0 with "OK" if marker file exists
    - Other commands: exits 1
    """
    marker = tmp_path / "server-running"
    fake_bin = tmp_path / "opencode"
    fake_bin.write_text(
        textwrap.dedent(f"""\
        #!/usr/bin/env python3
        import sys, time, os, signal, socket, threading
        marker = "{marker}"

        def handle_term(signum, frame):
            try:
                os.unlink(marker)
            except FileNotFoundError:
                pass
            sys.exit(0)

        signal.signal(signal.SIGTERM, handle_term)

        if "serve" in sys.argv:
            # Extract port from --port arg
            port = 4096
            if "--port" in sys.argv:
                port = int(sys.argv[sys.argv.index("--port") + 1])
            # Listen on the port so TCP health checks succeed
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", port))
            srv.listen(1)
            srv.settimeout(1.0)
            open(marker, "w").close()
            try:
                while os.path.exists(marker):
                    try:
                        conn, _ = srv.accept()
                        conn.close()
                    except socket.timeout:
                        pass
            except KeyboardInterrupt:
                pass
            finally:
                srv.close()
                try:
                    os.unlink(marker)
                except FileNotFoundError:
                    pass
        elif "--attach" in sys.argv:
            if os.path.exists(marker):
                print("OK")
                sys.exit(0)
            else:
                sys.exit(1)
        else:
            sys.exit(1)
        """)
    )
    fake_bin.chmod(0o755)

    # Put fake binary first in PATH
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ.get('PATH', '')}")

    yield {"bin": fake_bin, "marker": marker}
    marker.unlink(missing_ok=True)


@pytest.fixture
def clean_refs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Isolate the user state and server port for each lifecycle test."""
    monkeypatch.setenv("HOME", str(tmp_path))
    state = tmp_path
    lock_file = state / "opencode-server.lock"
    refs_file = state / "opencode-server.refs"

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    wrapper = tmp_path / "lifecycle_wrapper.py"
    wrapper.write_text(
        textwrap.dedent(f"""\
        import sys
        sys.path.insert(0, "{PLUGIN_DIR / "scripts"}")
        import server_lifecycle
        from pathlib import Path
        server_lifecycle._STATE_DIR = Path({str(state)!r})
        server_lifecycle.OPENCODE_SERVER_PORT = {port}
        server_lifecycle.main()
        """)
    )

    return {
        "wrapper": wrapper,
        "lock_file": lock_file,
        "refs_file": refs_file,
    }


def run_wrapped(
    clean_refs: dict,
    action: str,
    session_id: str = "test-session",
    env_extra: dict | None = None,
    timeout: int = 15,
) -> tuple[int, str, str]:
    """Run the lifecycle wrapper with patched paths."""
    hook_input = json.dumps({"session_id": session_id})

    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)

    result = run_lifecycle_hook(
        hook_input,
        action=action,
        wrapper=Path(clean_refs["wrapper"]),
        env=env,
        timeout=timeout,
    )
    return result.returncode, result.stdout, result.stderr


class TestAcquireStartsServer:
    """--acquire should start the server when none is running."""

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_acquire_starts_server(clean_refs: dict[str, Path]) -> None:
        """First acquire should start the server and set refcount to 1."""
        exit_code, _stdout, stderr = run_wrapped(clean_refs, "acquire")
        assert exit_code == 0
        assert "acquired successfully" in stderr.lower()

        # Check refs file
        refs = json.loads(clean_refs["refs_file"].read_text())
        assert refs["count"] == 1
        assert refs["pid"] is not None

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_acquire_exits_zero_on_success(clean_refs: dict[str, Path]) -> None:
        """--acquire should always exit 0 (hooks must not fail the session)."""
        exit_code, _, _ = run_wrapped(clean_refs, "acquire")
        assert exit_code == 0


class TestReleaseStopsServer:
    """--release after last acquire should stop the server."""

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_release_after_single_acquire(clean_refs: dict[str, Path]) -> None:
        """Single acquire then release should stop server and reset refs."""
        run_wrapped(clean_refs, "acquire")
        exit_code, _stdout, stderr = run_wrapped(clean_refs, "release")
        assert exit_code == 0
        assert "released" in stderr.lower()

        refs = json.loads(clean_refs["refs_file"].read_text())
        assert refs["count"] == 0
        assert refs["pid"] is None

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_release_without_acquire(clean_refs: dict[str, Path]) -> None:
        """Release without prior acquire should exit cleanly."""
        exit_code, _, _ = run_wrapped(clean_refs, "release")
        assert exit_code == 0


class TestReferenceCounting:
    """Multiple acquires should keep server alive until last release."""

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_multiple_acquires_increment_count(clean_refs: dict[str, Path]) -> None:
        """Two acquires should set refcount to 2."""
        run_wrapped(clean_refs, "acquire", session_id="session-1")
        run_wrapped(clean_refs, "acquire", session_id="session-2")

        refs = json.loads(clean_refs["refs_file"].read_text())
        session_count = 2
        assert refs["count"] == session_count
        assert refs["pid"] is not None

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_partial_release_keeps_server(
        clean_refs: dict[str, Path], tmp_path: Path
    ) -> None:
        """Keep the second session alive across distinct temporary directories."""
        first = tmp_path / "one"
        second = tmp_path / "two"
        first.mkdir()
        second.mkdir()
        run_wrapped(clean_refs, "acquire", "session-1", {"TMPDIR": str(first)})
        run_wrapped(clean_refs, "acquire", "session-2", {"TMPDIR": str(second)})
        run_wrapped(clean_refs, "release", "session-1", {"TMPDIR": str(first)})

        refs = json.loads(clean_refs["refs_file"].read_text())
        assert refs["count"] == 1
        assert refs["pid"] is not None

    @staticmethod
    @pytest.mark.usefixtures("fake_opencode")
    def test_last_release_stops_server(clean_refs: dict[str, Path]) -> None:
        """Releasing all acquires should stop the server."""
        run_wrapped(clean_refs, "acquire", session_id="session-1")
        run_wrapped(clean_refs, "acquire", session_id="session-2")
        run_wrapped(clean_refs, "release", session_id="session-1")
        run_wrapped(clean_refs, "release", session_id="session-2")

        refs = json.loads(clean_refs["refs_file"].read_text())
        assert refs["count"] == 0
        assert refs["pid"] is None


class TestMissingOpencode:
    """Graceful handling when opencode binary is not found."""

    @staticmethod
    def test_acquire_without_opencode(
        clean_refs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--acquire with no opencode binary should exit 0 but show error."""
        # Set PATH to empty dir so opencode won't be found
        monkeypatch.setenv("PATH", "/nonexistent")
        # Also ensure no fallback paths exist
        monkeypatch.setenv("HOME", "/nonexistent")

        exit_code, stdout, stderr = run_wrapped(clean_refs, "acquire")
        assert exit_code == 0
        assert "could not start" in stderr.lower()
        # Should output a systemMessage so user sees the error in Claude Code
        assert "systemMessage" in stdout
        assert "opencode" in stdout.lower()

    @staticmethod
    def test_release_without_opencode(
        clean_refs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--release with no opencode binary should exit 0 gracefully."""
        monkeypatch.setenv("PATH", "/nonexistent")
        monkeypatch.setenv("HOME", "/nonexistent")

        exit_code, _, _ = run_wrapped(clean_refs, "release")
        assert exit_code == 0


class TestCliInterface:
    """Test the CLI argument parsing."""

    @staticmethod
    def test_no_args_fails() -> None:
        """Running without --acquire or --release should fail."""
        result = run_lifecycle_hook(
            "{}",
            timeout=5,
        )
        assert result.returncode != 0

    @staticmethod
    def test_empty_stdin(
        fake_opencode: dict[str, Path], clean_refs: dict[str, Path]
    ) -> None:
        """Empty stdin should be handled gracefully."""
        env = os.environ.copy()
        env["PATH"] = f"{fake_opencode['bin'].parent}:{env.get('PATH', '')}"

        result = run_lifecycle_hook(
            "",
            action="acquire",
            wrapper=Path(clean_refs["wrapper"]),
            env=env,
            timeout=15,
        )
        assert result.returncode == 0

    @staticmethod
    def test_invalid_json_stdin(
        fake_opencode: dict[str, Path], clean_refs: dict[str, Path]
    ) -> None:
        """Invalid JSON on stdin should be handled gracefully."""
        env = os.environ.copy()
        env["PATH"] = f"{fake_opencode['bin'].parent}:{env.get('PATH', '')}"

        result = run_lifecycle_hook(
            "not json",
            action="acquire",
            wrapper=Path(clean_refs["wrapper"]),
            env=env,
            timeout=15,
        )
        assert result.returncode == 0


@pytest.mark.usefixtures("fake_opencode")
def test_existing_session_shares_server(clean_refs: dict[str, Path]) -> None:
    """Count a session acquired by a previous plugin version."""
    refs = clean_refs["refs_file"]
    owner = os.getpid()
    refs.write_text(json.dumps({"pid": owner, "count": 1}))
    refs.chmod(0o664)
    code, _, _ = run_wrapped(clean_refs, "acquire")
    assert code == 0
    assert json.loads(refs.read_text()) == {"pid": owner, "count": 2}


@pytest.mark.usefixtures("fake_opencode")
def test_reject_linked_state(clean_refs: dict[str, Path], tmp_path: Path) -> None:
    """Leave the link target untouched when lifecycle state is a symlink."""
    target = tmp_path / "target"
    target.write_bytes(b"")
    clean_refs["refs_file"].symlink_to(target)
    code, output, _ = run_wrapped(clean_refs, "acquire")
    assert code != 0
    assert json.loads(output) == {
        "systemMessage": "⚠️ Cannot safely open OpenCode state: opencode-server.refs"
    }
    assert target.read_bytes() == b""
