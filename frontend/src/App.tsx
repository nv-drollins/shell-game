import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useWebSocket } from "./hooks/useWebSocket";
import { useReefState, type SidebarTab } from "./hooks/useReefState";
import ThreeUnderwaterMap from "./components/ThreeUnderwaterMap";
import HealthBanner from "./components/HealthBanner";
import ChatPanel from "./components/ChatPanel";
import ActivityPanel from "./components/ActivityPanel";
import Whiteboard from "./components/Whiteboard";
import QueryInput from "./components/QueryInput";
import LobsterDetailModal from "./components/LobsterDetailModal";
import LobsterBuilder from "./components/LobsterBuilder";
import ModelSelector from "./components/ModelSelector";
import DemoReadinessPanel from "./components/DemoReadinessPanel";
import ClusterPanel from "./components/ClusterPanel";
import { useCluster } from "./hooks/useCluster";
import WaterCoolerControls from "./components/WaterCoolerControls";
import HistoryPanel from "./components/HistoryPanel";
import SandboxOrchestrator from "./components/SandboxOrchestrator";
import SandboxRunPanel from "./components/SandboxRunPanel";
import ErrorBoundary from "./components/ErrorBoundary";
import type { ChatMessage, NemoClawSandbox } from "./types";
import { withoutOffThemeIdleMessages } from "./utils/messageFilters";
import { assignTeam, fetchSandboxes } from "./utils/sandboxApi";

const TABS: { id: SidebarTab; label: string }[] = [
  { id: "chat", label: "Chat" },
  { id: "whiteboard", label: "Answer" },
  { id: "activity", label: "Activity" },
  { id: "history", label: "History" },
];

function TeamSummary({ agents }: { agents: { name: string; state: string }[] }) {
  const activeAgents = agents.filter((a) => a.state !== "idle");
  const label = activeAgents.length === 0
    ? `${agents.length} ready`
    : `${activeAgents.length} active`;

  const dots = activeAgents.length === 0 ? agents.slice(0, 7) : activeAgents.slice(0, 7);

  return (
    <div className="flex h-8 shrink-0 items-center gap-2 rounded-lg bg-slate-950/48 px-3 text-[11px] font-semibold text-white/78 ring-1 ring-white/12 backdrop-blur-xl">
      <span className="shrink-0 leading-none">{label}</span>
      <span className="flex shrink-0 items-center gap-1" aria-hidden="true">
        {dots.map((a) => (
          <span
            key={a.name}
            className={`h-1.5 w-1.5 rounded-full ${activeAgents.length === 0 ? "bg-white/28" : "bg-emerald-200/80"}`}
          />
        ))}
      </span>
      {activeAgents.length > 7 && (
        <span className="shrink-0 text-white/42">+{activeAgents.length - 7}</span>
      )}
    </div>
  );
}

function ActiveStatus({ agents }: { agents: { state: string }[] }) {
  const activeCount = agents.filter((a) => a.state !== "idle").length;

  if (activeCount === 0) {
    return (
      <div className="hidden h-8 shrink-0 items-center rounded-lg bg-slate-950/48 px-3 text-[11px] font-semibold leading-none text-white/68 ring-1 ring-white/12 backdrop-blur-xl sm:flex">
        Idle chat
      </div>
    );
  }

  return (
    <div className="hidden h-8 shrink-0 items-center rounded-lg bg-cyan-300/12 px-3 text-[11px] font-semibold leading-none text-cyan-50 ring-1 ring-cyan-100/16 backdrop-blur-xl sm:flex">
      {activeCount} moving
    </div>
  );
}

function HeaderButton({
  children,
  onClick,
  title,
  className = "",
}: {
  children: React.ReactNode;
  onClick?: () => void;
  title?: string;
  className?: string;
}) {
  return (
    <button
      onClick={onClick}
      className={`h-8 shrink-0 rounded-lg bg-slate-950/48 px-3 text-[11px] font-semibold leading-none text-white/75 ring-1 ring-white/12 backdrop-blur-xl transition hover:bg-slate-950/62 hover:text-white ${className}`}
      title={title}
    >
      {children}
    </button>
  );
}

