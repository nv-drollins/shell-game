#!/usr/bin/env bash
set -euo pipefail

# Launch an OpenAI-compatible vLLM server for NemoClaw Reef on any Linux host
# with a supported GPU. Every knob below is overridable via env vars instead of
# editing this file. Usually invoked as `./reef vllm`.
#
# VLLM_MODEL defaults to a large model; on smaller GPUs you will almost
# certainly want to override it, e.g.:
#   VLLM_MODEL=Qwen/Qwen2.5-7B-Instruct VLLM_SERVED_MODEL_NAME=qwen2.5-7b ./reef vllm
#
# On multi-GPU hosts pick the serving GPU explicitly, e.g.:
#   CUDA_VISIBLE_DEVICES=1 ./reef vllm
#
# MTP (speculative decoding) route for Qwen3.6:
#   VLLM_SERVED_MODEL_NAME=qwen3.6-27b-mtp \
#   VLLM_EXTRA_ARGS='--speculative-config {"method":"mtp","num_speculative_tokens":1}' \
#   ./reef vllm

MODEL="${VLLM_MODEL:-Qwen/Qwen3.6-27B-FP8}"
SERVED_MODEL_NAME="${VLLM_SERVED_MODEL_NAME:-qwen3.6-27b-fp8}"
HOST="${VLLM_HOST:-0.0.0.0}"
PORT="${VLLM_PORT:-8000}"
VENV="${VLLM_VENV:-$HOME/vllm-venv}"
LOG_FILE="${VLLM_LOG_FILE:-/tmp/nemoclaw-reef-vllm.log}"
PID_FILE="${VLLM_PID_FILE:-/tmp/nemoclaw-reef-vllm.pid}"
TENSOR_PARALLEL_SIZE="${VLLM_TENSOR_PARALLEL_SIZE:-1}"
GPU_MEMORY_UTILIZATION="${VLLM_GPU_MEMORY_UTILIZATION:-0.86}"
MAX_MODEL_LEN="${VLLM_MAX_MODEL_LEN:-32768}"
STARTUP_TIMEOUT_SECONDS="${VLLM_STARTUP_TIMEOUT_SECONDS:-900}"
INSTALL_IF_MISSING="${VLLM_INSTALL_IF_MISSING:-0}"
RESTART="${VLLM_RESTART:-0}"
EXTRA_ARGS="${VLLM_EXTRA_ARGS:-}"
ENABLE_AUTO_TOOL_CHOICE="${VLLM_ENABLE_AUTO_TOOL_CHOICE:-1}"
# Left unset by default; only passed to vLLM when the caller sets it, so we do
# not force a Qwen-specific parser onto arbitrary models.
TOOL_CALL_PARSER="${VLLM_TOOL_CALL_PARSER:-}"

echo "vLLM model: $MODEL (served as '$SERVED_MODEL_NAME')" >&2
echo "WARNING: VLLM_MODEL is an overridable example. The default" >&2
echo "         '$MODEL' is large and needs substantial VRAM; override" >&2
echo "         VLLM_MODEL/VLLM_SERVED_MODEL_NAME for smaller GPUs." >&2

TOOL_ARGS=()
if [[ "$ENABLE_AUTO_TOOL_CHOICE" == "1" ]]; then
  TOOL_ARGS+=(--enable-auto-tool-choice)
  if [[ -n "$TOOL_CALL_PARSER" ]]; then
    TOOL_ARGS+=(--tool-call-parser "$TOOL_CALL_PARSER")
  fi
fi

# Preflight: building vLLM (and many of its deps) from source needs the CPython
# development headers (Python.h). Warn early with the exact remediation.
python_dev_ok=0
if include_dir="$(python3-config --includes 2>/dev/null | sed 's/-I//g' | awk '{print $1}')" \
   && [[ -n "$include_dir" && -f "$include_dir/Python.h" ]]; then
  python_dev_ok=1
elif dpkg -s python3-dev >/dev/null 2>&1; then
  python_dev_ok=1
