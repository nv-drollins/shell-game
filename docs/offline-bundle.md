# Offline bundle: take the demo to a show with no internet

Everything the two Sparks need goes on one USB drive: model weights, Docker
images, NemoClaw/OpenShell, Node, and every Python and JS dependency. At the
venue there are **no large downloads**. Venue internet is still used when
it's there (NemoClaw verifies the sandbox image against GHCR, and Beat 4
reaches real websites), and everything also works with no internet at all.

## What's in the bundle (~83 GB for 2 Sparks, ~153 GB for 3 Sparks)

| Part | Size | Used on |
|---|---|---|
| Model weights: Qwen3.6-35B NVFP4 | ~22 GB | head (Spark 1) |
| Model weights: Nemotron 3.5 Lightning + DSpark drafter, Qwen3-Coder 30B FP8 | ~53 GB | worker 1 (Spark 2) |
| Model weights: Nemotron 3.5 Super 120B NVFP4 (when built on a 3-Spark setup) | ~70 GB | worker 2 (Spark 3) |
| vLLM image `vllm/vllm-openai:v0.30.0` (zstd) | ~9 GB | all Sparks |
| NemoClaw **Hermes** sandbox image (pinned digest) + its image catalog | ~0.6 GB | head |
| Node 22, NemoClaw v0.0.124 (pre-built), OpenShell 0.0.116 | ~0.4 GB | head |
| Backend Python wheels, frontend `node_modules` | ~0.1 GB | head |
| Repo (clean git bundle + working tree), `MANIFEST.sha256` | small | head |

**USB drive:** 128 GB+ for 2-Spark bundles or 256 GB+ for 3-Spark bundles. Use a **fast USB 3.x SSD-style drive**:
the vLLM image loads and model weights copy from it. Format **exFAT** or
**ext4**; both work because the bundle stores plain files with no symlinks.
FAT32 does not work (its 4 GB file limit).

## 1. Build the bundle (once, at home, online)

On the head Spark of a working install, i.e. after `./install.sh` has
succeeded online:

```bash
cd ~/shell-game
scripts/offline/make-bundle.sh /media/$USER/<USB-LABEL>/shell-game-offline
```

- It pulls the worker's two models from the worker over SSH, so you don't
  have to touch the worker.
- It snapshots NemoClaw's sandbox-image catalog and saves the **Hermes**
  sandbox image it pins (`catalog["hermes"]`). This needs internet, which you
  have at home.
- It writes `MANIFEST.sha256` with a checksum for every file.
- **First build:** ~25–40 min, mostly compressing the vLLM image and copying
  weights. **Refresh:** re-run the same command; unchanged images and models
  are skipped.
- Re-run it after `git pull` so the bundle has the latest app code.

## 2. At the show (no internet)

Prerequisites are the same as the online install (see README): Docker +
NVIDIA Container Toolkit on both Sparks, a LAN between them, key-based SSH
head→worker, `zstd`/`rsync` (stock on DGX OS). No sudo.

Plug the USB drive into the **head** Spark:

```bash
cd /media/$USER/<USB-LABEL>/shell-game-offline
./install-offline.sh          # asks for the worker Spark's address
```

It runs in four steps:
1. **Verifies** every file against `MANIFEST.sha256`, so a bad copy fails
   right away instead of halfway through (a few minutes on a fast drive).
2. **Installs the app** to `~/shell-game`, then resets every tracked file's
   mode to what git records (an exFAT/FAT drive has no Unix permissions, so
   files arrive `755` and `git status` would otherwise show the whole tree as
   modified).
3. **Sends the worker its share** (vLLM image + its 2 models, ~62 GB). You
   don't need a second drive. It automatically uses the Sparks' direct
   **200 GbE ConnectX link** when present (~380 MB/s, about 3 min) and falls
   back to the management LAN otherwise (1 GbE ≈ 110 MB/s, about 10 min).
   Uses resumable `rsync`, and skips it if the worker already has them.
4. **Runs `./install.sh --offline`**: the same installer as online, with every
   download replaced by the bundle. Models load serially, host tools come
   from the bundle, the sandboxes come from the saved image and catalog, and
   the smoke test runs at the end.

Options: `--check` (verify + preflight only), `--two-node` (2 Sparks),
`--three-node` (3 Sparks), `--single` (one Spark), `--yes` with
`REEF_WORKER_HOST=…` / `REEF_WORKER2_HOST=…` (unattended). Use
`REEF_SKIP_VERIFY=1` to skip the checksum pass on a re-run.

### Onsite IP addresses (Case A vs. Case B)

No IP addresses or lab hostnames are baked into the bundle. When the Sparks get
new venue IPs `<IP1>` (head/control), `<IP2>` (worker 1), and `<IP3>` (worker 2
/ PAIR joiner):

- **Case A — Machines are already installed and just got new venue IPs:**
  1. On `<IP1>` (the head Spark), update Shell Game's `.reef-cluster.conf`,
     `backend/.env`, and sandbox egress rules (~30 s when models are already up):
     ```bash
     cd ~/shell-game
     REEF_HEAD_HOST=<IP1> REEF_WORKER_HOST=<IP2> REEF_WORKER2_HOST=<IP3> ./install.sh --yes --skip-e2e
     ```
  2. If the PAIR demo is co-installed on the same 3 Sparks, update its node
     list on each Spark:
     ```bash
     for h in <IP1> <IP2> <IP3>; do
       ssh nvidia@$h "cd /media/nvidia/<USB-LABEL>/spark-pair-bundle && bash INSTALL-ONSITE.sh --nodes <IP1>,<IP2>,<IP3>"
     done
     ```

