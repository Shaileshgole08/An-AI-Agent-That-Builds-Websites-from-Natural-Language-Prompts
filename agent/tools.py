"""
agent/tools.py — Tool registry, JSON schemas, and implementations
=================================================================
AGENT CONCEPT — ACT:
  The agent acts by calling tools. This file is the only place where
  tools are defined. The controller calls execute(action, ctx) and
  gets back {ok: bool, data|error: ...}.

  Every tool has:
    SCHEMA  — jsonschema for args validation
    _impl_* — the implementation function
    execute — dispatcher that validates → runs → returns result

  ctx (context dict) carries: api_key, project_id, run_id, spec,
  build_dir, api_key, approved flag.
"""

import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

import jsonschema

from agent import memory, guardrails, validator
from agent import llm as llm_mod
from agent import prompts as pr
from agent import trace

BASE_DIR = Path(__file__).parent.parent
SITES_DIR = BASE_DIR / "sites"

# ── JSON Schemas ───────────────────────────────────────────────────────────
SCHEMAS: dict[str, dict] = {
    "ask_user": {
        "type": "object",
        "required": ["questions"],
        "properties": {
            "questions": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": 3,
            }
        },
        "additionalProperties": False,
    },
    "plan_site": {
        "type": "object",
        "required": ["requirements"],
        "properties": {
            "requirements": {
                "type": "object",
                "required": ["business_type", "pages"],
                "properties": {
                    "business_type": {"type": "string"},
                    "tone":          {"type": "string"},
                    "pages": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["slug", "title"],
                            "properties": {
                                "slug":     {"type": "string"},
                                "title":    {"type": "string"},
                                "sections": {"type": "array", "items": {"type": "string"}},
                            }
                        }
                    },
                    "theme_intent": {"type": "string"},
                    "contact_info": {"type": "object"},
                    "task_list":    {"type": "array", "items": {"type": "string"}},
                },
            }
        },
        "additionalProperties": False,
    },
    "generate_theme": {
        "type": "object",
        "properties": {
            "spec": {"type": "object"},
        },
        "additionalProperties": False,
    },
    "generate_page": {
        "type": "object",
        "required": ["slug"],
        "properties": {
            "slug": {"type": "string"},
        },
        "additionalProperties": False,
    },
    "edit_page": {
        "type": "object",
        "required": ["slug", "instruction"],
        "properties": {
            "slug":        {"type": "string"},
            "instruction": {"type": "string"},
        },
        "additionalProperties": False,
    },
    "fetch_image": {
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {"type": "string"},
        },
        "additionalProperties": False,
    },
    "build_preview": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    "validate_site": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    "save_version": {
        "type": "object",
        "properties": {
            "note": {"type": "string"},
        },
        "additionalProperties": False,
    },
    "restore_version": {
        "type": "object",
        "required": ["version_num"],
        "properties": {
            "version_num": {"type": "integer"},
        },
        "additionalProperties": False,
    },
    "finish": {
        "type": "object",
        "required": ["summary"],
        "properties": {
            "summary": {"type": "string"},
        },
        "additionalProperties": False,
    },
    "export_zip": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
}


# ── Helpers ────────────────────────────────────────────────────────────────

