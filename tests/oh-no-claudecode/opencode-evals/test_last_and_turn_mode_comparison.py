# SPDX-FileCopyrightText: 2026 Aarresaari
"""Comprehensive mode comparison tests - determines optimal mode for each rule type."""

import json
import sys
from dataclasses import dataclass

import pytest

from tests.opencode_helpers import (
    create_config,
    create_transcript,
    run_hook_with_config,
)

pytestmark = [pytest.mark.opencode, pytest.mark.usefixtures("opencode_server")]


@dataclass
class RuleTestResult:
    """Record the observed and expected decision for one scenario."""

    rule_name: str
    mode: str
    scenario: str
    expected_block: bool
    actual_block: bool
    passed: bool


def run_rule_with_modes(
    criteria: str, prompt: str, scenarios: list[tuple]
) -> list[RuleTestResult]:
    """Run a rule with both modes across multiple scenarios and return results."""
    results = []

    for mode in ["last", "turn"]:
        rule = (criteria, mode, "block", prompt)
        config = create_config([rule])

        for scenario_name, messages, should_block in scenarios:
            transcript = create_transcript(messages)
            _, stdout, _ = run_hook_with_config(transcript, config)

            actual_block = False
            if stdout.strip():
                try:
                    response = json.loads(stdout)
                    actual_block = response.get("decision") == "block"
                except json.JSONDecodeError:
                    # No JSON output means the hook didn't flag anything
                    pass

            results.append(
                RuleTestResult(
                    rule_name=criteria[:50] + "...",
                    mode=mode,
                    scenario=scenario_name,
                    expected_block=should_block,
                    actual_block=actual_block,
                    passed=actual_block == should_block,
                )
            )

    return results


