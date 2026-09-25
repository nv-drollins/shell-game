#!/usr/bin/env bash
# =============================================================================
#  Shell Game — OFFLINE install (from a USB / local bundle, no internet)
# =============================================================================
#  Run on the HEAD Spark, from the bundle directory:
#
#      ./install-offline.sh                 # asks for the worker's address
#      ./install-offline.sh --check         # verify bundle + preflight only
#      ./install-offline.sh --single        # one-Spark mode
#      REEF_WORKER_HOST=10.0.0.12 ./install-offline.sh --yes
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
set -uo pipefail
BUNDLE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${REEF_INSTALL_DIR:-$HOME/shell-game}"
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
cat "$BUNDLE/README.txt" 2>/dev/null | head -1

# 1. integrity ---------------------------------------------------------------
if [ "${REEF_SKIP_VERIFY:-0}" != 1 ]; then
  say "1/4  Verifying bundle checksums (~95 GB; a few minutes from a fast USB drive)"
  ( cd "$BUNDLE" && sha256sum --quiet -c MANIFEST.sha256 ) || die "bundle is corrupted — re-copy it (the lines above name the bad files)"
  ok "all $(wc -l <"$BUNDLE/MANIFEST.sha256") files verified"
else
  say "1/4  Checksum verification skipped (REEF_SKIP_VERIFY=1)"
fi

# 2. repo ---------------------------------------------------------------------
say "2/4  Installing the app to $DEST"
if [ -d "$DEST/.git" ]; then
  ok "existing checkout kept (config and .env preserved)"
  rsync -a --exclude .git "$BUNDLE/repo/shell-game/" "$DEST/"
else
  git clone -q "$BUNDLE/repo/shell-game.gitbundle" "$DEST" 2>/dev/null || mkdir -p "$DEST"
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
single=0; for a in "${PASS[@]}"; do [ "$a" = --single ] && single=1; done
if [ "$single" = 0 ]; then
  # shellcheck source=/dev/null
  [ -f "$DEST/.reef-cluster.conf" ] && . "$DEST/.reef-cluster.conf"
  WORKER_HOST="${REEF_WORKER_HOST:-${WORKER_HOST:-}}"
  WORKER_USER="${REEF_WORKER_USER:-${WORKER_USER:-$(id -un)}}"
  if [ -z "$WORKER_HOST" ] && [ -t 0 ]; then read -rp "  Worker Spark address (IP or hostname): " WORKER_HOST; fi
  [ -n "$WORKER_HOST" ] || die "a worker address is required (or use --single)"
  if [ -t 0 ] && [ -z "${REEF_WORKER_USER:-}" ]; then read -rp "  SSH user on the worker [$WORKER_USER]: " u; WORKER_USER="${u:-$WORKER_USER}"; fi
  export REEF_WORKER_HOST="$WORKER_HOST" REEF_WORKER_USER="$WORKER_USER"
  W="$WORKER_USER@$WORKER_HOST"; SSHO=(-o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
  if ! ssh "${SSHO[@]}" "$W" true 2>/dev/null; then
    die "cannot SSH to $W without a password. Run on this Spark:
      [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
      ssh-copy-id $W
    then re-run ./install-offline.sh"
  fi
  say "3/4  Staging the worker's share to $W over the LAN (~60 GB, skipped if already there)"
  ssh "${SSHO[@]}" "$W" 'mkdir -p ~/.shell-game/bundle/images ~/.shell-game/bundle/hf-cache/hub' || die "cannot write on the worker"
  # Prefer the Sparks' direct 200 GbE cluster link (ConnectX) over the 1 GbE
  # management LAN for the 60 GB copy: ~8x faster. Detected by finding a
  # worker address on a subnet shared by a >= 10 GbE local interface.
  XFER="$W"
  if [ -z "${REEF_TRANSFER_HOST:-}" ]; then
    for wip in $(ssh "${SSHO[@]}" "$W" "ip -4 -o addr show | awk '{print \$4}'" 2>/dev/null); do
      net="${wip%.*}"; ip4="${wip%/*}"
      for ifc in /sys/class/net/*; do
        sp="$(cat "$ifc/speed" 2>/dev/null || echo 0)"; [ "${sp:-0}" -ge 10000 ] 2>/dev/null || continue
        if ip -4 -o addr show "$(basename "$ifc")" 2>/dev/null | grep -q " ${net}\."; then
          [ "$ip4" != "$WORKER_HOST" ] && ssh "${SSHO[@]}" "$WORKER_USER@$ip4" true 2>/dev/null && XFER="$WORKER_USER@$ip4" && break 2
        fi
      done
    done
  else
    XFER="$WORKER_USER@$REEF_TRANSFER_HOST"
  fi
  [ "$XFER" != "$W" ] && ok "using the high-speed cluster link for the copy ($XFER)"
  RS=(rsync -a --partial --info=progress2 -e "ssh ${SSHO[*]}")
  "${RS[@]}" "$BUNDLE/images/vllm.tar.zst" "$BUNDLE/images/vllm.ref" "$XFER:.shell-game/bundle/images/" || die "copy of the vLLM image to the worker failed"
  for m in models--nvidia--NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4 \
           models--nvidia--NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark \
           models--Qwen--Qwen3-Coder-30B-A3B-Instruct-FP8; do
    "${RS[@]}" "$BUNDLE/hf-cache/hub/$m" "$XFER:.shell-game/bundle/hf-cache/hub/" || die "copy of $m to the worker failed"
  done
  ok "worker share staged at $W:~/.shell-game/bundle"
else
  say "3/4  Single-Spark mode — no worker"
fi

# 4. install ------------------------------------------------------------------
say "4/4  Running the installer in offline mode"
cd "$DEST" && exec ./install.sh --offline "$BUNDLE" "${PASS[@]}"
