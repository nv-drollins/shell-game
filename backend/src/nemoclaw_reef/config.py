import json
import os
from pathlib import Path
from typing import Annotated, Any

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode


NEW_ENV_PREFIX = "NEMOCLAW_REEF_"

# Stable anchor for state/asset paths so behavior does not depend on the
# process CWD. This file lives at <repo>/backend/src/nemoclaw_reef/config.py,
# so parents[3] is the repository root that holds examples/ and the db.
_REPO_ROOT = Path(__file__).resolve().parents[3]

class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    # Bind address for the backend API server (used by `nemoclaw-reef` /
    # `python -m nemoclaw_reef.main`; the launcher passes these to uvicorn).
    backend_host: str = "0.0.0.0"
    backend_port: int = 8001

    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o"
    llm_api_key: str = ""
    # Backend flavor of the OpenAI-compatible endpoint. "auto" keeps the
    # base_url heuristic in registry.default_profile_from_settings(); set
    # "openai" or "ollama" to override it explicitly.
    llm_kind: str = "auto"
    # Extra JSON merged into the chat request body (e.g. reasoning/thinking
    # toggles). Default {} is safe against strict OpenAI endpoints, which
    # reject unknown args. Opt in per backend, e.g.
    # NEMOCLAW_REEF_LLM_EXTRA_BODY='{"chat_template_kwargs":{"enable_thinking":false}}'.
    llm_extra_body: Annotated[dict[str, Any], NoDecode] = {}
    # Gate the model-specific "Thinking Process:" preamble scrubber. Generic
    # <think>...</think> stripping stays unconditional; this only controls the
    # extra heuristic some reasoning-tuned models need.
    llm_strip_reasoning_preamble: bool = False
    nemoclaw_provider: str = "custom"
    nemoclaw_endpoint_url: str = ""
    nemoclaw_model: str = ""
    nemoclaw_api_key: str = ""
    # NemoClaw onboard knobs surfaced by create_nemoclaw_sandbox.
    nemoclaw_preferred_api: str = "openai-completions"
    nemoclaw_policy_tier: str = "balanced"
    tick_interval: float = 4.0
    # Defaults resolve against the repo root (see below) so state does not
    # depend on CWD. Absolute overrides are honored as-is.
    db_path: str = str(_REPO_ROOT / "nemoclaw_reef.db")
    allowed_file_paths: Annotated[list[str], NoDecode] = []
    tavily_api_key: str = ""

    # Path where the live-editable water-cooler topics file is found.
    # Defaults to the bundled example under the repo root; override via
    # NEMOCLAW_REEF_WATER_COOLER_TOPICS_PATH.
    water_cooler_topics_path: str = str(_REPO_ROOT / "examples" / "water-cooler-topics.md")

    # Where /upload stores files handed to agents. Defaults under the repo
    # root (gitignored) so a fresh host needs no system directories.
    upload_dir: str = str(_REPO_ROOT / "data" / "uploads")

    # Reef autonomy controls whether idle agents chat when no user query or sandbox run is active.
    autonomy_enabled: bool = True

    # Reef chat tuning.
    # When the LLM times out / is unreachable, fall back to templated
    # narration so the canvas keeps moving instead of going silent.
    reef_fallback_on_outage: bool = True
    # Per-call timeout for reef chat. Local demo models can warm up slowly on first call.
    reef_chat_timeout: float = 180.0

    # Per-sandbox filesystem layout managed by openshell. These match the
    # NemoClaw/OpenShell host layout; override for local-dev environments.
    sandbox_workspaces_dir: str = "/sandbox/workspaces"
    sandbox_runs_dir: str = "/sandbox/runs"
    # OpenClaw turn timeout for NemoClaw relay runs. Match OpenClaw's CLI
    # default and leave enough room for first-token stalls on slower hosts.
    openclaw_turn_timeout_seconds: int = 600
    # Keep demo relay turns compatible with local vLLM routes. Some routes
    # only advertise `off`; hosts can opt into deeper thinking explicitly.
    openclaw_thinking_level: str = "off"
    # Profile preparation installs/filters skills before a turn starts.
    openclaw_profile_timeout_seconds: int = 120
    # Limit concurrent OpenClaw team runs across all sandboxes. Modest hosts
    # are most reliable at 1; higher-throughput backends can raise this.
    sandbox_max_concurrent_openclaw_runs: int = 1
    # Keep the reef map focused on configured app workspaces. Live-only
    # NemoClaw sandboxes can exist on the host without appearing in the UI.
    show_unregistered_live_sandboxes: bool = False

    # Optional Hermes runner for crab agents. The command is executed inside
    # the OpenShell sandbox with HERMES_TASK, HERMES_AGENT_NAME, HERMES_ROLE,
    # and HERMES_PERSONALITY in the environment. Leave empty to surface an
    # honest hermes_not_configured diagnostic.
    hermes_command: str = ""
    hermes_timeout_seconds: int = 300

    # Extra directories searched by integrations._which() when nemoclaw /
    # openshell aren't on PATH. Add host-specific locations via
    # NEMOCLAW_REEF_EXTRA_BIN_PATHS.
    extra_bin_paths: Annotated[list[str], NoDecode] = [
        "/usr/local/bin",
    ]

    # Extra model profiles seeded into the registry at startup. JSON list of
    # {id,label,kind,base_url,model,api_key}. Default [] seeds nothing beyond
    # the settings-derived default profile. Env
    # NEMOCLAW_REEF_EXTRA_MODEL_PROFILES.
    extra_model_profiles: Annotated[list[dict[str, Any]], NoDecode] = []

    # Cluster model roster for per-agent model routing across nodes. JSON
    # list of {id,label,node,base_url,model,kind?,api_key?,sandbox?,
    # context_window?,color?}. sandbox="inference" means sandboxes use the
    # gateway's managed inference.local route for that model (host-local
    # default); otherwise sandboxes call base_url directly through a scoped
    # egress preset. Empty disables per-agent routing.
    model_roster: Annotated[list[dict[str, Any]], NoDecode] = []

    # Default agent-name -> roster id assignments (JSON object). Agents not
    # listed use the default model. Reassign live from the agent panel.
    agent_models: Annotated[dict[str, str], NoDecode] = {}

    # Cluster nodes for the telemetry strip: JSON list of
    # {name,label,ssh,color}. ssh="local" polls this host; otherwise
    # user@host (passwordless SSH required).
    cluster_nodes: Annotated[list[dict[str, Any]], NoDecode] = []

    @field_validator("allowed_file_paths", "extra_bin_paths", mode="before")
    @classmethod
    def parse_path_list(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            return json.loads(text)
        return [part.strip() for part in text.split(",") if part.strip()]

    @field_validator("extra_model_profiles", "model_roster", "cluster_nodes", "agent_models", mode="before")
    @classmethod
    def parse_profile_list(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return []
        return json.loads(text)

    @field_validator("llm_extra_body", mode="before")
    @classmethod
    def parse_extra_body(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return {}
        return json.loads(text)

    @field_validator("openclaw_thinking_level", mode="before")
    @classmethod
    def normalize_openclaw_thinking_level(cls, value: Any) -> str:
        allowed = {"off", "minimal", "low", "medium", "high", "xhigh", "adaptive", "max"}
        if not isinstance(value, str):
            return "off"
        normalized = value.strip().lower()
        return normalized if normalized in allowed else "off"

    model_config = {
        "env_prefix": NEW_ENV_PREFIX,
        # Anchored to the repo so backend/.env works regardless of the
        # process CWD (uvicorn runs from backend/, `python -m
        # nemoclaw_reef.sandbox_onboard` typically from the repo root).
        "env_file": str(_REPO_ROOT / "backend" / ".env"),
        "env_file_encoding": "utf-8",
        # A stale or unrelated entry in .env must never crash the app.
        "extra": "ignore",
    }


settings = Settings()
