#!/usr/bin/env bash
# =============================================================================
#  Shell Game — OFFLINE install (from a USB / local bundle, no internet)
# =============================================================================
#  Run on the HEAD Spark, from the bundle directory:
#
#      ./install-offline.sh                 # asks for worker(s) address (2 or 3 Sparks)
#      ./install-offline.sh --two-node      # force 2-Spark mode
#      ./install-offline.sh --three-node    # require 3-Spark mode
#      ./install-offline.sh --check         # verify bundle + preflight only
#      ./install-offline.sh --single        # one-Spark mode
#      REEF_WORKER_HOST=10.0.0.12 REEF_WORKER2_HOST=10.0.0.13 ./install-offline.sh --yes
#
#  Steps:
#    1. Verify the bundle checksums (catches a corrupted copy up front)
#    2. Copy the repo to ~/shell-game (or REEF_INSTALL_DIR), then reset file
#       modes to what git records (exFAT/FAT copies mark every file executable)
#    3. Stage the worker's share (vLLM image + 2 models) to the worker over
#       the cluster LAN — no second USB drive needed
#    4. Run ./install.sh --offline <bundle> (same installer as online)
#
#  Same rules as the online installer: no sudo, no assumed IPs, re-runnable.
#  Set REEF_SKIP_VERIFY=1 to skip the checksum pass on a re-run.
# =============================================================================
set -euo pipefail
BUNDLE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${REEF_INSTALL_DIR:-$HOME/shell-game}"
export REEF_HEAD_HOST="${REEF_HEAD_HOST:-$(hostname)}"
PASS=()
for a in "$@"; do
  case "$a" in
    -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) PASS+=("$a") ;;
  esac
done
say() { printf '\n\e[1m==> %s\e[0m\n' "$*"; }
ok()  { printf '  \e[32m✓\e[0m %s\n' "$*"; }
die() { printf '\n\e[31mERROR:\e[0m %s\n' "$*" >&2; exit 1; }

for t in zstd sha256sum rsync ssh docker python3; do command -v "$t" >/dev/null || die "'$t' not found on this Spark"; done
[ -f "$BUNDLE/MANIFEST.sha256" ] || die "this does not look like a Shell Game bundle (no MANIFEST.sha256)"
[ ! -f "$BUNDLE/README.txt" ] || { IFS= read -r title <"$BUNDLE/README.txt"; printf '%s\n' "$title"; }
python3 - "$BUNDLE" <<'PYSIZE'
import os
import sys
count = size = 0
for directory, _, files in os.walk(sys.argv[1]):
    for name in files:
        count += 1
        size += os.stat(os.path.join(directory, name)).st_size
print(f'Bundle: {count:,} files, {size / 1024**3:.1f} GiB. Full verification reads every byte; large USB bundles may take many minutes.')
PYSIZE

# 1. integrity ---------------------------------------------------------------
if [ "${REEF_SKIP_VERIFY:-0}" != 1 ] || [[ " ${PASS[*]} " == *" --check "* ]]; then
  say "1/4  Verifying bundle checksums (quiet unless a file fails; please wait)"
  ( cd "$BUNDLE" && sha256sum --quiet -c MANIFEST.sha256 ) || die "bundle is corrupted — re-copy it (the lines above name the bad files)"
  ok "all $(wc -l <"$BUNDLE/MANIFEST.sha256") files verified"
else
  say "1/4  Checksum verification skipped (REEF_SKIP_VERIFY=1)"
fi

# Check is deliberately before checkout/config/network changes. Always invoke
# through bash: USB filesystems may be mounted noexec.
if [[ " ${PASS[*]} " == *" --check "* ]]; then
  cd "$BUNDLE/repo/shell-game" || die "bundled repository missing"
  exec bash ./install.sh --offline "$BUNDLE" "${PASS[@]}"
fi

# 2. repo ---------------------------------------------------------------------
say "2/4  Installing the app to $DEST"
if [ -d "$DEST/.git" ]; then
  [ -z "$(git -C "$DEST" status --porcelain)" ] || die "dirty checkout at $DEST — commit/stash changes or choose REEF_INSTALL_DIR"
  ok "existing clean checkout (config and .env preserved)"
  rsync -a --exclude .git "$BUNDLE/repo/shell-game/" "$DEST/"
else
  git clone -q "$BUNDLE/repo/shell-game.gitbundle" "$DEST" || die "cannot clone bundled repository to $DEST (choose an empty destination)"
  rsync -a "$BUNDLE/repo/shell-game/" "$DEST/"
  git -C "$DEST" remote set-url origin https://github.com/nv-drollins/shell-game.git 2>/dev/null || true
