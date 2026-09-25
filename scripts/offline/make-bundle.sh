#!/usr/bin/env bash
# =============================================================================
#  Build the Shell Game OFFLINE BUNDLE (run ONCE, on a working, ONLINE head
#  Spark where ./install.sh has already succeeded).
#
#      scripts/offline/make-bundle.sh /media/$USER/MYUSB/shell-game-offline
#
#  The bundle is a plain directory (~95 GB) you copy to any USB drive or disk:
#
#    install-offline.sh        entry point at the show (see its --help)
#    repo/                     this repo (git bundle + working tree)
#    images/*.tar.zst          docker images: vLLM, NemoClaw Hermes sandbox
#    hf-cache/                 model weights (HF hub layout, all 4 repos)
#    host/                     Node 22 (nvm), NemoClaw v0.0.124 built tree,
#                              OpenShell binaries, NemoClaw image catalog
#    python-wheels/            backend Python deps (pip --no-index)
#    frontend-node_modules.tar.zst
#    MANIFEST.sha256           checksums of every file (verified on install)
#
#  Nothing here requires sudo. Existing bundle dirs are updated in place
#  (unchanged files are skipped), so refreshing a bundle is fast.
# =============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${1:-}"
[ -n "$OUT" ] || { sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 64; }
mkdir -p "$OUT" && OUT="$(cd "$OUT" && pwd)"

# shellcheck source=/dev/null
[ -f "$ROOT/.reef-cluster.conf" ] && . "$ROOT/.reef-cluster.conf"
HF_CACHE="${REEF_HF_CACHE:-${HF_CACHE:-$HOME/.cache/huggingface}}"
VLLM_IMAGE="${REEF_VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}"
NC_SRC="$HOME/.nemoclaw/source"
NVM_NODE="$(ls -d "$HOME"/.nvm/versions/node/v22.* 2>/dev/null | sort -V | tail -1)"
MODELS=(nvidia/Qwen3.6-35B-A3B-NVFP4
        nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4
        nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark
        Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8)

say()  { printf '\n\e[1m==> %s\e[0m\n' "$*"; }
ok()   { printf '  \e[32m✓\e[0m %s\n' "$*"; }
die()  { printf '\n\e[31mERROR:\e[0m %s\n' "$*" >&2; exit 1; }

say "Checking the source machine"
command -v zstd >/dev/null || die "zstd is required (present on stock DGX OS)"
[ -d "$NC_SRC/dist" ] && [ -d "$NC_SRC/node_modules" ] || die "no built NemoClaw at $NC_SRC — run ./install.sh (online) first"
[ "$(cat "$NC_SRC/.version" 2>/dev/null)" = "0.0.124" ] || die "NemoClaw at $NC_SRC is not v0.0.124"
[ -n "$NVM_NODE" ] || die "Node 22 (nvm) not found — run ./install.sh (online) first"
for b in openshell openshell-gateway openshell-sandbox; do [ -x "$HOME/.local/bin/$b" ] || die "missing ~/.local/bin/$b"; done
docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1 || die "missing docker image $VLLM_IMAGE"
# In a cluster the worker's models live only on the worker; they're pulled
# into the bundle from there (over the LAN) below.
WORKER="${WORKER_USER:-$(id -un)}@${WORKER_HOST:-}"
SSHO=(-o BatchMode=yes -o ConnectTimeout=8)
model_src() {  # repo -> "local:<dir>" | "worker:<dir>"
  local d="models--${1//\//--}"
  if [ -d "$HF_CACHE/hub/$d/snapshots" ]; then echo "local:$HF_CACHE/hub/$d"; return; fi
  if [ -n "${WORKER_HOST:-}" ] && ssh "${SSHO[@]}" "$WORKER" "test -d '$HF_CACHE/hub/$d/snapshots'" 2>/dev/null; then
    echo "worker:$HF_CACHE/hub/$d"; return
  fi
  return 1
}
for m in "${MODELS[@]}"; do model_src "$m" >/dev/null || die "model $m not found locally or on the worker (${WORKER_HOST:-none}) — run ./install.sh (online) first"; done
need_gb=110; free_gb=$(df -BG --output=avail "$OUT" | tail -1 | tr -dc 0-9)
[ "$free_gb" -ge "$need_gb" ] || warn_space=1
[ -z "${warn_space:-}" ] || printf '  ! only %s GB free at %s (fresh bundle needs ~%s GB; ok if refreshing)\n' "$free_gb" "$OUT" "$need_gb"
ok "source looks complete"

