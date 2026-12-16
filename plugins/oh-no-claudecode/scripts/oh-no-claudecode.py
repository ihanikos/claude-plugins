#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Aarresaari
"""Oh No Claude Code - Hook for monitoring Claude Code behavior.

Monitors Claude's messages and checks them against configured criteria
using an LLM judge.
Actions: block (prevent response), notify (warn user), suggest (proactive suggestions).
Includes a safety valve that stops blocking after 10 blocks per session.
"""

import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from _subprocess import OPENCODE_SERVER, query_opencode
from monitor_rules import load_rules
from transcript import (
    build_queries,
    get_last_assistant_message,
    get_turn_messages,
    parse_response,
)

# OH_NO_CLAUDECODE_CONFIG defaults to ~/.config/oh-no-claudecode/rules.csv
#   GUARDRAILS_CONFIG: legacy alias for OH_NO_CLAUDECODE_CONFIG
#   OH_NO_CLAUDECODE_MIN_LENGTH: skip 'last' rules for messages shorter than this
# (default: 50)
#   OH_NO_CLAUDECODE_BLOCK_COUNT_DIR: directory for session block counts (default:
# $XDG_STATE_HOME/oh-no-claudecode/sessions)
#   XDG_STATE_HOME: base dir for logs and session state (default: ~/.local/state)
#   XDG_CONFIG_HOME: base dir for config files (default: ~/.config)
#   CLAUDE_PROJECT_DIR: used by find_claudemd() to locate CLAUDE.md
HOOK_DIR = Path(__file__).parent
XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
USER_CONFIG_FILE = XDG_CONFIG_HOME / "oh-no-claudecode" / "rules.csv"
EXAMPLE_CONFIG_FILE = HOOK_DIR / "oh-no-claudecode-rules.csv"


def get_config_file() -> Path:
    """Get the config file path, preferring user config over bundled example."""
    # 1. Explicit env var override
    env_config = os.environ.get(
        "OH_NO_CLAUDECODE_CONFIG", os.environ.get("GUARDRAILS_CONFIG")
    )
    if env_config:
        return Path(env_config)

    # 2. User config in ~/.config/oh-no-claudecode/rules.csv
    if USER_CONFIG_FILE.exists():
        return USER_CONFIG_FILE

    # 3. Fall back to bundled example
    return EXAMPLE_CONFIG_FILE


CONFIG_FILE = get_config_file()
BLOCK_COUNT_DIR = Path(
    os.environ.get(
        "OH_NO_CLAUDECODE_BLOCK_COUNT_DIR",
        Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
        / "oh-no-claudecode"
        / "sessions",
    )
)
MAX_BLOCKS_PER_SESSION = 10


def log(msg: str) -> None:
    """Log to stderr and file. Configure logrotate externally."""
    timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
    line = f"[oh-no-claudecode {timestamp}] {msg}"
    sys.stderr.write(line + "\n")
    try:
        log_dir = (
            Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
            / "oh-no-claudecode"
        )
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "oh-no-claudecode.log"
        with Path(log_file).open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass  # Stderr already written; file logging is best-effort


def _safe_session_filename(session_id: str) -> str:
    """Sanitize session_id for use as filename to prevent path traversal."""
    # Use hash to avoid path traversal from crafted session IDs like "../../etc/passwd"
    return hashlib.sha256(session_id.encode()).hexdigest()[:16]


def get_block_count(session_id: str) -> int:
    """Get current block count for session."""
    BLOCK_COUNT_DIR.mkdir(parents=True, exist_ok=True)
    count_file = BLOCK_COUNT_DIR / f"{_safe_session_filename(session_id)}.count"
    if count_file.exists():
        try:
            return int(count_file.read_text().strip())
        except (ValueError, OSError):
            return 0
    return 0


def increment_block_count(session_id: str) -> int:
    """Increment and return new block count for session.

    Note: No file locking here — hooks run sequentially per session in Claude Code,
    so concurrent access to the same session's count file doesn't occur in practice.
    """
    BLOCK_COUNT_DIR.mkdir(parents=True, exist_ok=True)
    count_file = BLOCK_COUNT_DIR / f"{_safe_session_filename(session_id)}.count"
    count = get_block_count(session_id) + 1
    count_file.write_text(str(count))
    return count


MAX_CLAUDEMD_SIZE = 10 * 1024  # 10KB - larger files truncated to fit LLM context


def find_claudemd() -> str | None:
    """Find and read CLAUDE.md from the project directory.

    Returns at most MAX_CLAUDEMD_SIZE characters to avoid excessive prompt sizes.
    """
    for candidate in [
        Path(os.environ.get("CLAUDE_PROJECT_DIR", "")) / "CLAUDE.md",
        HOOK_DIR.parent.parent / "CLAUDE.md",
        Path.cwd() / "CLAUDE.md",
    ]:
        if candidate.exists():
            try:
                content = candidate.read_text()
                if len(content) > MAX_CLAUDEMD_SIZE:
                    log(
                        f"CLAUDE.md truncated from {len(content)} to "
                        f"{MAX_CLAUDEMD_SIZE} chars"
                    )
                    content = content[:MAX_CLAUDEMD_SIZE] + "\n[... truncated ...]"
            except (OSError, UnicodeDecodeError) as e:
                log(f"Failed to read {candidate}: {e}")
                continue
            return content
    return None


