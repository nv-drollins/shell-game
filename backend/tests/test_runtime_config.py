from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nemoclaw_reef.agents.orchestrator import Orchestrator
from nemoclaw_reef.config import settings


class _IdleChatProbe:
    def __init__(self) -> None:
        self.called = False

    async def tick(self, *, enabled: bool, forced_topic: str | None) -> None:
        self.called = True


class _NoActiveSandboxes:
    def active_sandbox_names(self) -> set[str]:
        return set()


def test_unknown_env_entries_do_not_crash_settings(tmp_path) -> None:
    """A stale or unrelated entry in .env must be ignored, not fatal."""
    (tmp_path / ".env").write_text(
        "SOME_UNRELATED_TOOL_TOKEN=abc\n"
        "NEMOCLAW_REEF_RETIRED_SETTING=1\n"
        "NEMOCLAW_REEF_TICK_INTERVAL=9.5\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("NEMOCLAW_REEF_")}
    code = (
        "from nemoclaw_reef.config import Settings; "
        "print(Settings(_env_file='.env').tick_interval)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(tmp_path),
        env={**env, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        text=True,
        capture_output=True,
        check=True,
    )

    assert result.stdout.strip() == "9.5"


def test_autonomy_toggle_skips_idle_chat(monkeypatch) -> None:
    idle_chat = _IdleChatProbe()
    fake = SimpleNamespace(
        sandboxes=_NoActiveSandboxes(),
        _idle_chat=idle_chat,
        water_cooler_enabled=True,
        water_cooler_topic=None,
    )

    monkeypatch.setattr(settings, "autonomy_enabled", False)
    asyncio.run(Orchestrator._inject_idle_behavior(fake))

    assert idle_chat.called is False


def test_idle_chat_runs_when_autonomy_enabled(monkeypatch) -> None:
    idle_chat = _IdleChatProbe()
    fake = SimpleNamespace(
        sandboxes=_NoActiveSandboxes(),
        _idle_chat=idle_chat,
        water_cooler_enabled=True,
        water_cooler_topic="policy review",
    )

    monkeypatch.setattr(settings, "autonomy_enabled", True)
    asyncio.run(Orchestrator._inject_idle_behavior(fake))

    assert idle_chat.called is True


def test_agent_user_prompt_includes_todays_date() -> None:
    from datetime import datetime
    from typing import Any
    from nemoclaw_reef.agents.base import Agent
    from nemoclaw_reef.agents.roles import ALL_ROLES

    fake: Any = SimpleNamespace()
    agent = Agent(ALL_ROLES[0], llm_client=fake, memory=fake)
    prompt = agent._build_user_prompt({}, "", [], [])
    expected = f"- Today's date: {datetime.now().strftime('%B %d, %Y')}"
    assert expected in prompt
