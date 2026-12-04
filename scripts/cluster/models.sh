#!/usr/bin/env bash
# Download (if needed) and launch the NemoClaw Reef vLLM model servers on THIS node.
#
#   scripts/cluster/models.sh head      # Qwen3.6-35B-A3B NVFP4 on :8000
#   scripts/cluster/models.sh worker    # Nemotron 3.5 Lightning :8000 + Qwen3-Coder :8010
#   scripts/cluster/models.sh worker2   # Nemotron 3.5 Super 120B NVFP4 (+MTP) on :8000 (TP=1 or TP=2 head)
#   scripts/cluster/models.sh worker3   # Nemotron 3.5 Super 120B NVFP4 (+MTP) headless TP=2 rank 1
#   scripts/cluster/models.sh status    # show what's running
#   scripts/cluster/models.sh stop      # remove this node's reef model containers
#
# Idempotent: a server already answering /v1/models is left alone, and
# weights already in the cache are not downloaded again. Servers launch ONE
# AT A TIME (concurrent vLLM memory profiling on GB10 unified memory crashes).
# Never uses sudo.
#
# Weights are fetched by a throwaway container; the long-running servers run
# with HF_HUB_OFFLINE=1 and no token in their config, so after install the
# models start with no internet access at all.
#
# Env:
#   HF_TOKEN            optional; only used for the download step
#   REEF_HF_CACHE       model cache dir          (default ~/.cache/huggingface)
#   REEF_VLLM_IMAGE     vLLM image               (default vllm/vllm-openai:v0.30.0)
#   REEF_READY_TIMEOUT  seconds per model to become ready (default 1800)
#   REEF_OFFLINE_BUNDLE offline bundle dir: load the image + weights from it
#                       instead of the internet (see scripts/offline/)
set -uo pipefail

ROLE="${1:-}"
IMG="${REEF_VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}"
CACHE="${REEF_HF_CACHE:-$HOME/.cache/huggingface}"
READY_TIMEOUT="${REEF_READY_TIMEOUT:-1800}"
BUNDLE="${REEF_OFFLINE_BUNDLE:-}"

