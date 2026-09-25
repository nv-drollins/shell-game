from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nemoclaw_reef.agents import base as agent_base
from nemoclaw_reef.models import Action, ActionType
from nemoclaw_reef.services.sandbox_manager import SandboxManager


def _make_manager() -> SandboxManager:
    async def broadcast(payload: dict) -> None:
        return None

    async def broadcast_full_state() -> None:
        return None

    agents = [SimpleNamespace(name="Snips"), SimpleNamespace(name="Pearl")]
    return SandboxManager(
        agents=agents,  # type: ignore[arg-type]
        reef_state=SimpleNamespace(agent_states={}),  # type: ignore[arg-type]
        broadcast=broadcast,
        broadcast_full_state=broadcast_full_state,
    )


def test_concurrent_submits_register_one_run(monkeypatch) -> None:
    manager = _make_manager()
    manager.assignments["demo-sandbox"] = ["Snips", "Pearl"]

    async def slow_snapshot(sandbox_name: str) -> list[str]:
        await asyncio.sleep(0.05)
        return []

    async def noop_execute(**kwargs) -> None:
        # Stay "running" long enough for the second submit to observe us.
        await asyncio.sleep(0.2)

    monkeypatch.setattr(manager, "_snapshot_active_policies", slow_snapshot)
    monkeypatch.setattr(manager, "_execute_team_task", noop_execute)

    async def submit_twice() -> tuple[str, str]:
        return await asyncio.gather(
            manager.run_team_task("demo-sandbox", "do the thing"),
            manager.run_team_task("demo-sandbox", "do the thing"),
        )

    first, second = asyncio.run(submit_twice())

    assert first == second
    assert len(manager._run_tasks) == 1


def test_unassigned_lobster_code_action_is_blocked(monkeypatch) -> None:
    async def exploding_run_agent_turn(*args, **kwargs):  # pragma: no cover
        raise AssertionError("run_agent_turn must not be called when unassigned")

    monkeypatch.setattr(agent_base, "run_agent_turn", exploding_run_agent_turn)

    agent = object.__new__(agent_base.Agent)
    agent.name = "Snips"
    agent.role = "coder"
    agent.sandbox_name = None
    agent.state = None
    agent._idle_ticks = 0
    agent.location = "war_room"

    result = asyncio.run(
        agent_base.Agent.execute(agent, Action(type=ActionType.code, content="build it"))
    )

    assert result["blocked"] is True
    assert result["code_result"] == {"success": False, "error": "not_assigned"}
    assert "not assigned" in result["message"]
