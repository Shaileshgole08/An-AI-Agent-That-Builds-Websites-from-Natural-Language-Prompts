"""
agent/controller.py — The Agent Loop
=====================================
AGENT CONCEPT — FULL LOOP:

  Perceive   : load project memory + latest observations
  Plan       : LLM decides next action (JSON)
  Act        : execute the chosen tool
  Observe    : collect the result
  Reflect    : check limits, update state, decide whether to continue
  Present    : on finish or fallback, hand the preview to the user
  Refine     : refinement runs re-enter the loop with new instructions

The loop NEVER hard-codes which tool to call next.
The LLM picks the tool on every iteration based on the current state.

State machine (stored in runs.state):
  idle → understanding → (waiting_user) → planning → executing →
  validating → (fixing) → preview_ready → awaiting_feedback →
  (refining) → deployed | failed
"""

import os
import threading
import time
from pathlib import Path
from typing import Optional

from agent import guardrails, llm as llm_mod, memory, prompts, tools, trace

MAX_ITER       = int(os.getenv("MAX_ITER", "8"))
MAX_FIX_CYCLES = int(os.getenv("MAX_FIX_CYCLES", "3"))
RUN_TIMEOUT    = int(os.getenv("RUN_TIMEOUT", "180"))   # seconds

# One answer-event per run_id (threading.Event set by /answer endpoint)
_ANSWER_EVENTS: dict[str, threading.Event] = {}
_ANSWERS:       dict[str, list[str]]       = {}

# Global registry of running threads (run_id → Thread), used by Flask to
# confirm a run is active before streaming SSE.
_RUNNING: dict[str, threading.Thread] = {}


# ── Public entry points ────────────────────────────────────────────────────

def start_run(project_id: str, goal: str, api_key: str,
              refine_instruction: Optional[str] = None) -> str:
    """
    Create a run record and start the agent loop in a background thread.
    Returns the run_id immediately so Flask can open the SSE stream.
    """
    run_id = memory.create_run(project_id, goal)
    memory.update_run(run_id, state="understanding")

    t = threading.Thread(
        target=_run_loop,
        args=(project_id, run_id, goal, api_key, refine_instruction),
        daemon=True,
    )
    _RUNNING[run_id] = t
    t.start()
    return run_id


def submit_answer(run_id: str, answers: list[str]):
    """Called by the /answer route to unblock a waiting ask_user."""
    _ANSWERS[run_id] = answers
    ev = _ANSWER_EVENTS.get(run_id)
    if ev:
        ev.set()


# ── The loop ───────────────────────────────────────────────────────────────

