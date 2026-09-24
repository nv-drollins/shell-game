# Two-Spark cluster mode

Every reef agent can be pinned to its own model, served on either DGX Spark.
The pin covers the agent's reef chat **and** its OpenClaw turns inside the
NemoClaw sandbox. The sandboxes still run on the head node; only inference
goes across the network.

```text
Spark 1 (head)                                 Spark 2 (worker)
  reef backend :8001 / UI :4454                  reef-nemotron  :8000  Nemotron 3.5 Lightning 30B NVFP4 (+DSpark spec-decode)
  4 NemoClaw sandboxes ──── scoped egress ─────► reef-coder     :8010  Qwen3-Coder 30B-A3B FP8
  reef-vllm :8000 Qwen3.6 35B-A3B NVFP4 ◄── inference.local (gateway route)
```

Default roster: researcher, analyst and critic → Nemotron (Spark 2). Coder →
Qwen3-Coder (Spark 2). Planner, writer and lead → Qwen3.6 (Spark 1).

## Bring-up

Use the installer from the repo root; it does all of this (see README):

```bash
./install.sh            # asks for the worker address; no sudo, no hardcoded IPs
```

Under the hood: `scripts/cluster/models.sh worker` runs on the worker over SSH
(Nemotron :8000, then Qwen3-Coder :8010), `scripts/cluster/models.sh head` runs
on the head (Qwen3.6 :8000), `backend/.env` is generated with the roster, pins
and nodes, and `./reef up` creates the sandboxes and starts the app.

All three model containers use `--restart unless-stopped` and run offline
after the first download.

## How it works

- `NEMOCLAW_REEF_MODEL_ROSTER` lists models. `"sandbox":"inference"` means
  "use the gateway route". Any other entry is called directly from the
  sandbox.
- On an agent's first turn in a sandbox, Reef (`backend/src/nemoclaw_reef/cluster.py`):
  1. applies a scoped custom egress preset `reef-model-<id>`, which allows
     only `GET /v1/models` and `POST /v1/chat/completions` on that host:port
     (`nemoclaw policy-add --from-file … --trusted-private-host`);
  2. registers the model as an OpenClaw provider (`reef-<id>`) in the
     sandbox's `openclaw.json`;
  3. pins the agent's OpenClaw profile to `reef-<id>/<model>`.
- To reassign an agent live, click it (or its chip in the cluster panel), then
  go to **Model · runs on**. The API equivalent is
  `POST /cluster/assign {agent, model_id}`.
- `GET /cluster/telemetry` returns per-node GPU%, temperature, power and memory
  (via SSH `nvidia-smi` + `free`), plus per-model vLLM running/waiting requests.
  The UI polls it every 1.5s.

## Version pin

Keep **nemoclaw v0.0.124** (in-sandbox OpenClaw 2026.7.1). v0.0.129 ships
OpenClaw 2026.9.1, which moved `agents.list` → `agents.entries` and disables
gateway config reload. Reef's per-run agent creation then fails with "unknown
agent id" / "config is invalid".
