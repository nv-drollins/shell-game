from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentState(str, Enum):
    idle = "idle"
    researching = "researching"
    collaborating = "collaborating"
    presenting = "presenting"
    coding = "coding"
    thinking = "thinking"
    walking = "walking"


class ActionType(str, Enum):
    move_to = "move_to"
    speak = "speak"
    announce = "announce"
    research = "research"
    read_file = "read_file"
    code = "code"
    post_bulletin = "post_bulletin"
    write_whiteboard = "write_whiteboard"
    think = "think"
    ask_user = "ask_user"
    idle = "idle"


class Action(BaseModel):
    type: ActionType
    target: str | None = None
    content: str = ""
    metadata: dict[str, Any] | None = None
    reasoning: str = ""


class ReefEvent(BaseModel):
    type: str
    agent: str
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=datetime.now)


class QueryRequest(BaseModel):
    query: str
    files: list[str] | None = None


class ResetRequest(BaseModel):
    """Scope for POST /reset. Tiers nest: each includes everything below it.

    - session: cancel runs, clear query/chat/whiteboard/assignments (in-memory)
    - booth:   session + wipe sandbox files, clear pending rules, delete
               visitor agents, restore the starter sandboxes
    - factory: booth + rebuild every live sandbox in the background, erasing
               OpenShell network-rule history
    """

    scope: Literal["session", "booth", "factory"] = "booth"
    # Per-step overrides, honored for booth/factory scopes only.
    clear_sandbox_files: bool = True
    delete_visitor_agents: bool = True
    reset_to_default_sandboxes: bool = True
    clear_pending_rules: bool = True


class SandboxTeamRequest(BaseModel):
    agent_names: list[str] = Field(default_factory=list)


class SandboxCreateRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)
    sandbox_name: str | None = Field(default=None, min_length=3, max_length=80)
    provision: bool = True


class SandboxTaskRequest(BaseModel):
    task: str
    agent_names: list[str] | None = None


class SandboxPolicyRequest(BaseModel):
    preset: str
    enabled: bool
    dry_run: bool = True


class NetworkRuleDecisionRequest(BaseModel):
    decision: str


class NetworkRuleApproveAllRequest(BaseModel):
    include_security_flagged: bool = False


class WebSearchProviderRequest(BaseModel):
    provider: str = Field(pattern=r"^(auto|brave|duckduckgo|ollama|searxng|google|tavily)$")
    ollama_base_url: str | None = Field(default=None, max_length=240)
    rebuild_sandbox: bool = False
