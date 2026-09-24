"""Keep .env.example in lockstep with the Settings model.

config.py is the canonical config surface; .env.example is its documented
mirror. This test fails when a setting is added/removed on one side only.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nemoclaw_reef.config import NEW_ENV_PREFIX, Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


def test_env_example_mirrors_settings() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    documented = set(re.findall(rf"{NEW_ENV_PREFIX}[A-Z0-9_]+", text))
    expected = {f"{NEW_ENV_PREFIX}{name.upper()}" for name in Settings.model_fields}

    missing = expected - documented
    stale = documented - expected
    assert not missing, f".env.example is missing settings: {sorted(missing)}"
    assert not stale, f".env.example documents unknown settings: {sorted(stale)}"
