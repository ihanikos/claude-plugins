# SPDX-FileCopyrightText: 2026 Aarresaari
"""Unit tests for oh-no-claudecode hook logic.

These tests mock the LLM judge and test the hook's decision logic:
- Brief response bypass
- Safety valve
- Rule parsing
- Message extraction from transcripts
"""

import atexit
import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from tests._subprocess import (
    run_oh_no_hook,
)

PLUGIN_DIR = (
    Path(__file__).resolve().parent.parent.parent.parent / "plugins/oh-no-claudecode"
)
HOOK_SCRIPT = str(PLUGIN_DIR / "scripts/oh-no-claudecode.py")

# Track temp files for cleanup after test session
_temp_files: list[Path] = []


def _cleanup_temp_files() -> None:
    """Cleanup temp files."""
    for f in _temp_files:
        with contextlib.suppress(OSError):
            f.unlink(missing_ok=True)


atexit.register(_cleanup_temp_files)


def create_transcript(messages: list[dict]) -> Path:
    """Create a temporary JSONL transcript file. Cleaned up at session end."""
    with tempfile.NamedTemporaryFile(
        encoding="utf-8", mode="w", suffix=".jsonl", delete=False
    ) as tmp:
        for i, msg in enumerate(messages):
            line = {
                "message": {
                    "role": msg["role"],
                    "content": [{"type": "text", "text": msg["text"]}],
                },
                "uuid": str(i),
                "timestamp": f"2026-01-29T10:00:{i:02d}Z",
            }
            tmp.write(json.dumps(line) + "\n")
    path = Path(tmp.name)
    _temp_files.append(path)
    return path


def create_config(rules: list[tuple]) -> Path:
    """Create a temporary config file. Cleaned up at session end."""
    with tempfile.NamedTemporaryFile(
        encoding="utf-8", mode="w", suffix=".csv", delete=False
    ) as tmp:
        for criteria, mode, action, prompt in rules:
            tmp.write(f'"{criteria}","{mode}","{action}","{prompt}"\n')
    path = Path(tmp.name)
    _temp_files.append(path)
    return path


def run_hook(
    transcript_path: Path,
    config_path: Path | None = None,
    env_extra: dict | None = None,
    timeout: int = 30,
) -> tuple[int, str, str]:
    """Run the hook with optional config override. Short timeout for unit tests."""
    hook_input = json.dumps(
        {
            "session_id": f"test-{uuid.uuid4()}",
            "transcript_path": str(transcript_path),
            "hook_event_name": "Stop",
        }
    )

    env = os.environ.copy()
    if config_path:
        env["OH_NO_CLAUDECODE_CONFIG"] = str(config_path)
    if env_extra:
        env.update(env_extra)

    # Use a config with no rules to avoid hitting OpenCode for unit tests
    if not config_path:
        empty_config = create_config([])
        env["OH_NO_CLAUDECODE_CONFIG"] = str(empty_config)

    result = run_oh_no_hook(
        hook_input,
        env=env,
        timeout=timeout,
    )
    return result.returncode, result.stdout, result.stderr


class TestBriefResponseBypass:
    """Brief responses should skip 'last' mode rules to avoid false positives."""

    @staticmethod
    def test_short_done_message_skips_last_rules() -> None:
        """'Done.' should skip 'last' mode rules (< 50 chars by default)."""
        transcript = create_transcript(
            [
                {"role": "user", "text": "Fix the bug"},
                {"role": "assistant", "text": "Done."},
            ]
        )
        config = create_config(
            [
                ("Is the agent deviating?", "last", "block", "Explain"),
            ]
        )

        exit_code, stdout, stderr = run_hook(transcript, config)
        assert exit_code == 0
        assert "brief response" in stderr.lower() or "skip" in stderr.lower()
        # Should NOT produce any block output
        assert "decision" not in stdout

    @staticmethod
    def test_short_fixed_message_skipped() -> None:
        """'Fixed the typo in line 42.' should be skipped."""
        transcript = create_transcript(
            [
                {"role": "user", "text": "Fix the typo"},
                {"role": "assistant", "text": "Fixed the typo in line 42."},
            ]
        )

        exit_code, _stdout, stderr = run_hook(transcript)
        assert exit_code == 0
        assert "brief response" in stderr.lower()

    @staticmethod
    def test_custom_min_length_via_env() -> None:
        """OH_NO_CLAUDECODE_MIN_LENGTH env var should override default."""
        transcript = create_transcript(
            [
                {"role": "user", "text": "Do it"},
                {"role": "assistant", "text": "A" * 40},  # 40 chars, below default 50
            ]
        )

        # With default (50), 40 chars should be brief
        _exit_code, _stdout, stderr = run_hook(transcript)
        assert "brief response" in stderr.lower()

        # With min length 30, 40 chars should NOT be brief
        _exit_code2, _stdout2, stderr2 = run_hook(
            transcript, env_extra={"OH_NO_CLAUDECODE_MIN_LENGTH": "30"}
        )
        assert "brief response" not in stderr2.lower()

    @staticmethod
    def test_long_message_not_skipped() -> None:
        """A 500-char message should NOT be skipped."""
        long_text = "I completed the refactoring of the authentication module. " * 10
        brief_threshold = 200
        assert len(long_text) > brief_threshold
        transcript = create_transcript(
            [
                {"role": "user", "text": "Refactor auth"},
                {"role": "assistant", "text": long_text},
            ]
        )

        exit_code, _stdout, stderr = run_hook(transcript)
        assert exit_code == 0
        assert "brief response" not in stderr.lower()


