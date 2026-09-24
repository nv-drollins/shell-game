"""Shared mutable reef state visible to all agents."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Coroutine

from nemoclaw_reef.models import Action, ActionType, AgentState
from nemoclaw_reef.state.persistence import PersistentStore

logger = logging.getLogger(__name__)


def _fire_and_log(coro: Coroutine[Any, Any, Any], *, label: str) -> None:
    """Schedule a coroutine and log any exception it raises.

    The previous implementation called :func:`asyncio.ensure_future` with no
    done-callback, so a failed SQLite write would silently disappear into the
    void. We now attach a callback that surfaces the traceback via the module
    logger — same fire-and-forget semantics, but failures become visible.
    """

    task = asyncio.ensure_future(coro)

    def _on_done(t: asyncio.Task[Any]) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.exception("Background persistence failed: %s", label, exc_info=exc)

    task.add_done_callback(_on_done)


class ReefState:
    """Central store for everything that is happening in the reef."""

    def __init__(self, store: PersistentStore | None = None) -> None:
        self.bulletin_posts: list[dict[str, Any]] = []
        self.whiteboard: list[dict[str, Any]] = []
        self.current_query: str | None = None
        self.current_files: list[str] = []
        self.speech_language: str = "en"
        self.agent_states: dict[str, dict[str, Any]] = {}
        self._store = store

    def get_store(self) -> PersistentStore | None:
        """Public accessor for the persistent store. May be ``None`` when the
        in-memory state is constructed without persistence (e.g. tests)."""
        return self._store

    async def load_history(self) -> None:
        """Load persisted deliverables and bulletin posts from SQLite."""
        if not self._store:
            return
        # Load past deliverables into bulletin as archived entries
        deliverables = await self._store.get_deliverables(limit=50)
        for d in deliverables:
            self.bulletin_posts.append({
                "agent": d["agent"],
                "content": f"**Query:** {d['query']}\n\n{d['content']}",
                "category": "deliverable",
                "timestamp": d["timestamp"],
            })
        # Load past bulletin posts
        posts = await self._store.get_bulletin_posts(limit=50)
        for p in posts:
            self.bulletin_posts.append({
                "agent": p["agent"],
                "content": p["content"],
                "category": p.get("category", "finding"),
                "timestamp": p["timestamp"],
            })
        # Sort by timestamp
        self.bulletin_posts.sort(key=lambda x: x.get("timestamp", ""))

    # ------------------------------------------------------------------
    # Mutation helpers
    # ------------------------------------------------------------------

    def register_agent(
        self,
        name: str,
        role: str,
        location: str,
        position: tuple[int, int],
        metadata: dict[str, Any] | None = None,
        color: str | None = None,
        appearance: dict[str, str] | None = None,
        species: str = "lobster",
        runtime: str = "openclaw",
    ) -> None:
        self.agent_states[name] = {
            "role": role,
            "species": species,
            "runtime": runtime,
            "state": AgentState.idle.value,
            "location": location,
            "position": {"x": position[0], "y": position[1]},
            "current_task": None,
            # Per-lobster shell color (user-picked at build time). Kept on
            # reef_state so the /state REST snapshot carries it too,
            # otherwise a refreshReefState() call after spawn clobbers
            # the WS-delivered color back to null.
            "color": color,
            "appearance": appearance or {"headwear": "none", "eyewear": "none"},
            **(metadata or {}),
        }

    def update_agent_position(
        self, agent_name: str, location: str, position: tuple[int, int]
    ) -> None:
        """Update an agent's location and position (used by reef chat moves)."""
        info = self.agent_states.get(agent_name, {})
        info["location"] = location
        info["position"] = {"x": position[0], "y": position[1]}
        self.agent_states[agent_name] = info

    def update_from_action(
        self,
        agent_name: str,
        action: Action,
        *,
        new_location: str | None = None,
        new_position: tuple[int, int] | None = None,
    ) -> None:
        """Apply the side-effects of *action* to the shared state."""
        info = self.agent_states.get(agent_name, {})

        # Map action types to visible agent states
        state_map: dict[ActionType, AgentState] = {
            ActionType.research: AgentState.researching,
            ActionType.code: AgentState.coding,
            ActionType.think: AgentState.thinking,
            ActionType.speak: AgentState.collaborating,
            ActionType.announce: AgentState.presenting,
            ActionType.move_to: AgentState.walking,
            ActionType.idle: AgentState.idle,
            ActionType.read_file: AgentState.researching,
            ActionType.post_bulletin: AgentState.collaborating,
            ActionType.write_whiteboard: AgentState.collaborating,
        }
        info["state"] = state_map.get(action.type, AgentState.idle).value

        if new_location:
            info["location"] = new_location
        if new_position:
            info["position"] = {"x": new_position[0], "y": new_position[1]}

        ts = datetime.now().isoformat()

        if action.type == ActionType.post_bulletin:
            self.bulletin_posts.append({
                "agent": agent_name,
                "content": action.content,
                "category": "finding",
                "timestamp": ts,
            })
            # Persist
            if self._store:
                _fire_and_log(
                    self._store.save_bulletin_post(agent_name, action.content, "finding"),
                    label="save_bulletin_post",
                )

        if action.type == ActionType.write_whiteboard:
            self.whiteboard.append({
                "agent": agent_name,
                "content": action.content,
                "timestamp": ts,
            })
            # Also archive to bulletin board with the query
            query = self.current_query or "Unknown query"
            self.bulletin_posts.append({
                "agent": agent_name,
                "content": f"**Query:** {query}\n\n{action.content}",
                "category": "deliverable",
                "timestamp": ts,
            })
            # Persist
            if self._store:
                _fire_and_log(
                    self._store.save_deliverable(query, agent_name, action.content),
                    label="save_deliverable",
                )

        self.agent_states[agent_name] = info

    # ------------------------------------------------------------------
    # Read helpers
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_query": self.current_query,
            "current_files": self.current_files,
            "speech_language": self.speech_language,
            "agents": self.agent_states,
            "bulletin_posts": self.bulletin_posts[-50:],
            "whiteboard": self.whiteboard[-20:],
        }

