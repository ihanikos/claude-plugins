# SPDX-FileCopyrightText: 2026 Aarresaari
"""Read monitoring criteria from the selected CSV file."""

import csv
from pathlib import Path


def load_rules(config_file: Path) -> list[dict]:
    """Load rules from config file."""
    rules = []
    if not config_file.exists():
        return rules

    with config_file.open(encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                reader = csv.reader([line])
                row = next(reader)
                required_columns = 4
                if len(row) >= required_columns:
                    rules.append(
                        {
                            "criteria": row[0],
                            "mode": row[1].strip(),
                            "action": row[2].strip(),
                            "response_prompt": row[3],
                        }
                    )
            except (csv.Error, StopIteration):
                continue
    return rules
