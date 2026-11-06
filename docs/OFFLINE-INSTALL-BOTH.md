# Complete Offline Install Guide: PAIR Demo + Shell Game (3-Spark Cluster)

This single runbook covers bringing up **three freshly wiped DGX Sparks / HP ZGX Nanos** from the `KINGSTON` USB drive with **no internet required**, configuring the **200 GbE ConnectX-7 (CX7) ring fabric**, installing **both** demos (`spark-pair` and `shell-game`), and switching between them.

## Why Install in This Order?
1. **SSH + Docker + 200 GbE CX7 Ring First:** Both demos need SSH key access, and Shell Game transfers ~140 GB of model weights from the USB drive on Node 1 to Nodes 2 & 3 over the 200 GbE CX7 fabric (~3 minutes over 200 GbE vs. ~25 minutes over 1 GbE).
2. **PAIR Demo (`spark-pair`) Second:** Fast (~2 minutes per node), sets up `/etc/pairdemo/nodes.json`, `pair-daemon`, `viz-bridge` (`:8800`), and `nemotron-mini:4b` in Ollama.
3. **Shell Game (`shell-game`) Third:** Reads the cluster topology, unloads Ollama's model from GPU memory, stages the vLLM image and 4 large models (including `Nemotron 3.5 Super 120B` on Node 3), creates the 4 Hermes sandboxes, and brings up Reef (`:4454`).

---

## Step 0: Set Your Node Variables (Run on Node 1 / Control Spark)

Plug the `KINGSTON` USB drive into **Node 1** (your head/control Spark), log into **Node 1**, and set the three management LAN IPs for your venue/lab:

```bash
export NODE1=192.168.1.159    # Spark 1: Head / Control (runs UIs :8800 and :4454)
export NODE2=192.168.1.188    # Spark 2: Worker 1 (Nemotron 3.5 Lightning + Qwen3-Coder)
export NODE3=192.168.1.124    # Spark 3: Worker 2 / PAIR Joiner (Nemotron 3.5 Super 120B)
export USB=/media/$USER/KINGSTON
```

---

## Step 1: Passwordless SSH, Sudo, and Docker Prereqs (All 3 Nodes)

From **Node 1**, generate an SSH key and copy it to all 3 nodes (enter your `nvidia` password when prompted):

```bash
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
for h in $NODE1 $NODE2 $NODE3; do
  ssh-keygen -R "$h" >/dev/null 2>&1 || true
  ssh-copy-id -o StrictHostKeyChecking=accept-new "$USER@$h"
done
```

Configure passwordless `sudo`, the `docker` group, and the NVIDIA Container Toolkit on all 3 nodes (run from **Node 1**):

```bash
for h in $NODE1 $NODE2 $NODE3; do
  echo "=== Configuring $h ==="
  ssh -t "$USER@$h" '
    echo "$USER ALL=(ALL) NOPASSWD:ALL" | sudo tee /etc/sudoers.d/90-$USER-nopasswd >/dev/null
    sudo chmod 440 /etc/sudoers.d/90-$USER-nopasswd
    sudo usermod -aG docker "$USER"
    sudo nvidia-ctk runtime configure --runtime=docker >/dev/null
    sudo systemctl restart docker
  '
done
```

*(If Node 1's own current shell didn't have `docker` group membership yet, run `exec su -l $USER` on Node 1 and re-export `NODE1`, `NODE2`, `NODE3`, `USB` from Step 0.)*

---

## Step 2: Configure the 3-Node 200 GbE CX7 Ring Fabric (`192.168.10..15.0/24`)

Still on **Node 1**, run the L2 fabric discovery (`--discover`), stage the ring plans (`--stage`), apply the generated netplan YAML on all 3 nodes, and verify the ring:

```bash
# 1. Copy the L2 discovery script to all 3 nodes
for h in $NODE1 $NODE2 $NODE3; do
  scp -q "$USB/shell-game-offline/repo/shell-game/scripts/cluster/detect_and_configure_cluster_networking.py" \
    "$USER@$h:/tmp/detect_and_configure_cluster_networking.py"
done

# 2. Run 20-second L2 neighbor discovery in parallel (track explicit PIDs)
rm -rf /tmp/cx7-reports /tmp/cx7-plans
mkdir -p /tmp/cx7-reports
pids=()
for h in $NODE1 $NODE2 $NODE3; do
  ssh -n "$USER@$h" "sudo rm -f /tmp/cx7-report.json && sudo python3 /tmp/detect_and_configure_cluster_networking.py --discover /tmp/cx7-report.json" &
  pids+=("$!")
done
wait "${pids[@]}"
echo "Discovery complete."

# 3. Pull the 3 discovery reports and stage the ring3 netplan files
for h in $NODE1 $NODE2 $NODE3; do
  scp -q "$USER@$h:/tmp/cx7-report.json" "/tmp/cx7-reports/$h.json"
done
bash "$USB/shell-game-offline/repo/shell-game/scripts/cluster/setup-cluster.sh" \
  --stage /tmp/cx7-plans --reports /tmp/cx7-reports --topology ring3 "$NODE1" "$NODE2" "$NODE3"

# 4. Apply the staged netplan YAML on each node (cleaning any stale NM CX7 profiles)
for h in $NODE1 $NODE2 $NODE3; do
  mid=$(ssh -n "$USER@$h" "cat /etc/machine-id")
  scp -q "/tmp/cx7-plans/$mid.yaml" "$USER@$h:/tmp/60-shell-game-cx7.yaml"
  ssh -n "$USER@$h" '
    nmcli -t -f UUID,NAME con show 2>/dev/null | grep -E "netplan-(enp1s0|enP2p1)" | cut -d: -f1 | xargs -rn1 sudo nmcli con delete >/dev/null 2>&1 || true
    sudo rm -f /etc/netplan/90-NM-*.yaml /etc/netplan/40-cx7.yaml
    sudo install -m 600 /tmp/60-shell-game-cx7.yaml /etc/netplan/60-shell-game-cx7.yaml
    sudo netplan apply
  '
done
sleep 3

# 5. Seed SSH host keys for all management + 200 GbE fabric IPs and verify the ring
for h in $NODE1 $NODE2 $NODE3; do
  ssh-keyscan -T 3 "$h" >> ~/.ssh/known_hosts 2>/dev/null || true
  for fip in $(ssh -n "$USER@$h" "ip -4 -o addr show | awk '\$2 ~ /^(enp1s0|enP2p1)/ {split(\$4,a,\"/\"); print a[1]}'"); do
    ssh-keyscan -T 3 "$fip" >> ~/.ssh/known_hosts 2>/dev/null || true
  done
done
bash "$USB/shell-game-offline/repo/shell-game/scripts/cluster/setup-cluster.sh" --check "$NODE1" "$NODE2" "$NODE3"
```

