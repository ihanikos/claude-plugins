# SPDX-FileCopyrightText: 2026 Aarresaari
"""Pytest configuration for oh-no-claudecode tests."""

from collections.abc import Iterator

import pytest

from server_lifecycle import (
    OPENCODE_SERVER_PORT,
    opencode_acquire,
    opencode_release,
)

# Pytest hooks and fixtures


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the OpenCode opt-out for interactive runs."""
    parser.addoption(
        "--skip-opencode",
        action="store_true",
        default=False,
        help="Skip tests that require OpenCode service",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register the OpenCode evaluation marker."""
    config.addinivalue_line(
        "markers", "opencode: marks tests as requiring OpenCode service"
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Honor the interactive OpenCode opt-out."""
    if config.getoption("--skip-opencode"):
        skip_opencode = pytest.mark.skip(reason="--skip-opencode flag provided")
        for item in items:
            if "opencode" in item.keywords:
                item.add_marker(skip_opencode)


@pytest.fixture(scope="session")
def opencode_server() -> Iterator[str]:
    """Session-scoped fixture that ensures OpenCode server is running.

    Uses reference counting so multiple test sessions can share one server.
    NOT autouse — only tests that request this fixture or use the opencode mark need it.
    Unit tests run without OpenCode.
    """
    available = opencode_acquire()
    if not available:
        pytest.fail("OpenCode could not start on the configured port")

    yield f"http://127.0.0.1:{OPENCODE_SERVER_PORT}"

    opencode_release()


@pytest.fixture
def opencode_available(opencode_server: str) -> str:
    """Fixture that provides OpenCode server URL. Marks test as requiring OpenCode."""
    return opencode_server
