#!/usr/bin/env bash
# Shared helpers for ./reef and scripts/*. Source-only; no side effects.

# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

say()  { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
#   fail MESSAGE [EXIT_CODE]
fail() { printf 'ERROR: %s\n' "$1" >&2; exit "${2:-1}"; }

# ---------------------------------------------------------------------------
# Ports and processes
# ---------------------------------------------------------------------------

# PID of whatever LISTENs on tcp $1, or empty. The `|| true` guards matter:
# lsof exits 1 on no match, and callers run under `set -eo pipefail`, where a
# failing command-substitution assignment kills the shell silently.
port_listener_pid() {
  local port="$1" pid=""
  if command -v ss >/dev/null 2>&1; then
    pid="$(ss -ltnpH "sport = :$port" 2>/dev/null | sed -nE 's/.*pid=([0-9]+).*/\1/p' | head -1 || true)"
  fi
  if [[ -z "$pid" ]] && command -v lsof >/dev/null 2>&1; then
    pid="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null | head -1 || true)"
  fi
  printf '%s' "$pid"
}

proc_cmdline() {
  local pid="$1"
  if [[ -r "/proc/$pid/cmdline" ]]; then
    tr '\0' ' ' <"/proc/$pid/cmdline"
  else
    ps -o command= -p "$pid" 2>/dev/null
  fi
}

# Start CMD detached in its own process group (so `reef down` can stop the
# whole tree, e.g. npm + its vite child). Writes the pid to $2, logs to $3.
#   start_service NAME PIDFILE LOGFILE CMD [ARGS...]
start_service() {
  local name="$1" pid_file="$2" log_file="$3"
  shift 3
  mkdir -p "$(dirname "$log_file")" "$(dirname "$pid_file")"
  if command -v setsid >/dev/null 2>&1; then
    setsid nohup "$@" >"$log_file" 2>&1 &
  else
    nohup "$@" >"$log_file" 2>&1 &
  fi
  local pid="$!"
  echo "$pid" >"$pid_file"
  say "$name started (pid $pid, log $log_file)"
}

# Stop a service: prefer the recorded pid (process group), fall back to the
# port holder ONLY when its command line matches our signature. Never kills
# an unrelated process.
#   stop_service NAME PIDFILE PORT MATCH_REGEX
stop_service() {
  local name="$1" pid_file="$2" port="$3" match="$4"
  local pid=""
  [[ -f "$pid_file" ]] && pid="$(cat "$pid_file" 2>/dev/null || true)"

  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  else
    pid="$(port_listener_pid "$port")"
    if [[ -z "$pid" ]]; then
      say "$name: not running"
      rm -f "$pid_file"
      return 0
    fi
    local cmd
    cmd="$(proc_cmdline "$pid")"
    if [[ ! "$cmd" =~ $match ]]; then
      warn "$name: port :$port is held by unrelated pid $pid ($cmd) — not killing."
      return 1
    fi
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  fi

  local deadline=$((SECONDS + 10))
  while (( SECONDS < deadline )); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  fi
  rm -f "$pid_file"
  say "$name: stopped (pid $pid)"
}

# ---------------------------------------------------------------------------
# Readiness polling with visible progress
# ---------------------------------------------------------------------------

#   wait_for_url URL TIMEOUT_SECONDS LABEL [LOGFILE]
# Interactive: a live \r-rewritten progress line. Non-tty (CI, tee, logs):
# plain lines every 30s so captured output stays readable. NOTE: callers run
# under `set -e`, so no bare `(( flag )) && cmd` lists here — a false flag
# would kill the caller.
wait_for_url() {
  local url="$1" timeout="${2:-60}" label="${3:-$1}" log_file="${4:-}"
  local start=$SECONDS deadline=$((SECONDS + timeout)) last_note=-30 tty=0
  if [[ -t 1 ]]; then tty=1; fi
  while (( SECONDS < deadline )); do
    if curl -fsS "$url" >/dev/null 2>&1; then
      if (( tty )); then printf '\r\033[K'; fi
      return 0
    fi
    local elapsed=$((SECONDS - start))
    if (( tty )); then
      printf '\r\033[Kwaiting for %s … %ss/%ss' "$label" "$elapsed" "$timeout"
    fi
    if (( elapsed - last_note >= 30 )); then
      last_note=$elapsed
      if (( tty )); then
        printf '\n'
      else
        printf 'waiting for %s … %ss/%ss\n' "$label" "$elapsed" "$timeout"
      fi
      if [[ -n "$log_file" && -f "$log_file" ]]; then
        printf '  last log: %s\n' "$(tail -1 "$log_file" 2>/dev/null | cut -c1-140)"
      fi
    fi
    sleep 5
  done
  if (( tty )); then printf '\r\033[K'; fi
  return 1
}

# ---------------------------------------------------------------------------
# Model endpoint helpers
# ---------------------------------------------------------------------------

# Auth curl args for the configured endpoint (only when a key is set).
models_curl_args() {
  if [[ -n "${NEMOCLAW_REEF_LLM_API_KEY:-}" ]]; then
    printf -- '-H\nAuthorization: Bearer %s\n' "$NEMOCLAW_REEF_LLM_API_KEY"
  fi
}

# First model id from {base_url}/models. Usage: first_model_id BASE_URL
first_model_id() {
  local base_url="$1" body
  local -a curl_args=()
  while IFS= read -r line; do [[ -n "$line" ]] && curl_args+=("$line"); done < <(models_curl_args)
  # ${arr[@]+...} keeps empty-array expansion safe under `set -u` on old bash.
  body="$(curl -fsS ${curl_args[@]+"${curl_args[@]}"} "${base_url%/}/models" 2>/dev/null || true)"
  [[ -n "$body" ]] || return 1
  printf '%s' "$body" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
for item in data.get("data", []):
    mid = item.get("id")
    if mid:
        print(mid)
        raise SystemExit(0)
raise SystemExit(1)
'
}

# ---------------------------------------------------------------------------
# Node via nvm (bootstrap installs nvm when system node is too old)
# ---------------------------------------------------------------------------

node_ge_22() {
  command -v node >/dev/null 2>&1 || return 1
  local major
  major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
  [[ "${major:-0}" -ge 22 ]]
}

# Make Node >= 22 available in this shell, sourcing nvm if needed.
use_node() {
  node_ge_22 && return 0
  export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  if [[ -s "$NVM_DIR/nvm.sh" ]]; then
    # shellcheck source=/dev/null
    source "$NVM_DIR/nvm.sh"
    nvm use 22 >/dev/null 2>&1 || nvm use default >/dev/null 2>&1 || true
  fi
  node_ge_22
}

# ---------------------------------------------------------------------------
# Stamp-gated dependency installs (skip work when nothing changed)
# ---------------------------------------------------------------------------

file_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d' ' -f1
  else
    shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

#   ensure_backend_env REPO_ROOT
ensure_backend_env() {
  local root="$1" backend_dir="$1/backend"
  local stamp="$backend_dir/.venv/.pyproject.sha256" want have
  if [[ ! -x "$backend_dir/.venv/bin/python" ]]; then
    python3 -m venv "$backend_dir/.venv" || fail "could not create backend venv"
  fi
  want="$(file_sha256 "$backend_dir/pyproject.toml")"
  have="$(cat "$stamp" 2>/dev/null || true)"
  if [[ "$have" != "$want" ]] \
     || ! "$backend_dir/.venv/bin/python" -c 'import nemoclaw_reef' >/dev/null 2>&1; then
    say "installing backend dependencies (pyproject changed or first run)…"
    "$backend_dir/.venv/bin/python" -m pip install -q --upgrade pip
    (cd "$backend_dir" && .venv/bin/python -m pip install -q -e '.[dev]') \
      || fail "backend dependency install failed"
    echo "$want" >"$stamp"
  fi
}

#   ensure_frontend_env REPO_ROOT
ensure_frontend_env() {
  local root="$1" frontend_dir="$1/frontend"
  use_node || fail "Node >= 22 is required for the frontend. Run: ./reef setup"
  local stamp="$frontend_dir/node_modules/.package.sha256" want have src
  src="$frontend_dir/package.json"
  if [[ -f "$frontend_dir/package-lock.json" ]]; then src="$frontend_dir/package-lock.json"; fi
  want="$(file_sha256 "$src")"
  have="$(cat "$stamp" 2>/dev/null || true)"
  if [[ ! -d "$frontend_dir/node_modules" || "$have" != "$want" ]]; then
    say "installing frontend dependencies…"
    (cd "$frontend_dir" && npm install --no-fund --no-audit) \
      || fail "frontend dependency install failed"
    echo "$want" >"$stamp"
  fi
}
