#!/usr/bin/env bash
# =============================================================================
#  Shell Game — installer for NemoClaw Reef + Hermes Agent on a two-DGX-Spark cluster
# =============================================================================
#  Run on the HEAD Spark (the one that will host the sandboxes + web UI):
#
#      ./install.sh                 # interactive: asks for the worker address
#      ./install.sh --check         # preflight only, changes nothing
#      ./install.sh --single        # one-Spark mode (no worker; smaller demo)
#      ./install.sh --offline DIR   # install from an offline bundle (no internet)
#                                   #   (normally invoked by DIR/install-offline.sh)
#
#  Non-interactive: set the answers in the environment, e.g.
#      REEF_WORKER_HOST=10.0.0.12 REEF_WORKER_USER=nvidia HF_TOKEN=hf_xxx ./install.sh --yes
#
#  What it does (every step is idempotent — re-running is safe):
#    1. Preflight both nodes (docker, GPU, disk, tools) over SSH
#    2. Download + serve the models: head = Qwen3.6-35B; worker = Nemotron 3.5
#       Lightning + Qwen3-Coder (serially, auto-restart on reboot)
#    3. Install host CLIs on the head node (Node 22, nemoclaw v0.0.124 pinned,
#       openshell) — user-space only; sandboxes run Hermes Agent
#    4. Write backend/.env (model roster, per-agent model pins, nodes)
#    5. Create the 4 NemoClaw Hermes sandboxes, start the backend + UI
#    6. Run the upstream end-to-end smoke test
#
#  It NEVER runs sudo and never assumes IP addresses. If something needs root
#  it stops and prints the exact command for an admin to run.
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="$ROOT/.reef-cluster.conf"          # remembered answers (gitignored)
LOG="$ROOT/.install.log"
NEMOCLAW_TAG="v0.0.124"                  # pinned: tested Hermes 0.20.6 sandbox image (v0.0.129 is untested here)
VLLM_IMAGE="${REEF_VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}"

MODE=cluster; ASSUME_YES=0; CHECK_ONLY=0; SKIP_E2E=0; OFFLINE=""
args=("$@"); i=0
while [ $i -lt ${#args[@]} ]; do
  arg="${args[$i]}"; i=$((i+1))
  case "$arg" in
    --offline) OFFLINE="${args[$i]:-}"; i=$((i+1)); [ -d "$OFFLINE" ] || { echo "--offline needs a bundle directory"; exit 64; }; OFFLINE="$(cd "$OFFLINE" && pwd)" ;;
    --single) MODE=single ;;
    --yes|-y) ASSUME_YES=1 ;;
    --check) CHECK_ONLY=1 ;;
    --skip-e2e) SKIP_E2E=1 ;;
    -h|--help) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (see --help)"; exit 64 ;;
  esac
done