fi
# A USB stick formatted exFAT/FAT has no Unix permissions: every file comes
# back mode 755, so `git status` would list every file as modified. Reset each
# tracked file to the mode git records (100755 -> 755, else 644).
if [ -d "$DEST/.git" ]; then
  git -C "$DEST" ls-files -s | while read -r mode _ _ path; do
    if [ "$mode" = 100755 ]; then chmod 755 "$DEST/$path"; else chmod 644 "$DEST/$path"; fi
  done 2>/dev/null
  git -C "$DEST" update-index -q --refresh >/dev/null 2>&1 || true
  changed="$(git -C "$DEST" diff --name-only | wc -l)"
  ok "file modes reset to the repo's ($changed file(s) differ from the bundled commit)"
fi
ok "app files in place"

# 3. worker share -------------------------------------------------------------
single=0; topo_force=""; assume_yes=0
for a in "${PASS[@]}"; do
  case "$a" in
    --single) single=1 ;;
    --yes|-y) assume_yes=1 ;;
    --two-node|--2) topo_force=2 ;;
    --three-node|--3) topo_force=3 ;;
    --four-node|--4) topo_force=4 ;;
  esac
done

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
  if [ "${REEF_ALLOW_SLOW_TRANSFER:-0}" = 1 ]; then
    printf 'WARNING: explicitly allowing management-LAN transfer to %s (150+ GB can take hours).\n' "$h" >&2
    printf '%s@%s\n' "$u" "$h"
  else
    die "no verified high-speed route to $h; configure fabric, set REEF_TRANSFER_HOST, or explicitly set REEF_ALLOW_SLOW_TRANSFER=1"
  fi
}

