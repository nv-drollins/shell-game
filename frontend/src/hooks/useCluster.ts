import { useCallback, useEffect, useState } from "react";

export interface RosterModel {
  id: string;
  label: string;
  node: string;
  nodes?: string[];
  base_url: string;
  model: string;
  sandbox: string;
  color: string;
  model_ref: string;
}

export interface ClusterNode {
  name: string;
  label?: string;
  color?: string;
}

export interface ClusterInfo {
  enabled: boolean;
  roster: RosterModel[];
  assignments: Record<string, string>;
  nodes: ClusterNode[];
}

export interface NodeStats {
  ok: boolean;
  gpu?: number | null;
  temp?: number | null;
  power?: number | null;
  mem_used_gb?: number;
  mem_total_gb?: number;
  mem_pct?: number | null;
}

export interface ModelStats {
  up: boolean;
  running?: number;
  waiting?: number;
  generation_tokens?: number;
}

export interface Telemetry {
  nodes: Record<string, NodeStats>;
  models: Record<string, ModelStats>;
  ts: number;
}

const EMPTY: ClusterInfo = { enabled: false, roster: [], assignments: {}, nodes: [] };

/** Cluster roster + live telemetry. Polls /cluster/telemetry ~1.5s. */
export function useCluster(pollMs = 1500) {
  const [cluster, setCluster] = useState<ClusterInfo>(EMPTY);
  const [telemetry, setTelemetry] = useState<Telemetry | null>(null);

  const refresh = useCallback(async () => {
    try {
      const r = await fetch("/cluster", { cache: "no-store" });
      if (r.ok) setCluster((await r.json()) as ClusterInfo);
    } catch {
      /* backend restarting — keep last known */
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!cluster.enabled) return;
    let stop = false;
    const tick = async () => {
      try {
        const r = await fetch("/cluster/telemetry", { cache: "no-store" });
        if (r.ok && !stop) setTelemetry((await r.json()) as Telemetry);
      } catch {
        /* ignore */
      }
    };
    void tick();
    const id = window.setInterval(tick, pollMs);
    return () => {
      stop = true;
      window.clearInterval(id);
    };
  }, [cluster.enabled, pollMs]);

  const assign = useCallback(async (agent: string, modelId: string | null) => {
    const r = await fetch("/cluster/assign", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent, model_id: modelId }),
    });
    if (!r.ok) throw new Error(`assign failed: ${r.status}`);
    const body = (await r.json()) as { cluster: ClusterInfo };
    setCluster(body.cluster);
  }, []);

  return { cluster, telemetry, refresh, assign };
}

export function modelById(cluster: ClusterInfo, id: string | null | undefined) {
  return id ? cluster.roster.find((m) => m.id === id) ?? null : null;
}
