# SPDX-FileCopyrightText: 2026 Aarresaari
"""Run the checked-in plugin entry points and their test fixtures."""

import shutil
import sys
from pathlib import Path
from subprocess import CompletedProcess, run

_PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "plugins"
_BASH_OUTPUT_HOOK = _PLUGIN_ROOT / "bash-output-guard/scripts/limit-bash-output.sh"
_OH_NO_SCRIPTS = _PLUGIN_ROOT / "oh-no-claudecode/scripts"


def run_bash_output_hook(payload: str, env: dict[str, str]) -> CompletedProcess[str]:
    """Send a test tool payload to the Bash output hook."""
    if not _BASH_OUTPUT_HOOK.is_file():
        raise FileNotFoundError(_BASH_OUTPUT_HOOK)
    return _run_fixture(
        [_tool("bash"), str(_BASH_OUTPUT_HOOK)], payload=payload, env=env, timeout=30
    )


def run_generated_bash_wrapper(path: Path, *, timeout: float) -> CompletedProcess[str]:
    """Execute the Bash output guard's generated wrapper script."""
    if path.suffix != ".sh":
        msg = f"Unexpected Bash wrapper fixture: {path}"
        raise ValueError(msg)
    return _run_fixture([_tool("bash"), str(path)], timeout=timeout)


def run_oh_no_hook(
    payload: str,
    *,
    env: dict[str, str] | None = None,
    timeout: float,
    copied_hook: Path | None = None,
) -> CompletedProcess[str]:
    """Exercise the Python hook or a copy with an isolated rules file."""
    hook = copied_hook or _OH_NO_SCRIPTS / "oh-no-claudecode.py"
    if hook.name != "oh-no-claudecode.py":
        msg = f"Unexpected Oh No hook fixture: {hook}"
        raise ValueError(msg)
    return _run_fixture(
        [_tool("python3"), str(hook)], payload=payload, env=env, timeout=timeout
    )


def run_lifecycle_hook(
    payload: str,
    *,
    action: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float,
    wrapper: Path | None = None,
) -> CompletedProcess[str]:
    """Run a lifecycle action in the plugin or its isolated state wrapper."""
    if action not in {None, "acquire", "release"}:
        msg = f"Unexpected lifecycle action: {action}"
        raise ValueError(msg)
    if wrapper is not None and wrapper.name != "lifecycle_wrapper.py":
        msg = f"Unexpected lifecycle wrapper fixture: {wrapper}"
        raise ValueError(msg)
    script = wrapper or _OH_NO_SCRIPTS / "server_lifecycle.py"
    flags = [f"--{action}"] if action is not None else []
    return _run_fixture(
        [sys.executable, str(script), *flags], payload=payload, env=env, timeout=timeout
    )


def claude_fixture_argv(plugin_dir: Path, prompt: str) -> list[str]:
    """Construct the exact agent command shared by the live plugin fixtures."""
    return [
        "claude",
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--plugin-dir",
        str(plugin_dir),
        "--",
        prompt,
    ]


def run_claude_plugin_fixture(
    plugin_dir: Path,
    prompt: str,
    *,
    cwd: Path | None,
    env: dict[str, str],
    timeout: float,
) -> CompletedProcess[str]:
    """Run the live plugin scenario with the test's isolated configuration."""
    if cwd is None:
        cwd = Path(env["CLAUDE_CONFIG_DIR"]).parent / "claude-cwd"
        cwd.mkdir(parents=True, exist_ok=True)
    return _run_fixture(
        claude_fixture_argv(plugin_dir, prompt), cwd=cwd, env=env, timeout=timeout
    )


def _tool(name: str) -> str:
    """Resolve a required executable on PATH."""
    path = shutil.which(name)
    if path is None:
        msg = f"{name} is required for the plugin fixture"
        raise FileNotFoundError(msg)
    return path


def _run_fixture(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    payload: str | None = None,
    timeout: float,
) -> CompletedProcess[str]:
    """Capture fixture output and preserve its exit status."""
    if timeout <= 0:
        msg = "Fixture timeout must be positive"
        raise ValueError(msg)
    return run(
        command,
        input=payload,
        cwd=cwd,
        env=env,
        timeout=timeout,
        check=False,
        text=True,
        capture_output=True,
    )


__all__ = [
    "CompletedProcess",
    "claude_fixture_argv",
    "run_bash_output_hook",
    "run_claude_plugin_fixture",
    "run_generated_bash_wrapper",
    "run_lifecycle_hook",
    "run_oh_no_hook",
]
