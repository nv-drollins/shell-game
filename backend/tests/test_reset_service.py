from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nemoclaw_reef.integrations import nemoclaw
from nemoclaw_reef.integrations.process import CapturedRun
from nemoclaw_reef.services import reset_service


class _RecordingBroadcaster:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def broadcast(self, payload: dict) -> None:
        self.events.append(payload)


def _ok_run(stdout: str = "done") -> CapturedRun:
    return CapturedRun(returncode=0, stdout=stdout, stderr="", timed_out=False)


# ---------------------------------------------------------------------------
# rebuild_nemoclaw_sandbox
# ---------------------------------------------------------------------------


def test_rebuild_builds_expected_command(monkeypatch) -> None:
    commands: list[tuple] = []

    async def fake_run_capture(*args, **kwargs):
        commands.append(args)
        return _ok_run()

    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(nemoclaw, "run_capture", fake_run_capture)

    result = asyncio.run(nemoclaw.rebuild_nemoclaw_sandbox("demo-sandbox"))

    assert commands == [("/bin/nemoclaw", "demo-sandbox", "rebuild", "--yes")]
    assert result["ok"] is True


def test_rebuild_reports_timeout_and_failure(monkeypatch) -> None:
    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")

    async def timed_out_run(*args, **kwargs):
        return CapturedRun(returncode=1, stdout="", stderr="", timed_out=True)

    monkeypatch.setattr(nemoclaw, "run_capture", timed_out_run)
    result = asyncio.run(nemoclaw.rebuild_nemoclaw_sandbox("demo-sandbox"))
    assert result["ok"] is False
    assert result["timed_out"] is True

    async def failed_run(*args, **kwargs):
        return CapturedRun(returncode=2, stdout="boom", stderr="", timed_out=False)

    monkeypatch.setattr(nemoclaw, "run_capture", failed_run)
    result = asyncio.run(nemoclaw.rebuild_nemoclaw_sandbox("demo-sandbox"))
    assert result["ok"] is False
    assert "boom" in result["error"]


