"""
app.py — Flask application for WebCraft AI (agent edition)
===========================================================
Thin HTTP layer.  All logic lives in agent/.

Routes:
  GET  /                              SPA shell
  POST /api/projects                  create project + start run
  GET  /api/runs/<run_id>/events      SSE stream
  POST /api/runs/<run_id>/answer      answer clarifying questions
  POST /api/projects/<pid>/refine     start refinement run
  GET  /api/projects/<pid>/preview    preview URL + version list
  GET  /preview/<pid>/<path>          serve built files (CSP headers)
  GET  /api/projects/<pid>/versions   list versions
  POST /api/projects/<pid>/versions/<n>/restore  undo/restore
  POST /api/projects/<pid>/approve    record explicit approval
  POST /api/projects/<pid>/deploy     deploy (requires approval)
  GET  /api/projects/<pid>/export     ZIP download
  GET  /api/projects                  list all projects

Legacy compatibility (kept so old bookmarks work):
  POST /api/clarify
  POST /api/generate
"""

import os
import time
import io
import zipfile
from pathlib import Path
from flask import (Flask, Response, jsonify, render_template,
                   request, send_file, stream_with_context, abort)
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

from agent import memory, trace, controller as ctrl

BASE_DIR  = Path(__file__).parent
SITES_DIR = BASE_DIR / "sites"

app = Flask(__name__)
CORS(app)

API_KEY = os.getenv("OPENROUTER_API_KEY", "")


# ── Helpers ────────────────────────────────────────────────────────────────

def _require_key():
    if not API_KEY:
        return jsonify({"error": "OPENROUTER_API_KEY not set in .env"}), 500
    return None

def _json_err(msg: str, code: int = 400):
    return jsonify({"error": msg}), code


# ── SPA ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


# ── Project creation ───────────────────────────────────────────────────────

@app.route("/api/projects", methods=["POST"])
def create_project():
    """
    Create a project and start the agent run.
    Body: { "prompt": "..." }
    Returns: { "projectId": "...", "runId": "..." }
    """
    err = _require_key()
    if err:
        return err

    data   = request.get_json(force=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return _json_err("prompt is required")

    # ── GUARDRAIL: moderate before creating anything ──────────────
    from agent import guardrails
    ok, reason = guardrails.moderate(prompt)
    if not ok:
        return _json_err(reason, 400)

    safe, inj_reason = guardrails.check_injection(prompt)
    if not safe:
        return _json_err(inj_reason, 400)
    # ──────────────────────────────────────────────────────────────

    project_id = memory.create_project(prompt)
    run_id     = ctrl.start_run(project_id, prompt, API_KEY)

    return jsonify({"projectId": project_id, "runId": run_id}), 201


@app.route("/api/projects", methods=["GET"])
def list_projects():
    return jsonify(memory.list_projects())


# ── SSE stream ─────────────────────────────────────────────────────────────

@app.route("/api/runs/<run_id>/events")
def run_events(run_id: str):
    """
    Server-Sent Events stream for a run.
    The browser subscribes here and receives every thought/tool_call/
    observation/question/validation/done/error event in real time.
    """
    def _gen():
        yield ": connected\n\n"
        yield from trace.subscribe(run_id, timeout=300)

    return Response(
        stream_with_context(_gen()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control":    "no-cache",
            "X-Accel-Buffering": "no",
            "Connection":       "keep-alive",
        },
    )


# ── Answer clarifying questions ────────────────────────────────────────────

@app.route("/api/runs/<run_id>/answer", methods=["POST"])
def run_answer(run_id: str):
    """
    Resume a paused run by supplying answers to clarifying questions.
    Body: { "answers": ["answer1", "answer2", ...] }
    """
    data    = request.get_json(force=True) or {}
    answers = data.get("answers", [])
    if not isinstance(answers, list):
        return _json_err("answers must be a list")

    ctrl.submit_answer(run_id, answers)
    return jsonify({"ok": True})


# ── Refinement ─────────────────────────────────────────────────────────────

@app.route("/api/projects/<project_id>/refine", methods=["POST"])
def refine(project_id: str):
    """
    Start a refinement run on an existing project.
    Body: { "instruction": "Add a pricing section" }
    """
    err = _require_key()
    if err:
        return err

    project = memory.get_project(project_id)
    if not project:
        return _json_err("project not found", 404)

    data        = request.get_json(force=True) or {}
    instruction = (data.get("instruction") or "").strip()
    if not instruction:
        return _json_err("instruction is required")

    run_id = ctrl.start_run(
        project_id,
        project["goal"],
        API_KEY,
        refine_instruction=instruction,
    )
    return jsonify({"runId": run_id}), 201


# ── Preview ────────────────────────────────────────────────────────────────

@app.route("/api/projects/<project_id>/preview")
def project_preview(project_id: str):
    project = memory.get_project(project_id)
    if not project:
        return _json_err("project not found", 404)

    spec     = project.get("spec") or {}
    pages    = [
        {"slug": p["slug"], "title": p["title"],
         "url": f"/preview/{project_id}/{p['slug']}.html"}
        for p in spec.get("pages", [])
        if (SITES_DIR / project_id / f"{p['slug']}.html").exists()
    ]
    versions = memory.list_versions(project_id)

    return jsonify({
        "previewUrl": f"/preview/{project_id}/index.html",
        "pages":      pages,
        "versions":   versions,
    })


@app.route("/preview/<project_id>/assets.css")
def serve_assets(project_id: str):
    path = SITES_DIR / project_id / "assets.css"
    if not path.exists():
        abort(404)
    return send_file(path, mimetype="text/css")


@app.route("/preview/<project_id>/<path:filename>")
def serve_preview(project_id: str, filename: str):
    """
    Serve a generated HTML page with security headers.
    Content-Security-Policy restricts what the generated site can do.
    """
    safe_path = (SITES_DIR / project_id / filename).resolve()
    # Path traversal guard
    if not str(safe_path).startswith(str((SITES_DIR / project_id).resolve())):
        abort(403)
    if not safe_path.exists():
        abort(404)

    resp = send_file(safe_path)
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self' https://fonts.googleapis.com https://fonts.gstatic.com "
        "https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "img-src 'self' data: https://picsum.photos https://images.unsplash.com; "
        "frame-ancestors 'self';"
    )
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    return resp


