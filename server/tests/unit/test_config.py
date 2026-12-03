import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(("override", "expected"), [(None, 100), ("2000", 2000), ("0", None), ("unlimited", None)])
def test_screening_budget_requires_an_explicit_positive_override(override, expected):
    env = os.environ.copy()
    env.pop("ROLEWATCH_DAILY_SCREENING_CALLS", None)
    if override is not None:
        env["ROLEWATCH_DAILY_SCREENING_CALLS"] = override
    result = subprocess.run(
        [sys.executable, "-c", "from rolewatch.config import DAILY_SCREENING_CALLS; print(DAILY_SCREENING_CALLS)"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    if expected is None:
        assert result.returncode != 0
        assert "ROLEWATCH_DAILY_SCREENING_CALLS must be a positive integer." in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == str(expected)
