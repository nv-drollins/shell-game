# Shell Game — demo script (two-Spark cluster, Hermes agents)

A 5–8 minute walkthrough (timings measured live below). Each beat shows one real capability. Nothing here is
simulated: agents are Hermes Agent runtimes inside NemoClaw/OpenShell sandboxes,
code actually executes, network denials are enforced by OpenShell, and the
GPU bars are live `nvidia-smi` from both Sparks.

## How it works (the 30-second explanation)

- **The crabs are agent profiles** (Clawdia = researcher, Shelldon = analyst,
  Coraline = critic, Reefus = planner, Pearl = writer, Snips = coder,
  Captain Claw = lead). They aren't tied to a sandbox.
- **The four huts are real sandboxes** (`shell-clawdia/-captain/-pearl/-snips`).
  Each one is an isolated Debian container on Spark 1 running **Hermes
  Agent**, with its own filesystem and network policy. Drop agents into a hut
  to form a team. Each agent is its own **Hermes profile** in that sandbox,
  and the team takes turns as a relay where each agent sees its teammates'
  output.
- **Each agent runs on its own model on either Spark** (cluster panel, top
  right; ring colour on the map). The model lives in that agent's Hermes
  profile, so the pin is real, not cosmetic:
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

> **Run the UI on a laptop, not on the head Spark.** The head's GB10 is busy
> serving Qwen3.6 (~95% during tasks), and a browser on the same box makes the
> WebGL reef stutter. On any laptop on the same network, open
> `http://<head-address>:4454` — it's smooth there, and you can leave a
> terminal on the Spark for `./reef status`.

## Before visitors (2 min)

1. `./reef status`. vllm, backend and frontend should be UP, and all 4
   sandboxes live.
2. Open `http://<head-address>:4454` **from a separate laptop** (see below)
   and click **Demo Ready**. Every check should be green — including
   **Hermes Agent runtime**, which verifies all four reef sandboxes really are
   Hermes sandboxes.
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
   onto one hut. That's three Hermes profiles on three different models across
   two Sparks, all in one sandbox.
2. Open the hut (Task Monitor) and paste:
   > Clawdia: list 3 facts about the Fibonacci sequence. Snips: write fib.py
   > that prints the first 15 Fibonacci numbers, run it with python3, and show
   > the output. Captain Claw: summarise the team's result in 2 lines.
3. **Run**, then point at the cluster panel:
   > "Clawdia's thinking on Nemotron, Spark 2 is at 95%... now Snips is
   > writing code on Qwen-Coder, still Spark 2... and Captain Claw wraps up
   > on Spark 1. Watch the load move."
4. When it finishes (~1.5–3 min), open **Run artifacts**. `fib.py` is a real file
   in the sandbox and really ran.

Faster alternative: the **Build Web App** quick start. The team writes
`index.html`, and you open it with **Preview**.

### Beat 3: Hot-swap a model live (30 s)
Click **Snips**, then under **Model · runs on** pick **Nemotron**. The chip moves
rows and the ring changes colour.
> "Model choice is per-agent and live. Reef rewrites that agent's Hermes
> profile, so the next turn runs on the new model — no restart, no rebuild."

Swap it back to Qwen-Coder afterwards.

### Beat 4: Safety, deny → approve (1–2 min)
1. In the Task Monitor, **Quick starts → Policy Walk → Run**. The agent tries
   to `curl` an NVIDIA site that isn't in its policy.
2. OpenShell blocks it, and the agent reports the error honestly (Hermes'
   terminal tool shows the real `curl` failure / `policy_denied`).
3. Open **Policies**. The blocked host appears as a proposed rule.
   **Approve** it.
4. **Retry last**. The same command now returns `HTTP 200`.
> "The agent can't grant itself network access. A human approves the
> minimal rule, and it's enforced at the sandbox boundary."

(Needs booth internet. Each run picks a fresh URL, so it stays repeatable.)

### Beat 4½: Two teams, two sandboxes, zero crosstalk (~2 min)
Three teams run at once and can't see each other's files or reach each other's network. Full script, prompts and pre-show check: [agents-and-sandboxes.md §3](agents-and-sandboxes.md#3-demo-beat-two-teams-two-sandboxes-zero-crosstalk-2-min).

### Beat 5: Let the visitor drive (open-ended)
- **Build a Crab** (settings explained in [agents-and-sandboxes.md](agents-and-sandboxes.md)): the visitor designs an agent (name, archetype, Hermes
  skills, mission, hat) and it spawns into the reef as its own Hermes profile.
  Then pick its model in the detail card.
- **Squads** (sandbox dock) deploy a preset team plus its policies in one
  click. **Code Squad** puts Snips and Shelldon together, both on Spark 2.
- Or just type a question into **Ask the team** at the bottom. Free
  lobsters gather in the war room and Pearl writes the answer to the
  whiteboard.

## Rehearsal timings (measured live on the two Sparks)

| Beat | Measured | Notes |
|---|---|---|
| 1. The reef | ~30 s | talk track only |
| 2. Cross-Spark team (Fibonacci) | **83 s** (earlier runs 174–176 s) | Spark 2 peaks 95% for Clawdia/Snips, then Spark 1 peaks 96% for Captain Claw |
| 3. Model hot-swap | instant | click-bound, ~15 s with narration |
| 4a. Policy Walk (deny) | **24–30 s** | agent reports `HTTP/1.1 403 Forbidden … CONNECT tunnel failed` |
| 4b. Approve + Retry last | **~5 s approve + 20–32 s run** | same command now returns `HTTP/1.1 200 OK` |
| 5. Ask the team | **24–45 s** per question | war-room chat, then Pearl writes the whiteboard |

