"""State endpoints + root liveness + file upload + demo cleanup.

The router is mounted at the application root with no prefix.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, UploadFile

from nemoclaw_reef.claw_config import CLAW_IDENTITIES, SANDBOX_WORKSPACES, SandboxWorkspace
from nemoclaw_reef.config import settings
from nemoclaw_reef.infra.app_state import app_state
from nemoclaw_reef.models import ResetRequest
from nemoclaw_reef.services import reset_service
from nemoclaw_reef.state.layout import ROOM_POSITIONS, ROOMS
from nemoclaw_reef.integrations.nemoclaw_cli import (
    clear_pending_network_rules,
    clear_sandbox_state,
    get_nemoclaw_status,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/")
async def root_liveness() -> dict[str, object]:
    """Cheap liveness probe — proves the FastAPI process is up."""

    orch = app_state.orchestrator
    return {
        "status": "ok",
        "service": "nemoclaw-reef",
        "simulation_running": orch.running if orch else False,
    }


@router.get("/state")
async def get_state() -> dict[str, object]:
    """Full reef snapshot — agents, current_query, bulletin, whiteboard."""

    return app_state.require_reef_state().to_dict()


@router.get("/whiteboard")
async def get_whiteboard() -> dict[str, object]:
    return {"entries": app_state.require_reef_state().whiteboard}


@router.get("/layout")
async def get_layout() -> dict[str, object]:
    return {
        "rooms": ROOMS,
        "room_positions": {
            name: {"x": pos[0], "y": pos[1]}
            for name, pos in ROOM_POSITIONS.items()
        },
    }


@router.get("/history")
async def get_history() -> dict[str, object]:
    reef = app_state.reef_state
    store = reef.get_store() if reef else None
    if not store:
        return {"deliverables": []}
    return {"deliverables": await store.get_deliverables(limit=20)}


@router.get("/agents")
async def get_agents() -> dict[str, object]:
    return {"agents": [a.to_info() for a in app_state.require_orchestrator().agents]}


@router.post("/reset")
async def reset(
    req: ResetRequest | None = None,
    background_tasks: BackgroundTasks = None,  # type: ignore[assignment]
) -> dict[str, object]:
    """The one reset endpoint. Tiers nest — see ResetRequest.

    Partial failure returns HTTP 200 with ``ok: false`` and the per-step
    errors: the reset did as much as it could, which is the honest contract
    for a cleanup operation. Only invalid input is a 4xx.

    Live NemoClaw/OpenShell sandboxes are never destroyed. ``factory`` scope
    rebuilds them in the background (sequentially — rebuilds are heavy),
    which erases OpenShell network-rule history so previously decided
    endpoints re-surface as fresh pending recommendations.
    """

    body = req or ResetRequest()
    scope = body.scope

    orch = app_state.require_orchestrator()
    reef = app_state.require_reef_state()
    store = reef.get_store()
    broadcaster = app_state.broadcaster

    results: dict[str, object] = {"scope": scope}
    errors: list[str] = []
    live_targets: list[str] = []

    await orch.reset_simulation(reason=f"{scope}_reset")

    if scope in {"booth", "factory"}:
        results.update({
            "deleted_agents": [],
            "sandbox_clears": [],
            "pending_rule_clears": [],
            "removed_dynamic_sandboxes": 0,
            "cleared_display_names": 0,
            "cleared_saved_agents": 0,
        })
        # Captured BEFORE the dynamic-registry wipe below — the factory
        # rebuild list must include user-created sandboxes too.
        workspaces_to_clear = await _cleanup_workspace_targets(store)
        live_names = await _live_sandbox_names()
        live_targets = [w.name for w in workspaces_to_clear if w.name in live_names]

        if body.clear_sandbox_files and live_targets:
            clear_results = await asyncio.gather(
                *(clear_sandbox_state(name, timeout_seconds=60) for name in live_targets),
                return_exceptions=True,
            )
            results["sandbox_clears"] = [_result_or_error(r) for r in clear_results]

        # Rebuilds also clear pending rules, but a sandbox can be excluded
        # from the rebuild list (already mid-reset), so clear here regardless.
        if body.clear_pending_rules and live_targets:
            rule_results = await asyncio.gather(
                *(clear_pending_network_rules(name) for name in live_targets),
                return_exceptions=True,
            )
            results["pending_rule_clears"] = [_result_or_error(r) for r in rule_results]

        if body.delete_visitor_agents:
            starter_names = set(CLAW_IDENTITIES)
            for agent in list(orch.agents):
                if agent.name in starter_names:
                    continue
                try:
                    removed = await orch.remove_lobster(agent.name)
                except RuntimeError as exc:
                    errors.append(f"delete {agent.name}: {exc}")
                    continue
                if removed:
                    results["deleted_agents"].append(agent.name)
            if store:
                results["cleared_saved_agents"] = await store.clear_visitor_agents()

        if body.reset_to_default_sandboxes and store:
            results["removed_dynamic_sandboxes"] = await store.clear_user_sandbox_workspaces()
            results["cleared_display_names"] = await store.clear_display_overrides()
            orch.sandboxes.sync_sandbox_workspaces(list(SANDBOX_WORKSPACES))

        for key in ("sandbox_clears", "pending_rule_clears"):
            for step in results.get(key) or []:
                if isinstance(step, dict) and not step.get("ok", True):
                    errors.append(f"{key}: {step.get('error') or 'failed'}")

    factory_reset: dict[str, object] | None = None
    if scope == "factory":
        # Claim every target synchronously so a second factory request 409s
        # per sandbox and GET /sandboxes reports the whole queue as busy,
        # not just the sandbox currently rebuilding.
        targets = [
            name for name in live_targets if reset_service.try_claim_policy_reset(name)
        ]
        if targets and background_tasks is not None:
            background_tasks.add_task(
                reset_service.factory_reset_all,
                targets,
                broadcaster=broadcaster,
                claimed=True,
            )
        elif targets:
            for name in targets:
                reset_service.release_policy_reset(name)
            targets = []
        factory_reset = {"status": "started" if targets else "skipped", "sandboxes": targets}

    ok = not errors
    if broadcaster:
        await broadcaster.broadcast({
            "type": "sandbox_team_updated",
            "sandbox_name": None,
            "assignments": {},
            "timestamp": datetime.now().isoformat(),
        })
        await broadcaster.broadcast({
            "type": "reset_finished",
            "scope": scope,
            "ok": ok,
            "results": results,
            "errors": errors,
            "timestamp": datetime.now().isoformat(),
        })
        await broadcaster.broadcast({
            "type": "full_state",
            "agents": [a.to_info() for a in orch.agents],
            "office": reef.to_dict(),
            "sandbox_assignments": orch.get_sandbox_assignments(),
            "speech_language": reef.speech_language,
            "timestamp": datetime.now().isoformat(),
        })

    return {
        "status": "ok",
        "ok": ok,
        "scope": scope,
        "results": results,
        "errors": errors,
        "factory_reset": factory_reset,
    }


async def _cleanup_workspace_targets(store) -> list[SandboxWorkspace]:
    workspaces = list(SANDBOX_WORKSPACES)
    if not store:
        return workspaces
    try:
        rows = await store.list_sandbox_workspaces()
    except Exception:
        logger.exception("Could not load dynamic workspaces for cleanup")
        return workspaces
    seen = {workspace.name for workspace in workspaces}
    for row in rows:
        name = str(row.get("sandbox_name") or "").strip()
        display_name = str(row.get("display_name") or name).strip() or name
        home_room = str(row.get("home_room") or f"sandbox_cleanup_{len(workspaces)}").strip()
        if not name or name in seen:
            continue
        workspaces.append(SandboxWorkspace(name, home_room, display_name, source=str(row.get("source") or "user")))
        seen.add(name)
    return workspaces


async def _live_sandbox_names() -> set[str]:
    try:
        status = await get_nemoclaw_status()
    except Exception:
        logger.exception("Could not load live sandbox names for cleanup")
        return set()
    names: set[str] = set()
    for sandbox in status.get("sandboxes", []):
        if isinstance(sandbox, dict) and isinstance(sandbox.get("name"), str):
            names.add(sandbox["name"])
    return names


def _result_or_error(result: object) -> object:
    if isinstance(result, Exception):
        return {"ok": False, "error": f"{type(result).__name__}: {result}"}
    return result


@router.post("/upload")
async def upload_file(file: UploadFile) -> dict[str, object]:
    """Save an uploaded file and expose it to agents via the file_reader tool."""

    upload_dir = settings.upload_dir
    os.makedirs(upload_dir, exist_ok=True)

    safe_name = os.path.basename(file.filename or "uploaded_file")
    dest = os.path.join(upload_dir, safe_name)
    content = await file.read()
    with open(dest, "wb") as f:
        f.write(content)

    if upload_dir not in settings.allowed_file_paths:
        settings.allowed_file_paths.append(upload_dir)

    logger.info("File uploaded: %s (%d bytes)", dest, len(content))
    return {"path": dest, "name": safe_name, "size": len(content)}
