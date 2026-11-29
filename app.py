"""
Flask backend for the WebCraft AI Website Builder Agent.

Primary Agent Endpoints:
  POST /api/agent/chat                     - SSE stream of agent reasoning, tool calls, and website updates
  POST /api/agent/reset                    - Create a fresh agent session
  GET  /api/agent/session/<session_id>     - Fetch current session state & HTML
  POST /api/agent/session/<session_id>/restore - Restore a previous generated version
  GET  /preview/<session_id>               - Serve the generated website HTML directly

Legacy Endpoints (preserved for compatibility):
  POST /api/clarify
  POST /api/generate
"""

from __future__ import annotations

import json
import os
from flask import Flask, Response, jsonify, render_template, request, stream_with_context
from flask_cors import CORS
from dotenv import load_dotenv

from agent import AgentSession, WebsiteAgent, run_clarify, run_generate

load_dotenv()

app = Flask(__name__)
CORS(app)

# In-memory session store (keyed by session_id)
SESSIONS: dict[str, AgentSession] = {}


def _get_api_key() -> str:
    return (os.getenv("GEMINI_API_KEY") or "").strip()


def _get_or_create_session(session_id: str | None) -> AgentSession:
    if session_id and session_id in SESSIONS:
        return SESSIONS[session_id]
    session = AgentSession(session_id=session_id) if session_id else AgentSession()
    SESSIONS[session.session_id] = session
    return session


# ---------------------------------------------------------------------------
# UI & Live Preview Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/preview/<session_id>")
def preview_site(session_id: str):
    session = SESSIONS.get(session_id)
    if not session or not session.current_html:
        return (
            "<!DOCTYPE html><html><body style='font-family:sans-serif;padding:2rem;'>"
            "<h2>No website generated yet for this session.</h2></body></html>",
            404,
        )
    return Response(session.current_html, mimetype="text/html")


# ---------------------------------------------------------------------------
# Agent Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/agent/reset", methods=["POST"])
def agent_reset():
    data = request.get_json(silent=True) or {}
    old_id = data.get("session_id")
    if old_id and old_id in SESSIONS:
        del SESSIONS[old_id]
    session = AgentSession()
    SESSIONS[session.session_id] = session
    return jsonify({"session_id": session.session_id})


@app.route("/api/agent/session/<session_id>", methods=["GET"])
def agent_get_session(session_id: str):
    session = SESSIONS.get(session_id)
    if not session:
        return jsonify({"error": "Session not found"}), 404
    return jsonify({
        "summary": session.to_summary(),
        "html": session.current_html,
    })


@app.route("/api/agent/session/<session_id>/restore", methods=["POST"])
def agent_restore_version(session_id: str):
    session = SESSIONS.get(session_id)
    if not session:
        return jsonify({"error": "Session not found"}), 404

    data = request.get_json(silent=True) or {}
    try:
        version_num = int(data.get("version"))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid integer 'version' is required"}), 400

    restored = session.restore_version(version_num)
    if not restored:
        return jsonify({"error": f"Version {version_num} not found"}), 404

    return jsonify({
        "html": restored["html"],
        "version": restored["version"],
        "label": restored["label"],
        "validation": restored["validation"],
        "summary": session.to_summary(),
    })


@app.route("/api/agent/chat", methods=["POST"])
def agent_chat():
    data = request.get_json(force=True, silent=True) or {}
    session_id = (data.get("session_id") or "").strip() or None
    message = (data.get("message") or "").strip()
    skip_questions = bool(data.get("skip_questions", False))

    if not message and not skip_questions:
        return jsonify({"error": "message is required"}), 400

    api_key = _get_api_key()
    if not api_key:
        return jsonify({"error": "GEMINI_API_KEY is missing in .env"}), 500

    session = _get_or_create_session(session_id)
    agent = WebsiteAgent(api_key=api_key)

    def event_stream():
        # Immediately emit session_id so client stays synced
        yield f"data: {json.dumps({'type': 'session', 'session_id': session.session_id})}\n\n"
        try:
            for event in agent.run_turn_stream(session, message, skip_questions=skip_questions):
                yield f"data: {json.dumps(event)}\n\n"
        except Exception as exc:
            app.logger.exception("Agent stream error")
            yield f"data: {json.dumps({'type': 'error', 'error': str(exc)})}\n\n"

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Legacy Endpoints (kept for backward compatibility)
# ---------------------------------------------------------------------------

@app.route("/api/clarify", methods=["POST"])
def clarify():
    data = request.get_json(force=True, silent=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"error": "prompt is required"}), 400

    try:
        questions = run_clarify(prompt, _get_api_key())
        return jsonify({"questions": questions})
    except Exception as exc:
        app.logger.error("Clarify error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/generate", methods=["POST"])
def generate():
    data = request.get_json(force=True, silent=True) or {}
    prompt = (data.get("prompt") or "").strip()
    answers = (data.get("answers") or "").strip()

    if not prompt:
        return jsonify({"error": "prompt is required"}), 400
    if not answers:
        return jsonify({"error": "answers are required"}), 400

    try:
        html = run_generate(prompt, answers, _get_api_key())
        return jsonify({"html": html})
    except Exception as exc:
        app.logger.error("Generate error: %s", exc)
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app.run(debug=True, port=5000)