def _build_dir(project_id: str) -> Path:
    d = SITES_DIR / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_html(raw: str) -> str:
    """Strip markdown fences and find the HTML document start."""
    text = raw.strip()
    text = re.sub(r"^```[a-z]*\n?", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\n?```$", "", text.strip())
    idx = text.lower().find("<!doctype")
    if idx == -1:
        idx = text.lower().find("<html")
    if idx != -1:
        text = text[idx:]
    return text


def _ok(data: Any) -> dict:
    return {"ok": True, "data": data}


def _err(msg: str) -> dict:
    return {"ok": False, "error": msg}


# ── Tool implementations ───────────────────────────────────────────────────

def _impl_ask_user(args: dict, ctx: dict) -> dict:
    """
    Pause the run and emit a 'question' event.
    The controller will set state='waiting_user' and return here when
    /api/runs/<run_id>/answer is called.
    """
    questions = args["questions"]
    # Hard cap: total ask_user calls per run
    total_asks = ctx.get("total_asks", 0) + 1
    if total_asks > 3:
        return _err("ask_user hard cap reached (max 3 questions total). Proceed without.")
    ctx["total_asks"] = total_asks

    trace.emit(ctx["run_id"], "question", {
        "questions": questions,
        "iteration": ctx.get("iteration", 0),
    })
    return _ok({"questions": questions, "paused": True})


def _impl_plan_site(args: dict, ctx: dict) -> dict:
    """
    PLAN step: store the site spec in the database and update the project.
    Marks each page as not yet generated.
    """
    req = args["requirements"]

    # Ensure each page has a 'generated' flag
    for page in req.get("pages", []):
        page.setdefault("sections", [])
        page.setdefault("generated", False)

    req.setdefault("task_list", [p["slug"] for p in req.get("pages", [])])
    req.setdefault("theme_generated", False)

    memory.update_project(ctx["project_id"], spec=req, state="planning")
    ctx["spec"] = req

    trace.emit(ctx["run_id"], "plan", {
        "spec": req,
        "iteration": ctx.get("iteration", 0),
    })
    return _ok({"spec": req, "pages": [p["slug"] for p in req.get("pages", [])]})


def _impl_generate_theme(args: dict, ctx: dict) -> dict:
    """
    ACT step: call the LLM to produce assets.css.
    Saves the file to the build directory.
    """
    spec = ctx.get("spec") or {}
    theme_intent = spec.get("theme_intent", "modern, clean, professional")

    system = pr.theme_system(theme_intent)
    user = (
        f"Generate shared CSS theme for a {spec.get('business_type','website')}.\n"
        f"Tone: {spec.get('tone','professional')}.\n"
        f"Theme intent: {theme_intent}.\n"
        f"Pages: {[p['slug'] for p in spec.get('pages',[])]}."
    )

    css = llm_mod.generate(ctx["api_key"], system, user,
                           max_tokens=3000, run_id=ctx["run_id"])
    # Strip fences
    css = re.sub(r"^```[a-z]*\n?", "", css.strip(), flags=re.IGNORECASE)
    css = re.sub(r"\n?```$", "", css.strip())

    build = _build_dir(ctx["project_id"])
    (build / "assets.css").write_text(css, encoding="utf-8")

    spec["theme_generated"] = True
    memory.update_project(ctx["project_id"], spec=spec)

    return _ok({"assets_css": f"/preview/{ctx['project_id']}/assets.css"})


def _impl_generate_page(args: dict, ctx: dict) -> dict:
    """
    ACT step: call the LLM to produce a full HTML page.
    Sanitizes the output and saves to the build directory.
    """
    slug = args["slug"]
    spec = ctx.get("spec") or {}

    page_spec = next((p for p in spec.get("pages", []) if p["slug"] == slug), None)
    if page_spec is None:
        return _err(f"Slug '{slug}' not in spec. Run plan_site first.")

    system = pr.page_system(page_spec, spec)
    user = (
        f"Generate the '{page_spec['title']}' page (slug: {slug}) "
        f"for a {spec.get('business_type','website')}.\n"
        f"Sections to include: {page_spec.get('sections', [])}.\n"
        f"User requirements: {guardrails.wrap_user_content(ctx.get('goal',''))}"
    )

    html_raw = llm_mod.generate(ctx["api_key"], system, user,
                                max_tokens=10000, run_id=ctx["run_id"])
    html = _clean_html(html_raw)
    html = guardrails.sanitize_html(html)

    build = _build_dir(ctx["project_id"])
    (build / f"{slug}.html").write_text(html, encoding="utf-8")

    # Mark as generated in spec
    page_spec["generated"] = True
    memory.update_project(ctx["project_id"], spec=spec)
    memory.upsert_page(ctx["project_id"], slug, page_spec["title"], html)

    return _ok({"slug": slug, "size_chars": len(html)})


def _impl_edit_page(args: dict, ctx: dict) -> dict:
    """
    ACT step (refinement): targeted edit of one existing page.
    Only the specified page changes; others are untouched.
    """
    slug        = args["slug"]
    instruction = args["instruction"]

    build  = _build_dir(ctx["project_id"])
    fpath  = build / f"{slug}.html"

    if not fpath.exists():
        return _err(f"Page '{slug}.html' does not exist. Generate it first.")

    existing_html = fpath.read_text(encoding="utf-8")

    system = pr.edit_system(instruction)
    user   = (
        f"Instruction: {instruction}\n\n"
        f"Current HTML of {slug}.html:\n{existing_html[:8000]}"
    )

    new_html_raw = llm_mod.generate(ctx["api_key"], system, user,
                                    max_tokens=10000, run_id=ctx["run_id"])
    new_html = _clean_html(new_html_raw)
    new_html = guardrails.sanitize_html(new_html)

    fpath.write_text(new_html, encoding="utf-8")

    spec = ctx.get("spec") or {}
    page_title = next((p["title"] for p in spec.get("pages",[]) if p["slug"]==slug), slug)
    memory.upsert_page(ctx["project_id"], slug, page_title, new_html)

    return _ok({"slug": slug, "edited": True})


def _impl_fetch_image(args: dict, ctx: dict) -> dict:
    """
    Return a royalty-free image URL or inline SVG placeholder.
    Uses Unsplash Source API (no key needed). Falls back to SVG if offline.
    """
    query = args["query"]
    slug_query = re.sub(r"[^a-z0-9]", "-", query.lower())[:60]

    # Try picsum for a generic photo (always available, no auth)
    # We use a deterministic seed so the same query gives the same image
    seed = abs(hash(query)) % 1000
    url = f"https://picsum.photos/seed/{seed}/800/500"
    alt = query

    # Provide inline SVG as fallback (safe, no network needed)
    svg_placeholder = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="500" '
        f'viewBox="0 0 800 500"><rect width="800" height="500" fill="#e5e7eb"/>'
        f'<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" '
        f'font-family="sans-serif" font-size="24" fill="#6b7280">{query}</text></svg>'
    )

    return _ok({"url": url, "alt": alt, "svg_fallback": svg_placeholder})