if [ "$single" = 0 ]; then
  # shellcheck source=/dev/null
  [ -f "$DEST/.reef-cluster.conf" ] && . "$DEST/.reef-cluster.conf"
  WORKER_HOST="${REEF_WORKER_HOST:-${WORKER_HOST:-}}"
  WORKER2_HOST="${REEF_WORKER2_HOST:-${WORKER2_HOST:-}}"
  WORKER3_HOST="${REEF_WORKER3_HOST:-${WORKER3_HOST:-}}"
  [ "$topo_force" = "3" ] && { WORKER2_HOST="${WORKER2_HOST:-${SAVED_WORKER2_HOST:-}}"; WORKER3_HOST=""; }
  [ "$topo_force" = "4" ] && { WORKER2_HOST="${WORKER2_HOST:-${SAVED_WORKER2_HOST:-}}"; WORKER3_HOST="${WORKER3_HOST:-${SAVED_WORKER3_HOST:-}}"; }
  WORKER_USER="${REEF_WORKER_USER:-${WORKER_USER:-$(id -un)}}"
  HF_CACHE="${REEF_HF_CACHE:-${HF_CACHE:-\$HOME/.cache/huggingface}}"
  VLLM_IMAGE_REF="$(cat "$BUNDLE/images/vllm.ref" 2>/dev/null || echo "vllm/vllm-openai:v0.30.0")"
  [ "$topo_force" = "2" ] && { WORKER2_HOST=""; WORKER3_HOST=""; }
  if [ -z "$WORKER_HOST" ] && [ "$assume_yes" = 0 ] && [ -t 0 ]; then read -rp "  Worker 1 Spark address (IP or hostname): " WORKER_HOST; fi
  [ -n "$WORKER_HOST" ] || die "a worker address is required (or use --single)"
  if [ "$topo_force" != "2" ] && [ -z "$WORKER2_HOST" ] && [ "$assume_yes" = 0 ] && [ -t 0 ] && [ -d "$BUNDLE/hf-cache/hub/models--nvidia--NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4" ]; then
    read -rp "  Worker 2 (3rd Spark) address (optional — Enter for 2-Spark mode): " WORKER2_HOST
  fi
  { [ "$topo_force" = "3" ] || [ "$topo_force" = "4" ]; } && [ -z "$WORKER2_HOST" ] && die "--three-node / --four-node requires REEF_WORKER2_HOST"
  if [ "$topo_force" != "2" ] && [ "$topo_force" != "3" ] && [ -n "$WORKER2_HOST" ] && [ -z "$WORKER3_HOST" ] && [ "$assume_yes" = 0 ] && [ -t 0 ] && [ -d "$BUNDLE/hf-cache/hub/models--nvidia--NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4" ]; then
    read -rp "  Worker 3 (4th Spark) address (optional — Enter for 3-Spark mode): " WORKER3_HOST
  fi
  [ "$topo_force" = "4" ] && [ -z "$WORKER3_HOST" ] && die "--four-node requires REEF_WORKER3_HOST"
  if [ "$assume_yes" = 0 ] && [ -t 0 ] && [ -z "${REEF_WORKER_USER:-}" ]; then read -rp "  SSH user on the worker(s) [$WORKER_USER]: " u; WORKER_USER="${u:-$WORKER_USER}"; fi
  export REEF_WORKER_HOST="$WORKER_HOST" REEF_WORKER2_HOST="$WORKER2_HOST" REEF_WORKER3_HOST="$WORKER3_HOST" REEF_WORKER_USER="$WORKER_USER"
  W="$WORKER_USER@$WORKER_HOST"; SSHO=(-o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
  for wt in "$W" ${WORKER2_HOST:+"$WORKER_USER@$WORKER2_HOST"} ${WORKER3_HOST:+"$WORKER_USER@$WORKER3_HOST"}; do
    if ! ssh "${SSHO[@]}" "$wt" true 2>/dev/null; then
      die "cannot SSH to $wt without a password. Run on this Spark:
      [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
      ssh-copy-id $wt
    then re-run ./install-offline.sh"
    fi
  done
  # Ensure the 200 GbE CX7 fabric is up before staging 60–70 GB per worker.
  [ -f "$DEST/scripts/cluster/setup-cluster.sh" ] || die "cluster fabric setup script is missing"
  CLUSTER_NODES=("${REEF_HEAD_HOST:-$(hostname)}" "$WORKER_HOST")
  [ -n "$WORKER2_HOST" ] && CLUSTER_NODES+=("$WORKER2_HOST")
  [ -n "$WORKER3_HOST" ] && CLUSTER_NODES+=("$WORKER3_HOST")
  bash "$DEST/scripts/cluster/setup-cluster.sh" --user "$WORKER_USER" "${CLUSTER_NODES[@]}" \
    || die "cluster fabric setup/verification failed — no worker bytes staged"
  # Existence is not completeness: checksum-rsync repairs interrupted archives
  # and empty/partial snapshots. Then SHA-256 read-back verifies worker bytes.
  RS=(rsync -a --checksum --partial --info=progress2 --no-inc-recursive -e "ssh ${SSHO[*]}")
  stage_worker() {
    local target="$1" xfer="$2" m
    shift 2
    local paths=(images/vllm.tar.zst images/vllm.ref)
    for m in "$@"; do
      [ -d "$BUNDLE/hf-cache/hub/$m" ] || die "$m is not in the offline bundle"
      paths+=("hf-cache/hub/$m")
    done
    say "Staging and verifying share on $target (resumable; checksum comparison may take several minutes)"
    ssh -n "${SSHO[@]}" "$target" 'mkdir -p ~/.shell-game/bundle/{images,hf-cache/hub}' || die "cannot write on $target"
    "${RS[@]}" "$BUNDLE/images/vllm.tar.zst" "$BUNDLE/images/vllm.ref" "$xfer:.shell-game/bundle/images/" || die "image transfer failed: $target"
    for m in "$@"; do
      "${RS[@]}" "$BUNDLE/hf-cache/hub/$m" "$xfer:.shell-game/bundle/hf-cache/hub/" || die "model transfer failed: $target ($m)"
    done
    # Use the verified manifest, never a worker-generated checksum of its own
    # possibly truncated files. No temporary manifest write is needed.
    python3 - "$BUNDLE/MANIFEST.sha256" "${paths[@]}" <<'PYVERIFY' | ssh "${SSHO[@]}" "$target" 'cd ~/.shell-game/bundle && sha256sum --quiet -c -' || die "worker byte verification failed: $target"
import sys
paths = sys.argv[2:]
counts = dict.fromkeys(paths, 0)
with open(sys.argv[1]) as manifest:
    for line in manifest:
        name = line[66:].rstrip('\n').removeprefix('./')
        for path in paths:
            if name == path or name.startswith(path + '/'):
                print(line, end='')
                counts[path] += 1
                break
if not all(counts.values()):
    raise SystemExit('Manifest missing worker payload: ' + str(counts))
PYVERIFY
    ok "worker bytes verified on $target"
  }
  XFER="${REEF_TRANSFER_HOST:+$WORKER_USER@$REEF_TRANSFER_HOST}"
  [ -n "$XFER" ] || XFER="$(fast_xfer_target "$WORKER_USER" "$WORKER_HOST")"
  stage_worker "$W" "$XFER" \
    models--nvidia--NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4 \
    models--nvidia--NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark \
    models--Qwen--Qwen3-Coder-30B-A3B-Instruct-FP8
  if [ -n "$WORKER2_HOST" ]; then
    W2="$WORKER_USER@$WORKER2_HOST"
    XFER2="${REEF_TRANSFER2_HOST:+$WORKER_USER@$REEF_TRANSFER2_HOST}"
    [ -n "$XFER2" ] || XFER2="$(fast_xfer_target "$WORKER_USER" "$WORKER2_HOST")"
    stage_worker "$W2" "$XFER2" \
      models--nvidia--NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4
  fi
  if [ -n "$WORKER3_HOST" ]; then
    W3="$WORKER_USER@$WORKER3_HOST"
    XFER3="${REEF_TRANSFER3_HOST:+$WORKER_USER@$REEF_TRANSFER3_HOST}"
    [ -n "$XFER3" ] || XFER3="$(fast_xfer_target "$WORKER_USER" "$WORKER3_HOST")"
    stage_worker "$W3" "$XFER3" \
      models--nvidia--NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4
  fi
else
  say "3/4  Single-Spark mode — no worker"
fi

# 4. install ------------------------------------------------------------------
say "4/4  Running the installer in offline mode"
cd "$DEST" && exec bash ./install.sh --offline "$BUNDLE" "${PASS[@]}"
