"""Live smoke of hermes_cli against an existing Hermes sandbox (no backend)."""
import asyncio
import json
import sys
from types import SimpleNamespace

sys.path.insert(0, "backend/src")
from nemoclaw_reef.cluster import roster  # noqa: E402
from nemoclaw_reef.integrations.hermes_cli import run_agent_turn  # noqa: E402

SBX = sys.argv[1]
AGENT = sys.argv[2] if len(sys.argv) > 2 else "Snips"
TASK = sys.argv[3] if len(sys.argv) > 3 else (
    "Write fib.py that prints the first 15 Fibonacci numbers comma-separated, "
    "run it with python3, and paste the output."
)


async def main() -> None:
    agent = SimpleNamespace(name=AGENT, claw_id=f"{AGENT.lower()}-smoke", role="coder",
                            personality="Practical, fast.", tools=["code_execution"],
                            hermes_skills=["test-driven-development"])
    print("roster entry:", roster.entry_for_agent(AGENT))

    async def chunk(stream, line):
        print(f"  [{stream}] {line[:140]}")

    async def prog(phase, msg):
        print(f"PROGRESS {phase}: {msg}")

    r = await run_agent_turn(agent, TASK, sandbox_name=SBX,
                             working_dir=f"/sandbox/runs/smoke/{agent.claw_id}",
                             on_chunk=chunk, on_progress=prog)
    slim = {k: r.get(k) for k in ("success", "output", "session_id", "execution_mode", "model_ref", "failure_kind")}
    slim["diag"] = {k: (r.get("diagnostics") or {}).get(k) for k in ("model", "api_calls", "tool_calls", "tools_used", "nudged")}
    slim["profile"] = {k: (r.get("profile") or {}).get(k) for k in ("success", "base_url", "skills_ready", "skills_missing")}
    print("RESULT", json.dumps(slim, indent=1))


asyncio.run(main())
