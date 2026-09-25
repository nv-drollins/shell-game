# 🦞 Claw & Order

**NemoClaw Reef on a two-DGX-Spark cluster.** A browser-based "reef" of AI
agents (lobsters) that work in real, isolated **NVIDIA NemoClaw / OpenShell
sandboxes**. Each agent runs on its own model on one of the two Sparks, with
live per-Spark GPU telemetry. Agents write and run real code, network egress
is deny-by-default with human approval, and sandboxes provably can't see each
other.

Built on [NemoClaw Reef](#credits) (Caleb Kim, originally *Office Agents*) and
extended with cluster mode, per-agent model routing, reliability fixes for
local models, a one-command installer, and a rehearsed booth demo script.

```text
 Spark 1 (head)                                   Spark 2 (worker)
 ┌───────────────────────────────────────────┐    ┌──────────────────────────────────────┐
 │ Reef UI :4454  ◄── browsers               │    │ reef-nemotron :8000                  │
 │ Reef backend :8001                        │    │   Nemotron 3.5 Lightning 30B NVFP4   │
 │ 4 NemoClaw sandboxes (OpenShell) ─────────┼───►│   + DSpark speculative decoding      │
 │   │ scoped egress, one rule per model     │    │ reef-coder :8010                     │
 │   ▼                                       │    │   Qwen3-Coder 30B-A3B FP8            │
 │ reef-vllm :8000  Qwen3.6 35B-A3B NVFP4    │    └──────────────────────────────────────┘
 └───────────────────────────────────────────┘
```

| Agent | Role | Model | Spark |
|---|---|---|---|
| Clawdia | researcher | Nemotron 3.5 Lightning | 2 |
| Shelldon | analyst | Nemotron 3.5 Lightning | 2 |
| Coraline | critic / fact-checker | Nemotron 3.5 Lightning | 2 |
| Snips | coder | Qwen3-Coder 30B | 2 |
| Reefus | planner | Qwen3.6 35B | 1 |
| Pearl | writer | Qwen3.6 35B | 1 |
| Captain Claw | lead | Qwen3.6 35B | 1 |

You can reassign any agent's model live from the UI.

---

## 📖 Presenting? Start here

| Doc | What's in it |
|---|---|
| **[docs/demo-script.md](docs/demo-script.md)** | **The booth demo:** a 7–8 min beat-by-beat script with talk track, measured timings, "Ask the team" question bank, sandbox team tasks, tips, reset between visitors, FAQ, troubleshooting |
| **[docs/agents-and-sandboxes.md](docs/agents-and-sandboxes.md)** | Visitors building their own agent (every builder setting explained, limits), how sandboxes work and differ, the **"two teams, zero crosstalk" isolation demo**, adding another Spark |
| **[docs/offline-bundle.md](docs/offline-bundle.md)** | **Taking it to a show with no internet:** build a USB bundle (models, images, tools) at home, install from it on site |
| [docs/cluster.md](docs/cluster.md) | How per-agent cross-node model routing works under the hood |
| [docs/booth-runbook.md](docs/booth-runbook.md) | Upstream venue checklist (daily start, between visitors) |

---

## Prerequisites

**Hardware / OS**
- **2 × NVIDIA DGX Spark (GB10)** on the same network (clustered) and able to
  reach each other on TCP **8000** and **8010**. One can run everything
  alone, with fewer models: see `--single`.
- Ubuntu 24.04 (DGX OS), aarch64, **~80 GB free disk** on the head and
  **~130 GB** on the worker.

**Already installed and configured on both nodes** (the installer checks
these but does not install them):
- **Docker**, usable by your user without sudo (`docker info` works; the user
  is in the `docker` group).
- **NVIDIA Container Toolkit** configured for Docker (`docker run --gpus all`
  works).
- `curl`, `git`, `python3` (≥ 3.10) with venv support. The head node also
  needs `strings` (binutils). All are present on stock DGX OS.

**Access**
- **Key-based SSH from the head node to the worker**, as a normal user. No
  sudo is needed anywhere. If it isn't set up, the installer stops and prints
  the two commands to fix it (`ssh-keygen` + `ssh-copy-id`).
- Internet on both nodes during install, for Hugging Face, Docker Hub,
  nvidia.com, npm, GitHub, and PyPI. Beat 4 of the demo (deny → approve)
  also uses it at show time.
- **Optional:** a Hugging Face token. All models are public; a token only
  raises download rate limits. It's used for the download and never written
  to disk.

**The installer never uses `sudo` and never assumes IP addresses.** If
something genuinely needs root (e.g. adding you to the `docker` group), it
stops and prints the exact command for an admin to run.

## Install

On the **head** Spark (the one that will host the sandboxes and the UI):

```bash
git clone https://github.com/nv-drollins/claw-and-order.git
cd claw-and-order
./install.sh --check      # optional: preflight both nodes, changes nothing
./install.sh
```

It asks for:
1. **This Spark's address**: how the worker and your browser reach the head
   (auto-detected; press Enter).
2. **The worker Spark's address and SSH user.**
3. **Model cache directory** (default `~/.cache/huggingface`, same path on
   both nodes).
4. **Hugging Face token** (optional; press Enter to skip).

Answers (never the token) are saved to `.reef-cluster.conf`, so re-runs don't
ask again. Unattended install:

```bash
REEF_WORKER_HOST=10.0.0.12 REEF_WORKER_USER=nvidia HF_TOKEN=hf_xxx ./install.sh --yes
```

**What it does** (every step is idempotent; safe to re-run after any failure):

| Step | Action | First-run time |
|---|---|---|
| 1 | Preflight both nodes: Docker, GPU, disk, tools, SSH | seconds |
| 2 | Pull the pinned vLLM image (`vllm/vllm-openai:v0.30.0`), download ~75 GB of weights, and start the models **one at a time**. Worker: Nemotron (:8000) then Qwen3-Coder (:8010). Head: Qwen3.6 35B (:8000). Containers auto-restart on reboot and run **offline** (`HF_HUB_OFFLINE=1`) after download. | 30–60 min (downloads) |
| 3 | Install host CLIs in user space: Node 22 (nvm), **NemoClaw pinned to v0.0.124**, OpenShell, OpenClaw | 3–5 min |
| 4 | Generate `backend/.env`: model roster, per-agent model pins, cluster nodes | seconds |
| 5 | Create the 4 sandboxes, then start the backend and UI (`./reef up`) | 4–6 min |
| 6 | Run the upstream end-to-end smoke test (real agents in a real sandbox) | ~1 min |

When it finishes, open **`http://<head-address>:4454`**.

Flags: `--check` (preflight only) · `--single` (one Spark, Qwen3.6 only) ·
`--yes` (no prompts) · `--skip-e2e`. The full log goes to `.install.log`.

> **Why NemoClaw is pinned to v0.0.124:** v0.0.129 ships OpenClaw 2026.9.1,
> which changed its agent config format and turned off live config reload.
> Reef's per-task agent setup then fails. The installer installs the pinned
> version.

## Offline install (USB bundle, no internet at the venue)

Build once at home on a working install, then install at the show from the
drive. No downloads on site.

```bash
# at home (online), after ./install.sh has succeeded:
scripts/offline/make-bundle.sh /media/$USER/<USB>/claw-and-order-offline   # ~83 GB

# at the show (no internet), on the head Spark:
cd /media/$USER/<USB>/claw-and-order-offline && ./install-offline.sh
```

The bundle holds all four models, the vLLM and NemoClaw sandbox images,
Node/NemoClaw/OpenShell, and every Python/JS dependency, plus checksums.
The worker gets its share over the cluster LAN, so one drive is enough.
Details, drive requirements, and what does and doesn't work offline:
**[docs/offline-bundle.md](docs/offline-bundle.md)**.

## Everyday operation

```bash
./reef status                         # UI, backend, model, sandboxes
./reef up | ./reef down               # app tiers (models keep running)
./reef down --all                     # also stops the model containers on BOTH Sparks
./install.sh                          # start everything again after down --all (skips done steps, ~17 min for model load)
scripts/cluster/models.sh status      # head models
ssh <worker> bash ~/.claw-and-order/models.sh status   # worker models
```

- After a reboot the models come back by themselves. Run `./reef up` to start
  the UI again.
- Between visitors: **Reset** (header) or **Reset Booth** (sandbox dock). See
  the demo script.
- Logs: `/tmp/nemoclaw-reef-{backend,frontend}.log`,
  `docker logs reef-vllm|reef-nemotron|reef-coder`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Installer: `cannot SSH to … without a password` | Run the `ssh-keygen` / `ssh-copy-id` lines it prints, then re-run. |
| Installer: `docker is not usable by <user>` | An admin runs `sudo usermod -aG docker <user>`; log out and in; re-run. |
| `head cannot reach http://<worker>:8000` | Open TCP 8000/8010 between the Sparks (cluster network / firewall). |
| A model never becomes ready | The installer prints its last log lines. Re-run `./install.sh`; it resumes and skips finished steps. |
| Cluster card says `offline` | Head→worker SSH isn't working for telemetry. Models may still be fine. |
| Agent answers but code never ran | That sandbox isn't Ready: `openshell sandbox list`, then `./reef up`. |

More in [docs/demo-script.md](docs/demo-script.md#if-something-looks-wrong).

## What we changed vs upstream NemoClaw Reef

- **Cluster mode** (`backend/src/nemoclaw_reef/cluster.py`): a per-agent model
  roster across nodes, live model hot-swap, and automatic scoped OpenShell
  egress presets and OpenClaw providers inside each sandbox. Adds a
  `/cluster` API, a telemetry panel, and model rings on the map.
- **Local-model reliability:** sub-agent spawning denied, OpenClaw Tool
  Search disabled, per-model `enable_thinking:false`, and a one-time nudge for
  stalled turns. Together these took 3-agent tasks from 5–12 min with failures
  to 1.5–4 min, all succeeding.
- NemoClaw ≥ 0.0.124 compatibility (19-character sandbox-name limit), and
  visitor-built agents inherit their archetype's model.
- The installer, demo script, question bank, and isolation demo.

## Repository layout

```text
install.sh               one-command cluster deploy (this README; --offline DIR for bundles)
reef                     day-to-day: up | down | status | check | setup
scripts/cluster/         models.sh (vLLM model servers), isolation_demo.py
scripts/offline/         make-bundle.sh, install-offline.sh (USB bundle for no-internet venues)
docs/                    demo-script, agents-and-sandboxes, cluster, booth-runbook
backend/src/nemoclaw_reef/
  cluster.py             model roster, per-agent routing, sandbox wiring, telemetry
  integrations/          NemoClaw, OpenShell, OpenClaw, Hermes adapters
  services/ agents/ reef/ routes/ state/
frontend/src/            React + Three.js reef UI (ClusterPanel, model picker, rings)
```

For generic single-host or non-Spark setups (any OpenAI-compatible
endpoint, Ollama, etc.), the upstream `./reef setup` / `./reef up` flow and
every `NEMOCLAW_REEF_*` setting still work. See `.env.example`.

## Credits

NemoClaw Reef by **Caleb Kim** (NVIDIA), evolved from *Office Agents* by
Selena Williams. Cluster mode, installer, and demo materials by Dave Rollins.
Built on NVIDIA NemoClaw, OpenShell, OpenClaw, and vLLM. Models: NVIDIA
Nemotron 3.5 Lightning, NVIDIA Qwen3.6-35B-A3B NVFP4, and Qwen3-Coder-30B-A3B.