def _run_loop(project_id: str, run_id: str, goal: str,
              api_key: str, refine_instruction: Optional[str]):
    """
    Main agent loop. Runs in a background thread.

    PERCEIVE → PLAN → ACT → OBSERVE → REFLECT (repeat)
    """
    start_time   = time.time()
    observations: list[dict] = []
    fix_cycles    = 0
    total_asks    = 0
    last_valid_version: Optional[int] = None

    # Build execution context (passed to every tool)
    project = memory.get_project(project_id) or {}
    spec    = project.get("spec", {})

    ctx = {
        "api_key":    api_key,
        "project_id": project_id,
        "run_id":     run_id,
        "goal":       goal,
        "spec":       spec,
        "iteration":  0,
        "total_asks": 0,
        "approved":   bool(project.get("approved")),
    }

    # For refinement runs, inject the instruction into the goal
    effective_goal = goal
    if refine_instruction:
        effective_goal = (
            f"Original goal: {goal}\n"
            f"Refinement instruction: {refine_instruction}"
        )
        memory.update_run(run_id, state="refining")
    else:
        memory.update_run(run_id, state="understanding")

    # ── GUARDRAIL: moderate the goal ──────────────────────────────────────
    ok, reason = guardrails.moderate(effective_goal)
    if not ok:
        _finish_run(run_id, "failed", error=reason)
        trace.emit(run_id, "error", {"message": reason})
        trace.close(run_id)
        return

    # ── GUARDRAIL: check for prompt injection ─────────────────────────────
    safe, inj_reason = guardrails.check_injection(effective_goal)
    if not safe:
        _finish_run(run_id, "failed", error=inj_reason)
        trace.emit(run_id, "error", {"message": inj_reason})
        trace.close(run_id)
        return

    # ── Main iteration loop ───────────────────────────────────────────────
    for iteration in range(MAX_ITER):
        ctx["iteration"] = iteration

        # ── Reflect: check time and token budgets ──────────────────────────
        elapsed = time.time() - start_time
        if elapsed > RUN_TIMEOUT:
            _budget_fallback(run_id, project_id, last_valid_version,
                             "Run time budget exceeded.", ctx)
            return

        if llm_mod.over_token_budget(run_id):
            _budget_fallback(run_id, project_id, last_valid_version,
                             "Token budget exceeded.", ctx)
            return

        # ── Perceive: build context for the LLM ───────────────────────────
        project = memory.get_project(project_id) or {}
        ctx["spec"]     = project.get("spec", {})
        ctx["approved"] = bool(project.get("approved"))

        memory_summary = guardrails.build_memory_summary(project, {
            "iteration":  iteration,
            "fix_cycles": fix_cycles,
        }, observations[-4:])  # last 4 observations to keep context small

        system = prompts.controller_system(memory_summary)

        # Build user message: goal + observations summary
        obs_text = _format_observations(observations)
        user_msg = (
            f"GOAL: {guardrails.wrap_user_content(effective_goal)}\n\n"
            f"OBSERVATIONS SO FAR:\n{obs_text}\n\n"
            "What is your next action? Output JSON only."
        )

        memory.update_run(run_id, state="executing", iteration=iteration)

        # ── Plan: LLM decides next action ─────────────────────────────────
        try:
            raw = llm_mod.decide(api_key, system, user_msg, run_id=run_id)
        except Exception as e:
            observations.append({"error": f"LLM call failed: {e}"})
            continue

        # ── Parse action ───────────────────────────────────────────────────
        try:
            action = llm_mod.parse_action(raw)
        except ValueError as e:
            # Send parse error back as observation — counts as one iteration
            observations.append({"parse_error": str(e), "raw": raw[:200]})
            trace.emit(run_id, "observation", {
                "parse_error": str(e),
                "iteration":   iteration,
            })
            continue

        tool_name = action["tool"]
        args      = action["args"]
        thought   = action.get("thought", "")

        trace.emit(run_id, "thought", {
            "thought":   thought,
            "iteration": iteration,
        })
        trace.emit(run_id, "tool_call", {
            "tool":      tool_name,
            "args":      args,
            "iteration": iteration,
        })

        # ── Guardrail: allow-list + schema ────────────────────────────────
        allowed, reason = guardrails.check_tool(tool_name)
        if not allowed:
            obs = {"tool_error": reason}
            observations.append(obs)
            trace.emit(run_id, "observation", {**obs, "iteration": iteration})
            continue

        ok_schema, schema_reason = tools.validate_args(tool_name, args)
        if not ok_schema:
            obs = {"schema_error": schema_reason}
            observations.append(obs)
            trace.emit(run_id, "observation", {**obs, "iteration": iteration})
            continue

        # ── Act: execute the tool ──────────────────────────────────────────
        result = tools.execute(action, ctx)

        # Persist tool call log
        memory.log_tool_call(run_id, iteration, tool_name, args, result,
                             ok=result.get("ok", False))

        trace.emit(run_id, "observation", {
            "tool":      tool_name,
            "result":    _summarise_result(result),
            "iteration": iteration,
        })

        # ── Observe: accumulate result ────────────────────────────────────
        observations.append({
            "tool":   tool_name,
            "result": result,
        })

        # ── Special tool handling ─────────────────────────────────────────

        if tool_name == "ask_user" and result.get("ok"):
            # Pause until the user answers
            ev = threading.Event()
            _ANSWER_EVENTS[run_id] = ev
            memory.update_run(run_id, state="waiting_user")
            answered = ev.wait(timeout=300)  # wait up to 5 min
            del _ANSWER_EVENTS[run_id]

            if answered:
                answers = _ANSWERS.pop(run_id, [])
                # Inject answers into next observation
                observations.append({
                    "tool":   "user_answer",
                    "result": {"answers": answers},
                })
                trace.emit(run_id, "observation", {
                    "tool":      "user_answer",
                    "result":    {"answers": answers},
                    "iteration": iteration,
                })
            else:
                observations.append({
                    "tool":   "user_answer",
                    "result": {"answers": [], "timeout": True},
                })
            memory.update_run(run_id, state="executing")
            continue

        if tool_name == "validate_site" and result.get("ok"):
            report = result["data"]
            if report.get("passed"):
                # Save a version on successful validation
                vnum = memory.save_version(project_id, f"Auto-save after validation (score {report['score']})")
                last_valid_version = vnum
                trace.emit(run_id, "version", {
                    "version_num": vnum,
                    "note":        "auto-save after passing validation",
                    "iteration":   iteration,
                })
            else:
                fix_cycles += 1
                memory.update_run(run_id, fix_cycles=fix_cycles, state="fixing")
                trace.emit(run_id, "fix", {
                    "fix_cycle": fix_cycles,
                    "errors":    report.get("errors", []),
                    "iteration": iteration,
                })
                if fix_cycles > MAX_FIX_CYCLES:
                    _budget_fallback(
                        run_id, project_id, last_valid_version,
                        f"Max fix cycles ({MAX_FIX_CYCLES}) reached. "
                        f"Returning last valid version.",
                        ctx,
                    )
                    return

        if tool_name == "finish" and result.get("ok"):
            memory.update_run(run_id, state="preview_ready",
                              finished_at=time.time())
            trace.emit(run_id, "done", {
                "summary":     result["data"].get("summary", ""),
                "preview_url": result["data"].get("preview_url", ""),
                "pages":       result["data"].get("pages", []),
                "iteration":   iteration,
            })
            trace.close(run_id)
            return

    # ── Fell off the end: max iterations reached ──────────────────────────
    _budget_fallback(run_id, project_id, last_valid_version,
                     f"Reached maximum iterations ({MAX_ITER}). "
                     f"Returning last valid version.", ctx)