def _impl_build_preview(args: dict, ctx: dict) -> dict:
    """
    Assemble pages and return the preview URL.
    Pages are already on disk; this just validates they exist and
    returns the URL structure for the SSE client to load.
    """
    project_id = ctx["project_id"]
    build = _build_dir(project_id)
    spec  = ctx.get("spec") or {}

    pages_built = []
    for page_spec in spec.get("pages", []):
        slug  = page_spec["slug"]
        fpath = build / f"{slug}.html"
        if fpath.exists():
            pages_built.append({
                "slug":  slug,
                "title": page_spec["title"],
                "url":   f"/preview/{project_id}/{slug}.html",
            })

    if not pages_built:
        return _err("No pages found in build directory. Generate pages first.")

    memory.update_project(project_id, state="preview_ready")

    return _ok({
        "preview_url":  f"/preview/{project_id}/index.html",
        "pages":        pages_built,
        "assets_url":   f"/preview/{project_id}/assets.css",
    })


def _impl_validate_site(args: dict, ctx: dict) -> dict:
    """
    OBSERVE step: run the rule-based validator and return the structured report.
    The controller will read errors and decide whether to fix or finish.
    """
    build  = _build_dir(ctx["project_id"])
    spec   = ctx.get("spec") or {}
    report = validator.validate_site(build, spec)

    trace.emit(ctx["run_id"], "validation", {
        "report":    report,
        "iteration": ctx.get("iteration", 0),
    })

    return _ok(report)