function HeaderStatus({ connected }: { connected: boolean }) {
  return (
    <div
      className={`flex h-8 shrink-0 items-center rounded-lg px-3 text-[11px] font-semibold leading-none ring-1 backdrop-blur-xl ${
        connected
          ? "bg-emerald-300/16 text-emerald-100 ring-emerald-200/20"
          : "bg-rose-300/16 text-rose-100 ring-rose-200/20"
      }`}
    >
      {connected ? "Live" : "Offline"}
    </div>
  );
}

function HeaderPhase({ phase }: { phase: string }) {
  const label = phase === "idle" ? "Idle" : phase[0].toUpperCase() + phase.slice(1);

  return (
    <div className="hidden h-8 shrink-0 items-center rounded-lg bg-slate-950/48 px-3 text-[11px] font-semibold leading-none text-white/68 ring-1 ring-white/12 backdrop-blur-xl sm:flex">
      {label}
    </div>
  );
}

function HeaderCluster({
  connected,
  workflowPhase,
  agents,
  onSetWaterCooler,
  speechLanguage,
  onSetSpeechLanguage,
  onTogglePresentation,
  presentationMode,
  onReset,
  onOpenLobsterBuilder,
  onOpenModelMenu,
  onOpenReadiness,
  activeModel,
}: {
  connected: boolean;
  workflowPhase: string;
  agents: { name: string; state: string }[];
  onSetWaterCooler: (opts: { enabled?: boolean; topic?: string | null }) => void;
  speechLanguage: "en" | "zh";
  onSetSpeechLanguage: (language: "en" | "zh") => void;
  onTogglePresentation: () => void;
  presentationMode: boolean;
  onReset: () => void;
  onOpenLobsterBuilder: () => void;
  onOpenModelMenu: () => void;
  onOpenReadiness: () => void;
  activeModel: { label: string; kind: string } | null;
}) {
  return (
    <div className="pointer-events-auto flex max-w-[min(820px,calc(100vw-260px))] shrink flex-wrap items-start justify-end gap-1.5 max-md:max-w-[calc(100vw-1.5rem)]">
      {workflowPhase !== "idle" && <HeaderPhase phase={workflowPhase} />}
      <TeamSummary agents={agents} />
      <ActiveStatus agents={agents} />
      <div className="relative hidden shrink-0 sm:block">
        <WaterCoolerControls onSetWaterCooler={onSetWaterCooler} />
      </div>
      <button
        type="button"
        onClick={onOpenModelMenu}
        className="hidden h-8 shrink-0 items-center gap-1.5 rounded-lg border border-white/15 bg-slate-950/52 px-2.5 text-[11px] font-semibold text-white/82 ring-1 ring-white/10 backdrop-blur-xl hover:bg-slate-950/72 hover:text-white sm:flex"
        title="Switch the LLM backend that drives the agents"
      >
        <span className="text-[10px] uppercase tracking-wider text-white/45">Model</span>
        <span className="max-w-[180px] truncate">{activeModel?.label ?? "—"}</span>
      </button>
      <HeaderButton
        onClick={() => onSetSpeechLanguage(speechLanguage === "zh" ? "en" : "zh")}
        title={
          speechLanguage === "zh"
            ? "Switch lobster speech back to English"
            : "Switch lobster speech to Mandarin Chinese"
        }
        className="hidden md:block"
      >
        {speechLanguage === "zh" ? "Mandarin" : "English"}
      </HeaderButton>
      <HeaderButton
        onClick={onOpenReadiness}
        title="Check demo readiness across backend, sandboxes, policies, and runtime"
        className="hidden border-emerald-300/32 bg-emerald-300/12 text-emerald-50 hover:bg-emerald-300/24 md:block"
      >
        Demo Ready
      </HeaderButton>
      <HeaderButton
        onClick={onOpenLobsterBuilder}
        title="Build a Claw — spawn a new OpenClaw lobster profile"
        className="border-cyan-300/40 bg-cyan-300/14 text-cyan-50 hover:bg-cyan-300/26"
      >
        🦞 Build a Claw
      </HeaderButton>
      <HeaderButton
        onClick={onTogglePresentation}
        title={presentationMode ? "Exit presentation mode" : "Enter presentation mode"}
        className="hidden lg:block"
      >
        {presentationMode ? "Exit" : "Present"}
      </HeaderButton>
      <HeaderButton
        onClick={onReset}
        title="Reset the session: cancel active runs, clear chat, query, and sandbox teams. Files and policies are untouched."
        className="hidden sm:block"
      >
        Reset
      </HeaderButton>
      <HeaderStatus connected={connected} />
    </div>
  );
}

