# SPDX-FileCopyrightText: 2026 Aarresaari
"""Extract Claude assistant messages from JSONL transcripts."""

import json
from pathlib import Path


def get_last_assistant_message(transcript_path: Path) -> str:
    """Get the last assistant message from transcript."""
    lines = transcript_path.read_text(encoding="utf-8").strip().split("\n")
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            if entry.get("message", {}).get("role") == "assistant":
                content = entry["message"].get("content", [])
                texts = [c.get("text", "") for c in content if c.get("type") == "text"]
                return "\n\n".join(texts)
        except json.JSONDecodeError:
            continue
    return ""


def get_turn_messages(transcript_path: Path) -> str:
    """Get all assistant messages from current turn (since last user message)."""
    lines = transcript_path.read_text(encoding="utf-8").strip().split("\n")
    messages = []

    for line in reversed(lines):
        try:
            entry = json.loads(line)
            role = entry.get("message", {}).get("role")
            if role == "user":
                break
            if role == "assistant":
                content = entry["message"].get("content", [])
                texts = [c.get("text", "") for c in content if c.get("type") == "text"]
                text = "\n\n".join(texts)
                if text:
                    messages.append(text)
        except json.JSONDecodeError:
            continue

    messages.reverse()
    return "\n---\n".join(messages)


def build_prompt(
    criteria: str,
    response_prompt: str,
    message_content: str,
    claudemd_content: str | None = None,
) -> str:
    """Build prompt for OpenCode."""
    claudemd_section = ""
    if claudemd_content:
        claudemd_section = f"""

Project rules (from CLAUDE.md):

{claudemd_content}

"""

    return f"""Your task is to deduce whether: {criteria}
{claudemd_section}
Answer with "YES" or "NO" in the first line, followed by \
two linefeeds, followed by details: {response_prompt}

Agent's message(s):

{message_content}"""


def build_queries(
    rules: list[dict],
    turn_content: str,
    last_message: str,
    claudemd_content: str | None,
    *,
    is_brief_response: bool,
) -> list[tuple]:
    """Select transcript content and prepare prompts in rule order."""
    defaults = "" if is_brief_response else last_message
    content = {
        "claudemd": (turn_content or last_message) if claudemd_content else "",
        "turn": turn_content,
        "all": turn_content,
    }
    queries = []
    for i, rule in enumerate(rules):
        mode = rule["mode"]
        content_to_check = content.get(mode, defaults)
        if content_to_check:
            prompt = build_prompt(
                rule["criteria"],
                rule["response_prompt"],
                content_to_check,
                claudemd_content if mode == "claudemd" else None,
            )
            queries.append((i, rule, prompt))

    return queries


def parse_response(response: str) -> tuple[str, str]:
    """Parse OpenCode response into verdict and explanation."""
    lines = response.split("\n")
    verdict = lines[0].strip().upper() if lines else ""
    # Extract YES or NO from the first line
    if "YES" in verdict:
        verdict = "YES"
    elif "NO" in verdict:
        verdict = "NO"
    else:
        verdict = ""

    explanation = "\n".join(lines[2:])
    return verdict, explanation
