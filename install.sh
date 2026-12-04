#!/usr/bin/env bash
# =============================================================================
#  Shell Game — installer for NemoClaw Reef + Hermes Agent on 2 or 3 DGX Sparks
# =============================================================================
#  Run on the HEAD Spark (the one that will host the sandboxes + web UI):
#
#      ./install.sh                 # interactive: asks for worker(s) (2 or 3 Sparks)
#      ./install.sh --two-node      # force 2-Spark mode (ignores any 3rd Spark)
#      ./install.sh --three-node    # require 3-Spark mode
#      ./install.sh --check         # preflight + fabric check only, changes nothing
#      ./install.sh --single        # one-Spark mode (no worker; smaller demo)
#      ./install.sh --offline DIR   # install from an offline bundle (no internet)
#                                   #   (normally invoked by DIR/install-offline.sh)
#
#  Non-interactive: set the answers in the environment, e.g.
#      REEF_WORKER_HOST=10.0.0.12 REEF_WORKER2_HOST=10.0.0.13 REEF_WORKER_USER=nvidia ./install.sh --yes
#
#  What it does (every step is idempotent — re-running is safe):
#    1. Preflight all nodes (docker, GPU, disk, tools, SSH, 200 GbE CX7 fabric)
#    2. Download + serve the models:
#         head    = Qwen3.6-35B (:8000)
#         worker1 = Nemotron 3.5 Lightning (:8000) + Qwen3-Coder (:8010)
#         worker2 = Nemotron 3.5 Super 120B (:8000, when a 3rd Spark is configured)
#    3. Install host CLIs on the head node (Node 22, nemoclaw v0.0.124 pinned,
#       openshell) — user-space only; sandboxes run Hermes Agent
#    4. Write backend/.env (model roster, per-agent model pins, nodes)
#    5. Create the 4 NemoClaw Hermes sandboxes, start the backend + UI
#    6. Run the upstream end-to-end smoke test
#
#  It never assumes IP addresses. If something needs root (docker group, NVIDIA
#  container toolkit) it stops and prints the exact command for an admin to run.
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="$ROOT/.reef-cluster.conf"          # remembered answers (gitignored)
LOG="$ROOT/.install.log"
NEMOCLAW_TAG="v0.0.124"                  # pinned: tested Hermes 0.20.6 sandbox image (v0.0.129 is untested here)
VLLM_IMAGE="${REEF_VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}"

MODE=cluster; TOPO_FORCE=""; ASSUME_YES=0; CHECK_ONLY=0; SKIP_E2E=0; OFFLINE=""
args=("$@"); i=0
while [ $i -lt ${#args[@]} ]; do
  arg="${args[$i]}"; i=$((i+1))
  case "$arg" in
    --offline) OFFLINE="${args[$i]:-}"; i=$((i+1)); [ -d "$OFFLINE" ] || { echo "--offline needs a bundle directory"; exit 64; }; OFFLINE="$(cd "$OFFLINE" && pwd)" ;;
    --single) MODE=single ;;
    --two-node|--2) MODE=cluster; TOPO_FORCE=2 ;;
    --three-node|--3) MODE=cluster; TOPO_FORCE=3 ;;
    --four-node|--4) MODE=cluster; TOPO_FORCE=4 ;;
    --yes|-y) ASSUME_YES=1 ;;
    --check) CHECK_ONLY=1 ;;
    --skip-e2e) SKIP_E2E=1 ;;
    -h|--help) sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

if [ "$CHECK_ONLY" = 0 ]; then
  exec > >(tee -a "$LOG") 2>&1
  printf '\n##### install.sh %s  (%s mode) #####\n' "$(date -Is)" "$MODE" >>"$LOG"
fi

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

