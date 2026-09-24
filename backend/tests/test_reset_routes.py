from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest
from fastapi.testclient import TestClient

from nemoclaw_reef.infra.app_state import app_state
from nemoclaw_reef.main import app
from nemoclaw_reef.routes import sandboxes as sandboxes_route
from nemoclaw_reef.routes import state as state_route
from nemoclaw_reef.services import reset_service


class _FakeSandboxManager:
    def __init__(self) -> None:
        self.synced: list = []

    def sync_sandbox_workspaces(self, workspaces) -> None:
        self.synced.append(workspaces)


class _FakeOrchestrator:
    def __init__(self) -> None:
        self.agents: list = []
        self.reset_calls: list[str] = []
        self.run_statuses: dict[str, dict] = {}
        self.sandboxes = _FakeSandboxManager()

    async def reset_simulation(self, *, reason: str = "reset") -> None:
        self.reset_calls.append(reason)

    def get_sandbox_assignments(self) -> dict:
        return {}

    def get_sandbox_run_statuses(self) -> dict:
        return self.run_statuses

    async def remove_lobster(self, name: str) -> bool:
        return True


class _FakeReefState:
    speech_language = "en"

    def get_store(self):
        return None

    def to_dict(self) -> dict:
        return {}


class _RecordingBroadcaster:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def broadcast(self, payload: dict) -> None:
        self.events.append(payload)


@pytest.fixture()
def fake_app_state(monkeypatch):
    orch = _FakeOrchestrator()
    reef = _FakeReefState()
    broadcaster = _RecordingBroadcaster()
    monkeypatch.setattr(app_state, "orchestrator", orch)
    monkeypatch.setattr(app_state, "reef_state", reef)
    monkeypatch.setattr(app_state, "broadcaster", broadcaster)
    return orch, reef, broadcaster


@pytest.fixture()
def client() -> TestClient:
    # No context manager: lifespan must not run (fakes replace it).
    return TestClient(app)


def _patch_live_sandboxes(monkeypatch, names: list[str]) -> None:
    async def fake_status():
        return {"available": True, "sandboxes": [{"name": name} for name in names]}

    monkeypatch.setattr(state_route, "get_nemoclaw_status", fake_status)


def test_reset_session_scope_touches_nothing_on_host(client, fake_app_state, monkeypatch) -> None:
    orch, _, broadcaster = fake_app_state

    async def exploding(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("session reset must not touch sandboxes")

    monkeypatch.setattr(state_route, "clear_sandbox_state", exploding)
    monkeypatch.setattr(state_route, "clear_pending_network_rules", exploding)
    monkeypatch.setattr(state_route, "get_nemoclaw_status", exploding)

    response = client.post("/reset", json={"scope": "session"})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["scope"] == "session"
    assert orch.reset_calls == ["session_reset"]
    event_types = [event["type"] for event in broadcaster.events]
    assert "reset_finished" in event_types
    assert "full_state" in event_types


def test_reset_booth_clears_live_sandboxes_and_reports_failures(
    client, fake_app_state, monkeypatch
) -> None:
    _, _, _ = fake_app_state
    _patch_live_sandboxes(monkeypatch, ["nemoclaw-snips", "nemoclaw-pearl"])

    cleared: list[str] = []

    async def fake_clear_state(name, timeout_seconds=60):
        cleared.append(name)
        if name == "nemoclaw-pearl":
            return {"ok": False, "error": "wipe failed"}
        return {"ok": True}

    async def fake_clear_rules(name):
        return {"ok": True}

    monkeypatch.setattr(state_route, "clear_sandbox_state", fake_clear_state)
    monkeypatch.setattr(state_route, "clear_pending_network_rules", fake_clear_rules)

    response = client.post("/reset", json={"scope": "booth"})

    assert response.status_code == 200
    body = response.json()
    assert sorted(cleared) == ["nemoclaw-pearl", "nemoclaw-snips"]
    assert body["ok"] is False
    assert any("wipe failed" in error for error in body["errors"])


def test_reset_factory_schedules_background_rebuilds(client, fake_app_state, monkeypatch) -> None:
    _patch_live_sandboxes(monkeypatch, ["nemoclaw-snips"])

    async def fake_clear_state(name, timeout_seconds=60):
        return {"ok": True}

    async def fake_clear_rules(name):
        return {"ok": True}

    monkeypatch.setattr(state_route, "clear_sandbox_state", fake_clear_state)
    monkeypatch.setattr(state_route, "clear_pending_network_rules", fake_clear_rules)

    rebuilt: list[tuple[list[str], bool]] = []

    async def fake_factory_reset_all(names, *, broadcaster=None, rebuild_timeout_seconds=900, claimed=False):
        rebuilt.append((list(names), claimed))
        for name in names:
            reset_service.release_policy_reset(name)
        return []

    monkeypatch.setattr(reset_service, "factory_reset_all", fake_factory_reset_all)

    response = client.post("/reset", json={"scope": "factory"})

    assert response.status_code == 200
    body = response.json()
    assert body["factory_reset"]["status"] == "started"
    assert body["factory_reset"]["sandboxes"] == ["nemoclaw-snips"]
    # Factory scope still clears pending rules up front (a sandbox can be
    # excluded from the rebuild list, and the rebuild's own clear is later).
    assert body["results"]["pending_rule_clears"] == [{"ok": True}]
    # TestClient runs background tasks before returning control; the route
    # claims every target before scheduling.
    assert rebuilt == [(["nemoclaw-snips"], True)]
    assert reset_service.policy_reset_in_progress("nemoclaw-snips") is False


def test_reset_rejects_unknown_scope(client, fake_app_state) -> None:
    response = client.post("/reset", json={"scope": "everything"})
    assert response.status_code == 422


def test_factory_reset_endpoint_guards(client, fake_app_state, monkeypatch) -> None:
    orch, _, _ = fake_app_state

    async def fake_status():
        return {"available": True, "sandboxes": [{"name": "nemoclaw-snips"}]}

    monkeypatch.setattr(sandboxes_route, "get_nemoclaw_status", fake_status)

    started: list[str] = []

    async def fake_reset(name, *, broadcaster=None, claimed=False):
        started.append(name)
        reset_service._policy_resets_in_flight.pop(name, None)
        return {"ok": True}

    monkeypatch.setattr(reset_service, "factory_reset_sandbox_policies", fake_reset)

    # 409: active run.
    orch.run_statuses = {"nemoclaw-snips": {"running": True}}
    response = client.post("/sandboxes/nemoclaw-snips/policies/factory-reset")
    assert response.status_code == 409

    # 409: not live.
    orch.run_statuses = {}
    response = client.post("/sandboxes/nemoclaw-clawdia/policies/factory-reset")
    assert response.status_code == 409

    # 409: already in flight.
    assert reset_service.try_claim_policy_reset("nemoclaw-snips") is True
    try:
        response = client.post("/sandboxes/nemoclaw-snips/policies/factory-reset")
        assert response.status_code == 409
    finally:
        reset_service._policy_resets_in_flight.pop("nemoclaw-snips", None)

    # 200: started, background task ran with the claim held.
    response = client.post("/sandboxes/nemoclaw-snips/policies/factory-reset")
    assert response.status_code == 200
    assert response.json()["status"] == "started"
    assert started == ["nemoclaw-snips"]