def _impl_save_version(args: dict, ctx: dict) -> dict:
    """Snapshot current pages as a named version."""
    note    = args.get("note", "")
    version = memory.save_version(ctx["project_id"], note)

    trace.emit(ctx["run_id"], "version", {
        "version_num": version,
        "note":        note,
        "iteration":   ctx.get("iteration", 0),
    })
    return _ok({"version_num": version})


def _impl_restore_version(args: dict, ctx: dict) -> dict:
    """Restore pages from a previous version snapshot."""
    version_num = args["version_num"]
    ok = memory.restore_version(ctx["project_id"], version_num)
    if not ok:
        return _err(f"Version {version_num} not found.")
    return _ok({"restored": version_num})


def _impl_finish(args: dict, ctx: dict) -> dict:
    """
    PRESENT step: declare the goal met.
    Builds final preview links and stores them for the UI.
    """
    summary    = args["summary"]
    project_id = ctx["project_id"]
    spec       = ctx.get("spec") or {}

    build  = _build_dir(project_id)
    pages  = []
    for page_spec in spec.get("pages", []):
        slug = page_spec["slug"]
        if (build / f"{slug}.html").exists():
            pages.append({
                "slug":  slug,
                "title": page_spec["title"],
                "url":   f"/preview/{project_id}/{slug}.html",
            })

    memory.update_project(project_id, state="preview_ready")

    return _ok({
        "summary":     summary,
        "preview_url": f"/preview/{project_id}/index.html",
        "pages":       pages,
        "done":        True,
    })


def _impl_export_zip(args: dict, ctx: dict) -> dict:
    """Package the current build directory as a ZIP in memory."""
    build = _build_dir(ctx["project_id"])
    buf   = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in build.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(build))
    buf.seek(0)

    # Save ZIP to disk so Flask can serve it
    zip_path = build / "export.zip"
    zip_path.write_bytes(buf.getvalue())

    return _ok({
        "zip_url":  f"/api/projects/{ctx['project_id']}/export",
        "size_kb":  round(len(buf.getvalue()) / 1024, 1),
    })


# ── Dispatcher ─────────────────────────────────────────────────────────────

_IMPLS = {
    "ask_user":        _impl_ask_user,
    "plan_site":       _impl_plan_site,
    "generate_theme":  _impl_generate_theme,
    "generate_page":   _impl_generate_page,
    "edit_page":       _impl_edit_page,
    "fetch_image":     _impl_fetch_image,
    "build_preview":   _impl_build_preview,
    "validate_site":   _impl_validate_site,
    "save_version":    _impl_save_version,
    "restore_version": _impl_restore_version,
    "finish":          _impl_finish,
    "export_zip":      _impl_export_zip,
}


def validate_args(tool: str, args: dict) -> tuple[bool, str]:
    """Validate args against the tool's JSON schema.
    Returns (ok, error_message).
    """
    schema = SCHEMAS.get(tool)
    if schema is None:
        return False, f"No schema for tool '{tool}'"
    try:
        jsonschema.validate(args, schema)
        return True, ""
    except jsonschema.ValidationError as e:
        return False, f"Args schema error for '{tool}': {e.message}"


def execute(action: dict, ctx: dict) -> dict:
    """
    Validate and run a tool action.

    action = {"thought": "...", "tool": "...", "args": {...}}
    ctx    = runtime context dict

    Returns {"ok": bool, "data"|"error": ...}
    Always safe to call — never raises.
    """
    tool = action.get("tool", "")
    args = action.get("args", {})

    # Allow-list check
    allowed, reason = guardrails.check_tool(tool)
    if not allowed:
        return _err(reason)

    # Schema validation
    ok, reason = validate_args(tool, args)
    if not ok:
        return _err(reason)

    impl = _IMPLS.get(tool)
    if impl is None:
        return _err(f"Tool '{tool}' has no implementation.")

    try:
        result = impl(args, ctx)
    except Exception as e:
        result = _err(f"Tool '{tool}' raised an exception: {e}")

    return result
