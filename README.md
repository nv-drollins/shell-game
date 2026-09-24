# NemoClaw Reef

NemoClaw Reef is a visual workbench over NemoClaw/OpenShell sandboxes. It shows
live sandbox workspaces, visible OpenClaw agents, policy state, network-rule
recommendations, run output, diagnostics, and artifacts in one browser UI. It
runs against **any OpenAI-compatible model backend** — a local vLLM, Ollama,
SGLang, or a remote endpoint such as OpenAI — on any Linux box, with or
without a GPU.

```text
Model server (OpenAI-compatible)   e.g. vLLM :8000 / Ollama :11434 / remote
        ^
        |  chat completions
FastAPI backend            :8001   nemoclaw_reef.main:app
        ^
        |  REST + WebSocket
React + Vite frontend      :4454   the reef UI
```

NemoClaw, OpenShell, and OpenClaw run on the same host as the backend.
Sandboxes reach a loopback-local model through `host.openshell.internal`; a
remote/LAN model URL is reused as-is. `./reef up` works this out for you.

## Requirements

- Linux (x86_64 or aarch64), `git`, Python 3.10+ (3.12 recommended), `curl`
- Docker usable without sudo (`docker info` works)
- Outbound access to github.com, registry.npmjs.org, pypi.org, ghcr.io,
  www.nvidia.com — `./reef check` verifies all of this
- Node.js ≥ 22 and the host CLIs (`nemoclaw`, `openshell`, `openclaw`) are
  installed by `./reef setup` if missing

## Quickstart

```bash
git clone --branch main https://gitlab-master.nvidia.com/calebk/nemoclaw-reef.git && cd nemoclaw-reef
./reef setup                # host CLIs + Node (one-time; safe to re-run)

# Point at any OpenAI-compatible endpoint (or see "Local vLLM" below):
export NEMOCLAW_REEF_LLM_BASE_URL=http://localhost:11434/v1
export NEMOCLAW_REEF_LLM_API_KEY=<key-if-needed>

./reef up                   # sandboxes + backend + frontend
```

Open `http://<host>:4454`. The model id is auto-detected from the endpoint;
set `NEMOCLAW_REEF_LLM_MODEL` to pin it. Instead of exporting variables you
can `cp .env.example backend/.env` and edit — that file documents every
setting.

The first `./reef up` onboards four starter sandboxes (pulls container
images — takes a few minutes). Everything is idempotent: re-running `up`
leaves healthy services untouched.

> Model on another machine? Sandboxes must be allowed to reach it: after the
> first denied request, open **Policies** in the UI and approve the proposed
> rule for the model host.

## Local vLLM (optional, NVIDIA GPU)

```bash
VLLM_INSTALL_IF_MISSING=1 ./reef vllm     # serves on :8000
./reef up
```

- `VLLM_MODEL` is an example default (`Qwen/Qwen3.6-27B-FP8`, needs a
  large-VRAM GPU) — override it for your hardware, e.g.
  `VLLM_MODEL=Qwen/Qwen3-8B VLLM_SERVED_MODEL_NAME=qwen3-8b ./reef vllm`.
- For Qwen models set `VLLM_TOOL_CALL_PARSER=qwen3_xml` (OpenClaw tool calls
  need it).
- Multi-GPU host: pick the serving GPU with `CUDA_VISIBLE_DEVICES=1 ./reef vllm`
  (indices follow `nvidia-smi`; the launcher pins `CUDA_DEVICE_ORDER=PCI_BUS_ID`).
- Building vLLM needs `sudo apt install -y python3-dev build-essential`.
- Restart explicitly with `VLLM_RESTART=1 ./reef vllm`. See
  `scripts/launch_vllm.sh` for all knobs (MTP speculative decoding included).

## Everyday commands

| Command | What it does |
| --- | --- |
| `./reef up` | Start (or verify) sandboxes, backend, frontend |
| `./reef down` | Stop frontend + backend (`--all` also stops vLLM) |
| `./reef status` | Ports, health, PIDs, model, sandbox liveness |
| `./reef check` | Read-only doctor: prereqs, network, ports, endpoint |
| `./reef vllm` | Start the optional local model server |
| `./reef setup` | Install/repair host prerequisites |

Logs land in `/tmp/nemoclaw-reef-{backend,frontend,vllm}.log`.

## Configuration

The backend reads `NEMOCLAW_REEF_*` environment variables, from the shell or
from `backend/.env`. **`.env.example` is the complete, documented reference**
(a test keeps it in sync with the code). The ones you're most likely to set:

