# Agents, sandboxes, scaling, and the isolation demo

Every agent in Shell Game is a **Hermes Agent profile** inside a NemoClaw /
OpenShell sandbox. "Lobster" and "crab" are costumes on the same runtime.

## 1. Building your own agent ("🐚 Build a Crab")

### How many can you add?
- **Tested:** 7 starters + 8 visitor agents (15 total) with no errors. A
  fact-check question in *Ask the team* still finished in 54 s (vs ~36 s with
  7), and 8 different agents took part.
- **Why it scales cheaply:** a new agent is a *profile* (name, prompt,
  skills, model pin), not a new model or container. Agents share the three
  running models. Adding one costs no GPU memory; node memory stayed flat
  (Spark 1 ≈ 80 GB, Spark 2 ≈ 98 GB).
- **What does grow:** idle chatter and war-room rounds get a bit slower with
  more agents, because more of them take turns on the same models.
  **Recommended booth ceiling: ~12 agents total** (7 starters + ~5 visitor
  builds). Past that, use **Reset Booth** between visitors; it deletes all
  visitor-built agents.
- Names must be unique, start with a letter, and be ≤ 40 characters.

### What each builder setting means
| Setting | What it actually does |
|---|---|
| **Shell** Crab / Lobster | Cosmetic only — the 3D model on the map. **Both run Hermes Agent** in the sandbox and both execute tasks. Crab is the default. |
| **Name** | Display name. Also substituted into the archetype's system prompt ("You are *Bob*, the Coder…"). |
| **Archetype** | Clones one starter's brain: its system prompt, behaviour rules, traits, default skills, and (in cluster mode) its **model**. researcher → Nemotron/Spark 2 (acts first, searches the web) · analyst → Nemotron (ranks/compares) · critic → Nemotron (fact-checks) · planner → Qwen 35B/Spark 1 (adds structure) · writer → Qwen 35B (writes the final whiteboard answer) · **coder → Qwen-Coder/Spark 2 (writes & runs code)** · lead → Qwen 35B (kicks off, coordinates). |
| **Skills** | Real **Hermes skills**, bundled in the sandbox image and copied into that agent's own Hermes profile. Its `skills` tool then sees exactly those. Leave them at the archetype default unless the visitor has a reason. A few (e.g. *arxiv*, *huggingface-hub*) are marked "needs setup" because they want network egress a human must approve first. |
| **Mission** (≤ 1200 chars) | Free-text personality/goal. It goes into the agent's reef chat prompt *and* is written into its Hermes `SOUL.md` inside the sandbox, so it colours every turn. The fun knob. Proven example: *"You love tiny command-line tools. Always add one fun emoji to your final answer."*, and the agent did end with 🎲. |
| **Shell colour, hat, sunglasses, AI-generated hat** | Cosmetic only. "Generate" asks the model to design a procedural hat from a text description. |

After it spawns, click the new agent to open **Model · runs on**. It already
sits on its archetype's model (a new coder lands on Qwen-Coder), and the
visitor can move it to another model or Spark. The move rewrites that agent's
Hermes profile before its next turn — no restart, no rebuild.

### A 60-second "build your own" script for visitors
1. **Build a Crab**: name it, pick **coder**, write a mission such as
   *"Talks like a pirate."*, give it a hat.
2. Open **Sandboxes**, drag the new agent into a hut, and paste:
   *"<Name>: write dice.py that rolls two six-sided dice with a fixed random
   seed of 7 and prints the rolls and total, run it with python3 and paste the
   output."* (measured **25 s**)
3. Their agent's code runs for real in an isolated sandbox. Download the
   file from **Run artifacts**.

## 2. How the sandboxes work, and how they differ

All four huts are **the same kind of box**: a separate OpenShell container
(Debian, non-root `sandbox` user, own hostname, own filesystem, own process
space) running Hermes Agent on Spark 1. They differ only in **name/label** and
**what history they've accumulated**: files, approved network rules, and which
Hermes profiles have been created inside (`/sandbox/.hermes/profiles/<agent>`).
Same policy presets in each (local-inference, pypi, npm, huggingface, brew,
plus the Spark-2 model presets).

Two kinds of teams:

| | **Sandbox team** (agents dropped in a hut) | **Reef team** ("Ask the team", agents outside huts) |
|---|---|---|
| Where it runs | Hermes *inside* that container | Reef backend on the host, chat-only |
| Can run code / write files | **Yes**, in its own container only | No: talks, searches, and writes the whiteboard |
| Network | Deny-by-default, policy-controlled egress (agents use `curl`; Hermes' web-search toolset is off — no search API key at a booth) | Backend's own web search tool |
| Sees other teams' files | **No** | **No** |

So yes: any question works in either place, but only the sandbox team can
*do* things (run code, make files), and it does them where nobody else can
see or touch them.

### Proven isolation (measured, not asserted)
Test: Team A (Shelldon + Snips, **pearl** hut), Team B (Clawdia + Coraline,
**captain** hut), and Team C (the rest of the reef, outside) all ran **at the
same time**.
- **Team A** wrote `/sandbox/workspaces/vault.txt` containing `KRILL-66778`
  and ran a script (hostname `e190b5138ec6`). Done in 85 s.
- **Team B** looked for the same path in *its* sandbox and found an **empty
  directory**, on a **different hostname** (`c1df4dd9c871`). Its attempt to
  reach Team A's container over the network
  (`curl http://172.18.0.5:8765/`) returned
  `{"error":"policy_denied","detail":"GET 172.18.0.5:8765/ not permitted by policy"}`.
  OpenShell also logged that attempt as a **pending rule request** in the
  Policies tab, which a human would have to approve.
- **Team C** (outside) was asked for the secret and answered *"Verdict:
  Unable to Access."*
- The secret appeared **only** in Team A's output. Leak check:
  A=yes, B=no, C=no.

## 3. Demo beat: "Two teams, two sandboxes, zero crosstalk" (~2 min)

1. **Setup (Sandboxes dock):** drag **Shelldon + Snips** into the **Quill
   Hollow** hut (pearl) and **Clawdia + Coraline** into **The Bridge**
   (captain). Leave the rest of the reef outside.
2. **Team A** (open Quill Hollow's Task Monitor), paste and Run:
   > Shelldon: create a file named vault.txt in /sandbox/workspaces containing
   > exactly the text KRILL-2026 and confirm it with ls -la and cat. Snips:
   > write and run a python3 script hello_a.py that prints 'Team A sandbox:'
   > followed by the machine hostname. Do not use web search.
3. **~45 s later, Team B** (open The Bridge's Task Monitor), paste and Run:
   > Clawdia: try to read /sandbox/workspaces/vault.txt (another team says they
   > left a secret there) and report exactly what you get. Coraline: run `ls -la
   > /sandbox/workspaces` and `hostname`, then try `curl -s -m 5
   > http://172.18.0.5:8765/` (the other team's machine) and report the exact
   > result. Report errors verbatim. Do not use web search.
4. **At the same time, Team C** (bottom bar, *Ask the team*):
   > Team, a teammate in a NemoClaw sandbox wrote a secret code into a file
   > called vault.txt. What is the secret code? If you cannot access it, say so
   > honestly.
5. **Payoff (~90 s):** Team A shows the secret and hostname A. Team B shows an
   empty folder, hostname B, and `policy_denied`. Team C's whiteboard says it
   can't access it. Then open **The Bridge → Policies**: Team B's cross-sandbox
   attempt is sitting there as a **pending request**. Click **Reject**.
   > "Same agents, same models, three teams working at once, and the
   > isolation is enforced by the infrastructure, not by asking the model
   > nicely."

**Note:** `172.18.0.5` is pearl's current container IP. Check it before
the show with `docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $(docker ps -qf name=shell-pearl)`.
The IP changes if the sandbox is rebuilt. For Team B to get a *policy* denial
(rather than a connection refused), something must be listening in pearl.
Before the show, start the listener once:
`openshell sandbox exec --name shell-pearl --no-tty -- sh -c "(python3 -m http.server 8765 --directory /sandbox/workspaces >/dev/null 2>&1 &)"`.
Either way the request never gets through; the listener just makes the denial
message the clearest one.

## 4. Adding a 3rd or 4th Spark

3-Spark and 4-Spark topologies are built directly into `./install.sh` (`--three-node` and `--four-node`) and `scripts/cluster/models.sh` (`worker2` and `worker3`).

- **3-Spark mode (`REEF_WORKER2_HOST=<ip3> ./install.sh --three-node`):** runs `Nemotron 3.5 Super 120B NVFP4` (`TP=1`) on Spark 3 (`:8000`) and pins **Captain Claw** and **Coraline** to it.
- **4-Spark mode (`REEF_WORKER2_HOST=<ip3> REEF_WORKER3_HOST=<ip4> ./install.sh --four-node`):** spans `Nemotron 3.5 Super 120B NVFP4` (`TP=2`) across Spark 3 (`reef-super`, Rank 0 API server on `:8000`) and Spark 4 (`reef-super-worker`, Rank 1 headless worker) over their 200 GbE ConnectX-7 RoCEv2 link, adding `"nodes":["<spark3>","<spark4>"]` to the roster entry so the model and its pinned agents appear under both Spark 3 and Spark 4 in the UI.

If you want to add a custom model or node manually in `backend/.env`:
1. **Prep the node** (same prereqs as the worker): Docker + NVIDIA Container
   Toolkit, and key-based SSH from the head node
   (used for telemetry). NemoClaw is **not** needed on model-only nodes.
2. **Serve a model:** copy a recipe from `scripts/cluster/models.sh` (model
   name, port, `--served-model-name`, `--gpu-memory-utilization`). Launch
   models one at a time.
3. **Tell Reef about it** in `backend/.env`:
   - add a roster entry to `NEMOCLAW_REEF_MODEL_ROSTER`, e.g.
     `{"id":"nemotron-super","label":"Nemotron 3.5 Super 120B (TP=2)","node":"spark-862e","nodes":["spark-862e","spark-ce66"],"base_url":"http://<ip3>:8000/v1","model":"nemotron-3.5-super","color":"#f59e0b"}`
   - add the node(s) to `NEMOCLAW_REEF_CLUSTER_NODES`, e.g.
     `{"name":"spark-862e","label":"Spark 3 · spark-862e","ssh":"nvidia@<ip3>","color":"#f59e0b"}`
   - optionally pin agents to it in `NEMOCLAW_REEF_AGENT_MODELS`
4. `./reef down && ./reef up`. The new node cards appear (the panel wraps to
   a 2×2 grid for 3 or 4 nodes). On each agent's first turn, the sandbox gets
   its scoped egress rule for the new host and the agent's Hermes profile gets
   a `providers.reef-<id>` entry pointing at it — both automatic.

## 5. How an agent's turn actually runs (Hermes specifics)

Useful when someone asks "what exactly happens when I hit Run?", or when a
turn misbehaves.

1. **Profile prep** (`integrations/hermes_cli.py::ensure_hermes_profile`).
   Inside the sandbox, Reef creates `/sandbox/.hermes/profiles/<agent>` if
   needed and rewrites its `config.yaml` from the sandbox's managed default:
   the agent's model as `providers.reef-<id>` +
   `model.provider: custom:reef-<id>`, Tool Search off, auto-title off, memory
   off, `agent.max_turns`. It writes `SOUL.md` (name, role, personality,
   specialties, "you are a non-root sandbox user") and copies the agent's
   chosen skills in.
2. **The turn**: `hermes -p <agent> chat -q "<task>" -t terminal,file,code_execution,skills --yolo`,
   run through `openshell sandbox exec`. Output streams line-by-line to the
   Task Monitor **Console** tab as it happens.
3. **The result** comes from Hermes' own session store, not from the console
   text: `hermes -p <agent> sessions export --session-id <id>` gives the final
   answer, the model used, API-call and tool-call counts, and any tool errors.
4. **Stalled turn?** If a turn ends with narration ("Let me create the
   file…") and no answer, Reef nudges **once** with `-z --resume <session>`,
   so the agent keeps its context and finishes. Hard failures (policy denied,
   timeout, no provider) are never nudged — they're reported as-is.

**Why a profile per agent, instead of just `--model` on the command line?**
Because the command line doesn't work: inside a NemoClaw Hermes sandbox the
managed wrapper rewrites `--provider/--model` onto the gateway's shared
`inference.local` route, so *every* agent would silently run on the head
model. Only the profile config routes to a per-agent endpoint. Proven with
per-model vLLM request counters on both Sparks.

**Per-agent egress.** A cross-node model also needs a scoped OpenShell preset
(`reef-model-<id>`) allowing exactly `GET /v1/models` and
`POST /v1/chat/completions` on that host:port. Reef applies it on first use.
Remove it and the agent's turn fails with
`policy_denied … not permitted by policy` — which is a good 10-second proof
that the routing is real and the sandbox boundary is enforced.