say()  { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

ready() { [ "$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$1/v1/models")" = 200 ]; }

download() {  # repo min_gb
  local repo="$1" min_gb="$2" dir size
  dir="$CACHE/hub/models--${repo//\//--}/snapshots"
  # hf >= 1.x keeps weights in a shared hub/blobs pool behind symlinks, so
  # measure the snapshot with -L (follow links) rather than the model dir.
  size=$(du -sLBG "$dir" 2>/dev/null | awk '{print $1+0}')
  if [ "${size:-0}" -ge "$min_gb" ]; then
    say "   $repo already cached (${size} GB)"; return 0
  fi
  if [ -n "$BUNDLE" ]; then
    local src="$BUNDLE/hf-cache/hub/models--${repo//\//--}"
    [ -d "$src" ] || fail "$repo is not in the offline bundle ($src)"
    say "   copying $repo from the offline bundle …"
    mkdir -p "$CACHE/hub" && cp -a "$src" "$CACHE/hub/" || fail "copy of $repo failed"
    size=$(du -sLBG "$dir" 2>/dev/null | awk '{print $1+0}')
    [ "${size:-0}" -ge "$min_gb" ] || fail "$repo only ${size:-0} GB after copy (expected ≥ ${min_gb} GB)"
    say "   $repo installed (${size} GB)"; return 0
  fi
  say "   downloading $repo …"
  docker run --rm -e HF_TOKEN -e HF_HUB_ENABLE_HF_TRANSFER=0 \
    -v "$CACHE:/root/.cache/huggingface" --entrypoint hf "$IMG" \
    download "$repo" >/dev/null || fail "download of $repo failed (check internet / HF_TOKEN)"
  size=$(du -sLBG "$dir" 2>/dev/null | awk '{print $1+0}')
  [ "${size:-0}" -ge "$min_gb" ] || fail "$repo only ${size:-0} GB after download (expected ≥ ${min_gb} GB)"
  say "   $repo cached (${size} GB)"
}

wait_ready() {  # port name
  local port="$1" name="$2" start=$SECONDS
  say "   waiting for $name on :$port (model load + warm-up, typically 5–10 min)…"
  while (( SECONDS - start < READY_TIMEOUT )); do
    if ready "$port"; then say "   $name READY after $((SECONDS - start))s"; return 0; fi
    if ! docker ps --filter "name=^${name}$" --format '{{.Status}}' | grep -q '^Up'; then
      say "   $name stopped unexpectedly. Last log lines:"
      docker logs --tail 40 "$name" 2>&1 | sed 's/^/     /'; return 1
    fi
    sleep 15
  done
  say "   $name not ready after ${READY_TIMEOUT}s. Last log lines:"
  docker logs --tail 40 "$name" 2>&1 | sed 's/^/     /'; return 1
}

launch() {  # name port -- vllm args...
  local name="$1" port="$2"; shift 2
  if ready "$port"; then say "== $name already serving on :$port"; return 0; fi
  # Reuse an existing stopped container if it matches the image so compiled
  # Triton/FlashInfer/torch.compile caches inside the container survive stops.
  if docker ps -a --filter "name=^${name}$" --format '{{.Image}}' 2>/dev/null | grep -qx "$IMG"; then
    say "== starting existing container $name on :$port"
    if docker start "$name" >/dev/null 2>&1 && wait_ready "$port" "$name"; then
      return 0
    fi
    say "   existing $name did not start cleanly; recreating…"
  fi
  say "== starting $name on :$port"
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker run -d --name "$name" --gpus all --ipc host \
    --ulimit memlock=-1 --ulimit stack=67108864 --restart unless-stopped \
    -e HF_HUB_OFFLINE=1 -v "$CACHE:/root/.cache/huggingface" \
    -p "$port:$port" "$IMG" "$@" --host 0.0.0.0 --port "$port" >/dev/null || return 1
  wait_ready "$port" "$name"
}

preflight() {
  command -v docker >/dev/null || fail "docker not found"
  docker info >/dev/null 2>&1 || fail "docker is not usable by $(id -un). An admin must run: sudo usermod -aG docker $(id -un)   (then log out and back in)"
  command -v curl >/dev/null || fail "curl not found"
  mkdir -p "$CACHE" || fail "cannot create $CACHE"
  if ! docker image inspect "$IMG" >/dev/null 2>&1 && [ -n "$BUNDLE" ]; then
    say "== loading $IMG from the offline bundle (~3–5 min)"
    command -v zstd >/dev/null || fail "zstd not found"
    zstd -dc "$BUNDLE/images/vllm.tar.zst" | docker load -q >/dev/null || fail "docker load of the vLLM image failed"
    docker image inspect "$IMG" >/dev/null 2>&1 || fail "bundle image does not provide $IMG"
  fi
  if ! docker image inspect "$IMG" >/dev/null 2>&1; then
    say "== pulling $IMG (~30 GB, one time)"
    docker pull -q "$IMG" >/dev/null || fail "docker pull $IMG failed"
  fi
}

# --- recipes (validated on GB10 with vLLM 0.30.0) ----------------------------
head_node() {
  say "== head models"
  download nvidia/Qwen3.6-35B-A3B-NVFP4 20
  launch reef-vllm 8000 nvidia/Qwen3.6-35B-A3B-NVFP4 --served-model-name qwen3.6-35b-a3b \
    --max-model-len 131072 --gpu-memory-utilization 0.55 --max-num-seqs 8 \
    --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_xml
}

worker_node() {
  say "== worker models"
  download nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4 18
  download nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark 1
  download Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8 29
  launch reef-nemotron 8000 nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4 \
    --served-model-name nemotron-3.5-lightning --trust-remote-code \
    --moe-backend marlin --kv-cache-dtype fp8 --enable-prefix-caching \
    --mamba-backend flashinfer --mamba-cache-mode align \
    --speculative-config '{"model":"nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark","num_speculative_tokens":3}' \
    --reasoning-parser nemotron_v3 --enable-auto-tool-choice --tool-call-parser qwen3_coder \
    --max-model-len 131072 --gpu-memory-utilization 0.32 --max-num-seqs 8 || return 1
  launch reef-coder 8010 Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8 --served-model-name qwen3-coder-30b \
    --enable-auto-tool-choice --tool-call-parser qwen3_coder --enable-prefix-caching \
    --max-model-len 131072 --gpu-memory-utilization 0.40 --max-num-seqs 8
}

detect_cx7_peer() {  # peer_mgmt_ip -> prints "local_ip peer_ip local_eth local_ib"
  local peer="$1" local_line peer_out l_if l_cidr l_ip l_net p_if p_cidr p_ip p_net ib
  peer_out="$(ssh -n -o BatchMode=yes -o ConnectTimeout=5 "$peer" "ip -4 -o addr show | awk '\$2 ~ /^(enp1s0|enP2p1)/ {print \$2, \$4}'" 2>/dev/null)" || return 1
  while read -r l_if l_cidr; do
    [ -n "$l_if" ] || continue
    l_ip="${l_cidr%/*}"; l_net="${l_ip%.*}"
    while read -r p_if p_cidr; do
      [ -n "$p_if" ] || continue
      p_ip="${p_cidr%/*}"; p_net="${p_ip%.*}"
      if [ "$l_net" = "$p_net" ] && [ "$l_ip" != "$p_ip" ]; then
        case "$l_if" in
          *f0np0) ib="rocep1s0f0,roceP2p1s0f0" ;;
          *f1np1) ib="rocep1s0f1,roceP2p1s0f1" ;;
          *) ib="rocep1s0f0,roceP2p1s0f0,rocep1s0f1,roceP2p1s0f1" ;;
        esac
        printf '%s %s %s %s\n' "$l_ip" "$p_ip" "$l_if" "$ib"
        return 0
      fi
    done <<<"$peer_out"
  done < <(ip -4 -o addr show | awk '$2 ~ /^(enp1s0|enP2p1)/ {print $2, $4}')
  return 1
}