HEAD_HOST="${REEF_HEAD_HOST:-${HEAD_HOST:-}}"
WORKER_HOST="${REEF_WORKER_HOST:-${WORKER_HOST:-}}"
WORKER2_HOST="${REEF_WORKER2_HOST:-${WORKER2_HOST:-}}"
WORKER3_HOST="${REEF_WORKER3_HOST:-${WORKER3_HOST:-}}"
SAVED_WORKER2_HOST="${WORKER2_HOST:-${SAVED_WORKER2_HOST:-}}"
SAVED_WORKER3_HOST="${WORKER3_HOST:-${SAVED_WORKER3_HOST:-}}"
[ "$TOPO_FORCE" = "3" ] && { WORKER2_HOST="${WORKER2_HOST:-$SAVED_WORKER2_HOST}"; WORKER3_HOST=""; }
[ "$TOPO_FORCE" = "4" ] && { WORKER2_HOST="${WORKER2_HOST:-$SAVED_WORKER2_HOST}"; WORKER3_HOST="${WORKER3_HOST:-$SAVED_WORKER3_HOST}"; }
WORKER_USER="${REEF_WORKER_USER:-${WORKER_USER:-$(id -un)}}"
HF_CACHE="${REEF_HF_CACHE:-${HF_CACHE:-$HOME/.cache/huggingface}}"
[ "$TOPO_FORCE" = "2" ] && { WORKER2_HOST=""; WORKER3_HOST=""; }
if [ "$MODE" = single ]; then WORKER_HOST=""; WORKER2_HOST=""; WORKER3_HOST=""; fi
for host in "$HEAD_HOST" "$WORKER_HOST" "$WORKER2_HOST" "$WORKER3_HOST"; do
  [[ -z "$host" || "$host" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || die "Use a hostname or IPv4 address, not shell syntax: $host"
done
if [ -n "$WORKER_HOST" ] && { [ "$WORKER_HOST" = "$HEAD_HOST" ] || [ "$WORKER_HOST" = "$WORKER2_HOST" ] || [ "$WORKER_HOST" = "$WORKER3_HOST" ]; }; then
  die "Each cluster role must use a distinct node"
fi
[ -n "$WORKER2_HOST" ] && { [ "$WORKER2_HOST" = "$HEAD_HOST" ] || [ "$WORKER2_HOST" = "$WORKER3_HOST" ]; } && die "Each cluster role must use a distinct node"
[ -n "$WORKER3_HOST" ] && [ "$WORKER3_HOST" = "$HEAD_HOST" ] && die "Each cluster role must use a distinct node"
[ -n "$WORKER3_HOST" ] && [ -z "$WORKER2_HOST" ] && die "A 4th Spark (REEF_WORKER3_HOST) requires a 3rd Spark (REEF_WORKER2_HOST)"

step "Configuration"
default_ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
ask HEAD_HOST "This (head) Spark's address, as workers and browsers will reach it" "${default_ip:-$(hostname -I | awk '{print $1}')}"
if [ "$MODE" = cluster ]; then
  ask WORKER_HOST "Worker 1 Spark address (IP or hostname)" ""
  [ -n "$WORKER_HOST" ] || die "a worker address is required in cluster mode (or use --single)"
  if [ "$TOPO_FORCE" != "2" ]; then
    ask WORKER2_HOST "Worker 2 (3rd Spark) address (optional — Enter for 2-Spark mode)" ""
    { [ "$TOPO_FORCE" = "3" ] || [ "$TOPO_FORCE" = "4" ]; } && [ -z "$WORKER2_HOST" ] && die "--three-node / --four-node requires a 3rd Spark address (REEF_WORKER2_HOST)"
    if [ -n "$WORKER2_HOST" ] && [ "$TOPO_FORCE" != "3" ]; then
      ask WORKER3_HOST "Worker 3 (4th Spark) address (optional — Enter for 3-Spark mode)" ""
      [ "$TOPO_FORCE" = "4" ] && [ -z "$WORKER3_HOST" ] && die "--four-node requires a 4th Spark address (REEF_WORKER3_HOST)"
    fi
  fi
  ask WORKER_USER "SSH user on the worker(s)" "$WORKER_USER"
fi
ask HF_CACHE "Model cache directory (same path on all nodes)" "$HF_CACHE"
if [ -z "${HF_TOKEN:-}" ] && [ -z "$OFFLINE" ]; then
  ask HF_TOKEN "Hugging Face token (optional — Enter to skip; only speeds up downloads, never saved)" "" secret
fi
export HF_TOKEN="${HF_TOKEN:-}"
ok "head=$HEAD_HOST  ${WORKER_HOST:+worker1=$WORKER_USER@$WORKER_HOST}  ${WORKER2_HOST:+worker2=$WORKER_USER@$WORKER2_HOST}  ${WORKER3_HOST:+worker3=$WORKER_USER@$WORKER3_HOST}  cache=$HF_CACHE  mode=$MODE"

WORKER="$WORKER_USER@${WORKER_HOST:-}"
WORKER2="${WORKER2_HOST:+$WORKER_USER@$WORKER2_HOST}"
WORKER3="${WORKER3_HOST:+$WORKER_USER@$WORKER3_HOST}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
wsh() { ssh "${SSH_OPTS[@]}" "$WORKER" "$@"; }
w2sh() { ssh "${SSH_OPTS[@]}" "$WORKER2" "$@"; }
w3sh() { ssh "${SSH_OPTS[@]}" "$WORKER3" "$@"; }
lsh() { bash -s; }                              # run stdin locally
wsh_script() { ssh "${SSH_OPTS[@]}" "$WORKER" "bash -s"; }   # run stdin on worker 1
w2sh_script() { ssh "${SSH_OPTS[@]}" "$WORKER2" "bash -s"; } # run stdin on worker 2
w3sh_script() { ssh "${SSH_OPTS[@]}" "$WORKER3" "bash -s"; } # run stdin on worker 3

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
  for wtarget in "$WORKER" ${WORKER2:+"$WORKER2"} ${WORKER3:+"$WORKER3"}; do
    if ! ssh "${SSH_OPTS[@]}" "$wtarget" true 2>/dev/null; then
      bad "cannot SSH to $wtarget without a password"
      cat <<EOF
    The head must reach all workers over key-based SSH (no sudo needed).
    Easiest: run the cluster discovery helper once on this head node — it
    finds the other Spark(s) and sets up the SSH keys:
      bash scripts/cluster/discover-sparks.sh
    Or by hand:
      [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
      ssh-copy-id $wtarget
    (It is used to launch the worker's models and to read GPU/memory telemetry.)
EOF
      exit 2
    fi
  done
  check_node "worker1 ($WORKER_HOST)" 130 worker wsh_script || PF=1
  if [ -n "$WORKER2_HOST" ]; then
    check_node "worker2 ($WORKER2_HOST)" 130 worker w2sh_script || PF=1
  fi
  if [ -n "$WORKER3_HOST" ]; then
    check_node "worker3 ($WORKER3_HOST)" 130 worker w3sh_script || PF=1
  fi
  if [ "$PF" = 0 ] && [ -x "$ROOT/scripts/cluster/setup-cluster.sh" ]; then
    CLUSTER_ARGS=("$HEAD_HOST" "$WORKER_HOST")
    [ -n "$WORKER2_HOST" ] && CLUSTER_ARGS+=("$WORKER2_HOST")
    [ -n "$WORKER3_HOST" ] && CLUSTER_ARGS+=("$WORKER3_HOST")
    if [ "$CHECK_ONLY" = 1 ]; then
      bash "$ROOT/scripts/cluster/setup-cluster.sh" --check --user "$WORKER_USER" "${CLUSTER_ARGS[@]}" || PF=1
    else
      bash "$ROOT/scripts/cluster/setup-cluster.sh" --user "$WORKER_USER" "${CLUSTER_ARGS[@]}" || PF=1
    fi
  fi
fi
if [ "${#ADMIN_CMDS[@]}" -gt 0 ]; then admin "${ADMIN_CMDS[@]}"; fi
[ "$PF" = 0 ] || die "preflight failed — see the ✗ lines above"
ok "preflight passed"
[ "$CHECK_ONLY" = 1 ] && { echo; ok "--check only: nothing was changed."; exit 0; }
[ -n "$WORKER2_HOST" ] && SAVED_WORKER2_HOST="$WORKER2_HOST"
[ -n "$WORKER3_HOST" ] && SAVED_WORKER3_HOST="$WORKER3_HOST"
[ -n "$OFFLINE" ] && OFFLINE_BUNDLE="$OFFLINE"
{
  printf '# Generated cluster settings (no credentials).\n'
  for key in HEAD_HOST WORKER_HOST WORKER2_HOST WORKER3_HOST SAVED_WORKER2_HOST SAVED_WORKER3_HOST WORKER_USER HF_CACHE OFFLINE_BUNDLE; do
    printf '%s=%q\n' "$key" "${!key:-}"
  done
} > "$CONF"

# --- 2. models ----------------------------------------------------------------------
if [ -n "$OFFLINE" ]; then
  step "2/6  Models (from the offline bundle — no downloads)"
  VLLM_IMAGE="$(cat "$OFFLINE/images/vllm.ref")"
else
  step "2/6  Models (first run downloads weights and takes 30–60 min)"
fi
export REEF_HF_CACHE="$HF_CACHE" REEF_VLLM_IMAGE="$VLLM_IMAGE"
# Unload PAIR's Ollama model if resident so vLLM has full GPU memory headroom.
for ntarget in local ${WORKER_HOST:+"$WORKER"} ${WORKER2:+"$WORKER2"} ${WORKER3:+"$WORKER3"}; do
  if [ "$ntarget" = local ]; then
    ollama stop nemotron-mini:4b >/dev/null 2>&1 || true
  else
    ssh -n "${SSH_OPTS[@]}" "$ntarget" "ollama stop nemotron-mini:4b >/dev/null 2>&1 || true" || true
  fi
done
if [ "$MODE" = cluster ]; then
  # Worker 1 first, streamed so progress is visible.
  wsh "mkdir -p ~/.shell-game" || die "cannot write to worker1 home"
  scp -q "${SSH_OPTS[@]}" "$ROOT/scripts/cluster/models.sh" "$WORKER:.shell-game/models.sh" || die "scp to worker1 failed"
  W_OFF=""; [ -n "$OFFLINE" ] && W_OFF="REEF_OFFLINE_BUNDLE=\$HOME/.shell-game/bundle"
  printf '%s\n' "${HF_TOKEN:-}" | wsh "read -r HF_TOKEN; export HF_TOKEN REEF_HF_CACHE='$HF_CACHE' REEF_VLLM_IMAGE='$VLLM_IMAGE' $W_OFF; bash ~/.shell-game/models.sh worker" \
    | sed -u 's/^/  [worker1] /' ; [ "${PIPESTATUS[1]}" = 0 ] || die "worker1 models failed — see output above"
  if [ -n "$WORKER3_HOST" ]; then
    w3sh "mkdir -p ~/.shell-game" || die "cannot write to worker3 home"
    scp -q "${SSH_OPTS[@]}" "$ROOT/scripts/cluster/models.sh" "$WORKER3:.shell-game/models.sh" || die "scp to worker3 failed"
    printf '%s\n' "${HF_TOKEN:-}" | w3sh "read -r HF_TOKEN; export HF_TOKEN REEF_HF_CACHE='$HF_CACHE' REEF_VLLM_IMAGE='$VLLM_IMAGE' REEF_TP_MASTER='$WORKER2_HOST' $W_OFF; bash ~/.shell-game/models.sh worker3" \
      | sed -u 's/^/  [worker3] /' ; [ "${PIPESTATUS[1]}" = 0 ] || die "worker3 models failed — see output above"
  fi
  if [ -n "$WORKER2_HOST" ]; then
    w2sh "mkdir -p ~/.shell-game" || die "cannot write to worker2 home"
    scp -q "${SSH_OPTS[@]}" "$ROOT/scripts/cluster/models.sh" "$WORKER2:.shell-game/models.sh" || die "scp to worker2 failed"
    printf '%s\n' "${HF_TOKEN:-}" | w2sh "read -r HF_TOKEN; export HF_TOKEN REEF_HF_CACHE='$HF_CACHE' REEF_VLLM_IMAGE='$VLLM_IMAGE' REEF_TP_PEER='${WORKER3_HOST:-}' $W_OFF; bash ~/.shell-game/models.sh worker2" \
      | sed -u 's/^/  [worker2] /' ; [ "${PIPESTATUS[1]}" = 0 ] || die "worker2 models failed — see output above"
  fi
fi
REEF_OFFLINE_BUNDLE="$OFFLINE" bash "$ROOT/scripts/cluster/models.sh" head | sed -u 's/^/  [head] /'; [ "${PIPESTATUS[0]}" = 0 ] || die "head model failed — see output above"

# Cross-node reachability (the head's sandboxes call the workers' models directly).
if [ "$MODE" = cluster ]; then
  for p in 8000 8010; do
    [ "$(curl -s -o /dev/null -m 8 -w '%{http_code}' "http://$WORKER_HOST:$p/v1/models")" = 200 ] \
      || die "head cannot reach http://$WORKER_HOST:$p — check the cluster network / firewall between the Sparks"
  done
  ok "head → worker1 ($WORKER_HOST) :8000 and :8010 reachable"
  if [ -n "$WORKER2_HOST" ]; then
    [ "$(curl -s -o /dev/null -m 8 -w '%{http_code}' "http://$WORKER2_HOST:8000/v1/models")" = 200 ] \
      || die "head cannot reach http://$WORKER2_HOST:8000 — check the cluster network / firewall between the Sparks"
    ok "head → worker2 ($WORKER2_HOST) :8000 reachable"
  fi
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
if [ "$MODE" = cluster ] && [ -n "$WORKER3_HOST" ]; then
  worker_name="$(wsh 'hostname -s')"
  worker2_name="$(w2sh 'hostname -s')"
  worker3_name="$(w3sh 'hostname -s')"
  ROSTER='[{"id":"qwen-35b","label":"Qwen3.6 35B-A3B NVFP4","node":"'"$head_name"'","base_url":"http://127.0.0.1:8000/v1","model":"qwen3.6-35b-a3b","sandbox":"inference","color":"#76b900"},{"id":"nemotron","label":"Nemotron 3.5 Lightning 30B","node":"'"$worker_name"'","base_url":"http://'"$WORKER_HOST"':8000/v1","model":"nemotron-3.5-lightning","color":"#38bdf8"},{"id":"qwen-coder","label":"Qwen3-Coder 30B-A3B FP8","node":"'"$worker_name"'","base_url":"http://'"$WORKER_HOST"':8010/v1","model":"qwen3-coder-30b","color":"#f472b6"},{"id":"nemotron-super","label":"Nemotron 3.5 Super 120B (TP=2)","node":"'"$worker2_name"'","nodes":["'"$worker2_name"'","'"$worker3_name"'"],"base_url":"http://'"$WORKER2_HOST"':8000/v1","model":"nemotron-3.5-super","color":"#f59e0b"}]'
  PINS='{"Clawdia":"nemotron","Shelldon":"nemotron","Coraline":"nemotron-super","Reefus":"qwen-35b","Pearl":"qwen-35b","Snips":"qwen-coder","Captain Claw":"nemotron-super"}'
  NODES='[{"name":"'"$head_name"'","label":"Spark 1 · '"$head_name"'","ssh":"local","color":"#76b900"},{"name":"'"$worker_name"'","label":"Spark 2 · '"$worker_name"'","ssh":"'"$WORKER"'","color":"#38bdf8"},{"name":"'"$worker2_name"'","label":"Spark 3 · '"$worker2_name"'","ssh":"'"$WORKER2"'","color":"#f59e0b"},{"name":"'"$worker3_name"'","label":"Spark 4 · '"$worker3_name"'","ssh":"'"$WORKER3"'","color":"#a855f7"}]'
elif [ "$MODE" = cluster ] && [ -n "$WORKER2_HOST" ]; then
  worker_name="$(wsh 'hostname -s')"
  worker2_name="$(w2sh 'hostname -s')"
  ROSTER='[{"id":"qwen-35b","label":"Qwen3.6 35B-A3B NVFP4","node":"'"$head_name"'","base_url":"http://127.0.0.1:8000/v1","model":"qwen3.6-35b-a3b","sandbox":"inference","color":"#76b900"},{"id":"nemotron","label":"Nemotron 3.5 Lightning 30B","node":"'"$worker_name"'","base_url":"http://'"$WORKER_HOST"':8000/v1","model":"nemotron-3.5-lightning","color":"#38bdf8"},{"id":"qwen-coder","label":"Qwen3-Coder 30B-A3B FP8","node":"'"$worker_name"'","base_url":"http://'"$WORKER_HOST"':8010/v1","model":"qwen3-coder-30b","color":"#f472b6"},{"id":"nemotron-super","label":"Nemotron 3.5 Super 120B","node":"'"$worker2_name"'","base_url":"http://'"$WORKER2_HOST"':8000/v1","model":"nemotron-3.5-super","color":"#f59e0b"}]'
  PINS='{"Clawdia":"nemotron","Shelldon":"nemotron","Coraline":"nemotron-super","Reefus":"qwen-35b","Pearl":"qwen-35b","Snips":"qwen-coder","Captain Claw":"nemotron-super"}'
  NODES='[{"name":"'"$head_name"'","label":"Spark 1 · '"$head_name"'","ssh":"local","color":"#76b900"},{"name":"'"$worker_name"'","label":"Spark 2 · '"$worker_name"'","ssh":"'"$WORKER"'","color":"#38bdf8"},{"name":"'"$worker2_name"'","label":"Spark 3 · '"$worker2_name"'","ssh":"'"$WORKER2"'","color":"#f59e0b"}]'
elif [ "$MODE" = cluster ]; then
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
    && ok "cluster telemetry live from all configured Sparks" || warn "telemetry not yet reporting all nodes (check SSH head→workers)"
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