mkdir -p "$OUT"/{images,host,python-wheels,repo}

# ---------------------------------------------------------------- repo -------
say "Repository"
( cd "$ROOT" && git bundle create "$OUT/repo/shell-game.gitbundle" --all >/dev/null 2>&1 ) && ok "git bundle ($(git -C "$ROOT" rev-parse --short HEAD))"
rsync -a --delete --exclude .git --exclude node_modules --exclude .venv --exclude '.install*' \
      --exclude .reef-cluster.conf --exclude 'backend/.env*' --exclude '*.db' --exclude data/ \
      "$ROOT/" "$OUT/repo/shell-game/"
cp "$ROOT/scripts/offline/install-offline.sh" "$OUT/install-offline.sh"; chmod +x "$OUT/install-offline.sh"
ok "working tree + install-offline.sh"

# -------------------------------------------------------------- images -------
say "Docker images (compressed; the vLLM image takes ~10 min the first time)"
save_image() {  # ref file
  local ref="$1" f="$OUT/images/$2" id
  id="$(docker image inspect "$ref" --format '{{.Id}}')"
  if [ -f "$f" ] && [ "$(cat "$f.id" 2>/dev/null)" = "$id" ]; then ok "$2 up to date"; return; fi
  docker save "$ref" | zstd -T0 -3 -q -o "$f.tmp" && mv "$f.tmp" "$f" && echo "$id" >"$f.id"
  ok "$2 ($(du -h "$f" | cut -f1))"
}
save_image "$VLLM_IMAGE" vllm.tar.zst
echo "$VLLM_IMAGE" >"$OUT/images/vllm.ref"
# NemoClaw managed sandbox image: capture the catalog NemoClaw would fetch
# from GHCR, then save exactly the Hermes sandbox image it pins (every reef
# sandbox is `nemoclaw onboard --agent hermes`).
"$NVM_NODE/bin/node" "$ROOT/scripts/offline/snapshot-catalog.js" "$NC_SRC" "$OUT/host/managed-image-catalog.json" >/dev/null \
  || die "could not snapshot the NemoClaw managed-image catalog (needs internet)"
SBX_REF="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["hermes"]["reference"])' "$OUT/host/managed-image-catalog.json")"
docker image inspect "$SBX_REF" >/dev/null 2>&1 || docker pull -q "$SBX_REF" >/dev/null || die "cannot pull $SBX_REF"
save_image "$SBX_REF" hermes-sandbox.tar.zst
echo "$SBX_REF" >"$OUT/images/hermes-sandbox.ref"
rm -f "$OUT/images/openclaw-sandbox."*   # from older bundles

# -------------------------------------------------------------- models -------
say "Model weights (~75 GB; copied with symlinks resolved per model)"
mkdir -p "$OUT/hf-cache/hub"
for m in "${MODELS[@]}"; do
  d="models--${m//\//--}"; src="$(model_src "$m")"
  # Only snapshots/ + refs/ are needed to load a model (vLLM resolves
  # refs/main -> snapshots/<rev>/). -L materializes hf >= 1.x's shared-blob
  # symlinks into real files, so the bundle is self-contained and works on
  # exFAT. (trees/ and .no_exist/ are hub metadata, root-owned and 0600 when
  # the container wrote them — skip them.)
  if [ "${src%%:*}" = local ]; then
    rsync -aL --delete --delete-excluded --include='/snapshots/***' --include='/refs/***' --exclude='*' "${src#local:}/" "$OUT/hf-cache/hub/$d/"
  else
    rsync -aL --delete --delete-excluded --include='/snapshots/***' --include='/refs/***' --exclude='*' -e "ssh ${SSHO[*]}" "$WORKER:${src#worker:}/" "$OUT/hf-cache/hub/$d/"
  fi
  ok "$m ($(du -sh "$OUT/hf-cache/hub/$d" | cut -f1), from ${src%%:*})"
