#!/usr/bin/env bash
# Download (if needed) and launch the NemoClaw Reef vLLM model servers on THIS node.
#
#   scripts/cluster/models.sh head      # Qwen3.6-35B-A3B NVFP4 on :8000
#   scripts/cluster/models.sh worker    # Nemotron 3.5 Lightning :8000 + Qwen3-Coder :8010
#   scripts/cluster/models.sh worker2   # Nemotron 3.5 Super 120B NVFP4 (+MTP) on :8000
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

worker2_node() {
  say "== worker2 models (Spark 3 — Nemotron 3.5 Super 120B)"
  download nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 68
  launch reef-super 8000 nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4 \
    --served-model-name nemotron-3.5-super --trust-remote-code \
    --enable-prefix-caching \
    --speculative-config '{"method":"mtp","num_speculative_tokens":3}' \
    --reasoning-parser nemotron_v3 --enable-auto-tool-choice --tool-call-parser qwen3_coder \
    --max-model-len 131072 --gpu-memory-utilization 0.80 --max-num-seqs 4
}

case "$ROLE" in
  head)    preflight; head_node ;;
  worker)  preflight; worker_node ;;
  worker2) preflight; worker2_node ;;
  status)
    for c in reef-vllm:8000 reef-nemotron:8000 reef-coder:8010 reef-super:8000; do
      n="${c%%:*}"; p="${c##*:}"
      docker ps -a --filter "name=^${n}$" --format '{{.Names}}' | grep -q . || continue
      if ready "$p"; then s=READY; else s="$(docker ps -a --filter "name=^${n}$" --format '{{.Status}}')"; fi
      printf '  %-14s :%-5s %s\n' "$n" "$p" "$s"
    done ;;
  stop)   docker rm -f reef-vllm reef-nemotron reef-coder reef-super 2>/dev/null | sed 's/^/  removed /'; true ;;
  *) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 64 ;;
esac
