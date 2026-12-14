# 🐚 Shell Game

**NemoClaw Reef on a 2-, 3-, or 4-DGX-Spark cluster, with every agent running
[Hermes Agent](https://github.com/NousResearch/hermes-agent) inside its
sandbox.** A browser-based "reef" of AI agents that work in real, isolated
**NVIDIA NemoClaw / OpenShell sandboxes**. Each agent is a Hermes profile
pinned to its own model across the Sparks, with live per-Spark GPU
telemetry. Agents write and run real code, network egress is deny-by-default
with human approval, and sandboxes provably can't see each other.

Built on [NemoClaw Reef](#credits) (Caleb Kim, originally *Office Agents*) and
extended with 2/3/4-Spark cluster modes (including `TP=2` distributed
`Nemotron 3.5 Super 120B` spanned across Sparks 3 & 4 over 200 GbE RoCEv2),
per-agent model routing, the Hermes runtime, reliability fixes for local
models, a one-command installer, and a rehearsed booth demo script.

> **Shell Game vs [Claw & Order](https://github.com/nv-drollins/claw-and-order):**
> same reef, same cluster, same demo beats — but the agent inside each sandbox
> is Hermes Agent instead of OpenClaw. Everything an agent does (its identity,
> skills and, crucially, *which model it calls*) lives in its own Hermes
> profile inside the sandbox. See [What changed vs Claw & Order](#what-changed-vs-claw--order).

```text
 Spark 1 (head)                    Spark 2 (worker 1)               Spark 3 (worker 2)               Spark 4 (worker 3, 4-Spark mode)
 ┌────────────────────────────┐    ┌───────────────────────────┐    ┌───────────────────────────┐    ┌───────────────────────────────┐
 │ Reef UI :4454  ◄─ browsers │    │ reef-nemotron :8000       │    │ reef-super :8000          │    │ reef-super-worker (headless)  │
 │ Reef backend :8001         │    │   Nemotron 3.5 Lightning  │    │   Nemotron 3.5 Super 120B │◄──►│   Nemotron 3.5 Super 120B     │
 │ 4 NemoClaw Hermes sandboxes┼───►│   30B + DSpark spec-decode├───►│   NVFP4 + MTP (TP=2 R0)   │CX7 │   NVFP4 + MTP (TP=2 R1)       │
 │   │ 1 Hermes profile/agent │    │ reef-coder :8010          │    └───────────────────────────┘RoCE└───────────────────────────────┘
 │   │ scoped egress / model  │    │   Qwen3-Coder 30B-A3B FP8 │
 │   ▼                        │    └───────────────────────────┘
 │ reef-vllm :8000 Qwen3.6 35B│
 └────────────────────────────┘
```

| Agent | Role | Model (2-Spark) | Model (3-Spark) | Model (4-Spark, TP=2) |
|---|---|---|---|---|
| Clawdia | researcher | Nemotron 3.5 Lightning (Spark 2) | Nemotron 3.5 Lightning (Spark 2) | Nemotron 3.5 Lightning (Spark 2) |
| Shelldon | analyst | Nemotron 3.5 Lightning (Spark 2) | Nemotron 3.5 Lightning (Spark 2) | Nemotron 3.5 Lightning (Spark 2) |
| Coraline | critic / fact-checker | Nemotron 3.5 Lightning (Spark 2) | **Nemotron 3.5 Super 120B (Spark 3)** | **Nemotron 3.5 Super 120B (`TP=2` across Sparks 3 & 4)** |
| Snips | coder | Qwen3-Coder 30B (Spark 2) | Qwen3-Coder 30B (Spark 2) | Qwen3-Coder 30B (Spark 2) |
| Reefus | planner | Qwen3.6 35B (Spark 1) | Qwen3.6 35B (Spark 1) | Qwen3.6 35B (Spark 1) |
| Pearl | writer | Qwen3.6 35B (Spark 1) | Qwen3.6 35B (Spark 1) | Qwen3.6 35B (Spark 1) |
| Captain Claw | lead / supervisor | Qwen3.6 35B (Spark 1) | **Nemotron 3.5 Super 120B (Spark 3)** | **Nemotron 3.5 Super 120B (`TP=2` across Sparks 3 & 4)** |

You can reassign any agent's model live from the UI; the next turn uses it.

---

## 📖 Presenting? Start here

| Doc | What's in it |
|---|---|
| **[docs/demo-script.md](docs/demo-script.md)** | **The booth demo:** a 7–8 min beat-by-beat script with talk track, measured timings, "Ask the team" question bank, sandbox team tasks, tips, reset between visitors, FAQ, troubleshooting |
| **[docs/agents-and-sandboxes.md](docs/agents-and-sandboxes.md)** | Visitors building their own agent (every builder setting explained, limits), how Hermes profiles and sandboxes work, the **"two teams, zero crosstalk" isolation demo**, adding another Spark |
| **[docs/offline-bundle.md](docs/offline-bundle.md)** | **Taking it to a show with no internet:** build a USB bundle (models, images, tools) at home, install from it on site |
| [docs/cluster.md](docs/cluster.md) | How per-agent cross-node model routing works under the hood |
| [docs/booth-runbook.md](docs/booth-runbook.md) | Upstream venue checklist (daily start, between visitors) |

---

## One-time cluster setup (admin, needs sudo)

**The installer itself never runs sudo.** These steps do, so an admin does
them once per machine, before the first install. The installer only *checks*
them and prints the exact command if something is missing.

On **all** Sparks in the cluster (2, 3, or 4 nodes):

```bash
# 1. Docker usable without sudo
sudo usermod -aG docker "$USER"          # then log out and back in
docker info >/dev/null && echo ok

# 2. NVIDIA Container Toolkit wired into Docker
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
docker run --rm --gpus all ubuntu nvidia-smi -L    # must list the GB10

# 3. Tools that stock DGX OS already has (install only if missing)
sudo apt-get install -y curl git python3-venv python3-yaml binutils zstd jq
```

**The 200 GbE ConnectX-7 cluster fabric** (direct cable for 2 Sparks, or a
3- or 4-node QSFP ring where **Port 0** of each Spark connects to **Port 1**
of the next Spark around the loop):

- **3- or 4-Spark ring (recommended):** follow the [Connect Multiple DGX Sparks](https://build.nvidia.com/spark/connect-multiple-sparks)
  playbook using `setup-cluster.sh` from `eugr/spark-vllm-docker` on the head Spark:
  ```bash
  git clone https://github.com/eugr/spark-vllm-docker.git ~/spark-vllm-docker
  cd ~/spark-vllm-docker
  # List nodes in cable order (Port 0 -> next node's Port 1):
  ./setup-cluster.sh --topology ring --yes <IP1> <IP2> <IP3> [<IP4>]
  ```
  This configures `10.20.0.0/24 .. 10.20.7.0/24` across both CX7 twin rails with
  `MTU 9000` and sets up mutual passwordless SSH across all nodes.
- **2-Spark direct link:** either run `./setup-cluster.sh --topology direct --yes <IP1> <IP2>`
  or give each node static addresses on both link subnets in `/etc/netplan/40-cx7.yaml`.

Verify the fabric from `~/shell-game` on the head Spark (read-only check):

```bash
bash scripts/cluster/setup-cluster.sh --check <IP1> <IP2> [<IP3>] [<IP4>]
```

That's the whole admin prerequisite list. Everything after it is `./install.sh`.

## Prerequisites

**Hardware / OS**
- **2, 3, or 4 × NVIDIA DGX Spark (GB10)** on the same management LAN and
  cabled over 200 GbE ConnectX-7 (able to reach each other on TCP **8000**,
  **8010**, and—between Sparks 3 & 4 in 4-node `TP=2` mode—**29501** + RoCEv2).
  One Spark can also run everything alone with fewer models (`--single`).
- Ubuntu 24.04 (DGX OS), aarch64, **~80 GB free disk** on the head and
  **~130 GB** on each worker.

**Already installed and configured on both nodes** (see
[One-time cluster setup](#one-time-cluster-setup-admin-needs-sudo)):
Docker usable without sudo, the NVIDIA Container Toolkit, `curl`, `git`,
`python3` (≥ 3.10) with venv, and `strings` (binutils) on the head.

**Access**
- **Key-based SSH from the head node to the worker**, as a normal user. If it
  isn't set up, the installer stops and points you at
  `scripts/cluster/discover-sparks.sh`.
- Internet on both nodes during install, for Hugging Face, Docker Hub,
  nvidia.com, npm, GitHub, and PyPI. Beat 4 of the demo (deny → approve)
  also uses it at show time.
- **Optional:** a Hugging Face token. All models are public; a token only
  raises download rate limits. It's used for the download and never written
  to disk.

**The installer never uses `sudo` and never assumes IP addresses.** If
something genuinely needs root, it stops and prints the exact command for an
admin to run.

## Install

On the **head** Spark (the one that will host the sandboxes and the UI):

```bash
git clone https://github.com/nv-drollins/shell-game.git
cd shell-game
./install.sh --check      # optional: preflight both nodes, changes nothing
./install.sh
```

It asks for:
1. **This Spark's address**: how workers and your browser reach the head
   (auto-detected; press Enter).
2. **Worker 1 (2nd Spark), optional Worker 2 (3rd Spark), and optional Worker 3 (4th Spark) addresses and SSH user.**
3. **Model cache directory** (default `~/.cache/huggingface`, same path on
   all nodes).
4. **Hugging Face token** (optional; press Enter to skip).

Answers (never the token) are saved to `.reef-cluster.conf`, so re-runs don't
ask again. Unattended install (2, 3, or 4 Sparks):

```bash
# 4-Spark mode (Nemotron 3.5 Super 120B TP=2 spanned across Sparks 3 & 4):
REEF_HEAD_HOST=192.168.1.159 \
REEF_WORKER_HOST=192.168.1.188 \
REEF_WORKER2_HOST=192.168.1.124 \
REEF_WORKER3_HOST=192.168.1.149 \
REEF_WORKER_USER=nvidia ./install.sh --four-node --yes

# 3-Spark mode (Nemotron 3.5 Super 120B TP=1 on Spark 3):
REEF_HEAD_HOST=192.168.1.159 REEF_WORKER_HOST=192.168.1.188 REEF_WORKER2_HOST=192.168.1.124 ./install.sh --three-node --yes

# 2-Spark mode:
REEF_HEAD_HOST=192.168.1.159 REEF_WORKER_HOST=192.168.1.188 ./install.sh --two-node --yes
```

**What it does** (every step is idempotent; safe to re-run after any failure):

| Step | Action | First-run time |
|---|---|---|
| 1 | Preflight all configured nodes: Docker, GPU, disk, tools, SSH, and 200 GbE CX7 fabric (`direct2`, `ring3`, or `ring4`) | seconds |
| 2 | Pull the pinned vLLM image (`vllm/vllm-openai:v0.30.0`), download weights (~145 GB total across the cluster), and start the models. **Spark 2:** Nemotron 3.5 Lightning (:8000) + Qwen3-Coder (:8010). **Spark 3 & 4 (optional):** Nemotron 3.5 Super 120B (:8000 on Spark 3; spanned `TP=2` over CX7 RoCEv2 with `reef-super-worker` on Spark 4 when 4 nodes are used). **Spark 1 (head):** Qwen3.6 35B (:8000). Containers auto-restart on reboot and run **offline** (`HF_HUB_OFFLINE=1`) after download. | 30–60 min (downloads) |
| 3 | Install host CLIs in user space: Node 22 (nvm), **NemoClaw pinned to v0.0.124**, OpenShell | 3–5 min |
| 4 | Generate `backend/.env`: model roster, per-agent model pins, cluster nodes (including multi-node `nodes` span for `TP=2` models) | seconds |
| 5 | Create the 4 **Hermes** sandboxes (`shell-clawdia/-captain/-pearl/-snips`), then start the backend and UI (`./reef up`) | 4–6 min |
| 6 | Run the end-to-end smoke test (real Hermes agents running real code in a real sandbox) | ~2 min |

When it finishes, open **`http://<head-address>:4454`**.

Flags: `--check` (preflight only) · `--single` (one Spark, Qwen3.6 only) ·
`--two-node` (`--2`) · `--three-node` (`--3`) · `--four-node` (`--4`) ·
`--yes` (no prompts) · `--skip-e2e`. The full log goes to `.install.log`.

> **Why NemoClaw is pinned to v0.0.124:** it ships the Hermes Agent 0.20.6
> sandbox image this demo is tested against, and its Reef-compatible sandbox
> behaviour. Later releases are untested here. The installer installs the
> pinned version.

> **Running alongside Claw & Order?** You can: the sandbox names differ
> (`shell-*` vs `nemoclaw-*`) and the model containers are shared on purpose.
> But both use ports 8001/4454, so only one UI runs at a time. `./reef up`
> in this repo stops the other app's backend/UI (and leaves the models
> running). Set `REEF_KEEP_OTHER_REEF=1` to make it refuse instead.

## Offline install (USB bundle, no internet at the venue)

Build once at home on a working install, then install at the show from the
drive. No downloads on site.

```bash
# at home (online), after ./install.sh has succeeded:
scripts/offline/make-bundle.sh /media/$USER/<USB>/shell-game-offline   # ~83 GB

# at the show (no internet), on the head Spark:
cd /media/$USER/<USB>/shell-game-offline && ./install-offline.sh
```

The bundle holds all four models, the vLLM and NemoClaw **Hermes** sandbox
images, Node/NemoClaw/OpenShell, and every Python/JS dependency, plus
checksums. The worker gets its share over the 200 GbE cluster link, so one
drive is enough. Details, drive requirements, and what does and doesn't work
offline: **[docs/offline-bundle.md](docs/offline-bundle.md)**.

## Everyday operation

```bash
./reef status                         # UI, backend, model, sandboxes, and remote worker containers
./reef up | ./reef down               # app tiers (models keep running)
./reef down --all                     # also stops the model containers on all Sparks (1..4)
./reef switch status                  # show PAIR vs Shell Game state across all Sparks
./reef switch pair                    # switch cluster to PAIR demo (:8800, preserves membership)
./reef switch shell-game --four-node  # switch cluster to 4-Spark Shell Game (:4454, Super 120B TP=2)
./reef switch shell-game --three-node # switch cluster to 3-Spark Shell Game (:4454, Super 120B TP=1)
./reef switch shell-game --two-node   # switch cluster to 2-Spark Shell Game (:4454)
./install.sh                          # start everything again after down --all (skips done steps)
scripts/cluster/models.sh status      # head models
ssh <worker> bash ~/.shell-game/models.sh status   # worker models (reef-nemotron, reef-coder, reef-super, reef-super-worker)
```

- After a reboot the models come back by themselves. Run `./reef up` to start
  the UI again.
- Between visitors: **Reset** (header) or **Reset Booth** (sandbox dock). See
  the demo script.
- Logs: `/tmp/shell-game-{backend,frontend}.log`,
  `docker logs reef-vllm|reef-nemotron|reef-coder|reef-super|reef-super-worker`.
- Inside a sandbox, an agent's own history is Hermes':
  `openshell sandbox exec --name shell-snips --no-tty -- hermes -p <profile> sessions list`.

## Changing IP addresses onsite (venue DHCP / static LAN)

No IP addresses or lab hostnames are hardcoded in the repository or offline
bundle. All site addresses live in gitignored config files generated at install
time (`~/shell-game/.reef-cluster.conf` + `~/shell-game/backend/.env` for Shell
Game, and `/etc/pairdemo/nodes.json` for the PAIR demo).

When your Sparks get new venue IPs `<IP1>` (head/control), `<IP2>` (worker 1),
optional `<IP3>` (worker 2), and optional `<IP4>` (worker 3):

### Case A: Machines are already installed and just got new venue IPs

1. **Update Shell Game (run on `<IP1>`, the head Spark):**
   ```bash
   cd ~/shell-game
   REEF_HEAD_HOST=<IP1> REEF_WORKER_HOST=<IP2> REEF_WORKER2_HOST=<IP3> REEF_WORKER3_HOST=<IP4> ./install.sh --four-node --yes --skip-e2e
   ```
   *(For 3-Spark mode, omit `REEF_WORKER3_HOST` and pass `--three-node`; for 2-Spark mode, omit both `REEF_WORKER2_HOST` and `REEF_WORKER3_HOST` and pass `--two-node`.)*
   If the models are already running, this finishes in ~30 seconds: it rewrites
   `.reef-cluster.conf` and `backend/.env`, adds the scoped sandbox egress
   rules for the new worker IPs, and restarts the backend/UI.

2. **Update PAIR Demo (if co-installed on the Sparks):**
   ```bash
   for h in <IP1> <IP2> <IP3>; do
     ssh nvidia@$h "cd /media/nvidia/<USB>/spark-pair-bundle && bash INSTALL-ONSITE.sh --nodes <IP1>,<IP2>,<IP3>"
   done
   ```

### Case B: Fresh offline install from the USB stick on wiped machines onsite

Plug the USB drive into `<IP1>` (the head Spark) and run:

```bash
cd /media/$USER/<USB>/shell-game-offline
REEF_HEAD_HOST=<IP1> REEF_WORKER_HOST=<IP2> REEF_WORKER2_HOST=<IP3> REEF_WORKER3_HOST=<IP4> bash install-offline.sh --four-node --yes
```

*(Or run `bash install-offline.sh` without environment variables and it will
prompt interactively for `<IP1>`, `<IP2>`, `<IP3>`, and `<IP4>`.)*

Once either Case A or Case B has run on `<IP1>`, `./reef switch pair` and
`./reef switch shell-game` read `.reef-cluster.conf` and `/etc/pairdemo/nodes.json`
automatically and never need IPs passed to them. Note: always run `./reef` and
`./reef switch` **on the head Spark (`<IP1>`)** where `.reef-cluster.conf` lives.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Installer: `cannot SSH to … without a password` | Run `bash scripts/cluster/discover-sparks.sh` (or the `ssh-keygen`/`ssh-copy-id` lines it prints), then re-run. |
| Installer: `docker is not usable by <user>` | An admin runs `sudo usermod -aG docker <user>`; log out and in; re-run. See [One-time cluster setup](#one-time-cluster-setup-admin-needs-sudo). |
| `head cannot reach http://<worker>:8000` | Open TCP 8000/8010 between the Sparks (cluster network / firewall). |
| Readiness: **Sandbox is not running Hermes Agent** | A sandbox with that name exists but is an OpenClaw one (e.g. left by Claw & Order). `./reef up` replaces it automatically; if it can't, `nemoclaw <name> destroy --yes` then `./reef up`. |
| A model never becomes ready | The installer prints its last log lines. Re-run `./install.sh`; it resumes and skips finished steps. |
| Cluster card says `offline` | Head→worker SSH isn't working for telemetry. Models may still be fine. |
| Agent answers but code never ran | That sandbox isn't Ready: `openshell sandbox list`, then `./reef up`. |

More in [docs/demo-script.md](docs/demo-script.md#if-something-looks-wrong).

## What changed vs Claw & Order

Everything below the agent runtime is the same; the runtime swap is the
point of this repo.

- **Hermes Agent in every sandbox.** Sandboxes are created with
  `nemoclaw onboard --agent hermes` (NemoClaw's `hermes-sandbox` image). The
  old `integrations/openclaw_cli.py` is gone, replaced by
  `integrations/hermes_cli.py`.
- **One Hermes profile per agent** (`hermes -p <profile>`), rebuilt before
  every turn from the sandbox's managed config. The profile carries the
  agent's identity (`SOUL.md`), its skills, and its model.
- **Per-agent model routing is profile-based, and it has to be.** On the
  command line, `hermes --provider X --model Y` is rewritten by NemoClaw's
  managed wrapper and lands on the gateway's shared `inference.local` route —
  i.e. the head model, whatever you asked for. Only a profile whose *config*
  sets `model.provider: custom:reef-<id>` reaches that model's own base URL.
  Verified with per-model vLLM request counters on both Sparks, and by
  removing the scoped egress preset (the turn then fails `policy_denied`).
- **Local-model reliability, Hermes equivalents** of the OpenClaw fixes:
  Hermes' Tool Search off (direct tool calls), per-provider
  `extra_body.chat_template_kwargs = {enable_thinking:false,
  force_nonempty_content:true}`, no sub-agent/delegation toolsets, auto-title
  and memory off for clean relay turns, and a one-time nudge that re-runs the
  **same Hermes session** (`-z --resume <session>`) when a turn ends with
  narration instead of an answer.
- **Skills are Hermes skills** bundled in the sandbox image (plan,
  test-driven-development, systematic-debugging, grounded-citations,
  humanizer, xlsx, …), copied into each agent's profile — no network needed.
- **Turn results come from Hermes' own session store**
  (`hermes sessions export`), so the final answer, model, API-call and
  tool-call counts are structured data, not scraped terminal text. The live
  console in the Task Monitor is Hermes' streaming tool progress.
- **Crabs are first class.** In Claw & Order, "crab" agents were visual-only
  because no Hermes command was configured. Here every agent is Hermes, so
  crab is the default costume and lobsters are the same thing in a different
  shell.
- **Sandbox names are `shell-*`** so both demos can be installed on one head.
- **Readiness is honest:** the Demo Ready check reads each sandbox's agent
  runtime from `nemoclaw status --json` and fails if a reef sandbox isn't
  Hermes (it used to be a warning about an unconfigured command).

Inherited from Claw & Order: cluster mode and the model roster, scoped
OpenShell egress presets per cross-node model, live telemetry, the 19-char
sandbox-name limit, the installer, the offline bundle, the demo script,
question bank, and the isolation demo.

## Repository layout

```text
install.sh               one-command cluster deploy (this README; --offline DIR for bundles)
reef                     day-to-day: up | down | status | check | setup
scripts/cluster/         models.sh (vLLM model servers), discover-sparks.sh, isolation_demo.py
scripts/offline/         make-bundle.sh, install-offline.sh (USB bundle for no-internet venues)
scripts/dev/             hermes_smoke.py (one real Hermes turn, no backend)
docs/                    demo-script, agents-and-sandboxes, cluster, offline-bundle, booth-runbook
backend/src/nemoclaw_reef/
  cluster.py             model roster, per-agent routing, egress presets, telemetry
  integrations/
    hermes_cli.py        Hermes profiles, turns, session parsing, the stalled-turn nudge
    nemoclaw_cli.py      NemoClaw / OpenShell: onboard (--agent hermes), policies, rules
  services/ agents/ reef/ routes/ state/
frontend/src/            React + Three.js reef UI (ClusterPanel, model picker, rings)
```

For generic single-host or non-Spark setups (any OpenAI-compatible
endpoint, Ollama, etc.), the upstream `./reef setup` / `./reef up` flow and
every `NEMOCLAW_REEF_*` setting still work. See `.env.example`.

## Credits

NemoClaw Reef by **Caleb Kim** (NVIDIA), evolved from *Office Agents* by
Selena Williams. Cluster mode, installer, Hermes runtime, and demo materials
by Dave Rollins. Built on NVIDIA NemoClaw, OpenShell, vLLM, and
[Hermes Agent](https://github.com/NousResearch/hermes-agent) by Nous Research.
Models: NVIDIA Nemotron 3.5 Lightning, NVIDIA Qwen3.6-35B-A3B NVFP4, and
Qwen3-Coder-30B-A3B.
