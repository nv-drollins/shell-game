from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nemoclaw_reef.integrations import nemoclaw
from nemoclaw_reef.integrations.process import CapturedRun
from nemoclaw_reef.integrations.nemoclaw_cli import (
    _parse_network_rule_list,
    _parse_policy_list,
    _redact_sensitive,
)
from nemoclaw_reef.integrations.hermes_cli import (
    format_hermes_message,
    looks_like_stalled_turn,
    profile_id_for,
    provider_block,
)


def test_profile_ids_are_valid_hermes_profile_names() -> None:
    assert profile_id_for("snips-code") == "snips-code"
    assert profile_id_for("Captain Claw Lead") == "captain-claw-lead"
    assert profile_id_for("--weird__") == "weird"
    assert len(profile_id_for("x" * 200)) == 64


def test_provider_block_normalizes_v1_and_carries_template_kwargs() -> None:
    block = provider_block(
        name="reef-nemotron",
        base_url="http://10.0.0.2:8000",
        model="nemotron-3.5-lightning",
        chat_template_kwargs={"enable_thinking": False},
    )
    assert block["api"] == "http://10.0.0.2:8000/v1"
    assert block["default_model"] == "nemotron-3.5-lightning"
    assert block["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert provider_block(name="p", base_url="https://inference.local/v1/", model="m")["api"] == (
        "https://inference.local/v1"
    )


def test_hermes_message_is_single_line_and_carries_relay_context() -> None:
    msg = format_hermes_message(
        "Write fib.py\nand run it",
        profile_id="snips-code",
        sandbox_name="shell-snips",
        working_dir="/sandbox/runs/r1/snips-code",
        display_name="Snips",
        role_label="coder",
        prior_turns=[{"name": "Clawdia", "role": "researcher", "output": "3 facts"}],
    )
    assert "\n" not in msg
    assert "Snips" in msg and "/sandbox/runs/r1/snips-code" in msg
    assert "Clawdia (researcher)" in msg and "3 facts" in msg
    assert msg.endswith("Write fib.py and run it")


def test_stall_detection_nudges_only_real_stalls() -> None:
    ok = {"success": True, "session_id": "s", "output": "Done. Output: 0 1 1 2 3"}
    stalled = {"success": True, "session_id": "s", "output": "Let me create the file now:"}
    empty = {"success": False, "session_id": "s", "failure_kind": "hermes_failed",
             "output": "Hermes ended the turn without a final answer."}
    denied = {"success": False, "session_id": "s", "failure_kind": "policy_denied",
              "output": "HTTP 403 policy_denied"}
    no_session = {"success": True, "output": ""}
    assert not looks_like_stalled_turn(ok)
    assert looks_like_stalled_turn(stalled)
    assert looks_like_stalled_turn(empty)
    assert not looks_like_stalled_turn(denied)
    assert not looks_like_stalled_turn(no_session)


def test_policy_list_parser_handles_enabled_and_disabled() -> None:
    policies = _parse_policy_list(
        "● brave — Brave Search API access\n"
        "○ github - GitHub CLI access\n"
        "not a policy line\n"
    )

    assert policies == [
        {"name": "brave", "description": "Brave Search API access", "enabled": True, "source": None},
        {"name": "github", "description": "GitHub CLI access", "enabled": False, "source": None},
    ]


def test_policy_list_parser_strips_origin_annotations() -> None:
    """nemoclaw >= ~0.0.7x annotates names, e.g. 'brave [from balanced tier]'."""
    policies = _parse_policy_list(
        "● brave [from balanced tier] — Brave Search API access\n"
        "● local-inference [user-added] — Host model route\n"
        "○ github — GitHub CLI access\n"
    )

    assert [(p["name"], p["enabled"], p["source"]) for p in policies] == [
        ("brave", True, "from balanced tier"),
        ("local-inference", True, "user-added"),
        ("github", False, None),
    ]


def test_approval_snapshot_redacts_sensitive_fields() -> None:
    redacted = _redact_sensitive(
        {
            "socket": {"path": "/tmp/openclaw.sock", "token": "secret-token"},
            "defaults": {"api_key": "secret-key", "ask": "off"},
        }
    )

    assert redacted["socket"]["path"] == "/tmp/openclaw.sock"
    assert redacted["socket"]["token"] == "<redacted>"
    assert redacted["defaults"]["api_key"] == "<redacted>"
    assert redacted["defaults"]["ask"] == "off"


