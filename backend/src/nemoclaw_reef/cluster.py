"""Cluster model roster — per-agent model routing across DGX Spark nodes.

Each reef agent can be pinned to a model from ``settings.model_roster``. The
roster entry says which node serves it and at which URL. Two things follow an
assignment:

1. The agent's in-reef LLM calls (think ticks, idle chat) use a dedicated
   ``LLMClient`` pointed at that endpoint.
2. Its Hermes profile inside the NemoClaw sandbox is pinned to the same
   model: the profile's ``config.yaml`` gets a ``providers.reef-<id>`` entry
   and ``model.provider: custom:reef-<id>`` (see integrations/hermes_cli.py).
   Remote (non-loopback) models also get a scoped OpenShell egress preset so
   the sandbox may reach exactly that host:port.

Entries with ``"sandbox": "inference"`` point the Hermes provider at the
gateway's managed ``https://inference.local/v1`` route (the head model).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from nemoclaw_reef.config import settings
from nemoclaw_reef.llm.client import ALLOWED_KINDS, KIND_OPENAI, LLMClient

logger = logging.getLogger(__name__)

_SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
_SAFE_SANDBOX = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_LOOPBACK = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
# Archetype role -> starter agent whose model pin a visitor clone inherits.
_ROLE_STARTER = {
    "researcher": "Clawdia", "analyst": "Shelldon", "critic": "Coraline",
    "planner": "Reefus", "writer": "Pearl", "coder": "Snips", "lead": "Captain Claw",
}


@dataclass(frozen=True)
class RosterEntry:
    id: str
    label: str
    node: str
    base_url: str
    model: str
    kind: str = KIND_OPENAI
    api_key: str = "dummy"
    # "inference" = use the sandbox gateway's managed route; "" = direct URL.
    sandbox: str = ""
    context_window: int = 131072
    color: str = ""
    nodes: tuple[str, ...] = ()

    @property
    def uses_gateway_route(self) -> bool:
        return self.sandbox == "inference"

    @property
    def host(self) -> str:
        return urlparse(self.base_url).hostname or ""

    @property
    def port(self) -> int:
        u = urlparse(self.base_url)
        return u.port or (443 if u.scheme == "https" else 80)

    @property
    def hermes_provider_name(self) -> str:
        return f"reef-{self.id}"

    @property
    def model_ref(self) -> str:
        return f"{self.hermes_provider_name}/{self.model}"

    @property
    def sandbox_base_url(self) -> str:
        """URL the sandbox (not the backend) uses to reach this model."""
        if self.uses_gateway_route:
            return "https://inference.local/v1"
        return self.base_url if self.base_url.endswith("/v1") else f"{self.base_url}/v1"

    def to_public(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("api_key", None)
        d["model_ref"] = self.model_ref
        return d


def _parse_roster(raw: list[dict[str, Any]]) -> dict[str, RosterEntry]:
    out: dict[str, RosterEntry] = {}
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        try:
            raw_nodes = item.get("nodes")
            node_tuple = tuple(str(n).strip() for n in raw_nodes if str(n).strip()) if isinstance(raw_nodes, list) else ()
            entry = RosterEntry(
                id=str(item["id"]).strip(),
                label=str(item.get("label") or item["id"]).strip(),
                node=str(item.get("node") or "").strip(),
                base_url=str(item["base_url"]).strip().rstrip("/"),
                model=str(item["model"]).strip(),
                kind=str(item.get("kind") or KIND_OPENAI).strip(),
                api_key=str(item.get("api_key") or "dummy"),
                sandbox=str(item.get("sandbox") or "").strip(),
                context_window=int(item.get("context_window") or 131072),
                color=str(item.get("color") or "").strip(),
                nodes=node_tuple,
            )
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning("Skipping invalid model_roster entry %r: %s", item, exc)
            continue
        if not _SAFE_ID.match(entry.id) or entry.kind not in ALLOWED_KINDS:
            logger.warning("Skipping model_roster entry with bad id/kind: %r", item)
            continue
        out[entry.id] = entry
    return out


class ClusterRoster:
    """Roster + live agent→model assignments + one LLM client per model."""

    def __init__(self) -> None:
        self.entries = _parse_roster(settings.model_roster)
        self.assignments: dict[str, str] = {
            str(k): str(v)
            for k, v in (settings.agent_models or {}).items()
            if str(v) in self.entries
        }
        self._clients: dict[str, LLMClient] = {}
        # sandbox -> set(entry ids) whose provider+policy are known-installed
        self._sandbox_ready: dict[str, set[str]] = {}
        self._sandbox_locks: dict[str, asyncio.Lock] = {}
        self._telemetry_cache: tuple[float, dict[str, Any]] | None = None
        self._telemetry_lock = asyncio.Lock()

    # ---------------------------------------------------------------- lookup
    @property
    def enabled(self) -> bool:
        return bool(self.entries)

    def entry_for_agent(self, agent_name: str) -> RosterEntry | None:
        entry_id = self.assignments.get(agent_name)
        return self.entries.get(entry_id) if entry_id else None

    def client_for(self, entry: RosterEntry) -> LLMClient:
        client = self._clients.get(entry.id)
        if client is None:
            client = LLMClient(
                base_url=entry.base_url,
                api_key=entry.api_key,
                model=entry.model,
                kind=entry.kind,
            )
            self._clients[entry.id] = client
        return client

    def bind_agent(self, agent: Any, default_client: LLMClient) -> None:
        """Point an Agent's in-reef LLM at its assigned model (or the default).

        Visitor-built agents have no explicit pin; they inherit the model of
        the starter agent whose archetype (role) they cloned, so a new "coder"
        lands on the coder model instead of silently using the default.
        """
        if self.enabled and agent.name not in self.assignments:
            role_default = settings.agent_models.get(_ROLE_STARTER.get(getattr(agent, "role", ""), ""))
            if role_default in self.entries:
                self.assignments[agent.name] = role_default
        entry = self.entry_for_agent(agent.name)
        agent.llm = self.client_for(entry) if entry else default_client
        agent.model_id = entry.id if entry else None

    def forget_agent(self, name: str) -> None:
        self.assignments.pop(name, None)

    def assign(self, agent: Any, entry_id: str | None, default_client: LLMClient) -> RosterEntry | None:
        if entry_id:
            if entry_id not in self.entries:
                raise KeyError(entry_id)
            self.assignments[agent.name] = entry_id
        else:
            self.assignments.pop(agent.name, None)
        self.bind_agent(agent, default_client)
        return self.entry_for_agent(agent.name)

    def public(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "roster": [e.to_public() for e in self.entries.values()],
            "assignments": dict(self.assignments),
            "nodes": [
                {k: v for k, v in n.items() if k != "ssh"} for n in settings.cluster_nodes
            ],
        }

    # ------------------------------------------------------- sandbox wiring
    def hermes_provider(self, entry: RosterEntry) -> dict[str, Any]:
        """Hermes ``providers`` block for ``entry`` (used by hermes_cli)."""
        from nemoclaw_reef.integrations.hermes_cli import provider_block

        return provider_block(
            name=entry.hermes_provider_name,
            base_url=entry.sandbox_base_url,
            model=entry.model,
            api_key=entry.api_key or "dummy",
            chat_template_kwargs=settings.hermes_chat_template_kwargs,
        )

    async def ensure_sandbox_model(self, sandbox_name: str, entry: RosterEntry) -> dict[str, Any]:
        """Make ``entry`` reachable from ``sandbox_name``.

        Gateway-route entries need nothing. Direct entries get a scoped egress
        preset for exactly host:port (GET /v1/models, POST
        /v1/chat/completions). The Hermes provider itself is written into the
        agent's profile on every turn by ``hermes_cli.ensure_hermes_profile``.
        Idempotent; cached per sandbox for the backend's lifetime (a policy
        factory-reset rebuild clears the cache via ``forget``).
        """
        if entry.uses_gateway_route:
            return {"ok": True, "model": entry.model_ref, "cached": True}
        if not _SAFE_SANDBOX.match(sandbox_name):
            return {"ok": False, "error": "invalid sandbox name"}
        lock = self._sandbox_locks.setdefault(sandbox_name, asyncio.Lock())
        async with lock:
            if entry.id in self._sandbox_ready.get(sandbox_name, set()):
                return {"ok": True, "model": entry.model_ref, "cached": True}
            policy = await self._ensure_policy(sandbox_name, entry)
            if not policy.get("ok"):
                return policy
            self._sandbox_ready.setdefault(sandbox_name, set()).add(entry.id)
            return {"ok": True, "model": entry.model_ref, "cached": False}

    def forget(self, sandbox_name: str) -> None:
        self._sandbox_ready.pop(sandbox_name, None)

    async def _ensure_policy(self, sandbox_name: str, entry: RosterEntry) -> dict[str, Any]:
        host = entry.host
        if host in _LOOPBACK:
            return {"ok": True}
        preset = f"reef-model-{entry.id}"
        nemoclaw = shutil.which("nemoclaw")
        if not nemoclaw:
            return {"ok": False, "error": "nemoclaw CLI not found"}
        listing = await _run(nemoclaw, sandbox_name, "policy-list", timeout=60)
        if re.search(rf"●\s+{re.escape(preset)}\b", listing[1]):
            return {"ok": True}
        yaml_text = (
            "preset:\n"
            f"  name: {preset}\n"
            f"  description: \"NemoClaw Reef model {entry.label} on {entry.node or host}\"\n"
            "network_policies:\n"
            f"  reef_model_{entry.id.replace('-', '_')}:\n"
            f"    name: reef_model_{entry.id.replace('-', '_')}\n"
            "    endpoints:\n"
            f"      - host: {host}\n"
            f"        port: {entry.port}\n"
            "        protocol: rest\n"
            "        enforcement: enforce\n"
            "        rules:\n"
            "          - allow: { method: GET, path: \"/v1/models\" }\n"
            "          - allow: { method: POST, path: \"/v1/chat/completions\" }\n"
            # Hermes runs from /opt/hermes/.venv, whose python3 resolves to
            # /usr/bin/python3.13 — OpenShell matches the real executable.
            "    binaries:\n"
            "      - { path: /usr/bin/python3.13 }\n"
            "      - { path: /opt/hermes/.venv/bin/python3 }\n"
            "      - { path: /usr/bin/python3 }\n"
            "      - { path: /usr/bin/curl }\n"
        )
        fd, path = tempfile.mkstemp(prefix=f"{preset}-", suffix=".yaml")
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(yaml_text)
            rc, out = await _run(
                nemoclaw, sandbox_name, "policy-add",
                "--from-file", path, "--trusted-private-host", host, "--yes",
                timeout=120,
            )
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if rc != 0:
            return {"ok": False, "error": f"policy-add {preset} failed: {out[-400:]}"}
        logger.info("Applied egress preset %s to %s (%s:%s)", preset, sandbox_name, host, entry.port)
        return {"ok": True}

    # ------------------------------------------------------------ telemetry
    async def telemetry(self) -> dict[str, Any]:
        async with self._telemetry_lock:
            now = time.monotonic()
            if self._telemetry_cache and now - self._telemetry_cache[0] < 1.2:
                return self._telemetry_cache[1]
            nodes = settings.cluster_nodes or []
            node_stats, model_stats = await asyncio.gather(
                asyncio.gather(*(_node_stats(n) for n in nodes)),
                asyncio.gather(*(_model_stats(e) for e in self.entries.values())),
            )
            result = {
                "nodes": {n.get("name", f"node{i}"): s for i, (n, s) in enumerate(zip(nodes, node_stats))},
                "models": {e.id: s for e, s in zip(self.entries.values(), model_stats)},
                "ts": time.time(),
            }
            self._telemetry_cache = (now, result)
            return result


_STATS_CMD = (
    "nvidia-smi --query-gpu=utilization.gpu,temperature.gpu,power.draw "
    "--format=csv,noheader,nounits | head -1; free -m | awk '/^Mem:/{print $2, $3}'"
)


async def _node_stats(node: dict[str, Any]) -> dict[str, Any]:
    ssh = str(node.get("ssh") or "").strip()
    if ssh and ssh != "local":
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", ssh, _STATS_CMD]
    else:
        argv = ["sh", "-c", _STATS_CMD]
    rc, out = await _run(*argv, timeout=6)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    stats: dict[str, Any] = {"ok": rc == 0}
    try:
        gpu, temp, power = (p.strip() for p in lines[0].split(","))
        stats.update(gpu=_num(gpu), temp=_num(temp), power=_num(power))
        total, used = (int(x) for x in lines[1].split())
        stats.update(mem_total_gb=round(total / 1024, 1), mem_used_gb=round(used / 1024, 1),
                     mem_pct=round(100 * used / total, 1) if total else None)
    except (IndexError, ValueError):
        stats["ok"] = False
        stats["error"] = out[-200:]
    return stats


async def _model_stats(entry: RosterEntry) -> dict[str, Any]:
    root = entry.base_url[:-3] if entry.base_url.endswith("/v1") else entry.base_url
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{root}/metrics")
        r.raise_for_status()
    except Exception as exc:  # noqa: BLE001 — telemetry must never raise
        return {"up": False, "error": type(exc).__name__}
    running = waiting = 0.0
    gen_tokens = 0.0
    for line in r.text.splitlines():
        if line.startswith("vllm:num_requests_running"):
            running += _num(line.rsplit(" ", 1)[-1]) or 0
        elif line.startswith("vllm:num_requests_waiting"):
            waiting += _num(line.rsplit(" ", 1)[-1]) or 0
        elif line.startswith("vllm:generation_tokens_total"):
            gen_tokens += _num(line.rsplit(" ", 1)[-1]) or 0
    return {"up": True, "running": int(running), "waiting": int(waiting), "generation_tokens": int(gen_tokens)}


def _num(text: str) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


async def _run(*argv: str, timeout: float) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError as exc:
        return 127, str(exc)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "timeout"
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


roster = ClusterRoster()