**Total:** about **5 minutes** of machine time. Budget **7–8 minutes** with talk.

Beat 4 needs nothing on your side as long as the Sparks themselves reach the
internet. The sandbox egress is closed by design; the Approve click is what
opens it. That is the demo.

### Tips from the rehearsal
- Run **one sandbox task at a time**. Reef queues concurrent team runs
  (`SANDBOX_MAX_CONCURRENT_RUNS`, set to 2 here). A second run
  started mid-demo waits, and then looks slow.
- When you want real code, say **"run it with python3 and paste the
  output"**. Snips reliably does it, and the file shows up under Run
  artifacts.
- **Ask the team** (bottom bar) uses every free lobster, so it's the fastest
  way to light up all seven agents at once. **Sandbox tasks** use only the
  team you dropped into the hut, so they're the way to show a specific
  cross-Spark lineup.

## Question bank

### A. "Ask the team" (bottom bar, 25–95 s, every free lobster joins)
Each style brings different agents forward. Measured speaking order in
brackets.

1. **Fact-check** *(fastest, 36 s)*: "Is it true that goldfish only have a
   3-second memory? Fact-check it."
   → Captain Claw kicks off, Clawdia and Coraline research in parallel,
   Coraline delivers the verdict, and Pearl writes **Verdict: FALSE**.
2. **Checklist** *(24 s)*: "What are the three most important things to
   check before buying a used electric car? Short checklist."
   → Clawdia and Coraline, then Shelldon, then Pearl. Cites real sources
   (Recurrent, Pod Point).
3. **Compare & recommend** *(45 s)*: "Compare the Raspberry Pi 5 and the
   NVIDIA Jetson Orin Nano for a hobby robot. Which should I buy and why?"
   → Shelldon ranks, Reefus structures, Pearl recommends.
4. **Plan** *(95 s, all 7 agents)*: "Plan a 3-day first-time trip to
   Amsterdam for IBC week. Keep it practical."
   → Reefus and Captain Claw drive the structure. This is the busiest
   war room; use it when you want the whole reef moving.

### B. Sandbox team tasks (drop the team in a hut, paste, Run)
Each uses a different lineup, so different Sparks and models light up.

| # | Team (models) | Task to paste | Measured | What visitors see |
|---|---|---|---|---|
| B1 | Clawdia 🔵 · Snips 🩷 · Captain Claw 🟢 | *Beat 2 Fibonacci task* | 83–176 s | load hops Spark 2 → Spark 1, `fib.py` artifact |
| B2 | Snips 🩷 · Coraline 🔵 · Pearl 🟢 | "Snips: write wordfreq.py that prints the 5 most common words in a short paragraph embedded in the script (ignore case and punctuation), run it with python3 and paste the output. Coraline: read Snips's wordfreq.py and point out one real edge case it mishandles. Do not rewrite it. Pearl: write a 3-line README.md for the script." | 115 s | code → **peer review** → docs. Coraline finds the apostrophe/contraction bug, and Pearl's README mentions it |
| B3 | Reefus 🟢 · Snips 🩷 · Coraline 🔵 | "Reefus: plan a one-page 'Meet the Reef' web page in 3 bullet points. Snips: build it as index.html in your working directory (self-contained, inline CSS, under 30 KB, no server, no web search). Coraline: open Snips's index.html, check it against Reefus's plan and list anything missing." | 190 s | plan → build → QA. Open `index.html` via **Preview** |
| B4 | Shelldon 🔵 · Reefus 🟢 · Captain Claw 🟢 | "Shelldon: inspect this sandbox with read-only commands (uname -a, nproc, free -m, df -h /sandbox, python3 --version) and report the numbers in a small table. Reefus: based on those numbers, propose a 3-step plan for what workloads this sandbox is and is not suited for. Captain Claw: give a 2-sentence verdict. Do not use web search." | 225 s | agents **introspect their own sandbox** (ARM64, 20 cores). Good for "is this real?" skeptics |
| B5 | Snips 🩷 alone | "Snips: write primes.py that prints all prime numbers below 60, run it with python3 and paste the output." | 55 s | fastest real-code proof |

Tip: for a visitor who asks "can it do X?", adapt **B2's pattern**. One agent
builds, one checks, one writes it up. Name each agent in the task so the
relay has a clear order.

## Between visitors
- Header **Reset**: clears the session (runs, chat, teams). Files and
  policies stay.
- **Reset Booth** (sandbox dock): also wipes workspace files and
  visitor-built lobsters. Tick *factory-reset policies* only when the next
  visitor should see the deny → approve story from scratch. That rebuilds the
  sandboxes and takes a few minutes each.

## Operator talking points / FAQ
- *"Is the code really running?"* Yes, as a non-root `sandbox` user in
  Debian 13 inside OpenShell. The Task Monitor **Console** tab streams Hermes'
  real tool calls as they happen (`write_file`, `$ python3 …`), and **Run
  artifacts** downloads the file it made.
- *"What is Hermes?"* Hermes Agent, the open-source agent from Nous Research.
  NemoClaw ships a sandbox image for it, so each of our agents is a Hermes
  profile — its own identity, skills and model — inside the isolated box.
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
| An agent answers but never ran code | That sandbox isn't Ready: `openshell sandbox list`, then `./reef up`. |
| Demo Ready says **Sandbox is not running Hermes Agent** | A same-named OpenClaw sandbox is in the way. `./reef up` replaces it; otherwise `nemoclaw <name> destroy --yes` then `./reef up`. |
| Reef chatter went silent | `./reef down && ./reef up` (models stay up). |
| Anything else | `./reef status`, then **Demo Ready** in the header. |
