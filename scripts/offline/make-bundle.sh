#!/usr/bin/env bash
# =============================================================================
#  Build the Shell Game OFFLINE BUNDLE (run ONCE, on a working, ONLINE head
#  Spark where ./install.sh has already succeeded).
#
#      scripts/offline/make-bundle.sh /media/$USER/MYUSB/shell-game-offline
#
#  The bundle is a plain directory (150+ GB in three-Spark mode) you copy to any USB drive or disk:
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
# A release bundles a committed tree, never an unreviewed workstation overlay.
# Check before creating output or touching large caches.
[ -z "$(git -C "$ROOT" status --porcelain --untracked-files=all)" ] || {
  printf 'ERROR: dirty source checkout; commit/stash changes before building a release bundle.\n' >&2
  exit 1
}
mkdir -p "$OUT" && OUT="$(cd "$OUT" && pwd)"
# Publish the manifest only after every stage succeeds.
rm -f "$OUT/MANIFEST.sha256"

export PATH="$HOME/.local/bin:$PATH"
[ -s "$HOME/.nvm/nvm.sh" ] && . "$HOME/.nvm/nvm.sh" >/dev/null 2>&1

# shellcheck source=/dev/null
[ -f "$ROOT/.reef-cluster.conf" ] && . "$ROOT/.reef-cluster.conf"
HF_CACHE="${REEF_HF_CACHE:-${HF_CACHE:-$HOME/.cache/huggingface}}"
VLLM_IMAGE="${REEF_VLLM_IMAGE:-vllm/vllm-openai:v0.30.0}"
NC_SRC="$HOME/.nemoclaw/source"
NVM_NODE="$(ls -d "$HOME"/.nvm/versions/node/v22.* 2>/dev/null | sort -V | tail -1 || true)"
MODELS=(nvidia/Qwen3.6-35B-A3B-NVFP4
        nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4
        nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark
        Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8)
