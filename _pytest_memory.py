# SPDX-FileCopyrightText: 2026 Aarresaari
"""Bound pytest and its children before test collection. See docs/pytest.md."""

import os
import re
import resource

import pytest


def limit_memory() -> None:
    """Apply the configured limit without raising any inherited ceiling."""
    value = os.environ.get("PYTEST_MAX_MEMORY_MB", "4096")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        message = "PYTEST_MAX_MEMORY_MB must be a positive integer in MiB"
        raise pytest.UsageError(message)

    limit = int(value) * 1024 * 1024
    soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    if soft == resource.RLIM_INFINITY:
        soft = limit
    resource.setrlimit(resource.RLIMIT_DATA, (min(soft, limit), limit))