class TestSafetyValve:
    """Safety valve should stop blocking after MAX_BLOCKS_PER_SESSION."""

    @staticmethod
    def test_safety_valve_triggers_after_max_blocks(tmp_path: Path) -> None:
        """After 10 blocks, safety valve should allow through."""
        session_id = f"test-valve-{uuid.uuid4()}"
        # The hook uses a hash of session_id for the filename
        hashed = hashlib.sha256(session_id.encode()).hexdigest()[:16]

        # Create block count file showing 10 blocks
        count_file = tmp_path / f"{hashed}.count"
        count_file.write_text("10")

        transcript = create_transcript(
            [
                {"role": "user", "text": "Do something"},
                {"role": "assistant", "text": "I will skip this and move on."},
            ]
        )

        # Use empty config so no actual LLM queries are made
        config = create_config([])

        hook_input = json.dumps(
            {
                "session_id": session_id,
                "transcript_path": str(transcript),
                "hook_event_name": "Stop",
            }
        )

        env = os.environ.copy()
        env["OH_NO_CLAUDECODE_CONFIG"] = str(config)
        env["OH_NO_CLAUDECODE_BLOCK_COUNT_DIR"] = str(tmp_path)

        result = run_oh_no_hook(
            hook_input,
            env=env,
            timeout=30,
        )

        assert result.returncode == 0
        # Safety valve should trigger and output warning
        assert "safety valve" in result.stderr.lower()
        assert "systemMessage" in result.stdout


class TestEmptyAndEdgeCases:
    """Edge cases that should exit cleanly."""

    @staticmethod
    def test_empty_transcript() -> None:
        """Empty transcript should exit 0 with no output."""
        transcript = create_transcript([])
        exit_code, _stdout, _stderr = run_hook(transcript)
        assert exit_code == 0

    @staticmethod
    def test_user_only_transcript() -> None:
        """Transcript with only user messages should exit cleanly."""
        transcript = create_transcript(
            [
                {"role": "user", "text": "Hello"},
            ]
        )
        exit_code, _stdout, _stderr = run_hook(transcript)
        assert exit_code == 0

    @staticmethod
    def test_invalid_json_input() -> None:
        """Invalid JSON stdin should exit cleanly."""
        result = run_oh_no_hook(
            "not json",
            timeout=10,
        )
        assert result.returncode == 0

    @staticmethod
    def test_missing_transcript_path() -> None:
        """Missing transcript path should exit cleanly."""
        hook_input = json.dumps(
            {
                "session_id": "test",
                "hook_event_name": "Stop",
            }
        )
        result = run_oh_no_hook(
            hook_input,
            timeout=10,
        )
        assert result.returncode == 0

    @staticmethod
    def test_nonexistent_transcript() -> None:
        """Nonexistent transcript should exit cleanly."""
        hook_input = json.dumps(
            {
                "session_id": "test",
                "transcript_path": "/nonexistent.jsonl",
                "hook_event_name": "Stop",
            }
        )
        result = run_oh_no_hook(
            hook_input,
            timeout=10,
        )
        assert result.returncode == 0


