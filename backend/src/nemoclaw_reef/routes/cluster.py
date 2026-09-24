"""Cluster routes — model roster, per-agent model assignment, node telemetry."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from nemoclaw_reef.cluster import roster
from nemoclaw_reef.infra.app_state import app_state

logger = logging.getLogger(__name__)

router = APIRouter()


class AssignRequest(BaseModel):
    agent: str
    model_id: str | None = None


@router.get("/cluster")
async def get_cluster() -> dict[str, object]:
    return roster.public()


@router.get("/cluster/telemetry")
async def get_telemetry() -> dict[str, object]:
    return await roster.telemetry()


@router.post("/cluster/assign")
async def assign_model(req: AssignRequest) -> dict[str, object]:
    orch = app_state.require_orchestrator()
    agent = next((a for a in orch.agents if a.name == req.agent), None)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"No agent named {req.agent!r}")
    if app_state.llm is None:
        raise HTTPException(status_code=503, detail="LLM client not initialized")
    try:
        entry = roster.assign(agent, req.model_id or None, app_state.llm)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"No roster model {req.model_id!r}") from exc
    reef = app_state.reef_state
    if reef is not None and agent.name in reef.agent_states:
        reef.agent_states[agent.name]["model_id"] = entry.id if entry else None
    if app_state.broadcaster is not None:
        await app_state.broadcaster.broadcast({
            "type": "agent_model_changed",
            "agent": agent.name,
            "model_id": entry.id if entry else None,
        })
    logger.info("Assigned %s -> %s", agent.name, entry.id if entry else "default")
    return {"agent": agent.name, "model_id": entry.id if entry else None, "cluster": roster.public()}