fi
if [[ "$python_dev_ok" != "1" ]]; then
  echo "WARNING: Python development headers (Python.h) not detected." >&2
  echo "         If vLLM or a dependency needs to build from source, run:" >&2
  echo "           sudo apt install -y python3-dev build-essential" >&2
  echo "         Continuing anyway." >&2
fi

if [[ ! -d "$VENV" ]]; then
  python3 -m venv "$VENV"
fi

# shellcheck source=/dev/null
source "$VENV/bin/activate"

if ! python - <<'PY' >/dev/null 2>&1
import importlib.util
raise SystemExit(0 if importlib.util.find_spec("vllm") else 1)
PY
then
  if [[ "$INSTALL_IF_MISSING" == "1" ]]; then
    python -m pip install --upgrade pip
    python -m pip install --upgrade vllm
  else
    cat >&2 <<EOF
vLLM is not installed in $VENV.

Install it explicitly, then rerun:
  VLLM_INSTALL_IF_MISSING=1 $0

or install manually:
  source "$VENV/bin/activate"
  python -m pip install --upgrade vllm
EOF
    exit 2
  fi
fi

if [[ -f "$PID_FILE" ]]; then
  existing_pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "${existing_pid:-}" ]] && kill -0 "$existing_pid" 2>/dev/null; then
    if [[ "$RESTART" == "1" ]]; then
      kill "$existing_pid"
      for _ in {1..30}; do
        kill -0 "$existing_pid" 2>/dev/null || break
        sleep 1
      done
    else
      echo "vLLM already appears to be running from $PID_FILE as pid $existing_pid."
      echo "Set VLLM_RESTART=1 to stop that pid and relaunch."
      exit 0
    fi
  fi
fi

if curl -fsS "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then
  echo "A vLLM/OpenAI-compatible server is already responding on 127.0.0.1:${PORT}."
  if ! curl -fsS "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null \
       | grep -q "\"id\"[[:space:]]*:[[:space:]]*\"${SERVED_MODEL_NAME}\""; then
    echo "WARNING: served /v1/models does not list '${SERVED_MODEL_NAME}'." >&2
    echo "         The running server may be serving a different model." >&2
  fi
  echo "Leaving it untouched. Set VLLM_PORT to use a different port."
  exit 0
fi

# The port can be bound while /v1/models is not yet answering — a server mid
# weight-load. Never launch a second one into that; wait on the existing
# process instead (first loads compile kernels and can take 5-10 minutes).
# `|| true` inside the substitutions: lsof exits 1 on no match, and under
# `set -eo pipefail` a failing assignment would kill the script silently.
existing_listener=""
if command -v ss >/dev/null 2>&1; then
  existing_listener="$(ss -ltnpH "sport = :$PORT" 2>/dev/null | sed -nE 's/.*pid=([0-9]+).*/\1/p' | head -1 || true)"
fi
if [[ -z "$existing_listener" ]] && command -v lsof >/dev/null 2>&1; then
  existing_listener="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -1 || true)"
fi
if [[ -n "$existing_listener" ]]; then
  echo "Port :$PORT is bound by pid $existing_listener but /v1/models is not answering yet."
  echo "Assuming a server is still loading; waiting for readiness instead of launching."
  wait_start=$SECONDS
  deadline=$((SECONDS + STARTUP_TIMEOUT_SECONDS))
  while (( SECONDS < deadline )); do
    if curl -fsS "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then
      echo "Existing server is ready: http://127.0.0.1:${PORT}/v1"
      exit 0
    fi
    if ! kill -0 "$existing_listener" 2>/dev/null; then
      echo "The process holding :$PORT exited; retry this command to launch fresh." >&2
      exit 1
    fi
    if [[ -t 1 ]]; then
      printf '\r\033[Kwaiting for existing server on :%s … %ss/%ss' \
        "$PORT" "$((SECONDS - wait_start))" "$STARTUP_TIMEOUT_SECONDS"
    elif (( (SECONDS - wait_start) % 30 < 5 )); then
      printf 'waiting for existing server on :%s … %ss/%ss\n' \
        "$PORT" "$((SECONDS - wait_start))" "$STARTUP_TIMEOUT_SECONDS"
    fi
    sleep 5
  done
  printf '\n'
  echo "Timed out waiting for the existing server on :$PORT." >&2
  exit 1
