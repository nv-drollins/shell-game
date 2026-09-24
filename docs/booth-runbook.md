# Booth Runbook

Operating NemoClaw Reef at a physical venue. Do the README Quickstart first —
this page only covers what's different about a booth.

## Before the venue

- Budget ~30–45 minutes for a first-time bring-up (most of it is downloads:
  CLIs, sandbox images, and the model).
- Venue firewalls are the #1 failure mode. On the venue network, run
  `./reef check` — it verifies every install channel
  (npm/PyPI/ghcr/nvidia.com), docker, and the model endpoint. Sort out any
  UNREACHABLE line before anything else (`HTTPS_PROXY=...` or an allowlist).
- Visitors' browsers reach the UI at `http://<station-ip>:4454`, so the
  station must be reachable from the booth LAN/VPN. Ports used: model `:8000`
  (local vLLM only) · backend `:8001` · frontend `:4454` · OpenShell gateway
  `:8080` (internal — sandbox egress control; nothing to configure).

## Daily start

```bash
cd Lobster-Agents && git pull --ff-only
# (local-model stations only) CUDA_VISIBLE_DEVICES=<gpu> ./reef vllm
./reef up
./reef status        # everything UP, sandboxes live
```

## Between visitors

Click **Reset Booth** in the sandbox dock: cancels runs, wipes workspace
files, deletes visitor-built agents, clears pending rule requests, and
restores the starter roster. Tick **"Also factory-reset sandbox policies"**
when you want the next visitor to see the full deny → approve story from
scratch — it rebuilds each sandbox in the background (minutes), erasing
approved/rejected rule history so endpoints re-surface as fresh pending
requests.

## Booth-specific notes

- `docker ps` may show sandbox containers as "unhealthy" — cosmetic; they are
  Ready and work.
- If ambient reef chatter goes silent, restart the app tiers with
  `./reef down && ./reef up` (backend + frontend; the model server stays
  up — don't touch it).
- Multi-GPU stations: serve the model from the big GPU with
  `CUDA_VISIBLE_DEVICES=<index> ./reef vllm`; the display GPU stays free for
  the UI.
- End of day: `./reef down --all`.
