"""Hermes Agent runtime inside NemoClaw/OpenShell sandboxes.

Every reef agent is a **Hermes profile** inside the sandbox it is assigned to
(``hermes -p <profile>``). The profile carries the agent's identity
(``SOUL.md``), its skills, and — most importantly — its model: a per-profile
``providers`` entry plus ``model.provider: custom:<provider>``.

Why a profile per agent (proven on the Sparks, NemoClaw v0.0.124 / Hermes
0.20.6): inside a NemoClaw Hermes sandbox, ``hermes --provider X --model Y``
on the command line is rewritten by NemoClaw's wrapper and ends up on the
gateway's managed ``inference.local`` route (the head model) no matter which
provider was named. Only a profile whose *config* selects
``custom:<provider>`` sends its requests to that provider's own base URL —
verified with vLLM request counters on both Sparks and by removing the
scoped egress preset (the turn then fails with ``policy_denied``).

A turn runs ``hermes -p <profile> chat -q <message>`` so tool progress
streams live to the Task Monitor console. The final answer, token counts and
tool-call counts are then read from Hermes' own session store
(``hermes sessions export``) instead of scraping the terminal UI.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import shutil
from typing import Any, Awaitable, Callable

from .process import terminate_process as _terminate
from ..config import settings

logger = logging.getLogger(__name__)

DEFAULT_SANDBOX_WORKDIR = settings.sandbox_workspaces_dir
DEFAULT_RUNS_WORKDIR = settings.sandbox_runs_dir

_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SESSION_RE = re.compile(r"\b(\d{8}_\d{6}_[0-9a-f]{6})\b")
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\a]*(?:\a|\x1b\\)")
_RESULT_MARK = "==REEF_HERMES_RESULT=="
_PROFILE_MARK = "==REEF_HERMES_PROFILE=="

# Runs inside the sandbox (python3 there is Hermes' venv, which has PyYAML).
# Rebuilds the profile's config.yaml from the sandbox's managed default
# config every time, so a model hot-swap or a skill change takes effect on the
# next turn and nothing drifts. Shipped base64-encoded because `openshell
# sandbox exec` rejects arguments that contain newlines.
_ENSURE_PROFILE_PY = r'''
import base64, json, os, shutil, subprocess, sys
import yaml

a = json.loads(base64.b64decode(sys.argv[1]))
home = "/sandbox/.hermes"
pid = a["profile"]
pdir = os.path.join(home, "profiles", pid)
out = {"ok": False, "profile": pid, "created": False}
if not os.path.isdir(pdir):
    r = subprocess.run(["hermes", "profile", "create", pid, "--no-skills", "--no-alias"],
                       capture_output=True, text=True, timeout=60)
    out["created"] = True
    if not os.path.isdir(pdir):
        out["error"] = "hermes profile create failed: " + (r.stderr or r.stdout or "")[-400:]
        print(a["mark"] + json.dumps(out)); sys.exit(1)

with open(os.path.join(home, "config.yaml")) as fh:
    cfg = yaml.safe_load(fh) or {}
prov = a["provider"]
cfg.setdefault("providers", {})[prov["name"]] = prov
cfg["model"] = {"default": a["model"], "provider": "custom:" + prov["name"]}
tools = cfg.setdefault("tools", {})
ts = tools.setdefault("tool_search", {})
if isinstance(ts, dict):
    ts["enabled"] = False            # direct tool calls; no search->describe->call indirection
aux = cfg.setdefault("auxiliary", {})
aux.setdefault("title_generation", {})["enabled"] = False   # no extra model call per turn
cfg["memory"] = {"memory_enabled": False, "user_profile_enabled": False}  # fresh relay turns
if isinstance(cfg.get("curator"), dict):
    cfg["curator"]["enabled"] = False
cfg.setdefault("agent", {})["max_turns"] = int(a.get("max_turns") or 40)
text = yaml.safe_dump(cfg, sort_keys=False)
cpath = os.path.join(pdir, "config.yaml")
old = open(cpath).read() if os.path.isfile(cpath) else ""
if old != text:
    with open(cpath, "w") as fh:
        fh.write(text)
soul = a.get("soul") or ""
spath = os.path.join(pdir, "SOUL.md")
if soul and (not os.path.isfile(spath) or open(spath).read() != soul):
    with open(spath, "w") as fh:
        fh.write(soul)

# Skills: copy requested bundled skills into the profile; drop ones we added
# earlier that are no longer requested. Hermes then lists them as available.
src_root = os.path.join(home, "skills")
dst_root = os.path.join(pdir, "skills")
os.makedirs(dst_root, exist_ok=True)
mpath = os.path.join(dst_root, ".reef-managed.json")
managed = json.load(open(mpath)) if os.path.isfile(mpath) else {}
index = {}
for root, dirs, files in os.walk(src_root):
    if "SKILL.md" in files:
        rel = os.path.relpath(root, src_root)
        index.setdefault(os.path.basename(root), rel)
ready, missing = [], []
for slug in a.get("skills") or []:
    rel = index.get(slug)
    if not rel:
        missing.append(slug); continue
    dst = os.path.join(dst_root, rel)
    if not os.path.isfile(os.path.join(dst, "SKILL.md")):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copytree(os.path.join(src_root, rel), dst, dirs_exist_ok=True)
    managed[slug] = rel
    ready.append(slug)
for slug, rel in list(managed.items()):
    if slug not in (a.get("skills") or []):
        shutil.rmtree(os.path.join(dst_root, rel), ignore_errors=True)
        managed.pop(slug, None)
with open(mpath, "w") as fh:
    json.dump(managed, fh)
out.update(ok=True, model=a["model"], provider=prov["name"], base_url=prov.get("api"),
           skills_ready=ready, skills_missing=missing, config_changed=(old != text))
print(a["mark"] + json.dumps(out))
'''

# Runs inside the sandbox after a turn: condense `hermes sessions export`
# (one JSON line, can be large) into what the reef needs.
_SUMMARIZE_SESSION_PY = r'''
import json, sys
raw = sys.stdin.readline()
try:
    d = json.loads(raw)
except Exception:
    print(json.dumps({"error": "no session export"})); sys.exit(0)
msgs = d.get("messages") or []
final = ""
for m in reversed(msgs):
    if m.get("role") == "assistant" and (m.get("content") or "").strip():
        final = m["content"].strip(); break
last = msgs[-1] if msgs else {}
tool_errors, tools_used = [], []
for m in msgs:
    if m.get("role") != "tool":
        continue
    name = m.get("tool_name") or "tool"
    tools_used.append(name)
    try:
        body = json.loads(m.get("content") or "{}")
    except Exception:
        continue
    if isinstance(body, dict):
        err = body.get("error")
        code = body.get("exit_code")
        if err or (isinstance(code, int) and code not in (0,)):
            tool_errors.append({"tool": name, "error": str(err or ("exit_code=%s" % code))[:200],
                                "message": str(body.get("output") or "")[:300]})
print(json.dumps({
    "session_id": d.get("id"), "model": d.get("model"), "end_reason": d.get("end_reason"),
    "message_count": d.get("message_count"), "tool_call_count": d.get("tool_call_count"),
    "api_call_count": d.get("api_call_count"), "input_tokens": d.get("input_tokens"),
    "output_tokens": d.get("output_tokens"), "final": final[:12000],
    "last_role": last.get("role"), "tools_used": tools_used[-40:], "tool_errors": tool_errors[-12:],
}))
'''

# The turn itself. Positional args keep every value out of shell parsing.
_RUN_TURN_SH = (
    'wd="$1"; prof="$2"; msg="$3"; ts="$4"; resume="$5"; tmo="$6"; summ="$7"; mark="$8"; '
    'mkdir -p "$wd" && cd "$wd" || { echo "cannot enter $wd"; exit 97; }; '
    'export TERMINAL_CWD="$wd" PYTHONUNBUFFERED=1 NO_COLOR=1 COLUMNS=100; '
    'log=$(mktemp /tmp/reef-hermes.XXXXXX); '
    'if [ -n "$resume" ]; then set -- --resume "$resume"; else set --; fi; '
    'timeout -k 10 "$tmo" hermes -p "$prof" chat -q "$msg" -t "$ts" --yolo "$@" 2>&1 | tee "$log"; '
    'rc=${PIPESTATUS[0]}; '
    'sid=$(grep -oE "[0-9]{8}_[0-9]{6}_[0-9a-f]{6}" "$log" | tail -1); '
    'summary=""; '
    'if [ -n "$sid" ]; then summary=$(hermes -p "$prof" sessions export --session-id "$sid" - 2>/dev/null '
    '| python3 -c "$summ"); fi; '
    '[ -n "$summary" ] || summary="{}"; '
    'printf "%s{\\"rc\\": %s, \\"sid\\": \\"%s\\", \\"session\\": %s}\\n" "$mark" "$rc" "$sid" "$summary"; '
    'rm -f "$log"'
)

_ERROR_LINE_RE = re.compile(
    r"(HTTP [45]\d\d|policy_denied|not permitted by policy|Error code:|error_type=|"
    r"agent failed|No inference provider|Connection (?:refused|error)|timed out|Traceback)",
    re.IGNORECASE,
)
_STALL_RE = re.compile(r"^(let me|i'll|i will|now i|next,? i)\b", re.IGNORECASE)

OnChunk = Callable[[str, str], Awaitable[None]]


def _which_openshell() -> str | None:
    return shutil.which("openshell")


def profile_id_for(claw_id: str) -> str:
    """Hermes profile name for a reef agent (Hermes: ^[a-z0-9][a-z0-9_-]{0,63}$)."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", (claw_id or "agent").lower()).strip("-_") or "agent"
    if not slug[0].isalnum():
        slug = f"a{slug}"
    return slug[:64]


