# Multi-Spark cluster mode (2, 3, or 4 DGX Sparks)

Every reef agent can be pinned to its own model, served on any DGX Spark in the
cluster. The pin covers the agent's reef chat **and** its Hermes turns inside
the NemoClaw sandbox. The sandboxes still run on the head node; only inference
goes across the network.

```text
Spark 1 (head)                                 Spark 2 (worker 1)
  reef backend :8001 / UI :4454                  reef-nemotron  :8000  Nemotron 3.5 Lightning 30B NVFP4 (+DSpark spec-decode)
  4 NemoClaw Hermes sandboxes ─ scoped egress ─► reef-coder     :8010  Qwen3-Coder 30B-A3B FP8
  reef-vllm :8000 Qwen3.6 35B-A3B NVFP4 ◄── inference.local (gateway route)

Spark 3 (worker 2, 3/4-Spark mode)             Spark 4 (worker 3, 4-Spark TP=2 mode)
  reef-super :8000                               reef-super-worker (headless)
  Nemotron 3.5 Super 120B NVFP4 (+MTP)   ◄─RoCE─► Nemotron 3.5 Super 120B NVFP4 (+MTP)
  (TP=1 on 3 Sparks, or TP=2 Rank 0)             (TP=2 Rank 1 over 200 GbE CX7)
```

Default roster:
- **2-Spark mode (`--two-node`):** Clawdia, Shelldon & Coraline → Nemotron Lightning (Spark 2). Snips → Qwen3-Coder (Spark 2). Reefus, Pearl & Captain Claw → Qwen3.6 35B (Spark 1).
- **3-Spark mode (`--three-node`):** Moves **Captain Claw** (lead) and **Coraline** (critic) onto **Nemotron 3.5 Super 120B** (`TP=1`) on Spark 3.
- **4-Spark mode (`--four-node`):** Spans **Nemotron 3.5 Super 120B (`TP=2`)** across **Spark 3 (Rank 0 API head)** and **Spark 4 (Rank 1 headless worker)** over their direct 200 GbE ConnectX-7 RoCEv2 link (`~41.5 GB` weights per node), with the model card and pinned agents (`Captain Claw` & `Coraline`) displayed on both Spark 3 and Spark 4 in the live cluster panel.

## Bring-up

Use the installer from the repo root; it does all of this (see README):

```bash
./install.sh            # asks for the worker address(es); no sudo, no hardcoded IPs
```

Under the hood:
1. `scripts/cluster/models.sh worker` runs on Spark 2 over SSH (Nemotron :8000, then Qwen3-Coder :8010).
2. In 4-Spark mode, `scripts/cluster/models.sh worker3` starts `reef-super-worker` (`--tensor-parallel-size 2 --nnodes 2 --node-rank 1 --headless`) on Spark 4, auto-detecting the 200 GbE CX7 RoCEv2 link (`enp1s0f*` / `rocep1s0f*`) shared with Spark 3.
3. In 3- or 4-Spark mode, `scripts/cluster/models.sh worker2` starts `reef-super` on Spark 3 (:8000, `TP=1` or `TP=2 --node-rank 0`).
4. `scripts/cluster/models.sh head` runs on Spark 1 (Qwen3.6 :8000).
5. `backend/.env` is generated with the roster, pins, and nodes (including `"nodes":["<spark3>","<spark4>"]` for multi-node spanned models), and `./reef up` creates the sandboxes and starts the app.

All model containers use `--restart unless-stopped` and run offline after the first download.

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