---

## Step 3: Install the PAIR Demo Offline (All 3 Nodes, ~5 min total)

From **Node 1**, stage the `spark-pair-bundle` (~1.7 GB) to Nodes 2 & 3 and run the offline installer on all 3 nodes:

```bash
# 1. Stage the 1.7 GB PAIR bundle to Nodes 2 and 3
for h in $NODE2 $NODE3; do
  rsync -a --info=progress2 "$USB/spark-pair-bundle/" "$USER@$h:~/spark-pair-bundle/"
done

# 2. Run the offline installer on Node 1, Node 2, and Node 3
bash "$USB/spark-pair-bundle/INSTALL-ONSITE.sh" --nodes "$NODE1,$NODE2,$NODE3"
ssh "$USER@$NODE2" "bash ~/spark-pair-bundle/INSTALL-ONSITE.sh --nodes $NODE1,$NODE2,$NODE3"
ssh "$USER@$NODE3" "bash ~/spark-pair-bundle/INSTALL-ONSITE.sh --nodes $NODE1,$NODE2,$NODE3"

# 3. Bootstrap the PAIR cluster from Node 1 (pair Node 2; wait for background pairing + mDNS sync)
curl -4 -s -X POST "http://127.0.0.1:8800/api/pair/start?ip=$NODE2"
while curl -4 -s http://127.0.0.1:8800/api/pair/status | grep -qE '"phase": "(inviting|joining)"'; do sleep 1; done
echo
bash "$USB/spark-pair-bundle/repo/scripts/preflight.sh"
```
*At this point, the PAIR demo is live at **`http://<NODE1>:8800`**.*

---

## Step 4: Install Shell Game Offline (Run on Node 1, ~25–35 min total)

Still on **Node 1**, run `install-offline.sh` from the USB drive. It verifies the bundle checksums, clones `~/shell-game`, pushes Node 2's and Node 3's model shares over the 200 GbE CX7 fabric, loads all 4 vLLM models, creates the 4 Hermes sandboxes, and runs the end-to-end smoke test:

```bash
cd "$USB/shell-game-offline"
REEF_HEAD_HOST="$NODE1" \
REEF_WORKER_HOST="$NODE2" \
REEF_WORKER2_HOST="$NODE3" \
REEF_WORKER_USER="$USER" \
bash install-offline.sh --three-node --yes
```
*(Tip: If you want 2-Spark mode instead, pass `--two-node` and omit `REEF_WORKER2_HOST`.)*

When it finishes, **3-Spark Shell Game** is live at **`http://<NODE1>:4454`**.

---

## Step 5: Switching Back and Forth Between Demos (Run on Node 1)

Once both are installed, switch between them anytime from `~/shell-game` on **Node 1**:

```bash
cd ~/shell-game

# Check what is currently running across all 3 Sparks
./reef switch status

# Switch to PAIR Demo (http://<NODE1>:8800) — takes ~45–60s
./reef switch pair

# Switch to 3-Spark Shell Game (http://<NODE1>:4454) — takes ~6–9 min (restarts stopped vLLM containers)
./reef switch shell-game --three-node

# Switch to 2-Spark Shell Game (http://<NODE1>:4454) — stops Super 120B on Node 3, keeps Node 3 saved
./reef switch shell-game --two-node
```

---

## Step 6: Changing IPs Later at a Venue (No Reinstall Needed)

If you move the already-installed Sparks to a venue where DHCP/static IPs change to `<NEW1>`, `<NEW2>`, `<NEW3>`:

```bash
# 1. Update PAIR Demo on all 3 nodes
for h in <NEW1> <NEW2> <NEW3>; do
  ssh "$USER@$h" "bash ~/spark-pair-bundle/INSTALL-ONSITE.sh --nodes <NEW1>,<NEW2>,<NEW3>"
done

# 2. Update Shell Game on Node 1 (~30s)
cd ~/shell-game
REEF_HEAD_HOST=<NEW1> REEF_WORKER_HOST=<NEW2> REEF_WORKER2_HOST=<NEW3> ./install.sh --yes --skip-e2e
```