def provider_block(
    *,
    name: str,
    base_url: str,
    model: str,
    api_key: str = "dummy",
    chat_template_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Hermes ``providers.<name>`` entry for an OpenAI-compatible endpoint."""
    url = base_url.rstrip("/")
    if not url.endswith("/v1"):
        url = f"{url}/v1"
    block: dict[str, Any] = {
        "name": name,
        "api": url,
        "api_key": api_key or "dummy",
        "default_model": model,
        "discover_models": False,
    }
    if chat_template_kwargs:
        block["extra_body"] = {"chat_template_kwargs": dict(chat_template_kwargs)}
    return block


def default_provider_block() -> tuple[dict[str, Any], str]:
    """Provider for agents without a roster pin: the gateway's managed route."""
    model = (settings.nemoclaw_model or settings.llm_model).strip()
    return (
        provider_block(
            name="reef-default",
            base_url="https://inference.local/v1",
            model=model,
            chat_template_kwargs=settings.hermes_chat_template_kwargs,
        ),
        model,
    )


def build_soul(
    *,
    display_name: str,
    role_label: str | None,
    personality: str | None,
    tools: list[str] | None,
) -> str:
    """SOUL.md — Hermes' per-profile identity file."""
    lines = [f"# {display_name}", ""]
    if role_label:
        lines.append(f"You are {display_name}, the reef's {role_label}.")
    else:
        lines.append(f"You are {display_name}.")
    if personality:
        lines.append(f"Personality: {personality}")
    if tools:
        lines.append("Your specialties: " + ", ".join(tools) + ". Lean into these.")
    lines += [
        "",
        "You work inside a NemoClaw/OpenShell sandbox as the non-root `sandbox` user "
        "(Debian, no sudo, no apt). Use the Python standard library. Network egress is "
        "denied unless a human approved it, so report blocked requests honestly.",
        "",
    ]
    return "\n".join(lines)


async def ensure_hermes_profile(
    *,
    sandbox_name: str,
    profile_id: str,
    provider: dict[str, Any],
    model: str,
    soul: str,
    skills: list[str] | None = None,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Create/refresh one Hermes profile inside ``sandbox_name``. Never raises."""
    openshell = _which_openshell()
    if not openshell:
        return {"success": False, "error": "openshell CLI not found on PATH.", "mode": "cli_missing"}
    if not _PROFILE_RE.match(profile_id):
        return {"success": False, "error": f"invalid Hermes profile name {profile_id!r}"}
    safe_skills = [s for s in (skills or []) if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", s)]
    payload = base64.b64encode(json.dumps({
        "profile": profile_id,
        "provider": provider,
        "model": model,
        "soul": soul,
        "skills": safe_skills,
        "max_turns": settings.hermes_max_turns,
        "mark": _PROFILE_MARK,
    }).encode()).decode()
    script = base64.b64encode(_ENSURE_PROFILE_PY.encode()).decode()
    timeout = timeout_seconds or settings.hermes_profile_timeout_seconds
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            openshell, "sandbox", "exec", "--name", sandbox_name, "--no-tty",
            "--timeout", str(timeout), "--",
            "python3", "-c", "import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))",
            script, payload,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout + 15)
    except asyncio.TimeoutError:
        await _terminate(proc, "ensure_hermes_profile timed out")
        return {"success": False, "error": f"Hermes profile setup timed out after {timeout}s."}
    except asyncio.CancelledError:
        await _terminate(proc, "ensure_hermes_profile cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("ensure_hermes_profile failed in %s", sandbox_name)
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}
    out = out_b.decode("utf-8", errors="replace")
    err = err_b.decode("utf-8", errors="replace")
    parsed: dict[str, Any] = {}
    for line in out.splitlines():
        if line.startswith(_PROFILE_MARK):
            try:
                parsed = json.loads(line[len(_PROFILE_MARK):])
            except json.JSONDecodeError:
                parsed = {}
    ok = proc.returncode == 0 and bool(parsed.get("ok"))
    if not ok:
        logger.warning("Hermes profile %s in %s not ready: %s", profile_id, sandbox_name, (err or out)[-500:])
    return {
        "success": ok,
        "profile": profile_id,
        "sandbox_name": sandbox_name,
        "model": parsed.get("model"),
        "provider": parsed.get("provider"),
        "base_url": parsed.get("base_url"),
        "created": parsed.get("created"),
        "skills_requested": safe_skills,
        "skills_ready": parsed.get("skills_ready") or [],
        "skills_missing": parsed.get("skills_missing") or ([] if ok else safe_skills),
        "error": None if ok else (parsed.get("error") or (err or out)[-600:] or "profile setup failed"),
    }


def format_hermes_message(
    task: str,
    *,
    profile_id: str,
    sandbox_name: str,
    working_dir: str,
    display_name: str | None = None,
    role_label: str | None = None,
    speech_language: str = "en",
    prior_turns: list[dict[str, str]] | None = None,
) -> str:
    """The message handed to ``hermes chat -q`` (identity lives in SOUL.md)."""
    parts: list[str] = []
    if display_name and role_label:
        parts.append(f"You are {display_name}, the reef's {role_label} (Hermes profile '{profile_id}').")
    else:
        parts.append(f"You are Hermes profile '{profile_id}'.")
    parts.append(
        f"You are working inside NemoClaw sandbox '{sandbox_name}'. "
        f"Your working directory is '{working_dir}'; create files there using relative paths."
    )
    parts.append(
        "This is a fresh sandbox task turn. Treat the Task below as authoritative; "
        "do not answer an older task from leftover files."
    )
    if speech_language == "zh":
        parts.append(
            "Use Mandarin Chinese with Simplified Chinese characters for user-facing answers. "
            "Keep Hermes, NemoClaw, URLs, commands, code, filenames, and product names in English."
        )
    else:
        parts.append("Use English for user-facing answers, summaries, and status text.")
    if prior_turns:
        parts.append("")
        parts.append("Teammate turns so far in this sandbox run:")
        for turn in prior_turns:
            text = (turn.get("output") or "").strip()
            if len(text) > 800:
                text = text[:797].rstrip() + "..."
            parts.append(f"--- {turn.get('name', '?')} ({turn.get('role', '')}) ---")
            parts.append(text)
        parts.append("")
        parts.append("Build on what your teammates produced. Add what only you can; don't duplicate their work.")
    parts.append(
        "NemoClaw coordinates this relay outside Hermes. Do only your own part of the Task: "
        "do not delegate to subagents, schedule jobs, or wait for teammates."
    )
    parts.append(
        "When the Task asks you to run code, actually run it with the terminal tool and "
        "report the real output. For writing, planning and summarizing tasks, answer directly."
    )
    parts.append("Respect explicit tool limits in the Task.")
    parts.append("")
    parts.append("Task:")
    parts.append(task)
    return " ".join("\n".join(parts).replace("\r", "\n").splitlines())


async def run_hermes(
    task: str,
    *,
    profile_id: str,
    sandbox_name: str,
    working_dir: str,
    display_name: str | None = None,
    role_label: str | None = None,
    speech_language: str = "en",
    prior_turns: list[dict[str, str]] | None = None,
    resume_session: str | None = None,
    raw_message: bool = False,
    timeout_seconds: int | None = None,
    on_chunk: OnChunk | None = None,
) -> dict[str, Any]:
    """Run one Hermes turn for ``profile_id`` inside ``sandbox_name``. Never raises."""
    openshell = _which_openshell()
    if not openshell:
        return _failure(profile_id, sandbox_name, "openshell CLI not found on PATH. "
                        "This backend must run on the NemoClaw/OpenShell host.", mode="cli_missing")
    timeout = int(timeout_seconds or settings.hermes_turn_timeout_seconds)
    if raw_message:
        message = " ".join(task.replace("\r", "\n").splitlines())
    else:
        message = format_hermes_message(
            task, profile_id=profile_id, sandbox_name=sandbox_name, working_dir=working_dir,
            display_name=display_name, role_label=role_label, speech_language=speech_language,
            prior_turns=prior_turns,
        )
    proc: asyncio.subprocess.Process | None = None
    lines: list[str] = []
    result_line: list[str] = []

    async def collect(stream: str, line: str) -> None:
        clean = _ANSI_RE.sub("", line).replace("\r", "").rstrip()
        if clean.startswith(_RESULT_MARK):
            result_line.append(clean[len(_RESULT_MARK):])
            return
        if not clean.strip():
            return
        lines.append(clean)
        if on_chunk is not None:
            await on_chunk(stream, clean)

    try:
        proc = await asyncio.create_subprocess_exec(
            openshell, "sandbox", "exec", "--name", sandbox_name, "--no-tty",
            "--workdir", "/sandbox", "--timeout", str(timeout + 60), "--",
            "bash", "-lc", _RUN_TURN_SH, "hermes-turn",
            working_dir, profile_id, message, settings.hermes_toolsets,
            resume_session or "", str(timeout), _SUMMARIZE_SESSION_PY, _RESULT_MARK,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(_stream(proc, collect), timeout=timeout + 75)
    except asyncio.TimeoutError:
        await _terminate(proc, "Hermes turn timed out")
        return _failure(profile_id, sandbox_name, f"Hermes timed out after {timeout}s.",
                        mode="timeout", timed_out=True, partial="\n".join(lines[-20:]))
    except asyncio.CancelledError:
        await _terminate(proc, "Hermes turn cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected error running Hermes in %s", sandbox_name)
        return _failure(profile_id, sandbox_name, f"{type(exc).__name__}: {exc}", mode="unexpected")

    parsed: dict[str, Any] = {}
    if result_line:
        try:
            parsed = json.loads(result_line[-1])
        except json.JSONDecodeError:
            parsed = {}
    raw_session = parsed.get("session")
    session: dict[str, Any] = raw_session if isinstance(raw_session, dict) else {}
    sid = parsed.get("sid") or session.get("session_id") or _last_session_id(lines)
    rc = parsed.get("rc")
    final = str(session.get("final") or "").strip()
    error_lines = [ln.strip("│ ").strip() for ln in lines if _ERROR_LINE_RE.search(ln)]
    diagnostics: dict[str, Any] = {
        "runtime": "hermes",
        "profile": profile_id,
        "session_id": sid,
        "model": session.get("model"),
        "end_reason": session.get("end_reason"),
        "api_calls": session.get("api_call_count"),
        "tool_calls": session.get("tool_call_count"),
        "tools_used": session.get("tools_used") or [],
        "input_tokens": session.get("input_tokens"),
        "output_tokens": session.get("output_tokens"),
        "tool_errors": session.get("tool_errors") or [],
        "timed_out": rc == 124,
    }
    if rc == 124:
        return _failure(profile_id, sandbox_name, f"Hermes timed out after {timeout}s.", mode="timeout",
                        timed_out=True, session_id=sid, diagnostics=diagnostics,
                        partial=final or "\n".join(lines[-20:]))
    if proc is not None and proc.returncode not in (0, None) and not result_line:
        detail = "\n".join(lines[-12:]) or f"openshell exited with code {proc.returncode}"
        return _failure(profile_id, sandbox_name, detail, mode="exec_failed", diagnostics=diagnostics)
    if not final or final == "NO_REPLY":
        detail = "\n".join(error_lines[-4:]) or "Hermes ended the turn without a final answer."
        mode = "policy_denied" if "policy" in detail.lower() else "hermes_failed"
        return _failure(profile_id, sandbox_name, detail, mode=mode, session_id=sid,
                        diagnostics=diagnostics, partial="\n".join(lines[-20:]))
    diagnostics["partial_output"] = final[:4000]
    return {
        "success": True,
        "output": final,
        "files_created": [],
        "claw_id": profile_id,
        "sandbox_name": sandbox_name,
        "session_id": sid,
        "nemoclaw_available": True,
        "execution_mode": "hermes",
        "diagnostics": diagnostics,
        "partial_output": None,
        "tool_errors": diagnostics["tool_errors"],
    }


def looks_like_stalled_turn(result: dict[str, Any]) -> bool:
    """True when a turn ended without a deliverable answer worth nudging.

    Hard failures (policy denials, missing provider, timeouts) are NOT
    nudged: repeating them would only hide the real error.
    """
    kind = str(result.get("failure_kind") or "")
    if kind in {"timeout", "policy_denied", "cli_missing", "exec_failed", "unexpected"}:
        return False
    if not result.get("session_id"):
        return False
    text = str(result.get("output") or "").strip()
    if not result.get("success"):
        return "without a final answer" in text
    if text in ("", "NO_REPLY"):
        return True
    return len(text) < 220 and bool(_STALL_RE.match(text)) and text.rstrip().endswith((":", "…", "..."))


def _last_session_id(lines: list[str]) -> str | None:
    for line in reversed(lines):
        m = _SESSION_RE.search(line)
        if m:
            return m.group(1)
    return None


async def _stream(proc: asyncio.subprocess.Process, on_line: OnChunk) -> None:
    if proc.stdout is None or proc.stderr is None:
        await proc.wait()
        return

    async def drain(reader: asyncio.StreamReader, name: str) -> None:
        while True:
            raw = await reader.readline()
            if not raw:
                return
            try:
                await on_line(name, raw.decode("utf-8", errors="replace").rstrip("\n"))
            except Exception:  # noqa: BLE001 — a UI callback must never break the read loop
                logger.exception("Hermes console callback failed")

    await asyncio.gather(drain(proc.stdout, "stdout"), drain(proc.stderr, "stderr"))
    await proc.wait()


def _failure(
    profile_id: str,
    sandbox_name: str,
    message: str,
    *,
    mode: str,
    timed_out: bool = False,
    session_id: str | None = None,
    diagnostics: dict[str, Any] | None = None,
    partial: str | None = None,
) -> dict[str, Any]:
    detail = str(message or "").strip() or "Hermes run did not complete."
    diag = dict(diagnostics or {})
    diag.setdefault("runtime", "hermes")
    diag["failure_kind"] = mode
    diag["failure_detail"] = detail
    diag["timed_out"] = bool(timed_out or diag.get("timed_out"))
    if partial:
        diag["partial_output"] = partial[:4000]
    return {
        "success": False,
        "output": detail,
        "files_created": [],
        "claw_id": profile_id,
        "sandbox_name": sandbox_name,
        **({"session_id": session_id} if session_id else {}),
        "nemoclaw_available": mode != "cli_missing",
        "execution_mode": mode,
        "failure_kind": mode,
        "failure_detail": detail,
        "timed_out": diag["timed_out"],
        "partial_output": diag.get("partial_output"),
        "tool_errors": diag.get("tool_errors") or [],
        "diagnostics": diag,
        "error": detail,
    }


async def run_agent_turn(
    agent: Any,
    task: str,
    *,
    sandbox_name: str,
    working_dir: str | None = None,
    prior_turns: list[dict[str, str]] | None = None,
    speech_language: str = "en",
    on_chunk: OnChunk | None = None,
    on_progress: Callable[[str, str], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Prepare the agent's Hermes profile (model, egress, skills) and run a turn.

    Shared by the sandbox relay (SandboxManager) and the in-reef ``code``
    action so both paths route an agent to the same model the same way.
    """
    from nemoclaw_reef.cluster import roster as cluster_roster  # local: avoids import cycle

    profile_id = profile_id_for(getattr(agent, "claw_id", "") or agent.name)
    workdir = working_dir or f"{DEFAULT_SANDBOX_WORKDIR}/{profile_id}"

    async def progress(phase: str, message: str) -> None:
        if on_progress is not None:
            await on_progress(phase, message)

    provider, model = default_provider_block()
    model_note = None
    entry = cluster_roster.entry_for_agent(agent.name)
    if entry is not None:
        wired = await cluster_roster.ensure_sandbox_model(sandbox_name, entry)
        if wired.get("ok"):
            provider, model = cluster_roster.hermes_provider(entry), entry.model
            model_note = f"{agent.name} runs on {entry.label}{' @ ' + entry.node if entry.node else ''}."
        else:
            logger.warning("Roster model %s unavailable in %s for %s: %s — using default",
                           entry.id, sandbox_name, agent.name, wired.get("error"))
    await progress("profile", f"Preparing {agent.name}'s Hermes profile in this sandbox.")
    ensure = await ensure_hermes_profile(
        sandbox_name=sandbox_name,
        profile_id=profile_id,
        provider=provider,
        model=model,
        soul=build_soul(
            display_name=agent.name,
            role_label=getattr(agent, "role", None),
            personality=getattr(agent, "personality", None),
            tools=list(getattr(agent, "tools", []) or []),
        ),
        skills=list(getattr(agent, "hermes_skills", []) or []),
    )
    if model_note:
        await progress("model", model_note)
    if not ensure.get("success"):
        result = _failure(profile_id, sandbox_name,
                          f"Hermes profile setup failed: {ensure.get('error')}", mode="profile_failed")
        result["profile"] = ensure
        result["model_ref"] = f"{provider['name']}/{model}"
        return result
    await progress("hermes", f"Running {agent.name}'s Hermes turn.")

    result = await run_hermes(
        task,
        profile_id=profile_id,
        sandbox_name=sandbox_name,
        working_dir=workdir,
        display_name=agent.name,
        role_label=getattr(agent, "role", None),
        speech_language=speech_language,
        prior_turns=prior_turns,
        on_chunk=on_chunk,
    )
    # Local models occasionally end a tool loop with narration only. Nudge
    # once in the SAME Hermes session so context is kept and the work lands.
    if looks_like_stalled_turn(result):
        await progress("retry", f"{agent.name} stalled mid-task; nudging once to finish.")
        retry = await run_hermes(
            "Continue and finish your part of the task now: run any remaining commands, "
            "then reply with the final result.",
            profile_id=profile_id,
            sandbox_name=sandbox_name,
            working_dir=workdir,
            resume_session=result.get("session_id"),
            raw_message=True,
            on_chunk=on_chunk,
        )
        if retry.get("success") and not looks_like_stalled_turn(retry):
            retry.setdefault("diagnostics", {})["nudged"] = True
            result = retry
    result["profile"] = ensure
    result["model_ref"] = f"{provider['name']}/{model}"
    return result
