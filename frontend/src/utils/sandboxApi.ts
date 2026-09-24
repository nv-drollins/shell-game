// Sandbox REST endpoints — keep URL + body construction in one place so
// callers (SandboxOrchestrator, SandboxRunPanel, App) cannot drift on
// contract. Error handling is intentionally left to the caller; the two main
// consumers want different shapes (throw-on-error vs. result-object).
//
// Deliberately NOT centralized here: the non-sandbox endpoint family
// (/models, /health, /state, /history, /lobsters, /upload, /archetypes).
// Those callers own their own timeout and error semantics (e.g. HealthBanner
// polling); routing them through fetchJson's multi-origin retry would change
// behavior for no benefit.

import type {
  DemoReadiness,
  NemoClawPolicyStatus,
  NemoClawStatus,
  OpenClawApprovalsStatus,
  OpenClawWebSearchProvider,
  OpenClawWebSearchStatus,
  OpenClawWebSearchUpdateResult,
  OpenShellNetworkRuleActionResult,
  OpenShellNetworkRulesStatus,
  SandboxRunArtifacts,
  SandboxRunDiagnostics,
} from "../types";
import { SANDBOX_API_TIMEOUT_MS } from "./config";


const API_TIMEOUT_MS = SANDBOX_API_TIMEOUT_MS;

function apiUrls(path: string): string[] {
  // Default to same-origin (relative) and let the dev/prod proxy route to the
  // backend. Only reach for a different origin when VITE_BACKEND is explicitly
  // set — and then match the page protocol so HTTPS pages don't get
  // mixed-content-blocked.
  const urls = [path];
  const backend = import.meta.env.VITE_BACKEND;
  if (typeof backend === "string" && backend.trim()) {
    try {
      const target = new URL(backend);
      target.protocol = window.location.protocol;
      urls.push(`${target.origin}${path}`);
    } catch {
      // Ignore a malformed VITE_BACKEND and fall back to same-origin.
    }
  }
  return Array.from(new Set(urls));
}

function requestHeaders(init?: RequestInit): Headers {
  const headers = new Headers(init?.headers);
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  return headers;
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const errors: string[] = [];

  for (const url of apiUrls(path)) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), API_TIMEOUT_MS);
    try {
      const res = await fetch(url, {
        ...init,
        cache: "no-store",
        headers: requestHeaders(init),
        signal: controller.signal,
      });
      const contentType = res.headers.get("content-type") ?? "";
      if (!res.ok) {
        let detail = "";
        if (contentType.includes("application/json")) {
          const body = await res.json().catch(() => null);
          detail = typeof body?.detail === "string" ? `: ${body.detail}` : "";
        }
        throw new Error(`${url} failed: ${res.status}${detail}`);
      }
      if (!contentType.includes("application/json")) {
        const preview = (await res.text()).slice(0, 60).replace(/\s+/g, " ");
        throw new Error(`${url} returned ${contentType || "non-JSON"}: ${preview}`);
      }
      return res.json();
    } catch (err) {
      errors.push(err instanceof Error ? err.message : String(err));
    } finally {
      window.clearTimeout(timeout);
    }
  }

  throw new Error(errors.join(" | ") || `Could not fetch ${path}`);
}

export async function fetchSandboxes(): Promise<NemoClawStatus> {
  return fetchJson<NemoClawStatus>("/sandboxes");
}

