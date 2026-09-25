# Booth Runbook

Operating Shell Game at a physical venue. Do the README install first —
this page only covers what's different about a booth.

## Before the venue

- Budget ~30–45 minutes for a first-time bring-up (most of it is downloads:
  CLIs, sandbox images, and the model).
- Venue firewalls are the #1 failure mode. On the venue network, run
  `./reef check` — it verifies every install channel
  (npm/PyPI/ghcr/nvidia.com), docker, and the model endpoint. Sort out any
  UNREACHABLE line before anything else (`HTTPS_PROXY=...` or an allowlist).
- Visitors' browsers reach the UI at `http://<station-ip>:4454`, so the
  station must be reachable from the booth LAN/VPN. **Drive the demo from a
  separate laptop**, not from a browser on the head Spark: its GB10 is busy
  serving the model and the WebGL reef stutters there. Ports used: model `:8000`
  (local vLLM only) · backend `:8001` · frontend `:4454` · OpenShell gateway
  `:8080` (internal — sandbox egress control; nothing to configure).

## Daily start

```bash
cd ~/shell-game && git pull --ff-only
./reef up
./reef status        # everything UP, 4 Hermes sandboxes live
```

Then click **Demo Ready** in the UI header: the **Hermes Agent runtime**
check confirms all four reef sandboxes really are Hermes sandboxes.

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
- A sandbox's Hermes state (profiles, sessions, skills) lives at
  `/sandbox/.hermes` inside it; **Reset Booth** clears workspaces, not that.
- If ambient reef chatter goes silent, restart the app tiers with
  `./reef down && ./reef up` (backend + frontend; the model server stays
  up — don't touch it).
- Multi-GPU stations: serve the model from the big GPU with
  `CUDA_VISIBLE_DEVICES=<index> ./reef vllm`; the display GPU stays free for
  the UI.
- End of day: `./reef down --all`.