def test_rebuild_rejects_unsafe_names_without_spawning(monkeypatch) -> None:
    async def exploding_run(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("run_capture must not be called for unsafe names")

    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(nemoclaw, "run_capture", exploding_run)

    result = asyncio.run(nemoclaw.rebuild_nemoclaw_sandbox("bad name; rm -rf /"))
    assert result["ok"] is False


def test_web_search_provider_is_not_applicable_to_hermes(monkeypatch) -> None:
    """Hermes sandboxes have no OpenClaw web_search provider: never rebuild."""
    rebuilds: list[str] = []

    async def fake_rebuild(sandbox_name, *, timeout_seconds=900):  # pragma: no cover
        rebuilds.append(sandbox_name)
        return {"ok": True}

    monkeypatch.setattr(nemoclaw, "rebuild_nemoclaw_sandbox", fake_rebuild)
    result = asyncio.run(
        nemoclaw.set_web_search_provider("demo-sandbox", provider="duckduckgo", rebuild_sandbox=True)
    )
    assert rebuilds == []
    assert result["ok"] is False
    assert "Hermes" in result["error"]


def test_onboard_creates_hermes_sandbox(monkeypatch) -> None:
    """Every reef sandbox is onboarded with the Hermes agent runtime."""
    calls: list[tuple[tuple, dict]] = []

    async def fake_run_capture(*args, **kwargs):
        calls.append((args, kwargs))
        return _ok_run()

    async def fake_route(_cmd):
        return {}

    async def ok(*_a, **_k):
        return {"ok": True}

    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(nemoclaw, "run_capture", fake_run_capture)
    monkeypatch.setattr(nemoclaw, "_get_active_inference_route", fake_route)
    monkeypatch.setattr(nemoclaw, "set_policy_preset", ok)
    monkeypatch.setattr(nemoclaw, "set_gateway_inference", ok)
    monkeypatch.setattr(nemoclaw, "ensure_compatible_endpoint_provider", ok)
    monkeypatch.delenv("NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG", raising=False)

    result = asyncio.run(nemoclaw.create_nemoclaw_sandbox("shell-snips"))
    assert result["ok"] is True
    args, kwargs = calls[0]
    assert args[:2] == ("/bin/nemoclaw", "onboard")
    assert "--agent" in args and args[args.index("--agent") + 1] == "hermes"
    assert kwargs["env"]["NEMOCLAW_AGENT"] == "hermes"


def test_gateway_inference_set_is_gateway_level(monkeypatch) -> None:
    """The gateway route is shared by all sandboxes — no --sandbox flag."""
    commands: list[tuple] = []

    async def fake_run_capture(*args, **kwargs):
        commands.append(args)
        return _ok_run()

    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(nemoclaw, "run_capture", fake_run_capture)

    result = asyncio.run(nemoclaw.set_gateway_inference("qwen3.6-27b-mtp"))

    assert commands == [(
        "/bin/openshell", "inference", "set",
        "--provider", "compatible-endpoint",
        "--model", "qwen3.6-27b-mtp",
        "--no-verify",
    )]
    assert result["ok"] is True


# ---------------------------------------------------------------------------
# factory_reset_sandbox_policies
# ---------------------------------------------------------------------------


def _patch_happy_path(monkeypatch, calls: list[str], *, pending_after_rebuild: int = 0):
    async def fake_clear(sandbox_name, **kwargs):
        calls.append("clear_pending")
        return {"ok": True}

    async def fake_rebuild(sandbox_name, *, timeout_seconds=900):
        calls.append("rebuild")
        return {"ok": True, "timed_out": False, "output": "", "error": None}

    async def fake_rules(sandbox_name, *, status="all", **kwargs):
        calls.append("get_rules")
        return {
            "ok": True,
            "rules": [],
            "counts": {"pending": pending_after_rebuild, "approved": 0, "rejected": 0},
        }

    async def fake_presets(sandbox_name, **kwargs):
        calls.append("get_presets")
        # get_policy_presets returns the list under "policies".
        return {"ok": True, "policies": [{"name": "local-inference", "enabled": True}]}

    monkeypatch.setattr(reset_service, "clear_pending_network_rules", fake_clear)
    monkeypatch.setattr(reset_service, "rebuild_nemoclaw_sandbox", fake_rebuild)
    monkeypatch.setattr(reset_service, "get_network_rules", fake_rules)
    monkeypatch.setattr(reset_service, "get_policy_presets", fake_presets)


def test_factory_reset_happy_path(monkeypatch) -> None:
    calls: list[str] = []
    _patch_happy_path(monkeypatch, calls)
    broadcaster = _RecordingBroadcaster()

    result = asyncio.run(
        reset_service.factory_reset_sandbox_policies("demo-sandbox", broadcaster=broadcaster)
    )

    assert result["ok"] is True
    assert calls == ["clear_pending", "rebuild", "get_rules", "get_presets"]
    assert result["rule_counts"] == {"pending": 0, "approved": 0, "rejected": 0}
    assert result["presets"] == [{"name": "local-inference", "enabled": True}]
    event_types = [event["type"] for event in broadcaster.events]
    assert event_types == [
        "sandbox_policy_reset_started",
        "sandbox_policy_reset_progress",
        "sandbox_policy_reset_finished",
    ]
    assert broadcaster.events[-1]["ok"] is True
    assert reset_service.policy_reset_in_progress("demo-sandbox") is False


def test_factory_reset_rebuild_failure(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_clear(sandbox_name, **kwargs):
        calls.append("clear_pending")
        return {"ok": True}

    async def failing_rebuild(sandbox_name, *, timeout_seconds=900):
        calls.append("rebuild")
        return {"ok": False, "timed_out": False, "output": "kaboom", "error": "kaboom"}

    monkeypatch.setattr(reset_service, "clear_pending_network_rules", fake_clear)
    monkeypatch.setattr(reset_service, "rebuild_nemoclaw_sandbox", failing_rebuild)
    broadcaster = _RecordingBroadcaster()

    result = asyncio.run(
        reset_service.factory_reset_sandbox_policies("demo-sandbox", broadcaster=broadcaster)
    )

    assert result["ok"] is False
    assert result["error"] == "kaboom"
    assert calls == ["clear_pending", "rebuild"]
    assert broadcaster.events[-1]["type"] == "sandbox_policy_reset_finished"
    assert broadcaster.events[-1]["ok"] is False
    assert reset_service.policy_reset_in_progress("demo-sandbox") is False


def test_factory_reset_concurrent_guard(monkeypatch) -> None:
    async def exploding(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("no CLI work while another reset is in flight")

    monkeypatch.setattr(reset_service, "clear_pending_network_rules", exploding)
    monkeypatch.setattr(reset_service, "rebuild_nemoclaw_sandbox", exploding)

    assert reset_service.try_claim_policy_reset("demo-sandbox") is True
    try:
        result = asyncio.run(
            reset_service.factory_reset_sandbox_policies("demo-sandbox")
        )
        assert result["ok"] is False
        assert "already in progress" in result["error"]
        # The failed call must not release the original claim.
        assert reset_service.policy_reset_in_progress("demo-sandbox") is True
    finally:
        reset_service._policy_resets_in_flight.pop("demo-sandbox", None)


def test_factory_reset_reclears_surviving_pending_rules(monkeypatch) -> None:
    calls: list[str] = []
    _patch_happy_path(monkeypatch, calls, pending_after_rebuild=2)

    result = asyncio.run(reset_service.factory_reset_sandbox_policies("demo-sandbox"))

    assert result["ok"] is True
    assert calls == ["clear_pending", "rebuild", "get_rules", "clear_pending", "get_presets"]


def test_factory_reset_blocked_by_active_run(monkeypatch) -> None:
    calls: list[str] = []
    _patch_happy_path(monkeypatch, calls)
    monkeypatch.setattr(reset_service, "_active_run_blocks", lambda name: True)
    broadcaster = _RecordingBroadcaster()

    result = asyncio.run(
        reset_service.factory_reset_sandbox_policies("demo-sandbox", broadcaster=broadcaster)
    )

    assert result["ok"] is False
    assert "run is active" in result["error"]
    assert "rebuild" not in calls
    assert broadcaster.events[-1]["type"] == "sandbox_policy_reset_finished"
    assert reset_service.policy_reset_in_progress("demo-sandbox") is False


def test_factory_reset_all_passes_claims_through(monkeypatch) -> None:
    seen: list[tuple[str, bool]] = []

    async def fake_reset(sandbox_name, *, broadcaster=None, rebuild_timeout_seconds=900, claimed=False):
        seen.append((sandbox_name, claimed))
        return {"ok": True, "sandbox_name": sandbox_name, "error": None}

    monkeypatch.setattr(reset_service, "factory_reset_sandbox_policies", fake_reset)

    asyncio.run(reset_service.factory_reset_all(["a", "b"], claimed=True))

    assert seen == [("a", True), ("b", True)]


def test_factory_reset_all_is_sequential_and_summarizes(monkeypatch) -> None:
    order: list[str] = []

    async def fake_reset(sandbox_name, *, broadcaster=None, rebuild_timeout_seconds=900, claimed=False):
        order.append(f"start:{sandbox_name}")
        await asyncio.sleep(0)
        order.append(f"end:{sandbox_name}")
        return {"ok": sandbox_name != "bad", "sandbox_name": sandbox_name, "error": None}

    monkeypatch.setattr(reset_service, "factory_reset_sandbox_policies", fake_reset)
    broadcaster = _RecordingBroadcaster()

    results = asyncio.run(
        reset_service.factory_reset_all(["a", "bad", "c"], broadcaster=broadcaster)
    )

    assert order == ["start:a", "end:a", "start:bad", "end:bad", "start:c", "end:c"]
    assert [r["ok"] for r in results] == [True, False, True]
    final = broadcaster.events[-1]
    assert final["type"] == "factory_reset_finished"
    assert final["ok"] is False
    assert [r["sandbox_name"] for r in final["results"]] == ["a", "bad", "c"]