done

# ---------------------------------------------------------- host tools -------
say "Host tools (Node 22, NemoClaw v0.0.124, OpenShell 0.0.116)"
tar -C "$HOME/.nvm" -cf - --exclude .cache --exclude .git . | zstd -T0 -3 -q -o "$OUT/host/nvm.tar.zst" -f
ok "nvm + $(basename "$NVM_NODE") ($(du -h "$OUT/host/nvm.tar.zst" | cut -f1))"
tar -C "$HOME/.nemoclaw" -cf - source | zstd -T0 -3 -q -o "$OUT/host/nemoclaw-source.tar.zst" -f
ok "NemoClaw built tree ($(du -h "$OUT/host/nemoclaw-source.tar.zst" | cut -f1))"
mkdir -p "$OUT/host/bin"
cp -f "$HOME/.local/bin/"{openshell,openshell-gateway,openshell-sandbox} "$OUT/host/bin/"
ok "openshell binaries ($("$HOME/.local/bin/openshell" --version))"
basename "$NVM_NODE" >"$OUT/host/node-version"

# ----------------------------------------------------------- app deps -------
say "App dependencies"
rm -rf "$OUT/python-wheels"; mkdir -p "$OUT/python-wheels"
# Build-time deps matter too: the backend is installed editable (-e), which
# pulls hatchling's build requirements (e.g. `editables`) at install time.
"$ROOT/backend/.venv/bin/python" -m pip download -q -d "$OUT/python-wheels" \
    "$ROOT/backend[dev]" pip setuptools wheel hatchling editables \
  || die "pip download failed"
# the local project itself is rebuilt from source; keep only third-party wheels
rm -f "$OUT/python-wheels"/nemoclaw_reef-*
# Prove the wheelhouse is complete: install into a throwaway venv with no index.
tmpv="$(mktemp -d)"; python3 -m venv "$tmpv/v" \
  && ( cd "$ROOT/backend" && PIP_NO_INDEX=1 PIP_FIND_LINKS="$OUT/python-wheels" \
       "$tmpv/v/bin/python" -m pip install -q --upgrade pip && \
       PIP_NO_INDEX=1 PIP_FIND_LINKS="$OUT/python-wheels" "$tmpv/v/bin/python" -m pip install -q -e '.[dev]' ) \
  || { rm -rf "$tmpv"; die "wheelhouse is incomplete (offline pip install failed)"; }
rm -rf "$tmpv"
ok "python wheels ($(ls "$OUT/python-wheels" | wc -l) files, offline install verified)"
[ -d "$ROOT/frontend/node_modules" ] || die "frontend/node_modules missing — run ./reef up once online"
tar -C "$ROOT/frontend" -cf - node_modules | zstd -T0 -3 -q -o "$OUT/frontend-node_modules.tar.zst" -f
ok "frontend node_modules ($(du -h "$OUT/frontend-node_modules.tar.zst" | cut -f1))"

# ------------------------------------------------------------ manifest -------
say "Checksums (MANIFEST.sha256)"
( cd "$OUT" && find . -type f ! -name MANIFEST.sha256 ! -name '*.tmp' -print0 | sort -z \
    | xargs -0 -P "$(nproc)" -n 64 sha256sum | sort -k2 >MANIFEST.sha256 )
ok "$(wc -l <"$OUT/MANIFEST.sha256") files, $(du -sh "$OUT" | cut -f1) total"
cat >"$OUT/README.txt" <<EOF
Shell Game — offline bundle   (built $(date -Is) from $(hostname), repo $(git -C "$ROOT" rev-parse --short HEAD))

At the show, on the HEAD Spark (no internet needed):
    cd <this folder>
    ./install-offline.sh            # asks for the worker Spark's address

Details: repo/shell-game/docs/offline-bundle.md
EOF
say "Bundle ready: $OUT"