# --- output helpers -----------------------------------------------------------
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else B=''; G=''; Y=''; R=''; N=''; fi
step()  { printf '\n%s==> %s%s\n' "$B" "$*" "$N"; }
ok()    { printf '  %s✓%s %s\n' "$G" "$N" "$*"; }
warn()  { printf '  %s!%s %s\n' "$Y" "$N" "$*"; }
bad()   { printf '  %s✗%s %s\n' "$R" "$N" "$*"; }
die()   { printf '\n%sERROR:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }
admin() { printf '\n%sNeeds an admin (this installer never uses sudo). Please run:%s\n' "$Y" "$N"; printf '    %s\n' "$@"; printf 'then re-run ./install.sh\n'; exit 2; }

exec > >(tee -a "$LOG") 2>&1
printf '\n##### install.sh %s  (%s mode) #####\n' "$(date -Is)" "$MODE" >>"$LOG"

# --- answers --------------------------------------------------------------------
# shellcheck source=/dev/null
[ -f "$CONF" ] && . "$CONF"
ask() {  # var prompt default [secret]
  local var="$1" prompt="$2" def="${3:-}" secret="${4:-}" cur="${!1:-}"
  [ -n "$cur" ] && return 0
  if [ "$ASSUME_YES" = 1 ] || [ ! -t 0 ]; then printf -v "$var" '%s' "$def"; return 0; fi
  local ans
  if [ -n "$secret" ]; then read -rsp "  $prompt: " ans; echo; else read -rp "  $prompt [${def}]: " ans; fi
  printf -v "$var" '%s' "${ans:-$def}"
}

HEAD_HOST="${REEF_HEAD_HOST:-}"
WORKER_HOST="${REEF_WORKER_HOST:-${WORKER_HOST:-}}"
WORKER_USER="${REEF_WORKER_USER:-${WORKER_USER:-$(id -un)}}"
HF_CACHE="${REEF_HF_CACHE:-${HF_CACHE:-$HOME/.cache/huggingface}}"

step "Configuration"
default_ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
ask HEAD_HOST "This (head) Spark's address, as the worker and browsers will reach it" "${default_ip:-$(hostname -I | awk '{print $1}')}"
if [ "$MODE" = cluster ]; then
  ask WORKER_HOST "Worker Spark address (IP or hostname)" ""
  [ -n "$WORKER_HOST" ] || die "a worker address is required in cluster mode (or use --single)"
  ask WORKER_USER "SSH user on the worker" "$WORKER_USER"
fi
ask HF_CACHE "Model cache directory (same path on both nodes, ~75 GB total)" "$HF_CACHE"
if [ -z "${HF_TOKEN:-}" ] && [ -z "$OFFLINE" ]; then
  ask HF_TOKEN "Hugging Face token (optional — Enter to skip; only speeds up downloads, never saved)" "" secret
fi
export HF_TOKEN="${HF_TOKEN:-}"
ok "head=$HEAD_HOST  ${WORKER_HOST:+worker=$WORKER_USER@$WORKER_HOST}  cache=$HF_CACHE  mode=$MODE"

WORKER="$WORKER_USER@${WORKER_HOST:-}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
wsh() { ssh "${SSH_OPTS[@]}" "$WORKER" "$@"; }
lsh() { bash -s; }                              # run stdin locally
wsh_script() { ssh "${SSH_OPTS[@]}" "$WORKER" "bash -s"; }   # run stdin on worker

# --- 1. preflight ---------------------------------------------------------------
check_node() {  # label min_disk_gb role runner...
  local label="$1" min_disk="$2" role="$3"; shift 3
  local out
  out="$("$@" <<'PRE'
set +e
p() { printf '%s=%s\n' "$1" "$2"; }
p os "$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"
p arch "$(uname -m)"
command -v docker >/dev/null && p docker yes || p docker no
docker info >/dev/null 2>&1 && p docker_usable yes || p docker_usable no
docker info 2>/dev/null | grep -qi 'nvidia' && p nvidia_runtime yes || p nvidia_runtime maybe
command -v nvidia-smi >/dev/null && p gpu "$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)" || p gpu none
p mem_gb "$(free -g | awk '/^Mem:/{print $2}')"
p free_disk_gb "$(df -BG --output=avail "$HOME" | tail -1 | tr -dc 0-9)"
for t in curl git python3 strings; do command -v $t >/dev/null && p "tool_$t" yes || p "tool_$t" no; done
python3 -c 'import venv, ensurepip' 2>/dev/null && p py_venv yes || p py_venv no
p py_ver "$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)"
PRE
)" || { bad "$label: unreachable"; return 1; }
  local fail=0 v
  get() { printf '%s\n' "$out" | sed -n "s/^$1=//p"; }
  ok "$label: $(get os) $(get arch), GPU: $(get gpu), ${B}$(get mem_gb) GB${N} RAM, $(get free_disk_gb) GB free disk"
  [ "$(get docker)" = yes ] || { bad "$label: docker not installed"; fail=1; }
  if [ "$(get docker_usable)" != yes ]; then
    bad "$label: docker not usable by this user"; ADMIN_CMDS+=("[$label] sudo usermod -aG docker \$USER    # then log out and back in"); fail=1
  fi
  [ "$(get gpu)" != none ] || { bad "$label: nvidia-smi not found"; fail=1; }
  [ "$(get nvidia_runtime)" = yes ] || warn "$label: NVIDIA runtime not listed in 'docker info' (fine if CDI is configured; model launch will confirm)"
  v="$(get free_disk_gb)"; [ "${v:-0}" -ge "$min_disk" ] || { bad "$label: need ≥ $min_disk GB free disk (have ${v:-?})"; fail=1; }
  for t in curl git python3; do [ "$(get "tool_$t")" = yes ] || { bad "$label: '$t' missing"; ADMIN_CMDS+=("[$label] sudo apt-get install -y $t"); fail=1; }; done
  if [ "$role" = head ]; then
    [ "$(get tool_strings)" = yes ] || { bad "$label: 'strings' (binutils) missing — needed by the NemoClaw installer"; ADMIN_CMDS+=("[$label] sudo apt-get install -y binutils"); fail=1; }
    [ "$(get py_venv)" = yes ] || { bad "$label: python3 venv support missing"; ADMIN_CMDS+=("[$label] sudo apt-get install -y python3-venv"); fail=1; }
    v="$(get py_ver)"; python3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" || { bad "$label: Python ≥ 3.10 required (have $v)"; fail=1; }
  fi
  return $fail
}

