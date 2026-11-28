"""
eval/run_eval.py — Benchmark script for WebCraft AI
=====================================================
Run: LLM_MOCK=1 python eval/run_eval.py
     (or without LLM_MOCK for real API calls — costs tokens)

Runs 10 test prompts through the full agent loop, measures:
  - time to first preview (seconds)
  - tool call success rate (%)
  - auto-fix rate (% of runs that needed fixing)
  - iterations per run
  - final validator score

Saves results to eval/results.csv for your report.
"""

import csv
import os
import shutil
import sys
import time
from pathlib import Path

# Project root on path
sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("LLM_MOCK", "1")

from agent import llm, memory
from agent.controller import start_run

SITES = Path(__file__).parent.parent / "sites"
OUT   = Path(__file__).parent / "results.csv"

# ── 10 test prompts covering different site types ──────────────────────────
EVAL_PROMPTS = [
    "A modern website for a real estate agency with property listings, an about page and a contact form",
    "A portfolio website for a graphic designer with work showcase, skills and contact",
    "A restaurant website with menu, reservations and location map",
    "A SaaS landing page for a project management tool with features, pricing and signup",
    "An e-commerce store for handmade jewelry with product gallery and cart",
    "A personal blog for a travel writer with destinations, stories and about page",
    "A fitness studio website with class schedule, trainers and membership plans",
    "A law firm website with practice areas, attorney profiles and contact",
    "A tech startup landing page with product demo, team and investor section",
    "A nonprofit charity website with mission, events, donate and volunteer pages",
]

FIELDNAMES = [
    "prompt_index",
    "prompt_short",
    "state",
    "time_to_preview_s",
    "iterations",
    "fix_cycles",
    "tool_calls_total",
    "tool_calls_ok",
    "tool_success_pct",
    "needed_fix",
    "validator_score",
    "pages_built",
    "error",
]


def run_one(index: int, prompt: str) -> dict:
    """Run the agent on one prompt and collect metrics."""
    llm.reset_mock()

    pid    = memory.create_project(prompt)
    t0     = time.time()
    run_id = start_run(pid, prompt, api_key=os.getenv("OPENROUTER_API_KEY", "mock"))

    # Poll until done (max 120 s), auto-answering ask_user pauses in mock mode
    for _ in range(240):
        time.sleep(0.5)
        run = memory.get_run(run_id)
        if not run:
            continue
        st = run["state"]
        # Auto-answer clarifying questions so the loop doesn't block
        if st == "waiting_user":
            from agent.controller import submit_answer
            submit_answer(run_id, ["General public, all ages"])
        if st in ("preview_ready", "failed", "deployed"):
            break

    t_preview = time.time() - t0
    run       = memory.get_run(run_id) or {}
    calls     = memory.get_tool_calls(run_id)

    # Count real tool_call events (not trace utility events)
    tool_calls_total = len([c for c in calls if c["tool"] not in (
        "thought", "observation", "plan", "validation", "version", "done",
        "error", "fix", "state", "question",
    )])
    tool_calls_ok    = len([c for c in calls if c["ok"] and c["tool"] not in (
        "thought", "observation", "plan", "validation", "version", "done",
        "error", "fix", "state", "question",
    )])
    success_pct = round(100 * tool_calls_ok / tool_calls_total, 1) if tool_calls_total else 0

    # Validator score from the last validation event
    score = 0
    for c in reversed(calls):
        if c["tool"] == "validation":
            import json as _json
            try:
                args = _json.loads(c["args"]) if isinstance(c["args"], str) else c["args"]
                report = args.get("report", {})
                score  = report.get("score", 0)
                break
            except Exception:
                pass

    # Count pages built on disk
    build = SITES / pid
    pages = len(list(build.glob("*.html"))) if build.exists() else 0

    # Cleanup
    if build.exists():
        shutil.rmtree(build)

    return {
        "prompt_index":      index + 1,
        "prompt_short":      prompt[:55] + ("…" if len(prompt) > 55 else ""),
        "state":             run.get("state", "?"),
        "time_to_preview_s": round(t_preview, 1),
        "iterations":        run.get("iteration", 0),
        "fix_cycles":        run.get("fix_cycles", 0),
        "tool_calls_total":  tool_calls_total,
        "tool_calls_ok":     tool_calls_ok,
        "tool_success_pct":  success_pct,
        "needed_fix":        "yes" if run.get("fix_cycles", 0) > 0 else "no",
        "validator_score":   score,
        "pages_built":       pages,
        "error":             run.get("error") or "",
    }


def main():
    print("=" * 70)
    print("WebCraft AI — Evaluation Benchmark")
    print(f"Mode: {'MOCK' if os.environ.get('LLM_MOCK') == '1' else 'LIVE API'}")
    print(f"Prompts: {len(EVAL_PROMPTS)}")
    print("=" * 70)

    rows = []
    for i, prompt in enumerate(EVAL_PROMPTS):
        print(f"\n[{i+1}/{len(EVAL_PROMPTS)}] {prompt[:60]}…")
        try:
            row = run_one(i, prompt)
        except Exception as e:
            row = {f: "" for f in FIELDNAMES}
            row["prompt_index"] = i + 1
            row["prompt_short"] = prompt[:55]
            row["state"]        = "error"
            row["error"]        = str(e)
        rows.append(row)
        print(f"       state={row['state']}  time={row['time_to_preview_s']}s  "
              f"iters={row['iterations']}  score={row['validator_score']}  "
              f"pages={row['pages_built']}  tool_ok%={row['tool_success_pct']}")

    # Write CSV
    OUT.parent.mkdir(exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDNAMES)
        w.writeheader()
        w.writerows(rows)

    # Summary statistics
    done_rows = [r for r in rows if r["state"] in ("preview_ready", "deployed")]
    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    print(f"Completed runs:          {len(done_rows)} / {len(rows)}")
    if done_rows:
        avg_t   = sum(float(r["time_to_preview_s"]) for r in done_rows) / len(done_rows)
        avg_it  = sum(int(r["iterations"] or 0) for r in done_rows) / len(done_rows)
        avg_sc  = sum(int(r["validator_score"] or 0) for r in done_rows) / len(done_rows)
        fix_pct = 100 * sum(1 for r in done_rows if r["needed_fix"] == "yes") / len(done_rows)
        ok_pct  = sum(float(r["tool_success_pct"] or 0) for r in done_rows) / len(done_rows)
        print(f"Avg time to preview:     {avg_t:.1f} s")
        print(f"Avg iterations per run:  {avg_it:.1f}")
        print(f"Avg validator score:     {avg_sc:.1f} / 100")
        print(f"Auto-fix rate:           {fix_pct:.0f} %")
        print(f"Tool success rate:       {ok_pct:.1f} %")
    print(f"\nResults saved to: {OUT}")
    print("=" * 70)


if __name__ == "__main__":
    main()