# ── Helper functions ───────────────────────────────────────────────────────

def _finish_run(run_id: str, state: str, error: str = ""):
    memory.update_run(run_id, state=state, finished_at=time.time(), error=error or None)


def _budget_fallback(run_id: str, project_id: str,
                     last_valid_version: Optional[int],
                     reason: str, ctx: dict):
    """Restore last valid version (if any) and emit done/error event."""
    if last_valid_version:
        memory.restore_version(project_id, last_valid_version)
        spec  = ctx.get("spec") or {}
        pages = [
            {"slug": p["slug"], "title": p["title"],
             "url": f"/preview/{project_id}/{p['slug']}.html"}
            for p in spec.get("pages", [])
        ]
        memory.update_run(run_id, state="preview_ready", finished_at=time.time())
        trace.emit(run_id, "done", {
            "summary":     f"{reason} Showing last valid version (v{last_valid_version}).",
            "preview_url": f"/preview/{project_id}/index.html",
            "pages":       pages,
            "fallback":    True,
        })
    else:
        memory.update_run(run_id, state="failed", finished_at=time.time(), error=reason)
        trace.emit(run_id, "error", {"message": reason})

    trace.close(run_id)


def _format_observations(observations: list[dict]) -> str:
    """Compact text summary of observations for the LLM context."""
    if not observations:
        return "None yet."
    lines = []
    # Last 5 in full, older ones summarised
    for i, obs in enumerate(observations[-5:], max(1, len(observations) - 4)):
        tool = obs.get("tool", "?")
        res  = obs.get("result", obs)
        # Truncate big results
        summary = str(res)
        if len(summary) > 300:
            summary = summary[:300] + "...[truncated]"
        lines.append(f"  [{i}] {tool}: {summary}")
    return "\n".join(lines)


def _summarise_result(result: dict) -> dict:
    """Strip large HTML from result before emitting to SSE trace."""
    if not result.get("ok"):
        return result
    data = result.get("data", {})
    if isinstance(data, dict):
        # Remove raw HTML from trace (too large)
        clean = {k: v for k, v in data.items()
                 if k not in ("html", "assets_css")}
        return {"ok": True, "data": clean}
    return result