- **Case B — Fresh offline install from the USB stick on wiped machines onsite:**
  Plug the USB drive into `<IP1>` (the head Spark) and run:
  ```bash
  cd /media/$USER/<USB-LABEL>/shell-game-offline
  REEF_HEAD_HOST=<IP1> REEF_WORKER_HOST=<IP2> REEF_WORKER2_HOST=<IP3> bash install-offline.sh --yes
  ```
  *(Or run `bash install-offline.sh` with no env vars to be prompted
  interactively for `<IP1>`, `<IP2>`, and `<IP3>`.)*

After either Case A or Case B finishes on `<IP1>`, `./reef switch pair`,
`./reef switch shell-game --three-node`, and `./reef switch shell-game --two-node`
read `.reef-cluster.conf` and `/etc/pairdemo/nodes.json` automatically (always
run `./reef switch` on the head Spark `<IP1>`).

## 3. With slow venue internet vs. none at all

| | Venue internet (even slow) | No internet |
|---|---|---|
| Models, images, tools, dependencies | from the bundle | from the bundle |
| Sandbox image check | NemoClaw verifies against GHCR as normal (small metadata request) | uses the catalog captured at build time |
| Demo Beat 4 (deny → approve → retry) | **works** (the approved request reaches the real site) | the retry can't reach the site; use Beat 4½ (isolation) instead |
| Web research in *Ask the team* | works | falls back to the models' own knowledge |

Nothing in the bundle blocks or disables internet access. The model servers
run with `HF_HUB_OFFLINE=1` in both online and offline installs, so they never
try to re-download weights over a slow link.

## Measured (worst case: both Sparks with internet blocked at the firewall)

| Phase | Time |
|---|---|
| Build the bundle at home (first time) | ~12 min (image compression + ~75 GB copy); refresh ~1 min |
| Stage the worker share over 1 GbE / 200 GbE | ~10 min / ~3 min |
| Load vLLM image, copy weights, start 3 models (one at a time) | ~20 min |
| Restore host tools, create 4 Hermes sandboxes, start app, smoke test | ~5 min |
| **Total at the show** | **~30–35 min** |

A failed or interrupted install can be re-run and skips finished steps. A
re-run with everything already in place took under 5 min.

### Verified on this bundle (Shell Game, 2 × GB10)

Both halves of the matrix were run from a wiped head — no NemoClaw, no
OpenShell, no gateway, no repo — installing only from the USB drive:

| Run | Result |
|---|---|
| **Venue internet up** | 4 Hermes sandboxes Ready, **37/37** e2e checks, cross-Spark team task **47 s**. NemoClaw verified the image against GHCR as normal; the captured catalog stayed unused. |
| **Both Sparks firewalled** (no internet for hosts *or* containers) | 4 Hermes sandboxes Ready, smoke test passed, cross-Spark team task **88 s** with real code executed. The captured catalog fallback fired. |

In the firewalled run, `_ghcr_reachable()` returned `False` and the onboard
call received `--temp-managed-runtime-catalog
~/.shell-game/managed-image-catalog.json`, loading
`hermes-sandbox@sha256:d8dfe280…` straight from the bundle. With internet up
the same code passes no catalog flag at all — the online path is never
bypassed.

Repo file modes were clean (`git status` = 0 modified) after the exFAT copy,
thanks to the mode reset in `install-offline.sh`.

## How offline sandboxes work

NemoClaw normally resolves its sandbox image from GHCR on every onboard, and
that is still what happens whenever GHCR is reachable. The bundle also
captures that exact resolution (a signed-digest catalog) at build time as a
fallback for when it isn't.
Reef passes it to `nemoclaw onboard --temp-managed-runtime-catalog`, set via
`NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG` in `backend/.env`. The image it names is
the **Hermes** sandbox (`ghcr.io/nvidia/nemoclaw/hermes-sandbox@sha256:…`),
pre-loaded from the bundle, and every sandbox is created with
`nemoclaw onboard --agent hermes`. Nothing is fetched and nothing is rebuilt.

**Docker's containerd image store detail:** an image saved by digest loads
back *unnamed*, so `repo@sha256:…` would no longer resolve and NemoClaw would
try to pull. `restore-host-tools.sh` re-tags the loaded ID into the same
repository after `docker load`, which restores the digest reference (the
digest is the content, so it's the same image).

**Hermes skills are already inside that image** (plan,
test-driven-development, grounded-citations, xlsx, …), which is why an agent's
skills work with no network at all: Reef copies them from
`/sandbox/.hermes/skills` into the agent's own profile.

**Hermes' web-search toolset stays off** in sandbox turns — it needs a search
API key. Agents reach the web with `curl` through an approved OpenShell rule,
so Beat 4 behaves identically online and offline (offline, the approved
request simply can't reach the site).