export default function App() {
  const {
    connected,
    reefState,
    sendQuery,
    resetReef,
    setWaterCooler,
    setSpeechLanguage,
    refreshReefState,
    applySandboxAssignments,
  } = useWebSocket();
  const {
    selectedAgent,
    selectAgent,
    activeTab,
    setActiveTab,
    agentFilter,
    setAgentFilter,
    filteredMessages,
    filteredActivity,
    getAgentMessages,
    getAgentThoughts,
    getAgent,
    workflowPhase,
  } = useReefState(reefState);
  const { cluster, telemetry, assign: assignModel, refresh: refreshCluster } = useCluster();
  const agentNamesKey = reefState.agents.map((a) => a.name).sort().join("|");
  useEffect(() => {
    void refreshCluster();
  }, [agentNamesKey, refreshCluster]);
  // Roster assignments are authoritative for model pins (reef_state may lag).
  const agentsWithModels = cluster.enabled
    ? reefState.agents.map((a) => ({ ...a, model_id: cluster.assignments[a.name] ?? null }))
    : reefState.agents;

  const [presentationMode, setPresentationMode] = useState(false);
  const [commsDockOpen, setCommsDockOpen] = useState(false);
  const [sandboxDockOpen, setSandboxDockOpen] = useState(false);
  // "Build a Claw" modal — state lifted to App level so it can be opened from
  // both the sandbox dock's "+ New" button and the top-level header button.
  const [builderOpen, setBuilderOpen] = useState(false);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const [readinessOpen, setReadinessOpen] = useState(false);
  // Active model name surfaced in the header pill so the user knows what's
  // driving the agents without opening the modal.
  const [activeModel, setActiveModel] = useState<{ label: string; kind: string } | null>(null);
  const refreshActiveModel = useCallback(async () => {
    try {
      const r = await fetch("/models", { cache: "no-store" });
      if (!r.ok) return;
      const j = (await r.json()) as {
        active_id: string;
        profiles: { id: string; label: string; kind: string }[];
      };
      const p = j.profiles.find((x) => x.id === j.active_id);
      if (p) setActiveModel({ label: p.label, kind: p.kind });
    } catch {
      // best-effort — leave previous label up if /models fails momentarily
    }
  }, []);
  useEffect(() => {
    refreshActiveModel();
  }, [refreshActiveModel]);
  const [sandboxNotice, setSandboxNotice] = useState<string | null>(null);
  // Which sandbox is open in the floating Task Monitor (null = closed).
  const [openSandboxName, setOpenSandboxName] = useState<string | null>(null);
  // Latest /sandboxes payload, lifted up so both the Orchestrator dock and the
  // floating monitor can read the same source of truth.
  const [sandboxesIndex, setSandboxesIndex] = useState<NemoClawSandbox[]>([]);
  const refreshSandboxesIndex = useCallback(async () => {
    try {
      const next = await fetchSandboxes();
      setSandboxesIndex(next.sandboxes ?? []);
      return next;
    } catch (err) {
      setSandboxNotice(err instanceof Error ? err.message : "Could not load sandboxes");
      return null;
    }
  }, []);
  const refreshSandboxSurfaces = useCallback(async () => {
    await Promise.all([refreshReefState(), refreshSandboxesIndex()]);
  }, [refreshReefState, refreshSandboxesIndex]);

  useEffect(() => {
    refreshSandboxesIndex();
  }, [refreshSandboxesIndex]);

  useEffect(() => {
    if (!openSandboxName) return;
    refreshSandboxesIndex();
    const id = window.setInterval(refreshSandboxesIndex, 5000);
    return () => window.clearInterval(id);
  }, [openSandboxName, refreshSandboxesIndex]);

  useEffect(() => {
    if (!sandboxesIndex.some((sandbox) => sandbox.configured && !sandbox.live)) return;
    const id = window.setInterval(refreshSandboxesIndex, 5000);
    return () => window.clearInterval(id);
  }, [refreshSandboxesIndex, sandboxesIndex]);

  useEffect(() => {
    if (!sandboxNotice) return;
    const id = window.setTimeout(() => setSandboxNotice(null), 5000);
    return () => window.clearTimeout(id);
  }, [sandboxNotice]);

  const togglePresentation = useCallback(() => {
    setPresentationMode((prev) => {
      const next = !prev;
      if (next) {
        document.documentElement.requestFullscreen?.();
      } else {
        document.exitFullscreen?.();
      }
      return next;
    });
  }, []);

  const selectedAgentInfo = selectedAgent ? getAgent(selectedAgent) : null;
  const selectedAgentThoughts = selectedAgent
    ? getAgentThoughts(selectedAgent)
    : [];
  const selectedAgentMessages = selectedAgent
    ? getAgentMessages(selectedAgent)
    : [];

  // For the canvas speech bubbles - pass all recent "speak" messages
  const recentSpeakMessages = useMemo(
    () =>
      withoutOffThemeIdleMessages(reefState.messages).map((m) => ({
          id: m.id,
          agent: m.agent,
          target: m.target,
          message: m.message,
          type: m.type,
          timestamp: m.timestamp,
        })),
    [reefState.messages]
  );
  const sandboxBusyCount = reefState.agents.filter(
    (agent) => agent.state === "coding" && Boolean(agent.sandbox_name)
  ).length;
  const sandboxSceneKey = useMemo(
    () => sandboxesIndex.map((sandbox) => `${sandbox.name}:${sandbox.home_room}:${sandbox.display_name ?? ""}`).join("|"),
    [sandboxesIndex],
  );
  const readinessSandboxName = useMemo(
    () =>
      openSandboxName
      ?? sandboxesIndex.find((sandbox) => sandbox.isDefault)?.name
      ?? sandboxesIndex[0]?.name
      ?? null,
    [openSandboxName, sandboxesIndex],
  );

  const assignAgentToSandbox = useCallback(
    async (agentName: string, sandboxName: string) => {
      try {
        const status = await fetchSandboxes();
        const sandbox = status.sandboxes?.find((item) => item.name === sandboxName);
        const existing = Array.isArray(sandbox?.assigned_agents) ? sandbox.assigned_agents : [];
        const nextTeam = Array.from(new Set([...existing, agentName]));

        const result = await assignTeam(sandboxName, nextTeam);
        applySandboxAssignments(result.assignments ?? { [sandboxName]: nextTeam });
        await refreshReefState();
        setSandboxDockOpen(true);
      } catch (err) {
        const message = err instanceof Error ? err.message : "Could not assign lobster to sandbox";
        console.warn("[sandbox] map assignment failed", err);
        setSandboxNotice(message);
      }
    },
    [applySandboxAssignments, refreshReefState]
  );

  return (
    <div className={`h-screen overflow-hidden bg-[#07333c] text-slate-900 ${presentationMode ? "presentation-mode" : ""}`}>
      <div className="absolute inset-0">
        <ErrorBoundary label="Scene">
          <ThreeUnderwaterMap
            key={sandboxSceneKey}
            agents={agentsWithModels}
            modelColors={Object.fromEntries(cluster.roster.map((m) => [m.id, m.color]))}
            sandboxes={sandboxesIndex}
            selectedAgent={selectedAgent}
            onSelectAgent={selectAgent}
            onAssignAgentToSandbox={assignAgentToSandbox}
            onOpenSandbox={setOpenSandboxName}
            messages={recentSpeakMessages}
            hasActiveQuery={!!reefState.current_query}
          />
        </ErrorBoundary>
      </div>

      <header className="pointer-events-none absolute left-5 right-5 top-5 z-20 flex items-start justify-between gap-3 max-md:left-3 max-md:right-3 max-md:top-3">
        <div className="pointer-events-auto rounded-xl border border-white/15 bg-slate-950/52 px-4 py-3 text-white shadow-[0_18px_60px_rgba(4,22,31,0.22)] backdrop-blur-md max-sm:hidden">
          <div className="min-w-0">
            <h1 className="text-base font-semibold">
              NemoClaw Reef
            </h1>
            <p className="mt-0.5 text-[11px] font-medium text-white/58 max-sm:hidden">OpenClaw profiles in shared sandboxes</p>
          </div>
        </div>
        <HeaderCluster
          connected={connected}
          workflowPhase={workflowPhase}
          agents={reefState.agents}
          onSetWaterCooler={setWaterCooler}
          speechLanguage={reefState.speech_language}
          onSetSpeechLanguage={setSpeechLanguage}
          onTogglePresentation={togglePresentation}
          presentationMode={presentationMode}
          onReset={resetReef}
          onOpenLobsterBuilder={() => setBuilderOpen(true)}
          onOpenModelMenu={() => setModelMenuOpen(true)}
          onOpenReadiness={() => setReadinessOpen(true)}
          activeModel={activeModel}
        />
      </header>

      <HealthBanner />

      {cluster.enabled && !presentationMode && (
        <div className="pointer-events-none absolute right-5 top-24 z-10">
          <ClusterPanel cluster={cluster} telemetry={telemetry} onSelectAgent={selectAgent} />
        </div>
      )}

      {sandboxNotice && (
        <div
          role="status"
          className="pointer-events-auto absolute left-1/2 top-20 z-30 -translate-x-1/2 rounded-md border border-rose-300/30 bg-rose-500/20 px-4 py-2 text-[12px] font-semibold text-rose-50 shadow-[0_18px_60px_rgba(4,22,31,0.32)] backdrop-blur-md"
        >
          {sandboxNotice}
        </div>
      )}

      <section
        className={`pointer-events-auto absolute z-20 flex overflow-hidden rounded-lg border border-white/18 bg-slate-950/46 shadow-[0_24px_80px_rgba(4,22,31,0.24)] backdrop-blur-md transition-[width,height,max-height,opacity,transform] duration-300 ease-out max-md:top-auto ${
          commsDockOpen
            ? `p-2 opacity-100 ${presentationMode ? "right-5 bottom-40 h-[72vh] max-h-[760px] w-[820px]" : "right-5 bottom-40 h-[68vh] max-h-[680px] w-[760px]"} max-md:left-3 max-md:right-3 max-md:bottom-28 max-md:h-[40vh] max-md:!w-auto`
            : "right-5 bottom-32 h-11 w-[172px] p-0 opacity-95 hover:opacity-100 max-md:right-3 max-md:bottom-28"
        }`}
      >
        {!commsDockOpen ? (
          <button
            type="button"
            onClick={() => setCommsDockOpen(true)}
            className="flex h-full w-full items-center justify-between gap-3 px-3 text-left text-white"
            title="Open comms"
            aria-label="Open comms"
          >
            <span className="min-w-0">
              <span className="block truncate text-[11px] font-bold uppercase leading-4 text-white/40">
                Dock
              </span>
              <span className="block truncate text-[12px] font-semibold leading-4 text-white/86">
                Comms Stream
              </span>
            </span>
            <span className="grid h-6 shrink-0 place-items-center rounded bg-cyan-300/16 px-2 text-[10px] font-bold leading-none text-cyan-100">
              Open
            </span>
          </button>
        ) : (
          <>
            <div className="flex min-h-0 flex-1">
              <nav className="flex w-[108px] shrink-0 flex-col border-r border-white/10 bg-slate-950/18 pr-2">
                <div className="mb-1 flex items-center justify-between gap-2 px-2 pt-1.5 text-[10px] font-bold uppercase leading-5 text-white/35">
                  <span>Dock</span>
                  <button
                    type="button"
                    onClick={() => setCommsDockOpen(false)}
                    className="grid h-6 w-6 place-items-center rounded-md bg-white/[0.08] text-sm font-semibold leading-none text-white/50 transition hover:bg-white/[0.13] hover:text-white"
                    title="Collapse comms"
                    aria-label="Collapse comms"
                  >
                    -
                  </button>
                </div>
                {TABS.map((tab) => {
                const isActive = activeTab === tab.id;
                const count =
                  tab.id === "chat" ? filteredMessages.length :
                  tab.id === "activity" ? filteredActivity.length :
                  tab.id === "whiteboard" ? reefState.whiteboard.length :
                  0;
                const isWhiteboard = tab.id === "whiteboard" && count > 0;

                return (
                  <button
                    key={tab.id}
                    onClick={() => setActiveTab(tab.id)}
                    className={`flex h-9 items-center justify-between gap-2 border-l-2 px-2 py-0 text-left text-[12px] font-semibold leading-4 transition-all ${
                      isActive
                        ? "border-cyan-300 bg-white/[0.09] text-white"
                        : "border-transparent text-white/54 hover:bg-white/[0.06] hover:text-white"
                    }`}
                  >
                    <span className="truncate">{tab.label}</span>
                    {count > 0 && (
                      <span className={`inline-grid h-5 min-w-5 shrink-0 place-items-center rounded px-1 text-[10px] font-bold leading-none ${
                        isWhiteboard
                          ? "bg-rose-500 text-white"
                          : isActive
                            ? "bg-cyan-300/18 text-cyan-100"
                            : "bg-white/12 text-white/62"
                      }`}>
                        {count}
                      </span>
                    )}
                  </button>
                );
              })}
              </nav>

              <div className="min-h-0 flex-1 overflow-hidden pl-2">
                {activeTab === "chat" && (
                  <ChatPanel
                    messages={filteredMessages}
                    agentFilter={agentFilter}
                    onFilterChange={setAgentFilter}
                    thinkingAgents={reefState.thinking_agents}
                  />
                )}
                {activeTab === "activity" && (
                  <ActivityPanel
                    activity={filteredActivity}
                    agentFilter={agentFilter}
                    onFilterChange={setAgentFilter}
                  />
                )}
                {activeTab === "history" && (
                  <HistoryPanel />
                )}
                {activeTab === "whiteboard" && (
                  <Whiteboard entries={reefState.whiteboard} />
                )}
              </div>
            </div>
          </>
        )}
      </section>

      <div
        className={`absolute left-5 z-20 max-lg:hidden overflow-hidden rounded-lg transition-all duration-300 ease-out ${
          sandboxDockOpen
            ? "top-24 bottom-32 w-[min(46vw,820px)] opacity-100"
            : "bottom-32 h-11 w-[190px] opacity-95 hover:opacity-100"
        }`}
      >
        {sandboxDockOpen ? (
          <ErrorBoundary label="Sandbox Dock">
            <SandboxOrchestrator
              agents={reefState.agents}
              messages={reefState.messages}
              onCollapse={() => setSandboxDockOpen(false)}
              onStateRefresh={refreshReefState}
              onSandboxAssignments={applySandboxAssignments}
              onOpenMonitor={setOpenSandboxName}
              onSandboxesChange={setSandboxesIndex}
              onOpenLobsterBuilder={() => setBuilderOpen(true)}
            />
          </ErrorBoundary>
        ) : (
          <button
            type="button"
            onClick={() => setSandboxDockOpen(true)}
            className="pointer-events-auto flex h-full w-full items-center justify-between gap-3 rounded-lg border border-white/18 bg-slate-950/48 px-3 text-left text-white shadow-[0_24px_80px_rgba(4,22,31,0.24)] backdrop-blur-md"
            title="Open sandboxes"
            aria-label="Open sandboxes"
          >
            <span className="min-w-0">
              <span className="block truncate text-[11px] font-bold uppercase leading-4 text-white/40">
                NemoClaw
              </span>
              <span className="block truncate text-[12px] font-semibold leading-4 text-white/86">
                Sandboxes
              </span>
            </span>
            <span className="grid h-6 shrink-0 place-items-center rounded bg-cyan-300/16 px-2 text-[10px] font-bold leading-none text-cyan-100">
              Open
            </span>
          </button>
        )}
      </div>

      <div className="absolute bottom-5 left-1/2 z-20 w-[min(760px,calc(100vw-2.5rem))] -translate-x-1/2 max-md:bottom-3 max-md:w-[calc(100vw-1.5rem)]">
        <QueryInput
          onSubmit={sendQuery}
          currentQuery={reefState.current_query}
          connected={connected}
          sandboxBusyCount={sandboxBusyCount}
        />
      </div>

      {openSandboxName && (() => {
        const sandbox = sandboxesIndex.find((s) => s.name === openSandboxName);
        if (!sandbox) return null;
        const messages: ChatMessage[] = reefState.messages.filter(
          (m) => m.sandbox_name === openSandboxName
        );
        const consoleLines = reefState.sandbox_consoles[openSandboxName] ?? [];
        return (
          <ErrorBoundary label="Task Monitor">
            <SandboxRunPanel
              sandbox={sandbox}
              messages={messages}
              consoleLines={consoleLines}
              onClose={() => setOpenSandboxName(null)}
              onAfterChange={refreshSandboxSurfaces}
              onLocalRename={(name, displayName) =>
                setSandboxesIndex((prev) =>
                  prev.map((s) =>
                    s.name === name ? { ...s, display_name: displayName } : s
                  )
                )
              }
            />
          </ErrorBoundary>
        );
      })()}

      {selectedAgentInfo && (
        <ErrorBoundary label="Lobster Detail">
          <LobsterDetailModal
            agent={selectedAgentInfo}
            cluster={cluster}
            onAssignModel={assignModel}
            thoughts={selectedAgentThoughts}
            recentMessages={selectedAgentMessages}
            onClose={() => selectAgent(null)}
          />
        </ErrorBoundary>
      )}

      <ErrorBoundary label="Lobster Builder">
        <LobsterBuilder
          open={builderOpen}
          onClose={() => setBuilderOpen(false)}
          onSpawned={refreshReefState}
        />
      </ErrorBoundary>

      <ErrorBoundary label="Model Selector">
        <ModelSelector
          open={modelMenuOpen}
          onClose={() => setModelMenuOpen(false)}
          onActiveChanged={refreshActiveModel}
        />
      </ErrorBoundary>

      <ErrorBoundary label="Demo Readiness">
        <DemoReadinessPanel
          open={readinessOpen}
          sandboxName={readinessSandboxName}
          onClose={() => setReadinessOpen(false)}
        />
      </ErrorBoundary>
    </div>
  );
}