def main() -> None:
    # Read hook input from stdin
    """Evaluate a Claude Stop event."""
    try:
        hook_input = json.load(sys.stdin)
    except json.JSONDecodeError:
        log("Failed to parse hook input")
        sys.exit(0)

    session_id = hook_input.get("session_id", "")
    transcript_path = hook_input.get("transcript_path", "")
    hook_event = hook_input.get("hook_event_name", "")

    log(f"Hook triggered: event={hook_event} session={session_id}")

    if not transcript_path or not Path(transcript_path).exists():
        log(f"No transcript path or file not found: {transcript_path}")
        sys.exit(0)

    transcript = Path(transcript_path)

    # Get last assistant message
    last_message = get_last_assistant_message(transcript)
    if not last_message:
        log("No assistant message found")
        sys.exit(0)

    log(f"Last message length: {len(last_message)} chars")

    # Very brief responses (< 50 chars) skip "last" mode rules to avoid false positives
    # on "Done.", "Fixed.", "OK." etc. Threshold is intentionally low (50, not 200)
    # so that short but violating responses like "Skipping tests." still get checked.
    # Turn/claudemd rules always run regardless of message length.
    try:
        min_message_length = int(os.environ.get("OH_NO_CLAUDECODE_MIN_LENGTH", "50"))
    except ValueError:
        log("Invalid OH_NO_CLAUDECODE_MIN_LENGTH env var, using default 50")
        min_message_length = 50
    is_brief_response = len(last_message) < min_message_length
    if is_brief_response:
        log(
            f"Brief response ({len(last_message)} < "
            f"{min_message_length} chars), will skip 'last' mode "
            "rules"
        )

    # Check block count for this session
    current_blocks = get_block_count(session_id)
    if current_blocks >= MAX_BLOCKS_PER_SESSION:
        log(
            f"Safety valve: session {session_id} has been blocked "
            f"{current_blocks} times, allowing through"
        )
        sys.stdout.write(
            json.dumps(
                {
                    "systemMessage": (
                        f"⚠️ Monitor safety valve: Stopped "
                        f"blocking after {current_blocks} attempts. Review "
                        "session manually."
                    )
                }
            )
            + "\n"
        )
        sys.exit(0)

    queries = _queries(transcript, last_message, is_brief_response=is_brief_response)
    if queries:
        _report(session_id, _evaluate(queries))
    sys.exit(0)


def _queries(
    transcript: Path, last_message: str, *, is_brief_response: bool
) -> list[tuple]:
    rules = load_rules(CONFIG_FILE)
    log(f"Loaded {len(rules)} rules from {CONFIG_FILE}")

    # Pre-compute content for each mode (avoid repeated parsing)
    turn_content = get_turn_messages(transcript)

    needs_guidance = any(rule["mode"] == "claudemd" for rule in rules)
    claudemd_content = find_claudemd() if needs_guidance else None

    queries = build_queries(
        rules,
        turn_content,
        last_message,
        claudemd_content,
        is_brief_response=is_brief_response,
    )
    log(f"Querying OpenCode for {len(queries)} rules concurrently...")

    return queries


def _evaluate(queries: list[tuple]) -> dict:

    # Execute all queries concurrently
    results = {}
    with ThreadPoolExecutor(max_workers=max(1, len(queries))) as executor:
        future_to_idx = {
            executor.submit(query_opencode, prompt): (idx, rule)
            for idx, rule, prompt in queries
        }

        for future in as_completed(future_to_idx):
            idx, rule = future_to_idx[future]
            if error := future.exception():
                log(f"Error querying rule {idx}: {error}")
                continue
            response = future.result()
            if response:
                verdict, explanation = parse_response(response)
                results[idx] = (rule, verdict, explanation)
                log(f"Rule '{rule['criteria'][:40]}...' verdict: {verdict}")
    log(f"Completed {len(results)}/{len(queries)} queries")

    if len(results) == 0 and len(queries) > 0:
        error_msg = (
            "oh-no-claudecode: Cannot check rules — OpenCode server is not "
            f"responding at {OPENCODE_SERVER}. Agent monitoring is disabled "
            "until the server is running and accessible."
        )
        log(error_msg)
        sys.stdout.write(json.dumps({"systemMessage": f"⚠️ {error_msg}"}) + "\n")
        sys.exit(0)

    return results


def _report(session_id: str, results: dict) -> None:
    # Claude Code expects exactly one JSON line — collect all messages then output once.
    system_messages = []

    # Check block rules first (in original order)
    for idx in sorted(results.keys()):
        rule, verdict, explanation = results[idx]
        if rule["action"] == "block" and verdict == "YES":
            new_count = increment_block_count(session_id)
            log(
                f"BLOCKING (block #{new_count}/{MAX_BLOCKS_PER_SESSION}): {explanation}"
            )
            sys.stdout.write(
                json.dumps(
                    {
                        "decision": "block",
                        "reason": f"[Rule: {rule['criteria']}]\n{explanation}",
                    }
                )
                + "\n"
            )
            sys.exit(0)

    for action, icon in {"notify": "⚠️", "suggest": "💡"}.items():
        for idx in sorted(results):
            rule, verdict, explanation = results[idx]
            if rule["action"] == action and verdict == "YES":
                log(f"{action.upper()}: {explanation}")
                system_messages.append(f"{icon} [{rule['criteria']}] {explanation}")

    if system_messages:
        sys.stdout.write(
            json.dumps({"systemMessage": "\n\n".join(system_messages)}) + "\n"
        )

    sys.exit(0)


if __name__ == "__main__":
    main()
