"""Factory reset for sandbox policies.

Approved and rejected OpenShell network rules live in gateway state, not in
this app; the only way to erase that history — so previously decided
endpoints re-surface as fresh pending recommendations — is to rebuild the
sandbox from its baseline. This module owns that flow: clear pending rules,
rebuild, verify, and broadcast progress over the WebSocket.

The in-flight registry is in-memory: a backend restart mid-rebuild loses the
finished event, and the rebuild subprocess dies with the backend. Clients
recover via the ``policy_reset_in_progress`` flag on ``GET /sandboxes``
(false again after restart) — a stuck sandbox is fixed by re-running the
factory reset, which is safely re-runnable.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from nemoclaw_reef.integrations.nemoclaw_cli import (
    clear_pending_network_rules,
    get_network_rules,
    get_policy_presets,
    rebuild_nemoclaw_sandbox,
)

logger = logging.getLogger(__name__)

_policy_resets_in_flight: dict[str, str] = {}


def policy_reset_in_progress(sandbox_name: str) -> bool:
    return sandbox_name in _policy_resets_in_flight


def try_claim_policy_reset(sandbox_name: str) -> bool:
    """Atomically claim the in-flight slot (single-threaded event loop).

    Callers that schedule ``factory_reset_sandbox_policies`` as a background
    task claim first so a second request 409s before the task even starts.
    """
    if sandbox_name in _policy_resets_in_flight:
        return False
    _policy_resets_in_flight[sandbox_name] = datetime.now().isoformat()
    return True


def release_policy_reset(sandbox_name: str) -> None:
    """Release a claim taken with try_claim_policy_reset without running."""
    _policy_resets_in_flight.pop(sandbox_name, None)


def _active_run_blocks(sandbox_name: str) -> bool:
    """True when an app-launched run is active in the sandbox right now.

    Re-checked immediately before each rebuild: in a bulk factory reset a
    queued sandbox waits minutes for its turn, and rebuilding a container
    with a live run inside would destroy that run without explanation.
    """
    try:
        from nemoclaw_reef.infra.app_state import app_state

        orch = app_state.orchestrator
        if orch is None:
            return False
        status = orch.get_sandbox_run_statuses().get(sandbox_name)
        return bool(status and status.get("running"))
    except Exception:
        logger.exception("Could not check run status for %s", sandbox_name)
        return False


async def _broadcast(broadcaster, payload: dict[str, Any]) -> None:
    if broadcaster is None:
        return
    try:
        await broadcaster.broadcast(payload)
    except Exception:
        logger.exception("Could not broadcast %s", payload.get("type"))


async def factory_reset_sandbox_policies(
    sandbox_name: str,
    *,
    broadcaster=None,
    rebuild_timeout_seconds: int = 900,
    claimed: bool = False,
) -> dict[str, Any]:
    """Clear pending rules, rebuild the sandbox, verify the rules are gone.

    Never raises; returns an aggregate result and always broadcasts a
    ``sandbox_policy_reset_finished`` event. Safe to re-run: rebuilding an
    already-fresh sandbox is a slow no-op. Pass ``claimed=True`` when the
    caller already holds the slot via ``try_claim_policy_reset``.
    """
    if not claimed and not try_claim_policy_reset(sandbox_name):
        return {
            "ok": False,
            "sandbox_name": sandbox_name,
            "error": "A policy factory reset is already in progress for this sandbox.",
        }

    steps: dict[str, Any] = {}
    result: dict[str, Any] = {
        "ok": False,
        "sandbox_name": sandbox_name,
        "steps": steps,
        "rule_counts": None,
        "presets": [],
        "error": None,
    }
    try:
        await _broadcast(broadcaster, {
            "type": "sandbox_policy_reset_started",
            "sandbox_name": sandbox_name,
            "timestamp": datetime.now().isoformat(),
        })

        # Pending recommendations are cheap to clear up front; the rebuild is
        # what erases approved/rejected history.
        try:
            steps["clear_pending"] = await clear_pending_network_rules(sandbox_name)
        except Exception as exc:
            logger.exception("clear_pending failed during factory reset of %s", sandbox_name)
            steps["clear_pending"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        if _active_run_blocks(sandbox_name):
            result["error"] = (
                "A run is active in this sandbox; stop it and re-run the factory reset."
            )
            return result

        await _broadcast(broadcaster, {
            "type": "sandbox_policy_reset_progress",
            "sandbox_name": sandbox_name,
            "phase": "rebuild",
            "message": "Rebuilding sandbox from baseline (may take minutes)…",
            "timestamp": datetime.now().isoformat(),
        })

        try:
            rebuild = await rebuild_nemoclaw_sandbox(
                sandbox_name, timeout_seconds=rebuild_timeout_seconds
            )
        except Exception as exc:  # never-raises contract; keep the bulk loop alive
            logger.exception("rebuild raised during factory reset of %s", sandbox_name)
            rebuild = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        steps["rebuild"] = rebuild
        if not rebuild.get("ok"):
            result["error"] = str(rebuild.get("error") or "Sandbox rebuild failed.")
            return result

        # Verify: rule history should be empty after a rebuild. If a pending
        # recommendation somehow survived, clear once more.
        try:
            rules = await get_network_rules(sandbox_name, status="all")
            steps["verify_rules"] = rules
            counts = rules.get("counts") if isinstance(rules, dict) else None
            result["rule_counts"] = counts
            if isinstance(counts, dict) and counts.get("pending"):
                steps["clear_pending_after_rebuild"] = await clear_pending_network_rules(
                    sandbox_name
                )
        except Exception as exc:
            logger.exception("rule verification failed after rebuild of %s", sandbox_name)
            steps["verify_rules"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        # Snapshot presets so the UI can show what the baseline re-applied.
        # get_policy_presets returns them under the "policies" key.
        try:
            presets = await get_policy_presets(sandbox_name)
            result["presets"] = presets.get("policies", []) if isinstance(presets, dict) else []
        except Exception:
            logger.exception("preset snapshot failed after rebuild of %s", sandbox_name)

        result["ok"] = True
        return result
    finally:
        _policy_resets_in_flight.pop(sandbox_name, None)
        await _broadcast(broadcaster, {
            "type": "sandbox_policy_reset_finished",
            "sandbox_name": sandbox_name,
            "ok": bool(result.get("ok")),
            "error": result.get("error"),
            "rule_counts": result.get("rule_counts"),
            "presets": result.get("presets"),
            "timestamp": datetime.now().isoformat(),
        })


async def factory_reset_all(
    sandbox_names: list[str],
    *,
    broadcaster=None,
    rebuild_timeout_seconds: int = 900,
    claimed: bool = False,
) -> list[dict[str, Any]]:
    """Factory-reset several sandboxes, sequentially — rebuilds are heavy.

    Pass ``claimed=True`` when the caller already claimed every name via
    ``try_claim_policy_reset``. Ends with a ``factory_reset_finished``
    broadcast summarizing all results.
    """
    results: list[dict[str, Any]] = []
    for name in sandbox_names:
        results.append(
            await factory_reset_sandbox_policies(
                name,
                broadcaster=broadcaster,
                rebuild_timeout_seconds=rebuild_timeout_seconds,
                claimed=claimed,
            )
        )
    await _broadcast(broadcaster, {
        "type": "factory_reset_finished",
        "ok": all(r.get("ok") for r in results),
        "results": [
            {
                "sandbox_name": r.get("sandbox_name"),
                "ok": r.get("ok"),
                "error": r.get("error"),
            }
            for r in results
        ],
        "timestamp": datetime.now().isoformat(),
    })
    return results
