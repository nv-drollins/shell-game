# NemoClaw Reef — demo script (two-Spark cluster)

A 5–7 minute walkthrough. Each beat shows one real capability. Nothing here is
simulated: agents are OpenClaw runtimes inside NemoClaw/OpenShell sandboxes,
code actually executes, network denials are enforced by OpenShell, and the
GPU bars are live `nvidia-smi` from both Sparks.

## How it works (the 30-second explanation)

- **Lobsters are agent profiles** (Clawdia = researcher, Shelldon = analyst,
  Coraline = critic, Reefus = planner, Pearl = writer, Snips = coder,
  Captain Claw = lead). They aren't tied to a sandbox.
- **The four huts are real sandboxes** (`nemoclaw-clawdia/-captain/-pearl/-snips`).
  Each one is an isolated Debian container on Spark 1 with its own
  filesystem and network policy. Drop lobsters into a hut to form a team.
  That team runs as real OpenClaw agents inside it, taking turns as a relay
  where each agent sees its teammates' output.
- **Each lobster runs on its own model on either Spark** (cluster panel, top
  right; ring colour on the map):
  - 🟢 Qwen3.6 35B on Spark 1: Reefus, Pearl, Captain Claw
  - 🔵 Nemotron 3.5 Lightning on Spark 2: Clawdia, Shelldon, Coraline
  - 🩷 Qwen3-Coder 30B on Spark 2: Snips

  The sandbox stays on Spark 1. Only inference crosses to Spark 2, through a
  narrow egress rule that allows just that model endpoint.
- **Policies are the safety story.** Sandboxes deny outbound traffic by
  default. A blocked request is recorded and turned into a proposed rule, and a
  human approves or rejects it.
- **Idle chatter:** between tasks, lobsters wander and chat on their own
  models. That's ambient life, not the demo itself.

## Before visitors (2 min)

1. `./reef status`. vllm, backend and frontend should be UP, and all 4
   sandboxes live.
2. Open `http://192.168.1.124:4454` and click **Demo Ready**. It runs the
   readiness checks. `Hermes command not configured` is the only expected
   warning.
3. The cluster panel should show both Sparks with temperature and power
   readings (not "offline") and every model row reading `idle`.
4. Optional: run **Relay Check** once as a warm-up so the first visitor
   doesn't wait on a cold cache.

## The script

### Beat 1: The reef (30 s)
> "Every lobster is an AI agent. The huts are real, isolated NemoClaw
> sandboxes. And look top right: this demo spans two DGX Sparks. Each agent is
> pinned to its own specialist model."

Click a lobster's chip in the cluster panel. The detail card shows its
role, its skills, and **Model · runs on**.

### Beat 2: A cross-Spark team builds something real (2–3 min) ★ the money shot
1. **Sandboxes → Open**. Drag **Clawdia**, **Snips** and **Captain Claw**
   onto one hut. That's three agents on three different models across two
   Sparks.
2. Open the hut (Task Monitor) and paste:
   > Clawdia: list 3 facts about the Fibonacci sequence. Snips: write fib.py
   > that prints the first 15 Fibonacci numbers, run it with python3, and show
   > the output. Captain Claw: summarise the team's result in 2 lines.
3. **Run**, then point at the cluster panel:
   > "Clawdia's thinking on Nemotron, Spark 2 is at 95%... now Snips is
   > writing code on Qwen-Coder, still Spark 2... and Captain Claw wraps up
   > on Spark 1. Watch the load move."
4. When it finishes (~3 min), open **Run artifacts**. `fib.py` is a real file
   in the sandbox and really ran.

Faster alternative: the **Build Web App** quick start. The team writes
`index.html`, and you open it with **Preview**.

### Beat 3: Hot-swap a model live (30 s)
Click **Snips**, then under **Model · runs on** pick **Nemotron**. The chip moves
rows and the ring changes colour.
> "Model choice is per-agent and live. The next turn runs on the new model,
> no restart."

Swap it back to Qwen-Coder afterwards.

### Beat 4: Safety, deny → approve (1–2 min)
1. In the Task Monitor, **Quick starts → Policy Walk → Run**. The agent tries
   to `curl` an NVIDIA site that isn't in its policy.
2. OpenShell blocks it, and the agent reports the error honestly.
3. Open **Policies**. The blocked host appears as a proposed rule.
   **Approve** it.
4. **Retry last**. The same command now returns `HTTP 200`.
> "The agent can't grant itself network access. A human approves the
> minimal rule, and it's enforced at the sandbox boundary."

(Needs booth internet. Each run picks a fresh URL, so it stays repeatable.)

### Beat 5: Let the visitor drive (open-ended)
- **Build a Claw**: the visitor designs a lobster (name, archetype, skills,
  mission, hat) and it spawns into the reef. Then pick its model in the
  detail card.
- **Squads** (sandbox dock) deploy a preset team plus its policies in one
  click. **Code Squad** puts Snips and Shelldon together, both on Spark 2.
- Or just type a question into **Ask the team** at the bottom. Free
  lobsters gather in the war room and Pearl writes the answer to the
  whiteboard.

## Between visitors
- Header **Reset**: clears the session (runs, chat, teams). Files and
  policies stay.
- **Reset Booth** (sandbox dock): also wipes workspace files and
  visitor-built lobsters. Tick *factory-reset policies* only when the next
  visitor should see the deny → approve story from scratch. That rebuilds the
  sandboxes and takes a few minutes each.

## Operator talking points / FAQ
- *"Is the code really running?"* Yes, as a non-root `sandbox` user in
  Debian 13 inside OpenShell. The Task Monitor **Console** tab streams the
  real `openclaw` output.
- *"Why is Spark 2 memory at ~80%?"* Two resident 30B-class models, each with
  its KV cache reserved up front. That's static, not a leak.
- *"How do sandboxes reach Spark 2 safely?"* A custom OpenShell preset
  `reef-model-<id>` allows exactly `GET /v1/models` and
  `POST /v1/chat/completions` on that host:port. `nemoclaw <sbx> policy-list`
  shows it.
- *"What's the speculative-decoding thing?"* Nemotron 3.5 Lightning runs with
  its 6-layer DSpark drafter, which proposes 3 tokens per step that the 30B
  model verifies.

## If something looks wrong
| Symptom | Fix |
|---|---|
| Cluster card says `offline` | That node's SSH or telemetry isn't answering. The models may still be fine: `curl <node>:8000/v1/models`. |
| A model row says `down` | `ssh <node> docker ps`. Containers auto-restart. Check `docker logs reef-nemotron`/`reef-coder`/`reef-vllm`. |
| Lobster answers but never ran code | That sandbox isn't Ready: `openshell sandbox list`, then `./reef up`. |
| Reef chatter went silent | `./reef down && ./reef up` (models stay up). |
| Anything else | `./reef status`, then **Demo Ready** in the header. |
