#!/usr/bin/env bash
# Serially launch the node2 specialist models (concurrent launches fight during mem profiling).
set -u
source ~/.hive_secrets.env
mkdir -p ~/hf-cache
IMG=vllm/vllm-openai:latest
COMMON=(--gpus all --ipc host --ulimit memlock=-1 --ulimit stack=67108864 --restart unless-stopped
        -e HF_TOKEN -v "$HOME/hf-cache:/root/.cache/huggingface")

wait_up() {  # port name
  for i in $(seq 1 120); do
    [ "$(curl -s -o /dev/null -w %{http_code} localhost:$1/v1/models)" = 200 ] && { echo "$2 READY after $((i*10))s"; return 0; }
    docker ps --filter name=$2 --format '{{.Status}}' | grep -q Up || { echo "$2 DIED"; docker logs --tail 40 $2; return 1; }
    sleep 10
  done; echo "$2 TIMEOUT"; return 1
}

docker rm -f reef-nemotron reef-coder >/dev/null 2>&1
docker run -d --name reef-nemotron "${COMMON[@]}" -p 8000:8000 $IMG \
  nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4 --served-model-name nemotron-3.5-lightning \
  --host 0.0.0.0 --port 8000 --trust-remote-code \
  --moe-backend marlin --kv-cache-dtype fp8 --enable-prefix-caching \
  --mamba-backend flashinfer --mamba-cache-mode align \
  --speculative-config '{"model":"nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark","num_speculative_tokens":3}' \
  --reasoning-parser nemotron_v3 --enable-auto-tool-choice --tool-call-parser qwen3_coder \
  --max-model-len 131072 --gpu-memory-utilization 0.32 --max-num-seqs 8
wait_up 8000 reef-nemotron || exit 1

docker run -d --name reef-coder "${COMMON[@]}" -p 8010:8010 $IMG \
  Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8 --served-model-name qwen3-coder-30b \
  --host 0.0.0.0 --port 8010 \
  --enable-auto-tool-choice --tool-call-parser qwen3_coder --enable-prefix-caching \
  --max-model-len 131072 --gpu-memory-utilization 0.40 --max-num-seqs 8
wait_up 8010 reef-coder || exit 1
free -g | head -2
