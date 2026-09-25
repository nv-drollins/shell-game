# Two-Spark cluster mode

Every reef agent can be pinned to its own model, served on either DGX Spark.
The pin covers the agent's reef chat **and** its Hermes turns inside the
NemoClaw sandbox. The sandboxes still run on the head node; only inference
goes across the network.

```text
Spark 1 (head)                                 Spark 2 (worker)
  reef backend :8001 / UI :4454                  reef-nemotron  :8000  Nemotron 3.5 Lightning 30B NVFP4 (+DSpark spec-decode)
  4 NemoClaw Hermes sandboxes ─ scoped egress ─► reef-coder     :8010  Qwen3-Coder 30B-A3B FP8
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
  2. writes the model into the agent's **Hermes profile** inside the sandbox
     (`/sandbox/.hermes/profiles/<agent>/config.yaml`) as
     `providers.reef-<id>` plus `model.provider: custom:reef-<id>`, with
     `extra_body.chat_template_kwargs` for thinking-off.

  Step 2 is what actually routes the traffic. Passing `--provider/--model` on
  the `hermes` command line does **not** work inside a managed NemoClaw
  sandbox: the wrapper rewrites it onto the gateway's shared
  `inference.local` route, so every agent would run on the head model.
  Verified with per-model vLLM `request_success_total` counters on both
  Sparks, and by removing the egress preset (the turn then fails
  `policy_denied`).
- To reassign an agent live, click it (or its chip in the cluster panel), then
  go to **Model · runs on**. The API equivalent is
  `POST /cluster/assign {agent, model_id}`.
- `GET /cluster/telemetry` returns per-node GPU%, temperature, power and memory
  (via SSH `nvidia-smi` + `free`), plus per-model vLLM running/waiting requests.
  The UI polls it every 1.5s.

## Version pin

Keep **nemoclaw v0.0.124** — it ships the Hermes Agent 0.20.6 sandbox image
(`ghcr.io/nvidia/nemoclaw/hermes-sandbox`) this demo is tested against, and
the `hermes-cli-adapter-v1` contract its wrapper uses. Later NemoClaw
releases are untested here; if you move the pin, re-check that (a) a profile
with `model.provider: custom:<name>` still reaches that provider's base URL,
and (b) `hermes -z --resume <session>` still resumes (Reef's stalled-turn
nudge depends on it).
