// WebSocket event types — discriminated union mirroring backend emissions.
//
// Keep in sync with the broadcast() / send_json() call sites in:
//   backend/src/nemoclaw_reef/agents/orchestrator.py
//   backend/src/nemoclaw_reef/services/{sandbox_manager,reset_service}.py
//   backend/src/nemoclaw_reef/reef/{idle_chat,query_workflow}.py
//   backend/src/nemoclaw_reef/routes/{websocket,state,sandboxes}.py
//
// Inbound (client -> server) types are in `WSClientMessage`.

import type {
  AgentInfo,
  AgentState,
  Position,
  Room,
  WhiteboardEntry,
} from "./index";

// Action verbs the orchestrator emits inside an `agent_action` payload.
// Keep aligned with backend/src/nemoclaw_reef/models.py::ActionType.
export type AgentAction =
  | "move_to"
  | "speak"
  | "announce"
  | "research"
  | "read_file"
  | "code"
  | "post_bulletin"
  | "write_whiteboard"
  | "think"
  | "ask_user"
  | "idle";

export interface SandboxViolation {
  agent: string;
  kind: "policy" | "skill";
  label: string;
  snippet: string;
}

// `office` is the stable websocket key for the reef snapshot. Mirrors ReefState fields the
// backend serializes (currently a subset of the in-memory state).
export interface BackendReefSnapshot {
  current_query?: string | null;
  speech_language?: "en" | "zh";
  whiteboard?: WhiteboardEntry[];
}

// Backend agent snapshot inside `full_state.agents`. Looser than AgentInfo
// because some fields may be omitted; useWebSocket normalizes them.
export interface BackendAgentSnapshot {
  name: string;
  role: AgentInfo["role"];
  species?: AgentInfo["species"];
  runtime?: AgentInfo["runtime"];
  state?: AgentState;
  location?: Room;
  position?: Position;
  current_task?: string | null;
  openclaw_capable?: boolean;
  claw_id?: string;
  sandbox_name?: string;
  sandbox_home_room?: string | null;
  connect_command?: string;
  tools?: string[];
  openclaw_skills?: string[];
  color?: string | null;
  appearance?: AgentInfo["appearance"];
}

// ----------------------------------------------------------------------------
// Server -> client events
// ----------------------------------------------------------------------------

export type WSServerEvent =
  // Full snapshot, sent on connect and every 5 ticks.
  | {
      type: "full_state";
      agents?: BackendAgentSnapshot[];
      office?: BackendReefSnapshot;
      sandbox_assignments?: Record<string, string[]>;
      speech_language?: "en" | "zh";
      tick?: number;
    }

  // One agent took an action. The action verb is in `action`; payload fields
  // vary by action but the orchestrator emits them uniformly.
  | {
      type: "agent_action";
      agent: string;
      action: AgentAction | string;
      content: string;
      target?: string | null;
      position?: Position;
      state?: AgentState;
      location?: Room;
      current_task?: string | null;
      species?: AgentInfo["species"];
      runtime?: AgentInfo["runtime"];
      claw_id?: string;
      sandbox_name?: string;
      sandbox_home_room?: string | null;
      connect_command?: string;
    }

  // Names of lobsters about to make an LLM call. Drives the spinner badges.
  | { type: "agents_thinking"; agents: string[] }

  // Query lifecycle.
  | { type: "query_received"; query: string }
  | { type: "query_completed" }
  | { type: "query_accepted"; query: string }
  | { type: "reply_accepted"; message?: string }

  // Lobster population changes (triggered by /lobsters POST/DELETE).
  | { type: "lobster_added"; lobster: BackendAgentSnapshot }
  | { type: "lobster_removed"; name: string }

  // Sandbox assignments + runs.
  | { type: "sandbox_team_updated"; assignments: Record<string, string[]> }
  | {
      type: "sandbox_task_started";
      sandbox_name: string;
      run_id: string;
      agents: string[];
      task: string;
      mode?: "single" | "sequential" | "coordinated";
    }
  | {
      type: "sandbox_task_progress";
      sandbox_name: string;
      run_id: string;
      message: string;
      agent?: string;
      phase?: string;
    }
  | {
      type: "sandbox_task_finished";
      sandbox_name: string;
      run_id: string;
      outputs?: Record<string, string>;
      errors?: Record<string, string>;
    }
  | { type: "sandbox_task_cancelling"; sandbox_name: string; run_id: string }
  | { type: "sandbox_task_cancelled"; sandbox_name: string; run_id: string }
  | {
      // Run died to a backend exception (a progress phase="error" event
      // follows for chat display).
      type: "sandbox_task_failed";
      sandbox_name: string;
      run_id: string;
      agents?: string[];
      failure_kind?: string;
      failure_detail?: string;
    }
  | {
      type: "sandbox_console";
      sandbox_name: string;
      run_id: string;
      agent: string;
      stream: "stdout" | "stderr";
      line: string;
      timestamp: string;
    }
  | {
      // Backend emits one event per violation, not one event with a list.
      // See _detect_and_broadcast_violations in integrations/manager.py.
      type: "sandbox_violation";
      sandbox_name: string;
      run_id: string;
      agent: string;
      claw_id?: string;
      kind: "policy" | "skill";
      label: string;
      snippet: string;
    }
  | { type: "sandbox_cleared"; sandbox_name: string; archive?: string }

  // Policy factory reset lifecycle (clear pending -> rebuild -> verify).
  | { type: "sandbox_policy_reset_started"; sandbox_name: string }
  | {
      type: "sandbox_policy_reset_progress";
      sandbox_name: string;
      phase: string;
      message: string;
    }
  | {
      type: "sandbox_policy_reset_finished";
      sandbox_name: string;
      ok: boolean;
      error?: string | null;
      rule_counts?: { pending?: number; approved?: number; rejected?: number } | null;
      presets?: { name?: string; enabled?: boolean }[];
    }

  // Global reset lifecycle (POST /reset).
  | {
      type: "reset_finished";
      scope: "session" | "booth" | "factory";
      ok: boolean;
      errors?: string[];
    }
  | {
      type: "factory_reset_finished";
      ok: boolean;
      results?: { sandbox_name?: string; ok?: boolean; error?: string | null }[];
    }
  | {
      type: "sandbox_renamed";
      sandbox_name: string;
      display_name: string | null;
    }
  | {
      type: "sandbox_created";
      sandbox_name: string;
      display_name: string | null;
      home_room?: string | null;
      provisioning?: boolean;
    }
  | {
      type: "sandbox_provision_started";
      sandbox_name: string;
      display_name: string | null;
      home_room?: string | null;
    }
  | {
      type: "sandbox_provision_finished";
      sandbox_name: string;
      display_name: string | null;
      home_room?: string | null;
      ok: boolean;
      error?: string | null;
    }

  // Misc.
  | { type: "water_cooler_status"; enabled: boolean; topic: string | null }
  | { type: "speech_language_status"; language: "en" | "zh" }
  | { type: "system_warning"; message: string }
  | { type: "error"; message: string }
  | { type: "pong" };

// Narrow on the discriminator to a specific event variant.
export type WSEventOf<T extends WSServerEvent["type"]> = Extract<
  WSServerEvent,
  { type: T }
>;

// ----------------------------------------------------------------------------
// Client -> server messages
// ----------------------------------------------------------------------------

export type WSClientMessage =
  | { type: "query"; query: string }
  | { type: "reply"; message: string }
  | { type: "water_cooler"; enabled?: boolean; topic?: string | null }
  | { type: "speech_language"; language: "en" | "zh" }
  | { type: "ping" };