| Variable | Purpose |
| --- | --- |
| `NEMOCLAW_REEF_LLM_BASE_URL` | OpenAI-compatible base URL for the backend's LLM calls |
| `NEMOCLAW_REEF_LLM_MODEL` | Served model id (auto-detected by `./reef up` when unset) |
| `NEMOCLAW_REEF_LLM_API_KEY` | API key for the endpoint |
| `NEMOCLAW_REEF_LLM_KIND` | Client behavior: `auto` \| `openai` \| `ollama` |
| `NEMOCLAW_REEF_NEMOCLAW_ENDPOINT_URL` | Model URL sandboxes use (computed when unset) |
| `NEMOCLAW_REEF_SANDBOX_MAX_CONCURRENT_OPENCLAW_RUNS` | Cap on concurrent OpenClaw runs |
| `NEMOCLAW_REEF_AUTONOMY_ENABLED` | `false` disables idle reef chatter |
| `NEMOCLAW_REEF_TAVILY_API_KEY` | Optional web-search key for the reef research tool |

## Sandboxes

`./reef up` creates or syncs the four starter sandboxes
(`nemoclaw-clawdia`, `nemoclaw-captain`, `nemoclaw-pearl`,
`nemoclaw-snips`) and pins them to the configured model. Repair or
customize anytime:

```bash
backend/.venv/bin/python -m nemoclaw_reef.sandbox_onboard            # starters
backend/.venv/bin/python -m nemoclaw_reef.sandbox_onboard --sandboxes my-box
nemoclaw status --json                                               # live state
```

If the UI shows a sandbox as not live, run `./reef up` again.

## Policies and resets

Two policy layers govern every sandbox:

- **NemoClaw presets** — coarse capability bundles (`npm`, `pypi`, `github`,
  `local-inference`, …), toggled in the Policies tab with a dry-run preview
  before anything is applied.
- **OpenShell network rules** — approval-after-deny. A blocked outbound
  request is denied, recorded, and proposed as a minimal rule you approve or
  reject in the Policies tab.

Reset actions nest, smallest to largest:

| Action | Where | Scope |
| --- | --- | --- |
| **Reset** | header | Session: cancels active runs, clears chat, query, and team assignments. No files or policies change. |
| **Clear files** | Task Monitor | One sandbox's workspace/run files (archived first). |
| **Reset Booth** | sandbox dock | Session + all workspace files + pending rule requests + visitor-built agents; restores the starter roster. Approved/rejected rule history is retained. |
| **Factory reset policies** | Policies tab (or the Reset Booth checkbox) | Rebuilds the sandbox from its baseline and **erases network-rule history** — previously decided endpoints ask for approval again. Takes minutes per sandbox. |

## Validate

```bash
./reef status                                  # everything up?
python3 scripts/demo_e2e.py \
  --base http://127.0.0.1:4454 \
  --sandbox nemoclaw-snips \
  --task-timeout-seconds 420 --json            # end-to-end smoke test

( cd backend && .venv/bin/python -m pytest -q )  # unit tests (offline)
( cd frontend && npm run build )                 # typecheck + build
```

The only expected warning is `Hermes command not configured` — crab agents
are visual-only unless you set `NEMOCLAW_REEF_HERMES_COMMAND`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `./reef setup` can't download a CLI | Firewall. `./reef check` shows which channel is blocked; use `HTTPS_PROXY=...` or an allowlist. |
| `docker` permission denied | `sudo usermod -aG docker $USER`, then log out and back in. |
| Model unavailable in the UI | `curl $NEMOCLAW_REEF_LLM_BASE_URL/models` — fix the endpoint or unset `NEMOCLAW_REEF_LLM_MODEL` to auto-detect. |
| Sandbox not live | `./reef up` again; inspect with `nemoclaw status --json`. |
| Port already in use | `./reef status` names the holder; `./reef down` stops reef services. |
| Idle reef chatter stops | `./reef down && ./reef up` (restarts backend + frontend; the model server stays up). |

Running a physical booth? See [docs/booth-runbook.md](docs/booth-runbook.md).

Presenting? Follow [docs/demo-script.md](docs/demo-script.md). Building agents / sandbox isolation / adding a Spark: [docs/agents-and-sandboxes.md](docs/agents-and-sandboxes.md).
Two DGX Sparks? See [docs/cluster.md](docs/cluster.md): each agent can run on its own model on either node, with live per-Spark telemetry.

## Repository shape

```text
reef              one entry point: setup | check | vllm | up | down | status
backend/src/nemoclaw_reef/
  integrations/   NemoClaw, OpenShell, OpenClaw, Hermes, subprocess adapters
  services/       run coordination, policy factory reset
  agents/         reef agent profiles and orchestration
  reef/           idle chat and query workflow
  routes/         FastAPI route modules
  state/          reef state, layout, persistence
  sandbox_onboard.py   starter-sandbox provisioning (CLI twin of POST /sandboxes)
frontend/src/
  components/     reef UI, task monitor, builder, panels
  hooks/          websocket transport and derived UI state
  utils/          sandbox API client, config, quick-start scenarios
scripts/          lib.sh, bootstrap.sh, launch_vllm.sh, demo_e2e.py
```
