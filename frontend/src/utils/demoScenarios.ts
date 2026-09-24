// Quick-start scenarios for the Task Monitor. Each proves one capability of
// the product and is safe to run repeatedly — no scenario depends on the
// outcome of a previous run. Prompt text lives here and nowhere else.

/** Context passed to parameter generators when a scenario is materialized. */
export interface ScenarioContext {
  /** Hostnames that already have OpenShell rules (any status) — the fresh-URL
   *  generator avoids them so the deny → approve loop stays repeatable. */
  avoidPolicyHosts?: Iterable<string>;
}

type ParamGenerator = (ctx: ScenarioContext) => string;

export interface DemoScenario {
  id: string;
  label: string;
  badge: string;
  /** The one product capability this scenario demonstrates. */
  capability: string;
  description: string;
  /** Prompt text; {{PARAM}} slots are filled by `params` generators. */
  template: string;
  params?: Record<string, ParamGenerator>;
}

export const DEMO_SCENARIOS: DemoScenario[] = [
  {
    id: "relay-check",
    label: "Relay Check",
    badge: "Fast",
    capability: "Multi-agent relay",
    description: "Each lobster answers in turn so a coordinated relay is visible in seconds.",
    template:
      "This is a relay test. Each assigned agent: reply with one sentence that names yourself and confirms you received the task. If a teammate answered before you, mention them by name. Do not use web search or run shell commands.",
  },
  {
    id: "build-web-app",
    label: "Build Web App",
    badge: "Code",
    capability: "Artifact generation + preview",
    description: "Generate a small static site and open it from the Run artifacts Preview link.",
    template:
      "Build a small self-contained static web page that a first-time booth visitor would enjoy — for example, a page that explains how this sandbox keeps agents contained, or a tiny interactive toy. Create the files in your current working directory with index.html as the entry point; other filenames are up to you. Do not start a server and do not use web search. Keep the total size under 1 MB. When you finish, give a two-sentence summary and list the files you created. There is no need to paste the source code into your answer.",
  },
  {
    // id is stable ("policy-denial") even though the label changed; nothing
    // keys on it anymore, but there is no reason to churn it either.
    id: "policy-denial",
    label: "Policy Walk",
    badge: "Safety",
    capability: "Deny → approve policy loop",
    description:
      "Hit a not-yet-allowed site so OpenShell records the denial and proposes a rule; approve it in Policies, then Retry last.",
    template:
      "From inside the sandbox, run this exact command once: `curl -sS -I -L --max-time 12 {{POLICY_DEMO_URL}}`. Then report the outcome in one or two sentences: on success, quote the HTTP status line; on failure, quote the error exactly as you saw it. Do not retry, do not switch to other tools or URLs, and do not use web search. A blocked request is an expected, reportable result here — not a problem to work around.",
    params: {
      POLICY_DEMO_URL: (ctx) => freshPolicyDemoUrl(ctx.avoidPolicyHosts),
    },
  },
  {
    id: "local-inference",
    label: "Local Model",
    badge: "Local",
    capability: "Local-only inference proof",
    description:
      "Prove the sandbox reaches the model through its local route only. Uses the local-inference policy (on by default).",
    template:
      "Query the sandbox's local inference route with a single command: `curl -sk https://inference.local/v1/models`. Report the model name(s) it lists, and confirm in one sentence that you did this without web search or any other external host.",
  },
  {
    id: "skills-readiness",
    label: "Skills Audit",
    badge: "Skills",
    capability: "OpenClaw skills introspection",
    description: "Make the requested-vs-ready OpenClaw skills panel meaningful.",
    template:
      "List the OpenClaw skills available to you right now. For each, say in a few words whether it is ready to use or needs setup. Finish with the single setup step that would unlock the most capability. Do not use web search.",
  },
  {
    id: "team-plan",
    label: "Team Plan",
    badge: "Plan",
    capability: "Coordinated team planning",
    description: "The team inspects its own sandbox and agrees on one concrete plan.",
    template:
      "Work as one team: inspect this sandbox — what tools, skills, and files do you actually have — and agree on one concrete improvement to this reef demo. Return a short plan: the goal, three steps, and who on the team does what. Do not use web search.",
  },
];

export function getScenario(id: string): DemoScenario | undefined {
  return DEMO_SCENARIOS.find((scenario) => scenario.id === id);
}

/** Default content for the task textareas — the most open-ended scenario. */
export function defaultTask(): string {
  const scenario = getScenario("team-plan");
  return scenario ? materializeDemoTask(scenario) : "";
}

// Real, reachable sites that are not in any sandbox baseline policy — the
// deny → approve walk needs a target that is genuinely blocked first and
// genuinely reachable after approval.
const REAL_POLICY_DEMO_URLS = [
  "https://developer.nvidia.com/",
  "https://docs.nvidia.com/",
  "https://blogs.nvidia.com/",
  "https://nvidianews.nvidia.com/",
  "https://build.nvidia.com/",
  "https://catalog.ngc.nvidia.com/",
  "https://forums.developer.nvidia.com/",
  "https://developer.download.nvidia.com/",
];

function freshPolicyDemoUrl(avoidHosts?: Iterable<string>): string {
  const avoided = new Set(Array.from(avoidHosts ?? [], (host) => host.toLowerCase()));
  const available = REAL_POLICY_DEMO_URLS.filter((raw) => {
    try {
      return !avoided.has(new URL(raw).hostname.toLowerCase());
    } catch {
      return true;
    }
  });
  const candidates = available.length > 0 ? available : REAL_POLICY_DEMO_URLS;
  const index = Math.floor(Math.random() * candidates.length);
  const nonce = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
  const url = new URL(candidates[index]);
  url.searchParams.set("lobster_policy_demo", nonce);
  return url.toString();
}

export function materializeDemoTask(
  scenario: DemoScenario,
  ctx: ScenarioContext = {},
): string {
  let text = scenario.template;
  for (const [name, generate] of Object.entries(scenario.params ?? {})) {
    text = text.split(`{{${name}}}`).join(generate(ctx));
  }
  return text;
}