fi

mkdir -p "$(dirname "$LOG_FILE")"
echo "Starting vLLM:"
echo "  model:              $MODEL"
echo "  served model name:  $SERVED_MODEL_NAME"
echo "  endpoint:           http://${HOST}:${PORT}/v1"
if [[ -n "${CUDA_VISIBLE_DEVICES:-}" ]]; then
  echo "  CUDA_VISIBLE_DEVICES=$CUDA_VISIBLE_DEVICES"
fi
if [[ "$ENABLE_AUTO_TOOL_CHOICE" == "1" ]]; then
  echo "  tool parser:        ${TOOL_CALL_PARSER:-<vLLM default>}"
fi
echo "  log:                $LOG_FILE"

# Intentionally use python -m so the selected venv controls the vLLM version.
# EXTRA_ARGS is deliberately split by the shell to support vLLM flags such as:
#   VLLM_EXTRA_ARGS="--enable-prefix-caching --max-num-seqs 8"
# CUDA_VISIBLE_DEVICES is only forwarded when the caller set it, so GPU
# selection is otherwise left to the driver/vLLM default. When it IS set,
# CUDA_DEVICE_ORDER=PCI_BUS_ID pins the numbering to what nvidia-smi shows —
# CUDA's default FASTEST_FIRST order can silently map index 1 to a different
# card on mixed-GPU hosts (observed: model landed on the 24GB display GPU
# instead of the GB300).
nohup env ${CUDA_VISIBLE_DEVICES:+CUDA_VISIBLE_DEVICES="$CUDA_VISIBLE_DEVICES"} \
  ${CUDA_VISIBLE_DEVICES:+CUDA_DEVICE_ORDER="${CUDA_DEVICE_ORDER:-PCI_BUS_ID}"} \
python -m vllm.entrypoints.openai.api_server \
  --host "$HOST" \
  --port "$PORT" \
  --model "$MODEL" \
  --served-model-name "$SERVED_MODEL_NAME" \
  --trust-remote-code \
  --tensor-parallel-size "$TENSOR_PARALLEL_SIZE" \
  --gpu-memory-utilization "$GPU_MEMORY_UTILIZATION" \
  --max-model-len "$MAX_MODEL_LEN" \
  ${TOOL_ARGS[@]+"${TOOL_ARGS[@]}"} \
  $EXTRA_ARGS \
  >"$LOG_FILE" 2>&1 &

pid="$!"
echo "$pid" > "$PID_FILE"
echo "vLLM pid: $pid"

start_time=$SECONDS
deadline=$((SECONDS + STARTUP_TIMEOUT_SECONDS))
last_log_at=0
while (( SECONDS < deadline )); do
  if curl -fsS "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then
    printf '\r\033[K'
    echo "vLLM is ready: http://127.0.0.1:${PORT}/v1"
    curl -fsS "http://127.0.0.1:${PORT}/v1/models" || true
    exit 0
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    printf '\r\033[K'
    echo "vLLM process exited before readiness. Last log lines:" >&2
    tail -80 "$LOG_FILE" >&2 || true
    exit 1
  fi
  elapsed=$((SECONDS - start_time))
  if [[ -t 1 ]]; then
    printf '\r\033[Kloading model … %ss/%ss (first load compiles kernels; GPU can look idle)' \
      "$elapsed" "$STARTUP_TIMEOUT_SECONDS"
  fi
  if (( elapsed - last_log_at >= 30 )); then
    last_log_at=$elapsed
    if [[ -t 1 ]]; then
      printf '\n'
    else
      printf 'loading model … %ss/%ss\n' "$elapsed" "$STARTUP_TIMEOUT_SECONDS"
    fi
    printf '  last log: %s\n' "$(tail -1 "$LOG_FILE" 2>/dev/null | cut -c1-140)"
  fi
  sleep 5
done
printf '\r\033[K'

echo "Timed out waiting for vLLM readiness after ${STARTUP_TIMEOUT_SECONDS}s." >&2
echo "Last log lines:" >&2
tail -80 "$LOG_FILE" >&2 || true
exit 1
