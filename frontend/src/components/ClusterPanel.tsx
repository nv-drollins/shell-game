import type { ClusterInfo, Telemetry } from "../hooks/useCluster";

interface Props {
  cluster: ClusterInfo;
  telemetry: Telemetry | null;
  onSelectAgent?: (name: string) => void;
}

function Bar({ pct, color }: { pct: number; color: string }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
      <div
        className="h-full rounded-full transition-[width] duration-700 ease-out"
        style={{ width: `${Math.max(0, Math.min(100, pct))}%`, background: color }}
      />
    </div>
  );
}

/** Live two-Spark strip: per-node GPU/mem + which agents run on which model. */
export default function ClusterPanel({ cluster, telemetry, onSelectAgent }: Props) {
  if (!cluster.enabled) return null;
  const agentsFor = (modelId: string) =>
    Object.entries(cluster.assignments)
      .filter(([, id]) => id === modelId)
      .map(([name]) => name);

  return (
    <div
      className={`pointer-events-auto flex gap-2.5 max-lg:hidden ${cluster.nodes.length > 2 ? "max-w-[510px] flex-wrap justify-end" : ""}`}
    >
      {cluster.nodes.map((node) => {
        const stats = telemetry?.nodes?.[node.name];
        const color = node.color || "#76b900";
        const models = cluster.roster.filter(
          (m) => m.node === node.name || (Array.isArray(m.nodes) && m.nodes.includes(node.name)),
        );
        const busy = models.some((m) => (telemetry?.models?.[m.id]?.running ?? 0) > 0);
        return (
          <div
            key={node.name}
            className="w-[250px] rounded-xl border bg-slate-950/60 px-3.5 py-2.5 text-white shadow-[0_18px_60px_rgba(4,22,31,0.25)] backdrop-blur-md transition-colors duration-500"
            style={{ borderColor: busy ? color : "rgba(255,255,255,0.14)" }}
          >
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <span
                  className={`h-2 w-2 shrink-0 rounded-full ${busy ? "animate-pulse" : ""}`}
                  style={{ background: stats?.ok ? color : "#64748b" }}
                />
                <span className="truncate text-[12px] font-semibold">{node.label || node.name}</span>
              </div>
              <span className="shrink-0 font-mono text-[10px] text-white/55">
                {stats?.ok ? `${Math.round(stats.temp ?? 0)}°C · ${Math.round(stats.power ?? 0)}W` : "offline"}
              </span>
            </div>
            <div className="mb-1 flex justify-between text-[10px] font-semibold uppercase tracking-wide text-white/45">
              <span>GPU</span>
              <span className="font-mono text-white/75">{stats?.ok ? `${Math.round(stats.gpu ?? 0)}%` : "–"}</span>
            </div>
            <Bar pct={stats?.gpu ?? 0} color={color} />
            <div className="mb-1 mt-2 flex justify-between text-[10px] font-semibold uppercase tracking-wide text-white/45">
              <span>Memory</span>
              <span className="font-mono text-white/75">
                {stats?.ok ? `${stats.mem_used_gb}/${stats.mem_total_gb} GB` : "–"}
              </span>
            </div>
            <Bar pct={stats?.mem_pct ?? 0} color="rgba(255,255,255,0.55)" />
            <div className="mt-2.5 space-y-1.5">
              {models.map((m) => {
                const ms = telemetry?.models?.[m.id];
                const running = ms?.running ?? 0;
                return (
                  <div key={m.id} className="rounded-md bg-white/[0.05] px-2 py-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex min-w-0 items-center gap-1.5">
                        <span className="h-2 w-2 shrink-0 rounded-sm" style={{ background: m.color || color }} />
                        <span className="truncate text-[11px] font-medium">{m.label}</span>
                      </span>
                      <span
                        className={`shrink-0 font-mono text-[10px] ${running ? "text-emerald-300" : ms?.up ? "text-white/40" : "text-rose-300"}`}
                      >
                        {ms?.up === false ? "down" : running ? `${running} active` : "idle"}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {agentsFor(m.id).map((a) => (
                        <button
                          key={a}
                          type="button"
                          onClick={() => onSelectAgent?.(a)}
                          className="rounded-full px-1.5 py-px text-[10px] font-medium text-slate-950 hover:brightness-110"
                          style={{ background: m.color || color }}
                        >
                          {a}
                        </button>
                      ))}
                      {agentsFor(m.id).length === 0 && <span className="text-[10px] text-white/30">no agents</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}