step "1/6  Preflight"
ADMIN_CMDS=(); PF=0
check_node "head ($HEAD_HOST)" 80 head lsh || PF=1
if [ "$MODE" = cluster ]; then
  if ! wsh true 2>/dev/null; then
    bad "cannot SSH to $WORKER without a password"
    cat <<EOF
    The head must reach the worker over key-based SSH (no sudo needed).
    Easiest: run the cluster discovery helper once on this head node — it
    finds the other Spark(s) and sets up the SSH keys:
      bash scripts/cluster/discover-sparks.sh
    Or by hand:
      [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
      ssh-copy-id $WORKER
    (It is used to launch the worker's models and to read GPU/memory telemetry.)
    One-time cluster setup that DOES need an admin (docker group, NVIDIA
    container toolkit, the 200 GbE netplan) is in README.md.
EOF
    exit 2
  fi
  check_node "worker ($WORKER_HOST)" 130 worker wsh_script || PF=1
fi
if [ "${#ADMIN_CMDS[@]}" -gt 0 ]; then admin "${ADMIN_CMDS[@]}"; fi
[ "$PF" = 0 ] || die "preflight failed — see the ✗ lines above"
ok "preflight passed"
cat >"$CONF" <<EOF
# written by install.sh — safe to edit; HF token is intentionally NOT stored
HEAD_HOST=$HEAD_HOST
WORKER_HOST=${WORKER_HOST:-}
WORKER_USER=$WORKER_USER
HF_CACHE=$HF_CACHE
EOF
[ "$CHECK_ONLY" = 1 ] && { echo; ok "--check only: nothing was changed (answers saved to .reef-cluster.conf)."; exit 0; }

# --- 2. models ----------------------------------------------------------------------
if [ -n "$OFFLINE" ]; then
  step "2/6  Models (from the offline bundle — no downloads)"
  VLLM_IMAGE="$(cat "$OFFLINE/images/vllm.ref")"
else
  step "2/6  Models (first run downloads ~75 GB and takes 30–60 min)"
fi
export REEF_HF_CACHE="$HF_CACHE" REEF_VLLM_IMAGE="$VLLM_IMAGE"
if [ "$MODE" = cluster ]; then
  # Worker first (bigger download), streamed so progress is visible.
  wsh "mkdir -p ~/.shell-game" || die "cannot write to worker home"
  scp -q "${SSH_OPTS[@]}" "$ROOT/scripts/cluster/models.sh" "$WORKER:.shell-game/models.sh" || die "scp to worker failed"
  # Offline: the worker's share of the bundle was already staged into
  # ~/.shell-game/bundle on the worker by install-offline.sh.
  W_OFF=""; [ -n "$OFFLINE" ] && W_OFF="REEF_OFFLINE_BUNDLE=\$HOME/.shell-game/bundle"
  printf '%s\n' "${HF_TOKEN:-}" | wsh "read -r HF_TOKEN; export HF_TOKEN REEF_HF_CACHE='$HF_CACHE' REEF_VLLM_IMAGE='$VLLM_IMAGE' $W_OFF; bash ~/.shell-game/models.sh worker" \
    | sed -u 's/^/  [worker] /' ; [ "${PIPESTATUS[1]}" = 0 ] || die "worker models failed — see output above"
fi
REEF_OFFLINE_BUNDLE="$OFFLINE" bash "$ROOT/scripts/cluster/models.sh" head | sed -u 's/^/  [head] /'; [ "${PIPESTATUS[0]}" = 0 ] || die "head model failed — see output above"

# Cross-node reachability (the head's sandboxes call the worker's models directly).
if [ "$MODE" = cluster ]; then
  for p in 8000 8010; do
    [ "$(curl -s -o /dev/null -m 8 -w '%{http_code}' "http://$WORKER_HOST:$p/v1/models")" = 200 ] \
      || die "head cannot reach http://$WORKER_HOST:$p — check the cluster network / firewall between the Sparks"
  done
  ok "head → worker :8000 and :8010 reachable"
fi

# --- 3. host CLIs (head) --------------------------------------------------------
step "3/6  Host CLIs on the head node (user-space; nemoclaw pinned to $NEMOCLAW_TAG)"
export PATH="$HOME/.local/bin:$PATH"
[ -s "$HOME/.nvm/nvm.sh" ] && . "$HOME/.nvm/nvm.sh" >/dev/null 2>&1
have_nemoclaw_ver="$( (nemoclaw --version 2>/dev/null || true) | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)"
if [ "v${have_nemoclaw_ver}" = "$NEMOCLAW_TAG" ] && command -v openshell >/dev/null; then
  ok "nemoclaw $have_nemoclaw_ver, $(openshell --version 2>/dev/null)"
elif [ -n "$OFFLINE" ]; then
  bash "$ROOT/scripts/offline/restore-host-tools.sh" "$OFFLINE" 2>&1 | sed -u 's/^/  /'
  [ "${PIPESTATUS[0]}" = 0 ] || die "restoring host tools from the bundle failed — see above"
  [ -s "$HOME/.nvm/nvm.sh" ] && . "$HOME/.nvm/nvm.sh" >/dev/null 2>&1
  export PATH="$HOME/.local/bin:$PATH"
  ok "nemoclaw $(nemoclaw --version 2>/dev/null | grep -oE '[0-9.]+' | head -1), $(openshell --version 2>/dev/null) (from bundle)"
else
  [ -n "$have_nemoclaw_ver" ] && warn "nemoclaw $have_nemoclaw_ver found — installing pinned $NEMOCLAW_TAG"
  # NemoClaw's installer ends with a first-run onboarding we cannot skip.
  # Make it a Hermes sandbox pointed at the head model that is already
  # serving (so it does NOT download its own 20 GB model), and give it a
  # THROWAWAY name: its onboarding uses different flags than Reef's
  # (GPU passthrough, no local-inference preset), so letting it own a reef
  # sandbox name would leave one hut different from the other three.
  # ./reef up creates all four consistently right after this.
  curl -fsSL https://www.nvidia.com/nemoclaw.sh | \
    NEMOCLAW_INSTALL_TAG="$NEMOCLAW_TAG" NEMOCLAW_ACCEPT_THIRD_PARTY_SOFTWARE=1 NEMOCLAW_NO_EXPRESS=1 \
    NEMOCLAW_AGENT=hermes NEMOCLAW_PROVIDER=custom NEMOCLAW_ENDPOINT_URL=http://host.openshell.internal:8000/v1 \
    NEMOCLAW_MODEL=qwen3.6-35b-a3b COMPATIBLE_API_KEY=dummy NEMOCLAW_SANDBOX_NAME=shell-bootstrap \
    bash -s -- --non-interactive >>"$LOG" 2>&1 \
    || warn "NemoClaw installer returned non-zero (often just its onboarding step; checked below)"
  [ -s "$HOME/.nvm/nvm.sh" ] && . "$HOME/.nvm/nvm.sh" >/dev/null 2>&1
  export PATH="$HOME/.local/bin:$PATH"
  command -v nemoclaw >/dev/null || die "nemoclaw not installed — see $LOG"
  command -v openshell >/dev/null || die "openshell not installed — see $LOG"
  ok "nemoclaw $(nemoclaw --version 2>/dev/null | grep -oE '[0-9.]+' | head -1), $(openshell --version 2>/dev/null)"
fi
# Remove NemoClaw's own default assistant/model if its onboarding created them.
if docker ps -a --format '{{.Names}}' | grep -qx nemoclaw-vllm; then
  docker rm -f nemoclaw-vllm >/dev/null 2>&1 && warn "removed NemoClaw's default nemoclaw-vllm container (Reef uses its own models)"
fi
# Drop NemoClaw's own first-run sandboxes; Reef creates the real four.
for stray in shell-bootstrap my-assistant; do
  nemoclaw "$stray" destroy --yes >/dev/null 2>&1 && warn "removed NemoClaw's first-run sandbox '$stray' (Reef creates the reef huts itself)"
done

# --- 4. backend/.env ------------------------------------------------------------
step "4/6  Configure Reef (backend/.env)"
ENVF="$ROOT/backend/.env"
[ -f "$ENVF" ] && cp "$ENVF" "$ENVF.bak.$(date +%s)" && ok "previous .env backed up"
head_name="$(hostname -s)"
if [ "$MODE" = cluster ]; then
  worker_name="$(wsh 'hostname -s')"
  ROSTER='[{"id":"qwen-35b","label":"Qwen3.6 35B-A3B NVFP4","node":"'"$head_name"'","base_url":"http://127.0.0.1:8000/v1","model":"qwen3.6-35b-a3b","sandbox":"inference","color":"#76b900"},{"id":"nemotron","label":"Nemotron 3.5 Lightning 30B","node":"'"$worker_name"'","base_url":"http://'"$WORKER_HOST"':8000/v1","model":"nemotron-3.5-lightning","color":"#38bdf8"},{"id":"qwen-coder","label":"Qwen3-Coder 30B-A3B FP8","node":"'"$worker_name"'","base_url":"http://'"$WORKER_HOST"':8010/v1","model":"qwen3-coder-30b","color":"#f472b6"}]'
  PINS='{"Clawdia":"nemotron","Shelldon":"nemotron","Coraline":"nemotron","Reefus":"qwen-35b","Pearl":"qwen-35b","Snips":"qwen-coder","Captain Claw":"qwen-35b"}'
  NODES='[{"name":"'"$head_name"'","label":"Spark 1 · '"$head_name"'","ssh":"local","color":"#76b900"},{"name":"'"$worker_name"'","label":"Spark 2 · '"$worker_name"'","ssh":"'"$WORKER"'","color":"#38bdf8"}]'
else
  ROSTER='[{"id":"qwen-35b","label":"Qwen3.6 35B-A3B NVFP4","node":"'"$head_name"'","base_url":"http://127.0.0.1:8000/v1","model":"qwen3.6-35b-a3b","sandbox":"inference","color":"#76b900"}]'
  PINS='{}'
  NODES='[{"name":"'"$head_name"'","label":"Spark · '"$head_name"'","ssh":"local","color":"#76b900"}]'
fi
cat >"$ENVF" <<EOF
# Generated by install.sh on $(date -Is). Re-run ./install.sh to regenerate.
NEMOCLAW_REEF_LLM_BASE_URL=http://127.0.0.1:8000/v1
NEMOCLAW_REEF_LLM_MODEL=qwen3.6-35b-a3b
NEMOCLAW_REEF_LLM_API_KEY=dummy
NEMOCLAW_REEF_LLM_KIND=openai
NEMOCLAW_REEF_NEMOCLAW_ENDPOINT_URL=http://host.openshell.internal:8000/v1
NEMOCLAW_REEF_NEMOCLAW_MODEL=qwen3.6-35b-a3b
NEMOCLAW_REEF_LLM_EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false}}
NEMOCLAW_REEF_LLM_STRIP_REASONING_PREAMBLE=true
NEMOCLAW_REEF_MODEL_ROSTER=$ROSTER
NEMOCLAW_REEF_AGENT_MODELS=$PINS
NEMOCLAW_REEF_CLUSTER_NODES=$NODES
NEMOCLAW_REEF_SANDBOX_MAX_CONCURRENT_RUNS=2
EOF
if [ -n "$OFFLINE" ]; then
  mkdir -p "$HOME/.shell-game"
  cp "$OFFLINE/host/managed-image-catalog.json" "$HOME/.shell-game/managed-image-catalog.json"
  echo "NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG=$HOME/.shell-game/managed-image-catalog.json" >>"$ENVF"
fi
python3 - "$ENVF" <<'PY' || die "generated backend/.env has invalid JSON"
import json, sys
for line in open(sys.argv[1]):
    if line.startswith(("NEMOCLAW_REEF_MODEL_ROSTER=", "NEMOCLAW_REEF_AGENT_MODELS=", "NEMOCLAW_REEF_CLUSTER_NODES=", "NEMOCLAW_REEF_LLM_EXTRA_BODY=")):
        json.loads(line.split("=", 1)[1])
PY
ok "wrote backend/.env ($MODE mode)"

# --- 5. sandboxes + app -----------------------------------------------------------
step "5/6  Sandboxes + backend + UI"
if [ -n "$OFFLINE" ]; then
  export PIP_NO_INDEX=1 PIP_FIND_LINKS="$OFFLINE/python-wheels"
  if [ ! -d "$ROOT/frontend/node_modules" ]; then
    zstd -dc "$OFFLINE/frontend-node_modules.tar.zst" | tar -C "$ROOT/frontend" -xf - || die "frontend deps from bundle failed"
    ok "frontend dependencies from bundle"
  fi
  # Pre-load the pinned sandbox image and provide the captured image catalog.
  # With internet, NemoClaw still verifies against GHCR as usual; the
  # catalog is only a fallback when GHCR is unreachable.
  export NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG="$HOME/.shell-game/managed-image-catalog.json"
  bash "$ROOT/scripts/offline/restore-host-tools.sh" "$OFFLINE" --image-only 2>&1 | sed -u 's/^/  /'
  [ "${PIPESTATUS[0]}" = 0 ] || die "loading the sandbox image from the bundle failed"
fi
"$ROOT/reef" down >/dev/null 2>&1 || true
"$ROOT/reef" up 2>&1 | tail -n 12 | sed 's/^/  /'; [ "${PIPESTATUS[0]}" = 0 ] || die "'./reef up' failed — see $LOG and /tmp/nemoclaw-reef-backend.log"
live="$(openshell sandbox list 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g' | awk '$NF=="Ready"' | wc -l)"
[ "$live" -ge 4 ] && ok "$live sandboxes Ready" || warn "only $live sandboxes Ready — re-run ./reef up"
if [ "$MODE" = cluster ]; then
  tel="$(curl -s -m 15 http://127.0.0.1:8001/cluster/telemetry)"
  python3 -c 'import json,sys; d=json.loads(sys.argv[1]); bad=[k for k,v in d["nodes"].items() if not v.get("ok")]; sys.exit(1 if bad else 0)' "$tel" \
    && ok "cluster telemetry live from both nodes" || warn "telemetry not yet reporting both nodes (check SSH head→worker)"
fi

# --- 6. smoke test ------------------------------------------------------------------
if [ "$SKIP_E2E" = 0 ]; then
  step "6/6  End-to-end smoke test (real agents in a real sandbox, ~1–2 min)"
  if python3 "$ROOT/scripts/demo_e2e.py" --base http://127.0.0.1:4454 --sandbox shell-snips \
       --task-timeout-seconds 420 --json >"$ROOT/.install-e2e.json" 2>&1; then
    ok "smoke test passed"
  else
    warn "smoke test reported failures — details in .install-e2e.json (the UI may still be usable)"
  fi
else
  step "6/6  Smoke test skipped (--skip-e2e)"
fi

cat <<EOF

${G}${B}Shell Game is up.${N}
  Open the reef:   ${B}http://$HEAD_HOST:4454${N}
  Demo script:     docs/demo-script.md
  Agents / isolation demo / adding Sparks: docs/agents-and-sandboxes.md
  Status:          ./reef status        Stop: ./reef down   (models keep running)
  Models:          scripts/cluster/models.sh status$( [ "$MODE" = cluster ] && printf '   (worker: ssh %s bash ~/.shell-game/models.sh status)' "$WORKER")
  Install log:     $LOG
EOF