[ -n "${WORKER2_HOST:-}" ] && MODELS+=(nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4)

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
WORKER_U="${WORKER_USER:-$(id -un)}"
WORKER="$WORKER_U@${WORKER_HOST:-}"
WORKER2="${WORKER2_HOST:+$WORKER_U@$WORKER2_HOST}"
SSHO=(-o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
fast_xfer_target() {  # user host -> prints user@fast_ip or user@host
  local u="$1" h="$2" wip net ip4 ifc sp
  for wip in $(ssh "${SSHO[@]}" "$u@$h" "ip -4 -o addr show | awk '{print \$4}'" 2>/dev/null); do
    net="${wip%.*}"; ip4="${wip%/*}"
    for ifc in /sys/class/net/*; do
      sp="$(cat "$ifc/speed" 2>/dev/null || echo 0)"; [ "${sp:-0}" -ge 10000 ] 2>/dev/null || continue
      if ip -4 -o addr show "$(basename "$ifc")" 2>/dev/null | grep -q " ${net}\."; then
        if [ "$ip4" != "$h" ] && ssh "${SSHO[@]}" "$u@$ip4" true 2>/dev/null; then
          printf '%s@%s\n' "$u" "$ip4"; return 0
        fi
      fi
    done
  done
  [ "${REEF_ALLOW_SLOW_TRANSFER:-0}" = 1 ] || die "no high-speed route to $h; configure fabric or explicitly set REEF_ALLOW_SLOW_TRANSFER=1"
  printf 'WARNING: explicitly using management LAN to %s; large transfers may take hours.\n' "$h" >&2
  printf '%s@%s\n' "$u" "$h"
}
WORKER_XFER="$WORKER"; WORKER2_XFER="$WORKER2"
if [ -n "${WORKER_HOST:-}" ]; then WORKER_XFER="$(fast_xfer_target "$WORKER_U" "$WORKER_HOST")"; fi
if [ -n "${WORKER2_HOST:-}" ]; then WORKER2_XFER="$(fast_xfer_target "$WORKER_U" "$WORKER2_HOST")"; fi
validate_model() {
  python3 - "$1" <<'PYMODEL'
import json
from pathlib import Path
import sys
root = Path(sys.argv[1])
snapshots = list((root / 'snapshots').glob('*'))
if not snapshots:
    raise SystemExit(f'No model snapshots: {root}')
for snap in snapshots:
    if not (snap / 'config.json').is_file():
        raise SystemExit(f'Missing model config: {snap}')
    indexes = list(snap.glob('*.index.json'))
    if indexes:
        weights = set()
        for index in indexes:
            mapping = json.loads(index.read_text()).get('weight_map', {})
            if not mapping:
                raise SystemExit(f'Empty weight index: {index}')
            weights.update(mapping.values())
    else:
        weights = {p.name for p in snap.glob('*.safetensors')} | {p.name for p in snap.glob('pytorch_model*.bin')}
    if not weights:
        raise SystemExit(f'No model weights: {snap}')
    for name in weights:
        p = snap / name
        if not p.resolve().is_relative_to(snap.resolve()) or not p.is_file() or p.stat().st_size == 0:
            raise SystemExit(f'Missing/empty/unsafe weight shard: {p}')
refs = root / 'refs'
if refs.exists():
    for ref in refs.rglob('*'):
        if ref.is_file() and not (root / 'snapshots' / ref.read_text().strip()).is_dir():
            raise SystemExit(f'Dangling model ref: {ref}')
PYMODEL
}
model_src() {  # repo -> "local:<dir>" | "worker:<dir>" | "worker2:<dir>"
  local d="models--${1//\//--}"
  if [ -d "$HF_CACHE/hub/$d/snapshots" ]; then echo "local:$HF_CACHE/hub/$d"; return; fi
  if [ -n "${WORKER_HOST:-}" ] && ssh "${SSHO[@]}" "$WORKER" "test -d '$HF_CACHE/hub/$d/snapshots'" 2>/dev/null; then
    echo "worker:$HF_CACHE/hub/$d"; return
  fi
  if [ -n "${WORKER2_HOST:-}" ] && ssh "${SSHO[@]}" "$WORKER2" "test -d '$HF_CACHE/hub/$d/snapshots'" 2>/dev/null; then
    echo "worker2:$HF_CACHE/hub/$d"; return
  fi
  return 1
}
for m in "${MODELS[@]}"; do model_src "$m" >/dev/null || die "model $m not found locally or on the workers (${WORKER_HOST:-none} ${WORKER2_HOST:-}) — run ./install.sh (online) first"; done
need_gb=200; free_gb=$(df -BG --output=avail "$OUT" | tail -1 | tr -dc 0-9)
[ "$free_gb" -ge "$need_gb" ] || warn_space=1
[ -z "${warn_space:-}" ] || printf '  ! only %s GB free at %s (fresh bundle needs ~%s GB; ok if refreshing)\n' "$free_gb" "$OUT" "$need_gb"
ok "source looks complete"

mkdir -p "$OUT"/{images,host,python-wheels,repo}

# ---------------------------------------------------------------- repo -------
export_repository() {
  local stage source_commit
  source_commit="$(git -C "$ROOT" rev-parse HEAD)"
  stage="$(mktemp -d)"
  # Export only committed files, without history (old commits may contain
  # credentials). A fresh git tree records exactly the sanitized release.
  git -C "$ROOT" archive HEAD | tar -xf - -C "$stage"
  python3 - "$stage" <<'PYSCRUB'
import fnmatch
from pathlib import Path
import shutil
import sys
root = Path(sys.argv[1])
patterns = ('.env*', 'credentials', 'credentials.*', '.credentials*', 'secrets', 'secrets.*', '*.pem', '*.key', 'id_rsa*',
            'id_ed25519*', '.ssh', '.aws', '.npmrc', '.pypirc', '.netrc',
            '.reef-cluster.conf', '*install*report*', '.install*',
            '*.local.*', 'cluster.conf', 'node_modules', '.venv', '*.db',
            '__pycache__', '.pytest_cache')
for p in sorted(root.rglob('*'), key=lambda p: len(p.parts), reverse=True):
    if any(fnmatch.fnmatch(p.name.lower(), pattern) for pattern in patterns):
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
PYSCRUB
  git -C "$stage" init -q -b main
  git -C "$stage" add -A
  git -C "$stage" -c user.name='Shell Game release' -c user.email=release@invalid \
    -c commit.gpgsign=false commit -qm "Sanitized offline release from $source_commit"
  mkdir -p "$OUT/repo"
  git -C "$stage" bundle create "$OUT/repo/shell-game.gitbundle" HEAD main >/dev/null 2>&1
  rsync -a --delete --delete-excluded --exclude .git "$stage/" "$OUT/repo/shell-game/"
  cp "$stage/scripts/offline/install-offline.sh" "$OUT/install-offline.sh"
  chmod +x "$OUT/install-offline.sh"
  rm -rf "$stage"
}
say "Repository (committed source; private state and git history excluded)"
export_repository
ok "clean release git tree + install-offline.sh"

# -------------------------------------------------------------- images -------
say "Docker images (compressed; the vLLM image takes ~10 min the first time)"
save_image() {  # ref file
  local ref="$1" f="$OUT/images/$2" id
  id="$(docker image inspect "$ref" --format '{{.Id}}')"
  if [ -s "$f" ] && [ "$(cat "$f.id" 2>/dev/null)" = "$id" ] &&
     [ -s "$f.sha256" ] && (cd "$OUT/images" && sha256sum --quiet -c "$2.sha256") && zstd -tq "$f"; then
    ok "$2 checksum verified, up to date"; return
  fi
  docker save "$ref" | zstd -T0 -3 -q -f -o "$f.tmp"
  zstd -tq "$f.tmp"
  mv "$f.tmp" "$f"
  echo "$id" >"$f.id"
  (cd "$OUT/images" && sha256sum "$2" >"$2.sha256")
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
say "Model weights (${#MODELS[@]} repositories; 150+ GB bundles may take many minutes; symlinks resolved)"
mkdir -p "$OUT/hf-cache/hub"
for m in "${MODELS[@]}"; do
  d="models--${m//\//--}"; src="$(model_src "$m")"
  # Only snapshots/ + refs/ are needed to load a model (vLLM resolves
  # refs/main -> snapshots/<rev>/). -L materializes hf >= 1.x's shared-blob
  # symlinks into real files, so the bundle is self-contained and works on
  # exFAT. (trees/ and .no_exist/ are hub metadata, root-owned and 0600 when
  # the container wrote them — skip them.)
  if [ "${src%%:*}" = local ]; then
    rsync -aL --checksum --partial --delete --delete-excluded --include='/snapshots/***' --include='/refs/***' --exclude='*' "${src#local:}/" "$OUT/hf-cache/hub/$d/"
  elif [ "${src%%:*}" = worker2 ]; then
    rsync -aL --checksum --partial --delete --delete-excluded --include='/snapshots/***' --include='/refs/***' --exclude='*' -e "ssh ${SSHO[*]}" "$WORKER2_XFER:${src#worker2:}/" "$OUT/hf-cache/hub/$d/"
  else
    rsync -aL --checksum --partial --delete --delete-excluded --include='/snapshots/***' --include='/refs/***' --exclude='*' -e "ssh ${SSHO[*]}" "$WORKER_XFER:${src#worker:}/" "$OUT/hf-cache/hub/$d/"
  fi
  validate_model "$OUT/hf-cache/hub/$d" || die "incomplete bundled model: $m"
  ok "$m ($(du -sh "$OUT/hf-cache/hub/$d" | cut -f1), from ${src%%:*}; weight shards verified)"
done

# ---------------------------------------------------------- host tools -------
archive_host() {
  local source="$1" archive="$2" item="$3"
  tar -C "$source" -cf - --exclude .cache --exclude .git --exclude '.env*' \
    --exclude credentials --exclude credentials.json --exclude credentials.yaml --exclude credentials.yml \
    --exclude '.credentials*' --exclude secrets.json --exclude secrets.yaml --exclude secrets.yml \
    --exclude '*.key' \
    --exclude 'id_rsa*' --exclude 'id_ed25519*' --exclude .ssh --exclude .aws \
    --exclude .npmrc --exclude .pypirc --exclude .netrc --exclude '.install*' \
    --exclude '*install*report*' --exclude '.reef-cluster.conf' --exclude '*.local.*' "$item" \
    | zstd -T0 -3 -q -o "$archive" -f
}
say "Host tools (Node 22, NemoClaw v0.0.124, OpenShell 0.0.116)"
archive_host "$HOME/.nvm" "$OUT/host/nvm.tar.zst" .
ok "nvm + $(basename "$NVM_NODE") ($(du -h "$OUT/host/nvm.tar.zst" | cut -f1))"
archive_host "$HOME/.nemoclaw" "$OUT/host/nemoclaw-source.tar.zst" source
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
archive_host "$ROOT/frontend" "$OUT/frontend-node_modules.tar.zst" node_modules
ok "frontend node_modules ($(du -h "$OUT/frontend-node_modules.tar.zst" | cut -f1))"

# ------------------------------------------------------------ manifest -------
say "Checksums (MANIFEST.sha256)"
cat >"$OUT/README.txt" <<EOF
Shell Game — offline bundle   (built $(date -Is) from $(hostname), repo $(git -C "$ROOT" rev-parse --short HEAD))

At the show, on the HEAD Spark (no internet needed):
    cd <this folder>
    bash install-offline.sh       # also works on noexec USB mounts

Details: repo/shell-game/docs/offline-bundle.md
EOF
( cd "$OUT" && find . -type f ! -name MANIFEST.sha256 ! -name '*.tmp' -print0 | sort -z \
    | xargs -0 -P "${REEF_HASH_JOBS:-2}" -n 64 sha256sum | sort -k2 >MANIFEST.sha256.tmp )
mv "$OUT/MANIFEST.sha256.tmp" "$OUT/MANIFEST.sha256"
ok "$(wc -l <"$OUT/MANIFEST.sha256") files, $(du -sh "$OUT" | cut -f1) total"
say "Bundle ready: $OUT"
