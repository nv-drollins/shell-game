#!/usr/bin/env bash
# Restore the head node's host tools from an offline bundle (no internet):
#   Node 22 via nvm, NemoClaw v0.0.124 (pre-built tree), OpenShell binaries,
#   the OpenShell gateway user service, and the NemoClaw Hermes sandbox image.
# Invoked by install.sh --offline; safe to re-run. Never uses sudo.
#   restore-host-tools.sh <bundle-dir>
set -euo pipefail
B="${1:?bundle dir}"
IMAGE_ONLY=0; [ "${2:-}" = --image-only ] && IMAGE_ONLY=1
say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
command -v zstd >/dev/null || die "zstd not found"

NODE_VER="$(cat "$B/host/node-version")"            # e.g. v22.23.3
NVM_DIR="$HOME/.nvm"; NODE_BIN="$NVM_DIR/versions/node/$NODE_VER/bin"
LOCAL_BIN="$HOME/.local/bin"

load_sandbox_image() {
  # With Docker's containerd image store, an image saved by digest loads back
  # UNNAMED, so `repo@sha256:...` no longer resolves and NemoClaw would try to
  # pull. Tagging the loaded ID into the same repository restores the
  # repo@digest reference (the digest is the content, so it is identical).
  local REF REPO DIGEST
  REF="$(cat "$B/images/hermes-sandbox.ref")"          # repo@sha256:<digest>
  REPO="${REF%@*}"; DIGEST="${REF#*@}"
  if ! docker image inspect "$REF" >/dev/null 2>&1; then
    say "loading the NemoClaw Hermes sandbox image"
    zstd -dc "$B/images/hermes-sandbox.tar.zst" | docker load -q >/dev/null
    docker image inspect "$DIGEST" >/dev/null 2>&1 || die "loaded sandbox image $DIGEST not found"
    docker tag "$DIGEST" "$REPO:shell-game-offline"
  fi
  docker image inspect "$REF" >/dev/null 2>&1 || die "sandbox image $REF not available after load"
  say "sandbox image ready"
}
if [ "$IMAGE_ONLY" = 1 ]; then load_sandbox_image; exit 0; fi

# 1. Node 22 (nvm tree). Existing nvm installs are merged, not replaced.
if [ ! -x "$NODE_BIN/node" ]; then
  say "restoring nvm + Node $NODE_VER"
  mkdir -p "$NVM_DIR"
  zstd -dc "$B/host/nvm.tar.zst" | tar -C "$NVM_DIR" -xf -
fi
"$NODE_BIN/node" --version >/dev/null || die "restored node does not run"

# 2. NemoClaw pre-built source tree (dist/ + node_modules/ included).
if [ "$(cat "$HOME/.nemoclaw/source/.version" 2>/dev/null)" != "0.0.124" ] || [ ! -d "$HOME/.nemoclaw/source/dist" ] || ! "$NODE_BIN/node" "$HOME/.nemoclaw/source/bin/nemoclaw.js" --version >/dev/null 2>&1; then
  say "restoring NemoClaw v0.0.124"
  rm -rf "$HOME/.nemoclaw/source"; mkdir -p "$HOME/.nemoclaw"
  zstd -dc "$B/host/nemoclaw-source.tar.zst" | tar -C "$HOME/.nemoclaw" -xf -
fi
# npm-global link → the source tree, exactly like `npm link` does.
mkdir -p "$NVM_DIR/versions/node/$NODE_VER/lib/node_modules"
ln -sfn "$HOME/.nemoclaw/source" "$NVM_DIR/versions/node/$NODE_VER/lib/node_modules/nemoclaw"
for b in nemoclaw nemohermes nemo-deepagents; do
  js=bin/nemoclaw.js; [ "$b" = nemohermes ] && js=bin/nemohermes.js
  ln -sfn "../lib/node_modules/nemoclaw/$js" "$NODE_BIN/$b"
done
ln -sfn ../lib/node_modules/nemoclaw/dist/lib/acp/main.js "$NODE_BIN/nemoclaw-acp"
chmod +x "$HOME/.nemoclaw/source/bin/"*.js 2>/dev/null || true

# 3. ~/.local/bin: OpenShell binaries + NemoClaw shims (node-pinning wrappers,
#    same shape NemoClaw's installer writes).
mkdir -p "$LOCAL_BIN"
for b in openshell openshell-gateway openshell-sandbox; do install -m 755 "$B/host/bin/$b" "$LOCAL_BIN/$b"; done
for b in nemoclaw nemoclaw-acp nemohermes nemo-deepagents; do
  cat >"$LOCAL_BIN/$b" <<EOF
#!/usr/bin/env bash
[[ "\$(command -v node 2>/dev/null)" == "$NODE_BIN/node" ]] || export PATH="$NODE_BIN:\$PATH"
exec "$NODE_BIN/$b" "\$@"
EOF
  chmod 755 "$LOCAL_BIN/$b"
done
export PATH="$LOCAL_BIN:$NODE_BIN:$PATH"
nemoclaw --version >/dev/null 2>&1 || die "nemoclaw does not run after restore"
say "nemoclaw $(nemoclaw --version | grep -oE '[0-9.]+' | head -1), $(openshell --version)"

# 4. Shell profile: make nvm + ~/.local/bin visible to future login shells
#    (idempotent; mirrors what the online installers append).
for f in "$HOME/.bashrc" "$HOME/.profile"; do
  [ -f "$f" ] || continue
  grep -q 'shell-game: tool paths' "$f" 2>/dev/null && continue
  cat >>"$f" <<'EOF'
# shell-game: tool paths (offline install)
export NVM_DIR="$HOME/.nvm"; [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac
EOF
done
( . "$NVM_DIR/nvm.sh" >/dev/null 2>&1 && nvm alias default "${NODE_VER#v}" >/dev/null 2>&1 ) || true

# 5. NemoClaw Hermes sandbox image.
load_sandbox_image