# ── Versions ───────────────────────────────────────────────────────────────

@app.route("/api/projects/<project_id>/versions")
def list_versions(project_id: str):
    return jsonify(memory.list_versions(project_id))


@app.route("/api/projects/<project_id>/versions/<int:version_num>/restore",
           methods=["POST"])
def restore_version(project_id: str, version_num: int):
    ok = memory.restore_version(project_id, version_num)
    if not ok:
        return _json_err(f"Version {version_num} not found", 404)

    # Rebuild preview after restore
    spec  = (memory.get_project(project_id) or {}).get("spec", {})
    pages = [
        {"slug": p["slug"], "title": p["title"],
         "url": f"/preview/{project_id}/{p['slug']}.html"}
        for p in spec.get("pages", [])
    ]
    return jsonify({"ok": True, "restored": version_num, "pages": pages})


# ── Approval & Deploy ──────────────────────────────────────────────────────

@app.route("/api/projects/<project_id>/approve", methods=["POST"])
def approve(project_id: str):
    """Record that the user has approved this exact build for deployment."""
    project = memory.get_project(project_id)
    if not project:
        return _json_err("project not found", 404)
    memory.approve_project(project_id)
    return jsonify({"ok": True, "approved": True})


@app.route("/api/projects/<project_id>/deploy", methods=["POST"])
def deploy(project_id: str):
    """
    Deploy the site (Netlify or similar).
    Hard rule: refuses if the user has not approved.
    """
    project = memory.get_project(project_id)
    if not project:
        return _json_err("project not found", 404)

    if not project.get("approved"):
        return _json_err(
            "Deployment requires explicit user approval. "
            "Call POST /api/projects/<id>/approve first.", 403
        )

    # Netlify deploy is optional — configure NETLIFY_AUTH_TOKEN + NETLIFY_SITE_ID
    netlify_token   = os.getenv("NETLIFY_AUTH_TOKEN")
    netlify_site_id = os.getenv("NETLIFY_SITE_ID")

    if not netlify_token or not netlify_site_id:
        return jsonify({
            "ok":      False,
            "message": "Deploy not configured. Set NETLIFY_AUTH_TOKEN and NETLIFY_SITE_ID in .env to enable.",
            "preview": f"/preview/{project_id}/index.html",
        })

    # TODO: implement Netlify ZIP deploy via their API
    # For now, return a clear "not configured" response
    return jsonify({
        "ok":     False,
        "message": "Netlify deploy support coming soon. Download the ZIP and deploy manually.",
    })


# ── Export ZIP ─────────────────────────────────────────────────────────────

@app.route("/api/projects/<project_id>/export")
def export_zip(project_id: str):
    build = SITES_DIR / project_id
    if not build.exists():
        return _json_err("No build found for this project", 404)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in build.rglob("*"):
            if f.is_file() and f.suffix != ".zip":
                zf.write(f, f.relative_to(build))
    buf.seek(0)

    slug = memory.get_project(project_id)
    name = (slug["goal"][:30] if slug else "website").replace(" ", "-").lower()
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"{name}.zip",
    )


# ── Legacy endpoints (backward compatibility) ──────────────────────────────

@app.route("/api/clarify", methods=["POST"])
def legacy_clarify():
    """Kept for backward compatibility. Wraps the new agent flow."""
    err = _require_key()
    if err:
        return err
    data   = request.get_json(force=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return _json_err("prompt is required")
    # Return generic questions using the old agent module if still present
    try:
        import agent as old_agent   # noqa: F401 — may not exist
        from agent.llm import MOCK_SCRIPT
        return jsonify({"questions": [
            "What is the main purpose of this website?",
            "Who is the target audience?",
            "What colour scheme do you prefer?",
            "Which pages do you need (e.g. Home, About, Contact)?",
            "Any specific features (gallery, booking form, blog)?",
            "What visual style — modern, minimal, bold, elegant?",
        ]})
    except Exception:
        return _json_err("Legacy clarify not available", 501)


@app.route("/api/generate", methods=["POST"])
def legacy_generate():
    """Kept for backward compatibility — redirects to new project flow."""
    err = _require_key()
    if err:
        return err
    data   = request.get_json(force=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return _json_err("prompt is required")
    project_id = memory.create_project(prompt)
    run_id     = ctrl.start_run(project_id, prompt, API_KEY)
    return jsonify({
        "projectId": project_id,
        "runId":     run_id,
        "message":   "Use GET /api/runs/{runId}/events to stream progress.",
    })


# ── Entry point ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)