worker2_node() {
  if [ -n "${REEF_TP_PEER:-}" ]; then
    say "== worker2 models (Spark 3 — Nemotron 3.5 Super 120B TP=2 Rank 0 with $REEF_TP_PEER)"
    download nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 68
    if ready 8000; then say "== reef-super already serving on :8000"; return 0; fi
    local cx7 l_ip p_ip l_if l_ib
    if cx7="$(detect_cx7_peer "$REEF_TP_PEER")"; then
      read -r l_ip p_ip l_if l_ib <<<"$cx7"
      say "   using 200GbE CX7 RoCEv2 link ($l_if: $l_ip <-> $p_ip, HCA: $l_ib)"
    else
      l_ip="$(hostname -I | awk '{print $1}')"
      l_if="$(ip -4 route show default | awk '{print $5; exit}')"
      l_ib="rocep1s0f0,roceP2p1s0f0,rocep1s0f1,roceP2p1s0f1"
    fi
    if docker ps -a --filter "name=^reef-super$" --format '{{.Image}}' 2>/dev/null | grep -qx "$IMG"; then
      say "== starting existing container reef-super on :8000"
      if docker start reef-super >/dev/null 2>&1 && wait_ready 8000 reef-super; then
        return 0
      fi
      say "   existing reef-super did not start cleanly; recreating…"
    fi
    say "== starting reef-super (TP=2 rank 0) on :8000"
    docker rm -f reef-super >/dev/null 2>&1 || true
    docker run -d --name reef-super --gpus all --privileged --network host --ipc host \
      --ulimit nofile=1048576:1048576 --ulimit memlock=-1:-1 --ulimit stack=67108864 --restart unless-stopped \
      -e HF_HUB_OFFLINE=1 -e NCCL_IGNORE_CPU_AFFINITY=1 \
      -e "VLLM_HOST_IP=$l_ip" -e "MN_IF_NAME=$l_if" -e "UCX_NET_DEVICES=$l_if" \
      -e "NCCL_SOCKET_IFNAME=$l_if" -e "GLOO_SOCKET_IFNAME=$l_if" -e "TP_SOCKET_IFNAME=$l_if" \
      -e "OMPI_MCA_btl_tcp_if_include=$l_if" -e "NCCL_IB_HCA=$l_ib" -e NCCL_IB_DISABLE=0 \
      -v "$CACHE:/root/.cache/huggingface" "$IMG" \
      nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 \
      --served-model-name nemotron-3.5-super --trust-remote-code \
      --enable-prefix-caching \
      --speculative-config '{"method":"mtp","num_speculative_tokens":3}' \
      --reasoning-parser nemotron_v3 --enable-auto-tool-choice --tool-call-parser qwen3_coder \
      --max-model-len 131072 --gpu-memory-utilization 0.65 --max-num-seqs 4 \
      --tensor-parallel-size 2 --nnodes 2 --node-rank 0 --master-addr "$l_ip" --master-port 29501 \
      --host 0.0.0.0 --port 8000 >/dev/null || return 1
    wait_ready 8000 reef-super
    return $?
  fi
  say "== worker2 models (Spark 3 — Nemotron 3.5 Super 120B)"
  download nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 68
  launch reef-super 8000 nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 \
    --served-model-name nemotron-3.5-super --trust-remote-code \
    --enable-prefix-caching \
    --speculative-config '{"method":"mtp","num_speculative_tokens":3}' \
    --reasoning-parser nemotron_v3 --enable-auto-tool-choice --tool-call-parser qwen3_coder \
    --max-model-len 131072 --gpu-memory-utilization 0.80 --max-num-seqs 4
}