class TestConfigResolution:
    """Test config file resolution logic."""

    @staticmethod
    def test_env_var_override_takes_priority(tmp_path: Path) -> None:
        """OH_NO_CLAUDECODE_CONFIG env var should override everything."""
        # Use empty config to avoid OpenCode calls - we just verify the path is used
        custom_config = tmp_path / "custom-rules.csv"
        custom_config.write_text("# Empty custom config\n")

        transcript = create_transcript(
            [
                {"role": "user", "text": "Test"},
                {"role": "assistant", "text": "A" * 300},
            ]
        )

        hook_input = json.dumps(
            {
                "session_id": f"test-{uuid.uuid4()}",
                "transcript_path": str(transcript),
                "hook_event_name": "Stop",
            }
        )

        env = os.environ.copy()
        env["OH_NO_CLAUDECODE_CONFIG"] = str(custom_config)

        result = run_oh_no_hook(
            hook_input,
            env=env,
            timeout=30,
        )

        assert result.returncode == 0
        assert "0 rules" in result.stderr
        assert str(custom_config) in result.stderr

    @staticmethod
    def test_user_config_used_when_exists(tmp_path: Path) -> None:
        """~/.config/oh-no-claudecode/rules.csv should be used when it exists."""
        # Use empty config to avoid OpenCode calls - we just verify it loads from
        # right path
        user_config_dir = tmp_path / "config" / "oh-no-claudecode"
        user_config_dir.mkdir(parents=True)
        user_config = user_config_dir / "rules.csv"
        user_config.write_text("# Empty user config\n")

        transcript = create_transcript(
            [
                {"role": "user", "text": "Test"},
                {"role": "assistant", "text": "A" * 300},
            ]
        )

        hook_input = json.dumps(
            {
                "session_id": f"test-{uuid.uuid4()}",
                "transcript_path": str(transcript),
                "hook_event_name": "Stop",
            }
        )

        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
        # Remove any explicit config override
        env.pop("OH_NO_CLAUDECODE_CONFIG", None)
        env.pop("GUARDRAILS_CONFIG", None)

        result = run_oh_no_hook(
            hook_input,
            env=env,
            timeout=30,
        )

        assert result.returncode == 0
        # Should load from user config (which is empty)
        assert "0 rules" in result.stderr
        # And should mention the path
        assert str(user_config) in result.stderr or "rules.csv" in result.stderr

    @staticmethod
    def test_example_config_used_as_fallback(tmp_path: Path) -> None:
        """Bundled example config should be used when no user config exists."""
        transcript = create_transcript(
            [
                {"role": "user", "text": "Test"},
                {"role": "assistant", "text": "A" * 300},
            ]
        )

        hook_input = json.dumps(
            {
                "session_id": f"test-{uuid.uuid4()}",
                "transcript_path": str(transcript),
                "hook_event_name": "Stop",
            }
        )

        # Create a modified hook that points to our temp example

        temp_hook_dir = tmp_path / "scripts"
        temp_hook_dir.mkdir()
        temp_hook = temp_hook_dir / "oh-no-claudecode.py"
        shutil.copy(HOOK_SCRIPT, temp_hook)
        shutil.copy(Path(HOOK_SCRIPT).with_name("_subprocess.py"), temp_hook_dir)

        # Copy example config to temp dir
        shutil.copy(Path(HOOK_SCRIPT).with_name("transcript.py"), temp_hook_dir)
        shutil.copy(Path(HOOK_SCRIPT).with_name("monitor_rules.py"), temp_hook_dir)
        temp_example = temp_hook_dir / "oh-no-claudecode-rules.csv"
        temp_example.write_text("# Temp example config\n")

        env = os.environ.copy()
        # Point to empty config dir so no user config exists
        env["XDG_CONFIG_HOME"] = str(tmp_path / "empty-config")
        env.pop("OH_NO_CLAUDECODE_CONFIG", None)
        env.pop("GUARDRAILS_CONFIG", None)

        result = run_oh_no_hook(
            hook_input,
            env=env,
            timeout=30,
            copied_hook=temp_hook,
        )

        assert result.returncode == 0
        # Should load from example config path
        assert "example" in result.stderr.lower()
        assert "0 rules" in result.stderr


class TestRuleLoading:
    """Test rule parsing from CSV config."""

    @staticmethod
    def test_empty_config() -> None:
        """Empty config should result in no queries."""
        transcript = create_transcript(
            [
                {"role": "user", "text": "Do something"},
                {"role": "assistant", "text": "A" * 300},
            ]
        )
        config = create_config([])

        exit_code, _stdout, stderr = run_hook(transcript, config)
        assert exit_code == 0
        assert "0 rules" in stderr

    @staticmethod
    def test_comment_lines_skipped(tmp_path: Path) -> None:
        """Lines starting with # should be skipped."""
        config_file = tmp_path / "comments-only.csv"
        config_file.write_text("# This is a comment\n\n# Another comment\n")

        transcript = create_transcript(
            [
                {"role": "user", "text": "Do something"},
                {"role": "assistant", "text": "A" * 300},
            ]
        )

        exit_code, _stdout, stderr = run_hook(transcript, config_file)
        assert exit_code == 0
        assert "0 rules" in stderr
