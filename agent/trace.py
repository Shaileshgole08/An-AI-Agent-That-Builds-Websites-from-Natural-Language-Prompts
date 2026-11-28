"""
agent/trace.py — SSE event bus for WebCraft AI
===============================================
AGENT CONCEPT — OBSERVE / REFLECT (visible trace):
  Every thought, tool call, observation and validation result is emitted
  here. The Flask /api/runs/<run_id>/events endpoint reads from the queue
  and streams them to the browser as Server-Sent Events (SSE).

  Design: one Queue per run_id, stored in _QUEUES.
  Sentinel value None signals the SSE generator to close the connection.
"""

import json
import queue
import threading
import time
from typing import Optional

from agent import memory

# run_id → Queue[str | None]
_QUEUES: dict[str, queue.Queue] = {}
_LOCK = threading.Lock()

# Event types (used by the frontend to decide how to render each line)
EVENT_TYPES = frozenset({
    "plan",          # spec / task-list produced by plan_site
    "thought",       # LLM's short reasoning text
    "tool_call",     # name + args of the tool being called
    "observation",   # result returned by the tool
    "question",      # agent asks the user something (pauses run)
    "validation",    # structured validator report
    "fix",           # agent is fixing an error
    "version",       # a version was saved
    "done",          # run completed successfully
    "error",         # run ended with an error / limit hit
    "state",         # state machine transition
})


def _get_queue(run_id: str) -> queue.Queue:
    with _LOCK:
        if run_id not in _QUEUES:
            _QUEUES[run_id] = queue.Queue(maxsize=200)
        return _QUEUES[run_id]


def emit(run_id: str, event_type: str, data: dict):
    """Push one SSE event onto the run's queue.

    Also persists it to the DB for later replay (trace panel on page reload).
    """
    if event_type not in EVENT_TYPES:
        event_type = "observation"

    payload = {
        "type": event_type,
        "ts":   time.time(),
        "data": data,
    }
    q = _get_queue(run_id)
    try:
        q.put_nowait(json.dumps(payload))
    except queue.Full:
        pass  # drop if consumer is too slow; non-critical

    # Persist to DB (best-effort)
    try:
        memory.log_tool_call(
            run_id=run_id,
            iteration=data.get("iteration", 0),
            tool=event_type,
            args=data,
            result={},
            ok=True,
        )
    except Exception:
        pass


def close(run_id: str):
    """Signal the SSE stream to close."""
    _get_queue(run_id).put(None)


def subscribe(run_id: str, timeout: float = 300.0):
    """Generator used by Flask SSE endpoint.

    Yields SSE-formatted strings.  Stops when None is received or timeout.
    """
    q = _get_queue(run_id)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            item = q.get(timeout=1.0)
        except queue.Empty:
            # heartbeat comment so the browser knows we're alive
            yield ": heartbeat\n\n"
            continue
        if item is None:
            yield "event: close\ndata: {}\n\n"
            break
        yield f"data: {item}\n\n"


def replay(run_id: str) -> list[dict]:
    """Return all logged events for a completed run (for page reload)."""
    calls = memory.get_tool_calls(run_id)
    events = []
    for c in calls:
        import json as _json
        args = _json.loads(c["args"]) if isinstance(c["args"], str) else c["args"]
        events.append({
            "type": c["tool"],
            "ts":   c["ts"],
            "data": args,
        })
    return events