worker3_node() {
  [ -n "${REEF_TP_MASTER:-}" ] || fail "worker3 requires REEF_TP_MASTER=<spark3_host>"
  say "== worker3 models (Spark 4 — Nemotron 3.5 Super 120B TP=2 Rank 1, master=$REEF_TP_MASTER)"
  download nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 68
  if docker ps --filter "name=^reef-super-worker$" --format '{{.Status}}' | grep -q '^Up'; then
    say "== reef-super-worker already running"; return 0
  fi
  local cx7 l_ip m_ip l_if l_ib
  if cx7="$(detect_cx7_peer "$REEF_TP_MASTER")"; then
    read -r l_ip m_ip l_if l_ib <<<"$cx7"
    say "   using 200GbE CX7 RoCEv2 link ($l_if: $l_ip <-> $m_ip, HCA: $l_ib)"
  else
    l_ip="$(hostname -I | awk '{print $1}')"
    m_ip="$REEF_TP_MASTER"
    l_if="$(ip -4 route show default | awk '{print $5; exit}')"
    l_ib="rocep1s0f0,roceP2p1s0f0,rocep1s0f1,roceP2p1s0f1"
  fi
  if docker ps -a --filter "name=^reef-super-worker$" --format '{{.Image}}' 2>/dev/null | grep -qx "$IMG"; then
    say "== starting existing container reef-super-worker"
    if docker start reef-super-worker >/dev/null 2>&1; then
      sleep 3
      docker ps --filter "name=^reef-super-worker$" --format '{{.Status}}' | grep -q '^Up' && return 0
    fi
    say "   existing reef-super-worker did not start cleanly; recreating…"
  fi
  say "== starting reef-super-worker (TP=2 rank 1)"
  docker rm -f reef-super-worker >/dev/null 2>&1 || true
  docker run -d --name reef-super-worker --gpus all --privileged --network host --ipc host \
    --ulimit nofile=1048576:1048576 --ulimit memlock=-1:-1 --ulimit stack=67108864 --restart unless-stopped \
    -e HF_HUB_OFFLINE=1 -e NCCL_IGNORE_CPU_AFFINITY=1 \
    -e "VLLM_HOST_IP=$l_ip" -e "MN_IF_NAME=$l_if" -e "UCX_NET_DEVICES=$l_if" \
    -e "NCCL_SOCKET_IFNAME=$l_if" -e "GLOO_SOCKET_IFNAME=$l_if" -e "TP_SOCKET_IFNAME=$l_if" \
    -e "OMPI_MCA_btl_tcp_if_include=$l_if" -e "NCCL_IB_HCA=$l_ib" -e NCCL_IB_DISABLE=0 \
    -v "$CACHE:/root/.cache/huggingface" "$IMG" \
    nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 \
    --served-model-name nemotron-3.5-super --trust-remote-code \
    --enable-prefix-caching \
    --speculative-config '{"method":"mtp","num_speculative_tokens":3}' \
    --reasoning-parser nemotron_v3 --enable-auto-tool-choice --tool-call-parser qwen3_coder \
    --max-model-len 131072 --gpu-memory-utilization 0.65 --max-num-seqs 4 \
    --tensor-parallel-size 2 --nnodes 2 --node-rank 1 --master-addr "$m_ip" --master-port 29501 --headless >/dev/null || return 1
  sleep 3
  docker ps --filter "name=^reef-super-worker$" --format '{{.Status}}' | grep -q '^Up' || {
    say "   reef-super-worker stopped unexpectedly. Last log lines:"
    docker logs --tail 40 reef-super-worker 2>&1 | sed 's/^/     /'; return 1
  }
  say "   reef-super-worker UP (waiting for rank 0 on $REEF_TP_MASTER)"
}

case "$ROLE" in
  head)    preflight; head_node ;;
  worker)  preflight; worker_node ;;
  worker2) preflight; worker2_node ;;
  worker3) preflight; worker3_node ;;
  status)
    for c in reef-vllm:8000 reef-nemotron:8000 reef-coder:8010 reef-super:8000 reef-super-worker:headless; do
      n="${c%%:*}"; p="${c##*:}"
      docker ps -a --filter "name=^${n}$" --format '{{.Names}}' | grep -q . || continue
      if [ "$p" = headless ]; then
        s="$(docker ps -a --filter "name=^${n}$" --format '{{.Status}}')"
      elif ready "$p"; then
        s=READY
      else
        s="$(docker ps -a --filter "name=^${n}$" --format '{{.Status}}')"
      fi
      printf '  %-18s :%-8s %s\n' "$n" "$p" "$s"
    done ;;
  stop)   docker rm -f reef-vllm reef-nemotron reef-coder reef-super reef-super-worker 2>/dev/null | sed 's/^/  removed /'; true ;;
  *) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 64 ;;
esac