def test_network_rule_parser_handles_ansi_pending_approved_rejected() -> None:
    parsed = _parse_network_rule_list(
        "\x1b[1m\x1b[36mNetwork Rules:\x1b[39m\x1b[0m  (version 7, 3 chunks)\n\n"
        "  \x1b[2mChunk:\x1b[0m pending-id\n"
        "  \x1b[2mStatus:\x1b[0m \x1b[33mpending\x1b[39m\n"
        "  \x1b[2mRule:\x1b[0m allow_example_com_443\n"
        "  \x1b[2mBinary:\x1b[0m /usr/local/bin/node\n"
        "  \x1b[2mConfidence:\x1b[0m 65%\n"
        "  \x1b[2mRationale:\x1b[0m Allow node to connect to example.com:443 (HTTPS).\n"
        "  \x1b[2mEndpoints:\x1b[0m example.com:443 [L4]\n"
        "  \x1b[2mBinaries:\x1b[0m /usr/local/bin/node\n"
        "  \x1b[2mHits:\x1b[0m 2 (first seen 2026-05-29 02:52:18, last seen 2026-05-29 05:20:38)\n\n"
        "  Chunk: approved-id\n"
        "  Status: approved\n"
        "  Rule: allow_api_example_com_443\n"
        "  Binary: /usr/bin/python3\n"
        "  Confidence: 80%\n"
        "  Endpoints: api.example.com:443 [L4]\n"
        "  Hits: 1\n\n"
        "  Chunk: rejected-id\n"
        "  Status: rejected\n"
        "  Rule: allow_bad_example_com_443\n"
        "  Binary: /usr/bin/curl\n"
        "  Endpoints: bad.example.com:443 [L4]\n"
        "  Hits: 3\n",
        sandbox_name="demo",
    )

    assert parsed["version"] == 7
    assert parsed["expected_count"] == 3
    assert parsed["counts"] == {"pending": 1, "approved": 1, "rejected": 1}
    assert [rule["id"] for rule in parsed["rules"]] == [
        "pending-id",
        "approved-id",
        "rejected-id",
    ]
    pending = parsed["rules"][0]
    assert pending["status"] == "pending"
    assert pending["rule_name"] == "allow_example_com_443"
    assert pending["confidence"] == 65
    assert pending["endpoints"] == ["example.com:443 [L4]"]
    assert pending["hit_count"] == 2
    assert pending["first_seen"] == "2026-05-29 02:52:18"
    assert pending["last_seen"] == "2026-05-29 05:20:38"


def test_network_rule_parser_handles_no_rules() -> None:
    parsed = _parse_network_rule_list("Network Rules: (version 2, 0 chunks)\n\nNo rules.\n")

    assert parsed["version"] == 2
    assert parsed["expected_count"] == 0
    assert parsed["rules"] == []
    assert parsed["counts"] == {"pending": 0, "approved": 0, "rejected": 0}


def test_get_network_rules_builds_status_command(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run_capture(*cmd: str, timeout_seconds: float, cwd: str | None = None) -> CapturedRun:
        calls.append(cmd)
        return CapturedRun(
            returncode=0,
            stdout="Network Rules: (version 1, 0 chunks)\n",
            stderr="",
            timed_out=False,
        )

    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(nemoclaw, "run_capture", fake_run_capture)

    result = asyncio.run(nemoclaw.get_network_rules("demo-sandbox", status="pending"))

    assert result["error"] is None
    assert calls == [("/bin/openshell", "rule", "get", "--status", "pending", "demo-sandbox")]


def test_network_rule_decision_rejects_unsafe_ids(monkeypatch) -> None:
    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")

    result = asyncio.run(
        nemoclaw.decide_network_rule(
            "demo-sandbox",
            "bad;id",
            decision="approve",
        )
    )

    assert result["ok"] is False
    assert result["error"] == "Invalid network rule chunk id"


def test_network_rule_actions_build_expected_commands(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run_capture(*cmd: str, timeout_seconds: float, cwd: str | None = None) -> CapturedRun:
        calls.append(cmd)
        return CapturedRun(returncode=0, stdout="OK", stderr="", timed_out=False)

    monkeypatch.setattr(nemoclaw, "_which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(nemoclaw, "run_capture", fake_run_capture)

    asyncio.run(nemoclaw.decide_network_rule("demo-sandbox", "abc-123", decision="reject"))
    asyncio.run(nemoclaw.approve_all_network_rules("demo-sandbox", include_security_flagged=True))
    asyncio.run(nemoclaw.clear_pending_network_rules("demo-sandbox"))

    assert calls == [
        ("/bin/openshell", "rule", "reject", "demo-sandbox", "--chunk-id", "abc-123"),
        ("/bin/openshell", "rule", "approve-all", "demo-sandbox", "--include-security-flagged"),
        ("/bin/openshell", "rule", "clear", "demo-sandbox"),
    ]
