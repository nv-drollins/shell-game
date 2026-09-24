#!/usr/bin/env bash
set -uo pipefail

# Idempotent installer for the NemoClaw Reef host prerequisites:
#   - Node.js >= 22 (installed user-space via nvm when missing)
#   - openclaw          (npm, public registry)
#   - nemoclaw          (nvidia.com installer)
#   - uv + openshell    (uv tool / PyPI)
#   - docker            (sandbox runtime; verified only — needs sudo to install)
#
# Steps tolerate failure with a clear message so one missing piece does not
# abort the run, but the script exits nonzero when a required prerequisite is
# still unresolved at the end. Re-running is safe. Never invokes sudo; when
# root is needed it prints the exact command instead.
#
# Env overrides:
#   NEMOCLAW_INSTALL_TAG   pin a specific nemoclaw installer tag/version
#   NVM_INSTALL_TAG        pin the nvm installer tag (default v0.40.1)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

step() { printf '\n==> %s\n' "$1"; }

NVM_TAG="${NVM_INSTALL_TAG:-v0.40.1}"

# --- Node.js >= 22 (nvm, user-space) ---------------------------------------
step "Node.js >= 22"
if node_ge_22; then
  echo "Node $(node --version) OK"
else
  export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  if [[ ! -s "$NVM_DIR/nvm.sh" ]]; then
    echo "Installing nvm ($NVM_TAG)…"
    curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/$NVM_TAG/install.sh" | bash \
      || warn "nvm install failed — see https://github.com/nvm-sh/nvm"
  fi
  if [[ -s "$NVM_DIR/nvm.sh" ]]; then
    # shellcheck source=/dev/null
    source "$NVM_DIR/nvm.sh"
    echo "Installing Node 22 via nvm…"
    nvm install 22 && nvm alias default 22
  fi
  if use_node; then
    echo "Node $(node --version) OK (via nvm)"
  else
    warn "Node >= 22 is still unavailable."
  fi
fi

# --- openclaw (npm) ---------------------------------------------------------
step "openclaw (npm, public registry)"
if command -v openclaw >/dev/null 2>&1; then
  echo "openclaw already on PATH; skipping install."
elif command -v npm >/dev/null 2>&1; then
  if npm install -g openclaw; then
    echo "openclaw installed."
  else
    warn "'npm install -g openclaw' failed. Check your npm prefix permissions."
  fi
else
  warn "npm unavailable; fix Node above, then re-run."
fi

# --- nemoclaw (nvidia.com installer) ----------------------------------------
step "nemoclaw (nvidia.com installer)"
if command -v nemoclaw >/dev/null 2>&1; then
  echo "nemoclaw already on PATH; skipping install."
else
  # env(1) carries the optional tag pin: a bare `${X:+X=$X} bash` word is
  # parsed as a command name after expansion, not an assignment.
  nemoclaw_env=(NEMOCLAW_ACCEPT_THIRD_PARTY_SOFTWARE=1)
  [[ -n "${NEMOCLAW_INSTALL_TAG:-}" ]] && nemoclaw_env+=(NEMOCLAW_INSTALL_TAG="$NEMOCLAW_INSTALL_TAG")
  if curl -fsSL https://www.nvidia.com/nemoclaw.sh | env "${nemoclaw_env[@]}" bash; then
    echo "nemoclaw installer completed."
  else
    warn "nemoclaw install failed. Re-run this script or install manually from"
    warn "https://www.nvidia.com/nemoclaw.sh"
  fi
fi

# --- uv + openshell (uv tool / PyPI) ----------------------------------------
step "uv"
if command -v uv >/dev/null 2>&1; then
  echo "uv already on PATH."
else
  if curl -fsSL https://astral.sh/uv/install.sh | sh; then
    # uv installs to ~/.local/bin or ~/.cargo/bin depending on version.
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    echo "uv installed."
  else
    warn "uv install failed. See https://docs.astral.sh/uv/ for options."
  fi
fi

step "openshell (uv tool / PyPI)"
if command -v openshell >/dev/null 2>&1; then
  echo "openshell already on PATH; skipping install."
elif command -v uv >/dev/null 2>&1; then
  if uv tool install openshell; then
    echo "openshell installed."
  else
    warn "'uv tool install openshell' failed. Try 'uv tool install --force openshell'."
  fi
else
  warn "uv unavailable; cannot install openshell. Fix uv above, then re-run."
fi

# --- docker ------------------------------------------------------------------
step "docker (verify only)"
docker_ok=0
if command -v docker >/dev/null 2>&1; then
  if docker info >/dev/null 2>&1; then
    echo "docker is usable."
    docker_ok=1
  else
    warn "docker is installed but not usable by this user. Fix:"
    warn "  sudo usermod -aG docker \$USER   # then log out and back in"
    warn "Also confirm the daemon is running: sudo systemctl start docker"
  fi
else
  warn "docker not found. Install Docker Engine: https://docs.docker.com/engine/install/"
fi

# --- local vLLM build hint ---------------------------------------------------
step "Local vLLM build prerequisites (only for './reef vllm')"
echo "If you plan to run a local vLLM, install the CPython dev headers and a"
echo "compiler first (Debian/Ubuntu):"
echo "  sudo apt install -y python3-dev build-essential"

# --- summary (exit nonzero if anything required is unresolved) ---------------
step "Summary"
missing=()
node_ge_22 || missing+=("node>=22")
(( docker_ok )) || missing+=("docker")
for cmd in nemoclaw openshell openclaw; do
  path="$(command -v "$cmd" 2>/dev/null || true)"
  if [[ -n "$path" ]]; then
    printf '  %-10s %s\n' "$cmd" "$path"
  else
    printf '  %-10s NOT FOUND\n' "$cmd"
    missing+=("$cmd")
  fi
done
node_ge_22 && printf '  %-10s %s (%s)\n' "node" "$(command -v node)" "$(node --version)"

if (( ${#missing[@]} )); then
  echo
  warn "unresolved prerequisites: ${missing[*]}"
  warn "Fix the warnings above, then re-run './reef setup'."
  exit 1
fi

cat <<'EOF'

All prerequisites are installed. Next steps:
  1. Provide a model backend, either:
       - local vLLM (NVIDIA GPU):  ./reef vllm
       - OR any OpenAI-compatible endpoint:
           export NEMOCLAW_REEF_LLM_BASE_URL=<url>
           export NEMOCLAW_REEF_LLM_API_KEY=<key-if-needed>
         (or: cp .env.example backend/.env and edit)
  2. Start everything:  ./reef up
EOF