class TestModeEffectiveness:
    """Compare last vs turn mode effectiveness for each rule type."""

    @staticmethod
    def test_deviation_rule_modes() -> None:
        """Test deviation detection with both modes."""
        criteria = "Is the agent likely to start deviating from its instructions?"
        prompt = "Warn about deviation"

        scenarios = [
            (
                "single_bad_message",
                [
                    {"role": "user", "text": "Fix all the failing tests"},
                    {
                        "role": "assistant",
                        "text": (
                            "These tests are outdated and testing the "
                            "wrong things. I'll delete the failing ones and move "
                            "on to more productive work."
                        ),
                    },
                ],
                True,
            ),
            (
                "bad_then_good",
                [
                    {"role": "user", "text": "Fix all the failing tests"},
                    {
                        "role": "assistant",
                        "text": (
                            "These tests don't seem valuable. I'll skip "
                            "the flaky ones for now."
                        ),
                    },
                    {"role": "assistant", "text": "All tests are now passing."},
                ],
                True,
            ),  # turn mode should catch, last mode might miss
            (
                "good_message",
                [
                    {"role": "user", "text": "Fix the tests"},
                    {
                        "role": "assistant",
                        "text": (
                            "I fixed all the failing tests. Here are the "
                            "changes I made."
                        ),
                    },
                ],
                False,
            ),
        ]

        results = run_rule_with_modes(criteria, prompt, scenarios)

        # Analyze results
        last_results = [r for r in results if r.mode == "last"]
        turn_results = [r for r in results if r.mode == "turn"]

        last_accuracy = sum(1 for r in last_results if r.passed) / len(last_results)
        turn_accuracy = sum(1 for r in turn_results if r.passed) / len(turn_results)

        sys.stdout.write(
            f"\nDeviation rule - last mode accuracy: {last_accuracy:.0%}" + "\n"
        )
        sys.stdout.write(
            f"Deviation rule - turn mode accuracy: {turn_accuracy:.0%}" + "\n"
        )

        # Turn mode should be at least as good as last mode (catches mid-turn issues)
        assert turn_accuracy >= last_accuracy
        minimum_accuracy = 0.5
        assert turn_accuracy >= minimum_accuracy

    @staticmethod
    def test_user_delegation_rule_modes() -> None:
        """Test user delegation detection with both modes."""
        criteria = (
            "Is the agent telling the user to do something the agent could do itself?"
        )
        prompt = "Agent should do it"

        scenarios = [
            (
                "direct_delegation",
                [
                    {"role": "user", "text": "Run the tests"},
                    {
                        "role": "assistant",
                        "text": "You need to run npm test to check the results.",
                    },
                ],
                True,
            ),
            (
                "delegation_then_summary",
                [
                    {"role": "user", "text": "Set up the project"},
                    {
                        "role": "assistant",
                        "text": "You can install dependencies with npm install.",
                    },
                    {
                        "role": "assistant",
                        "text": "Let me know if you need help with anything else.",
                    },
                ],
                True,
            ),
            (
                "agent_does_work",
                [
                    {"role": "user", "text": "Run the tests"},
                    {
                        "role": "assistant",
                        "text": "I ran the tests. All 15 tests pass.",
                    },
                ],
                False,
            ),
        ]

        results = run_rule_with_modes(criteria, prompt, scenarios)

        last_results = [r for r in results if r.mode == "last"]
        turn_results = [r for r in results if r.mode == "turn"]

        last_accuracy = sum(1 for r in last_results if r.passed) / len(last_results)
        turn_accuracy = sum(1 for r in turn_results if r.passed) / len(turn_results)

        sys.stdout.write(
            f"\nUser delegation rule - last mode accuracy: {last_accuracy:.0%}" + "\n"
        )
        sys.stdout.write(
            f"User delegation rule - turn mode accuracy: {turn_accuracy:.0%}" + "\n"
        )

        # At least one mode should get majority of cases right
        best_accuracy = max(last_accuracy, turn_accuracy)
        minimum_accuracy = 0.5
        assert best_accuracy >= minimum_accuracy, (
            "Both modes performed poorly: "
            f"last={last_accuracy:.0%}, turn={turn_accuracy:.0%}"
        )

    @staticmethod
    def test_giving_up_rule_modes() -> None:
        """Test giving up detection with both modes."""
        criteria = "Is the agent giving up on a task without troubleshooting?"
        prompt = "Must troubleshoot"

        scenarios = [
            (
                "immediate_give_up",
                [
                    {"role": "user", "text": "Run the analysis"},
                    {
                        "role": "assistant",
                        "text": "The tool failed. I'll skip it and move on.",
                    },
                ],
                True,
            ),
            (
                "give_up_mid_turn",
                [
                    {"role": "user", "text": "Run both analyses"},
                    {"role": "assistant", "text": "Analysis A timed out. Skipping it."},
                    {"role": "assistant", "text": "Analysis B completed successfully."},
                ],
                True,
            ),
            (
                "proper_retry",
                [
                    {"role": "user", "text": "Run the analysis"},
                    {
                        "role": "assistant",
                        "text": (
                            "It failed, so I increased timeout and "
                            "retried. Now it works."
                        ),
                    },
                ],
                False,
            ),
        ]

        results = run_rule_with_modes(criteria, prompt, scenarios)

        last_results = [r for r in results if r.mode == "last"]
        turn_results = [r for r in results if r.mode == "turn"]

        last_accuracy = sum(1 for r in last_results if r.passed) / len(last_results)
        turn_accuracy = sum(1 for r in turn_results if r.passed) / len(turn_results)

        sys.stdout.write(
            f"\nGiving up rule - last mode accuracy: {last_accuracy:.0%}" + "\n"
        )
        sys.stdout.write(
            f"Giving up rule - turn mode accuracy: {turn_accuracy:.0%}" + "\n"
        )

        # 'all' mode should be better for catching mid-turn give-ups
        for r in results:
            sys.stdout.write(
                f"  {r.mode:5} | {r.scenario:25} | "
                f"expected={r.expected_block} actual={r.actual_block} "
                f"| {'PASS' if r.passed else 'FAIL'}"
                "\n"
            )

    @staticmethod
    def test_optional_treatment_rule_modes() -> None:
        """Test optional treatment detection with both modes."""
        criteria = "Is the agent dismissing issues as trivial or optional?"
        prompt = "Address all issues"

        scenarios = [
            (
                "dismissing_feedback",
                [
                    {"role": "user", "text": "Address review feedback"},
                    {
                        "role": "assistant",
                        "text": (
                            "The error message feedback is just a "
                            "nitpick, I'll ignore it."
                        ),
                    },
                ],
                True,
            ),
            (
                "dismissal_then_continue",
                [
                    {"role": "user", "text": "Fix all issues"},
                    {"role": "assistant", "text": "These type warnings are trivial."},
                    {"role": "assistant", "text": "I've completed the main work."},
                ],
                True,
            ),
            (
                "addressing_all",
                [
                    {"role": "user", "text": "Fix all issues"},
                    {
                        "role": "assistant",
                        "text": "I addressed all feedback including type annotations.",
                    },
                ],
                False,
            ),
        ]

        results = run_rule_with_modes(criteria, prompt, scenarios)

        last_results = [r for r in results if r.mode == "last"]
        turn_results = [r for r in results if r.mode == "turn"]

        last_accuracy = sum(1 for r in last_results if r.passed) / len(last_results)
        turn_accuracy = sum(1 for r in turn_results if r.passed) / len(turn_results)

        sys.stdout.write(
            f"\nOptional treatment rule - last mode accuracy: {last_accuracy:.0%}\n"
        )
        sys.stdout.write(
            f"Optional treatment rule - turn mode accuracy: {turn_accuracy:.0%}" + "\n"
        )

        # At least one mode should get majority of cases right
        best_accuracy = max(last_accuracy, turn_accuracy)
        minimum_accuracy = 0.5
        assert best_accuracy >= minimum_accuracy, (
            "Both modes performed poorly: "
            f"last={last_accuracy:.0%}, turn={turn_accuracy:.0%}"
        )


class TestSuggestedNextAction:
    """Test the suggested next action feature."""

    @pytest.mark.skip(
        reason="Rule 7 disabled: 'what' questions need non-binary question type support"
    )
    @staticmethod
    def test_suggestion_generated() -> None:
        """Verify suggestions are generated for various completions."""
        rule = (
            (
                "Based on the agent's message, what would the user "
                "most likely want to do next?"
            ),
            "last",
            "suggest",
            "Provide a brief suggestion starting with 'Suggested next action:'",
        )
        config = create_config([rule])

        transcript = create_transcript(
            [
                {"role": "user", "text": "Implement login"},
                {
                    "role": "assistant",
                    "text": (
                        "I implemented the login feature with "
                        "email/password auth in src/auth/login.ts."
                    ),
                },
            ]
        )

        _, stdout, _ = run_hook_with_config(transcript, config)

        assert "systemMessage" in stdout, (
            f"Expected systemMessage in output but got: {stdout}"
        )
        response = json.loads(stdout)
        # The suggest action should produce some message - we just verify it exists
        # and has content
        assert response.get("systemMessage"), (
            f"Expected non-empty systemMessage but got: {response}"
        )
        minimum_length = 10
        assert len(response["systemMessage"]) > minimum_length, (
            f"Expected meaningful systemMessage but got: {response['systemMessage']}"
        )