export async function fetchDemoReadiness(sandboxName?: string | null): Promise<DemoReadiness> {
  const suffix = sandboxName ? `?sandbox_name=${encodeURIComponent(sandboxName)}` : "";
  const res = await fetch(`/demo/readiness${suffix}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`Could not load demo readiness (${res.status})`);
  return res.json();
}

export async function createSandbox(displayName: string): Promise<{
  status: string;
  sandbox?: NemoClawStatus["sandboxes"][number];
  provision?: { ok?: boolean | null; status?: string; output?: string; error?: string; background?: boolean } | null;
}> {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 30 * 1000);
  try {
    const res = await fetch("/sandboxes", {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ display_name: displayName, provision: true }),
      signal: controller.signal,
    });
    const body = (await res.json().catch(() => ({}))) as {
      status: string;
      sandbox?: NemoClawStatus["sandboxes"][number];
      provision?: { ok?: boolean | null; status?: string; output?: string; error?: string; background?: boolean } | null;
      detail?: string;
    };
    if (!res.ok) throw new Error(body.detail || `Could not create sandbox (${res.status})`);
    return body;
  } finally {
    window.clearTimeout(timeout);
  }
}

export interface ResetResult {
  status: string;
  ok: boolean;
  scope: "session" | "booth" | "factory";
  results: {
    deleted_agents?: string[];
    removed_dynamic_sandboxes?: number;
    pending_rule_clears?: { ok?: boolean }[];
    sandbox_clears?: { ok?: boolean }[];
  };
  errors: string[];
  factory_reset: { status: string; sandboxes: string[] } | null;
}

/** Session-scope reset: clears chat/query/assignments, touches nothing on the host. */
export async function resetSession(): Promise<ResetResult> {
  return fetchJson<ResetResult>("/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope: "session" }),
  });
}

/** Booth (or factory) reset. The sandbox file wipes can take a while, so this
 *  uses its own generous timeout instead of the 8s fetchJson default. */
export async function resetBooth(options?: {
  factoryResetPolicies?: boolean;
}): Promise<ResetResult> {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 120 * 1000);
  try {
    const res = await fetch("/reset", {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope: options?.factoryResetPolicies ? "factory" : "booth",
      }),
      signal: controller.signal,
    });
    const body = (await res.json().catch(() => ({}))) as ResetResult & { detail?: string };
    if (!res.ok) throw new Error(body.detail || `Reset failed (${res.status})`);
    return body;
  } finally {
    window.clearTimeout(timeout);
  }
}

/** Never throws — failures return `{ ok: false, error }`. The reset itself
 *  runs in the background; progress arrives via WS events and the
 *  policy_reset_in_progress flag on /sandboxes. */
export async function factoryResetPolicies(
  sandboxName: string,
): Promise<{ ok: boolean; status?: string; error?: string }> {
  const res = await fetch(
    `/sandboxes/${encodeURIComponent(sandboxName)}/policies/factory-reset`,
    { method: "POST" },
  );
  const body = (await res.json().catch(() => ({}))) as {
    status?: string;
    detail?: string;
  };
  if (!res.ok) {
    return { ok: false, error: body.detail || `Factory reset failed (${res.status})` };
  }
  return { ok: true, status: body.status };
}

export async function assignTeam(
  sandboxName: string,
  agentNames: string[],
): Promise<{ status: string; assignments: Record<string, string[]> }> {
  return fetchJson(`/sandboxes/${encodeURIComponent(sandboxName)}/team`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ agent_names: agentNames }),
  });
}

export async function runSandboxTask(
  sandboxName: string,
  task: string,
  agentNames: string[],
): Promise<{ status: string; run_id?: string }> {
  return fetchJson(`/sandboxes/${encodeURIComponent(sandboxName)}/task`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task, agent_names: agentNames }),
  });
}

export async function cancelSandboxTask(
  sandboxName: string,
  runId: string,
): Promise<{ status: string; cancelled: boolean; run_id: string }> {
  return fetchJson(
    `/sandboxes/${encodeURIComponent(sandboxName)}/task/${encodeURIComponent(runId)}/cancel`,
    { method: "POST" },
  );
}

/** Never throws — failures return `{ error }`. */
export async function clearSandbox(
  sandboxName: string,
): Promise<{ archive?: string; error?: string }> {
  const res = await fetch(`/sandboxes/${encodeURIComponent(sandboxName)}/clear`, {
    method: "POST",
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    return { error: body?.detail || `Clear failed (${res.status})` };
  }
  return body;
}

/** Throws on non-2xx. Empty displayName resets to the default label. */
export async function renameSandbox(
  sandboxName: string,
  displayName: string,
): Promise<{ display_name?: string }> {
  const res = await fetch(`/sandboxes/${encodeURIComponent(sandboxName)}/display-name`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ display_name: displayName }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(body?.detail || `Rename failed (${res.status})`);
  }
  return body;
}

/** Throws on non-2xx; otherwise parses JSON. Use when the caller has try/catch. */
export async function fetchPolicies(sandboxName: string): Promise<NemoClawPolicyStatus> {
  const res = await fetch(`/sandboxes/${encodeURIComponent(sandboxName)}/policies`, {
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`Could not load policies (${res.status})`);
  return res.json();
}

export async function fetchApprovals(sandboxName: string | null): Promise<OpenClawApprovalsStatus> {
  const suffix = sandboxName ? `?sandbox_name=${encodeURIComponent(sandboxName)}` : "";
  const res = await fetch(`/approvals${suffix}`, {
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`Could not load approvals (${res.status})`);
  return res.json();
}

export async function fetchNetworkRules(
  sandboxName: string,
  status: "pending" | "approved" | "rejected" | "all" = "all",
): Promise<OpenShellNetworkRulesStatus> {
  const res = await fetch(
    `/sandboxes/${encodeURIComponent(sandboxName)}/network-rules?status=${encodeURIComponent(status)}`,
    { cache: "no-store" },
  );
  const body = (await res.json().catch(() => ({}))) as OpenShellNetworkRulesStatus & {
    detail?: string;
  };
  if (!res.ok) {
    throw new Error(body.detail || body.error || `Could not load network rules (${res.status})`);
  }
  return body;
}

export async function fetchRunDiagnostics(
  sandboxName: string,
  runId: string,
): Promise<SandboxRunDiagnostics> {
  const res = await fetch(
    `/sandboxes/${encodeURIComponent(sandboxName)}/tasks/${encodeURIComponent(runId)}/diagnostics`,
    { cache: "no-store" },
  );
  if (!res.ok) throw new Error(`Could not load run diagnostics (${res.status})`);
  return res.json();
}

export async function fetchRunArtifacts(
  sandboxName: string,
  runId: string,
): Promise<SandboxRunArtifacts> {
  const res = await fetch(
    `/sandboxes/${encodeURIComponent(sandboxName)}/tasks/${encodeURIComponent(runId)}/artifacts`,
    { cache: "no-store" },
  );
  if (!res.ok) throw new Error(`Could not load run artifacts (${res.status})`);
  return res.json();
}

export interface SetPolicyResult {
  output?: string;
  ok?: boolean;
  error?: string;
}

async function networkRuleAction(
  url: string,
  init?: RequestInit,
): Promise<OpenShellNetworkRuleActionResult> {
  const res = await fetch(url, init);
  const body = (await res.json().catch(() => ({}))) as OpenShellNetworkRuleActionResult & {
    detail?: string;
  };
  if (!res.ok) {
    return {
      ok: false,
      error: body.error || body.detail || `Network rule action failed (${res.status})`,
    };
  }
  return body;
}

export async function decideNetworkRule(
  sandboxName: string,
  chunkId: string,
  decision: "approve" | "reject",
): Promise<OpenShellNetworkRuleActionResult> {
  return networkRuleAction(
    `/sandboxes/${encodeURIComponent(sandboxName)}/network-rules/${encodeURIComponent(chunkId)}/decision`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision }),
    },
  );
}

export async function approveAllNetworkRules(
  sandboxName: string,
  includeSecurityFlagged = false,
): Promise<OpenShellNetworkRuleActionResult> {
  return networkRuleAction(
    `/sandboxes/${encodeURIComponent(sandboxName)}/network-rules/approve-all`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ include_security_flagged: includeSecurityFlagged }),
    },
  );
}

export async function clearPendingNetworkRules(
  sandboxName: string,
): Promise<OpenShellNetworkRuleActionResult> {
  return networkRuleAction(
    `/sandboxes/${encodeURIComponent(sandboxName)}/network-rules/clear-pending`,
    { method: "POST" },
  );
}

export async function fetchWebSearchStatus(
  sandboxName: string,
): Promise<OpenClawWebSearchStatus> {
  const res = await fetch(`/sandboxes/${encodeURIComponent(sandboxName)}/web-search`, {
    cache: "no-store",
  });
  const body = (await res.json().catch(() => ({}))) as OpenClawWebSearchStatus & {
    detail?: string;
  };
  if (!res.ok) {
    throw new Error(body.detail || body.error || `Could not load web search setup (${res.status})`);
  }
  return body;
}

export async function setWebSearchProvider(
  sandboxName: string,
  provider: OpenClawWebSearchProvider,
  options?: {
    ollamaBaseUrl?: string | null;
    rebuildSandbox?: boolean;
  },
): Promise<OpenClawWebSearchUpdateResult> {
  const res = await fetch(`/sandboxes/${encodeURIComponent(sandboxName)}/web-search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider,
      ollama_base_url: options?.ollamaBaseUrl ?? null,
      rebuild_sandbox: options?.rebuildSandbox ?? false,
    }),
  });
  const body = (await res.json().catch(() => ({}))) as OpenClawWebSearchUpdateResult & {
    detail?: string;
  };
  if (!res.ok) {
    return {
      ok: false,
      error: body.error || body.detail || `Web search setup failed (${res.status})`,
    };
  }
  return body;
}

/** Never throws — failures return `{ ok: false, error }`. Use when the caller
 *  prefers to inspect the result over wrapping in try/catch. */
export async function setPolicy(
  sandboxName: string,
  preset: string,
  enabled: boolean,
  dryRun: boolean,
): Promise<SetPolicyResult> {
  const res = await fetch(`/sandboxes/${encodeURIComponent(sandboxName)}/policies`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ preset, enabled, dry_run: dryRun }),
  });
  const body = (await res.json().catch(() => ({}))) as SetPolicyResult;
  if (!res.ok) {
    return {
      ok: false,
      error:
        typeof body?.error === "string"
          ? body.error
          : typeof (body as { detail?: unknown })?.detail === "string"
            ? String((body as { detail: string }).detail)
            : `Policy change failed (${res.status})`,
    };
  }
  return body;
}

/** Throws on non-2xx. Same body as setPolicy. */
export async function setPolicyOrThrow(
  sandboxName: string,
  preset: string,
  enabled: boolean,
  dryRun: boolean,
): Promise<SetPolicyResult> {
  const result = await setPolicy(sandboxName, preset, enabled, dryRun);
  if (result.error) throw new Error(result.error);
  return result;
}
