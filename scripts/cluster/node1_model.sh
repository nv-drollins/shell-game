#!/usr/bin/env bash
# Node1 (head) model for the NemoClaw Reef cluster: Qwen3.6-35B-A3B NVFP4 on :8000.
# Sandboxes reach it through the gateway's managed inference.local route.
set -u
source ~/.hive_secrets.env 2>/dev/null || true
mkdir -p ~/hf-cache
docker rm -f reef-vllm >/dev/null 2>&1
docker run -d --name reef-vllm --restart unless-stopped --gpus all --ipc host \
  --ulimit memlock=-1 --ulimit stack=67108864 -p 8000:8000 -e HF_TOKEN \
  -v "$HOME/hf-cache:/root/.cache/huggingface" vllm/vllm-openai:latest \
  nvidia/Qwen3.6-35B-A3B-NVFP4 --served-model-name qwen3.6-35b-a3b \
  --host 0.0.0.0 --port 8000 --max-model-len 131072 --gpu-memory-utilization 0.55 \
  --max-num-seqs 8 --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_xml
for i in $(seq 1 90); do
  [ "$(curl -s -o /dev/null -w %{http_code} localhost:8000/v1/models)" = 200 ] && { echo "reef-vllm READY"; exit 0; }
  sleep 10
done
echo "reef-vllm TIMEOUT"; docker logs --tail 40 reef-vllm; exit 1
