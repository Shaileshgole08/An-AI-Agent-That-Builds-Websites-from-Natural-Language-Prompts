"""
Website Generator Agent — Autonomous multi-step agent powered by Google Gemini
Function Calling (ReAct tool-use loop).

Flow per user turn:
1. User sends a natural language prompt (new website or follow-up edit).
2. Agent autonomously plans (create_design_plan), asks clarifying questions ONLY
   when truly ambiguous (ask_user), builds or patches code (write_website /
   patch_website / read_website), and self-validates (validate_website).
3. If validation finds issues, the agent repairs them in-loop before replying.
4. Streams live agent events (status, tool_call, tool_result, plan,
   website_updated, questions, message, done) for real-time UI feedback.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterator

import httpx

from tools import (
    TOOL_DECLARATIONS,
    extract_html_part,
    sanitize_html_output,
    validate_html,
)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
REQUEST_TIMEOUT = 120  # seconds
MAX_AGENT_STEPS = 8


# ---------------------------------------------------------------------------
# System Prompt
# ---------------------------------------------------------------------------

AGENT_SYSTEM_PROMPT = """You are WebCraft AI, an autonomous senior web designer and full-stack frontend agent.
Your mission is to turn ANY natural language request into a production-quality, visually stunning, fully scrollable, self-contained HTML5 website, and iteratively refine it through conversation.

AVAILABLE TOOLS:
- ask_user: Ask 3-4 smart, context-specific clarifying questions to personalize the website (brand name, style, audience, etc.). ALWAYS call this FIRST on a new build request.
- create_design_plan: Define the site's name, purpose, aesthetic direction, color palette, Google Fonts pairing, page sections, and interactive JS features.
- write_website: Write a complete, self-contained HTML5 document (<!DOCTYPE html>...</html>) with embedded <style> and <script>.
- read_website: Inspect the current HTML (summary, head, css, body, js, or full) before editing.
- patch_website: Apply targeted search-and-replace edits for follow-up modifications or bug fixes.
- validate_website: Audit the current website HTML for structure, responsiveness, CSS/JS brace balance, scrolling, accessibility, and placeholder text.

WORKFLOW RULES:
1. New Website Build:
   - Step 0: Call `ask_user` with 3-4 smart, contextual questions tailored to the prompt type. For example:
     * E-commerce prompt → Ask: brand name, product categories, target demographic, preferred visual style
     * Portfolio prompt → Ask: person's name & profession, number of projects, color mood, include blog?
     * Restaurant prompt → Ask: restaurant name, cuisine type, ambiance, online ordering needed?
     * SaaS prompt → Ask: product name, key benefit, pricing tiers, CTA action
     Always include a question about the brand/business name and visual style preference.
   - Step 1: After receiving answers (or if user skips), call `create_design_plan` incorporating the user's preferences.
   - Step 2: Call `write_website` with a MASSIVE, rich, multi-section website following these strict requirements:
     * 300+ lines minimum of clean, semantic HTML5/CSS3/JS
     * ZERO placeholder text — write compelling, realistic copy throughout
     * CSS custom properties in :root for theming (--primary, --accent, --bg, --text, etc.)
     * Modern CSS: Grid + Flexbox layouts, clamp() for responsive typography, backdrop-filter for glassmorphism where appropriate
     * Google Fonts via @import rule in <style>
     * Fully responsive with @media queries for tablet (768px) and mobile (480px)
     * body { min-height: 100vh; overflow-y: auto; overflow-x: hidden; margin: 0; } — NEVER use overflow: hidden on html/body
     * Smooth scroll-behavior: smooth on html
     * Rich interactive JavaScript:
       - Sticky/shrinking navbar on scroll
       - Mobile hamburger menu with slide animation
       - Scroll-reveal animations (IntersectionObserver)
       - Domain-specific interactivity (e.g., product filters, cart, accordion FAQ, form validation, tabs, modals, counters)
     * Inline SVG icons (no external icon libraries)
     * Subtle CSS animations and transitions (hover effects, gradient shifts, fade-ins)
     * At least 5-6 distinct content sections with realistic, detailed content
     * Professional color palette with proper contrast ratios
   - Step 3: Call `validate_website`. If `valid` is false or errors appear, fix them immediately with `patch_website` or `write_website` and call `validate_website` again.
   - Step 4: Finish with a concise summary of what you built and 2-3 ideas for follow-up refinements.

2. Follow-Up Edits (when a website already exists):
   - Do NOT call ask_user for follow-up edits on an existing website.
   - Call `read_website` (e.g. part="summary", "css", "body", or "js") to inspect the existing code before editing.
   - Prefer `patch_website` for focused changes (colors, typography, adding/modifying a section, fixing JS). Use `write_website` only for full redesigns.
   - Always call `validate_website` after modifying the HTML.
   - Explain clearly what you changed.

QUALITY & SCROLLING STANDARDS FOR GENERATED WEBSITES:
- The generated website MUST scroll freely vertically! Always style `body { min-height: 100vh; overflow-y: auto; overflow-x: hidden; margin: 0; }`. NEVER put `overflow: hidden` or fixed `height: 100vh` on `html` or `body`!
- Must start with <!DOCTYPE html> and include <html lang="en">, <meta charset="UTF-8">, <meta name="viewport" content="width=device-width, initial-scale=1.0">, and a descriptive <title>.
- Use crisp inline SVGs or styled CSS art for visual elements. If using external <img> tags, always add clean onerror fallback styling so images never show broken icons.
- Never output raw HTML in your final chat message; always deliver websites via `write_website` or `patch_website`.
"""


# ---------------------------------------------------------------------------
# Session State
# ---------------------------------------------------------------------------

@dataclass
class AgentSession:
    """Holds conversation history, current website artifact, and version history."""

    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    history: list[dict[str, Any]] = field(default_factory=list)
    current_html: str = ""
    design_plan: dict[str, Any] | None = None
    versions: list[dict[str, Any]] = field(default_factory=list)
    pending_questions: list[str] | None = None
    last_validation: dict[str, Any] | None = None

    def add_version(self, html: str, label: str, validation: dict[str, Any]) -> dict[str, Any]:
        version_num = len(self.versions) + 1
        entry = {
            "version": version_num,
            "label": label,
            "html": html,
            "validation": validation,
            "timestamp": time.strftime("%H:%M:%S"),
        }
        self.versions.append(entry)
        self.current_html = html
        self.last_validation = validation
        return entry

    def restore_version(self, version_num: int) -> dict[str, Any] | None:
        for entry in self.versions:
            if entry["version"] == version_num:
                self.current_html = entry["html"]
                self.last_validation = entry["validation"]
                return entry
        return None

    def to_summary(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "has_website": bool(self.current_html),
            "design_plan": self.design_plan,
            "last_validation": self.last_validation,
            "versions": [
                {
                    "version": v["version"],
                    "label": v["label"],
                    "timestamp": v["timestamp"],
                    "score": v["validation"].get("score", 0),
                }
                for v in self.versions
            ],
        }


# ---------------------------------------------------------------------------
# Gemini API Caller
# ---------------------------------------------------------------------------

def _get_model_name() -> str:
    return os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL


def _call_gemini(
    api_key: str,
    contents: list[dict[str, Any]],
    system_prompt: str,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int = 8192,
    temperature: float = 0.7,
    model: str | None = None,
) -> dict[str, Any]:
    """Call Gemini generateContent and return the raw JSON response. Retries on 429/503."""
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured. Add GEMINI_API_KEY=your_key to the .env file."
        )

    model_name = model or _get_model_name()
    url = f"{GEMINI_API_BASE}/{model_name}:generateContent?key={api_key}"

    payload: dict[str, Any] = {
        "contents": contents,
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "generationConfig": {
            "maxOutputTokens": max_tokens,
            "temperature": temperature,
        },
    }
    if tools:
        payload["tools"] = [{"functionDeclarations": tools}]

    max_retries = 4
    delay = 2.5

    for attempt in range(max_retries):
        response = httpx.post(url, json=payload, timeout=REQUEST_TIMEOUT)

        if response.status_code == 200:
            data = response.json()
            if "candidates" not in data or not data["candidates"]:
                raise RuntimeError(f"Empty Gemini response: {data}")
            return data

        if response.status_code in (429, 503) and attempt < max_retries - 1:
            time.sleep(delay * (attempt + 1))
            continue

        try:
            err = response.json().get("error", {})
            msg = err.get("message", response.text)
        except Exception:
            msg = response.text
        raise RuntimeError(f"Gemini API error {response.status_code}: {msg}")

    raise RuntimeError("Gemini API unavailable after retries — please try again shortly.")


# ---------------------------------------------------------------------------
# Website Agent
# ---------------------------------------------------------------------------

class WebsiteAgent:
    """Autonomous multi-step Website Builder Agent using Gemini tool calling."""

    def __init__(self, api_key: str, model: str | None = None) -> None:
        self.api_key = api_key
        self.model = model

    def run_turn_stream(
        self,
        session: AgentSession,
        user_message: str,
        skip_questions: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """
        Execute one conversational turn of the agent loop, yielding structured events.
        """
        clean_msg = (user_message or "").strip()
        if not clean_msg and not skip_questions:
            yield {"type": "error", "error": "Message cannot be empty."}
            return

        # Build the user prompt for this turn
        if session.pending_questions:
            if skip_questions:
                turn_text = (
                    "Skip any questions and make smart, tasteful design choices "
                    "based on my request. Build the complete website now."
                )
            else:
                turn_text = (
                    f"Here are my answers to your questions:\n{clean_msg}\n\n"
                    "Please design and build the complete website now."
                )
            session.pending_questions = None
        else:
            turn_text = clean_msg or "Build the complete website now using your best design judgment."

        if session.current_html:
            turn_text += (
                "\n\n[Context: A website already exists in this workspace "
                f"(v{len(session.versions)}, {len(session.current_html.splitlines())} lines). "
                "Inspect with read_website if needed, apply patch_website or write_website, and validate_website.]"
            )

        session.history.append({"role": "user", "parts": [{"text": turn_text}]})

        yield {"type": "status", "message": "Agent is reasoning…"}
        nudged_write = False

        for step in range(1, MAX_AGENT_STEPS + 1):
            try:
                data = _call_gemini(
                    api_key=self.api_key,
                    contents=session.history,
                    system_prompt=AGENT_SYSTEM_PROMPT,
                    tools=TOOL_DECLARATIONS,
                    max_tokens=32768,
                    temperature=0.65,
                    model=self.model,
                )
            except Exception as exc:
                yield {"type": "error", "error": str(exc)}
                return

            candidate = data["candidates"][0]
            content = candidate.get("content") or {}
            parts = content.get("parts") or []

            # Preserve exact model content (including thoughtSignature if present)
            session.history.append(content)

            function_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            text_chunks = [
                p["text"]
                for p in parts
                if "text" in p and not p.get("thought")
            ]
            thought_chunks = [
                p["text"]
                for p in parts
                if "text" in p and p.get("thought")
            ]

            for thought in thought_chunks:
                if thought.strip():
                    yield {"type": "thought", "content": thought.strip()}

            # Case 1: Model wants to call one or more tools
            if function_calls:
                function_responses: list[dict[str, Any]] = []
                should_pause_for_user = False

                for fc in function_calls:
                    name = fc.get("name", "")
                    args = fc.get("args") or {}

                    yield {
                        "type": "tool_call",
                        "step": step,
                        "name": name,
                        "args": self._summarize_args(name, args),
                    }

                    result, extra_events, pause = self._execute_tool(session, name, args)

                    yield {
                        "type": "tool_result",
                        "step": step,
                        "name": name,
                        "result": self._summarize_result(name, result),
                    }

                    for ev in extra_events:
                        yield ev

                    function_responses.append({
                        "functionResponse": {
                            "name": name,
                            "response": result,
                        }
                    })

                    if pause:
                        should_pause_for_user = True

                session.history.append({"role": "user", "parts": function_responses})

                if should_pause_for_user:
                    yield {"type": "done", "session": session.to_summary()}
                    return

                yield {"type": "status", "message": f"Step {step} complete — continuing…"}
                continue

            # Case 2: Model responded with text only (no tool calls)
            reply_text = "\n".join(text_chunks).strip()

            # Resilience fallback: if the model emitted raw HTML in text instead of calling write_website
            if "<!doctype html" in reply_text.lower() or "<html" in reply_text.lower():
                captured_html = sanitize_html_output(reply_text)
                validation = validate_html(captured_html)
                ver = session.add_version(
                    captured_html,
                    "Generated website",
                    validation,
                )
                yield {
                    "type": "website_updated",
                    "html": captured_html,
                    "version": ver["version"],
                    "label": ver["label"],
                    "validation": validation,
                }
                reply_text = (
                    f"I have generated **v{ver['version']}** of your website "
                    f"({validation['metrics'].get('lines', 0)} lines, "
                    f"validation score: {validation['score']}/100). "
                    "You can inspect it in Preview or ask me to refine any section!"
                )
            elif not session.current_html and not nudged_write and step < MAX_AGENT_STEPS:
                # Ensure the agent never exits empty-handed on a build prompt
                nudged_write = True
                session.history.append({
                    "role": "user",
                    "parts": [{
                        "text": (
                            "Do not reply with just text. You MUST call a tool now. "
                            "If this is a new build, call create_design_plan first, then write_website with a complete, "
                            "rich, 300+ line HTML5 document. Include CSS custom properties, @media queries, "
                            "Google Fonts, and interactive JavaScript."
                        )
                    }],
                })
                yield {"type": "status", "message": "Generating website code…"}
                continue

            if reply_text:
                yield {"type": "message", "content": reply_text}

            yield {"type": "done", "session": session.to_summary()}
            return

        # Reached max steps
        yield {
            "type": "message",
            "content": (
                "I reached the maximum reasoning steps for this turn. "
                + (
                    "Your latest website version is ready in the Preview tab — let me know what you'd like to adjust!"
                    if session.current_html
                    else "Please try rephrasing or giving a bit more detail."
                )
            ),
        }
        yield {"type": "done", "session": session.to_summary()}

    def _execute_tool(
        self,
        session: AgentSession,
        name: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        """Run a tool and return (response_dict, emitted_ui_events, pause_for_user)."""
        events: list[dict[str, Any]] = []

        if name == "ask_user":
            questions = [str(q).strip() for q in (args.get("questions") or []) if str(q).strip()]
            reason = str(args.get("reason") or "A few quick details will help tailor the site.").strip()
            if not questions:
                return {"status": "error", "error": "No questions provided."}, events, False
            session.pending_questions = questions
            events.append({
                "type": "questions",
                "reason": reason,
                "questions": questions,
            })
            return {
                "status": "waiting_for_user",
                "message": "Questions have been shown to the user. Wait for their reply.",
            }, events, True

        if name == "create_design_plan":
            plan = {
                "site_name": args.get("site_name", "Untitled Site"),
                "purpose": args.get("purpose", ""),
                "aesthetic": args.get("aesthetic", "Modern"),
                "color_palette": args.get("color_palette") or [],
                "typography": args.get("typography", "Inter"),
                "sections": args.get("sections") or [],
                "interactive_features": args.get("interactive_features") or [],
            }
            session.design_plan = plan
            events.append({"type": "plan", "plan": plan})
            return {"status": "ok", "plan": plan}, events, False

        if name == "write_website":
            raw_html = str(args.get("html") or "")
            summary = str(args.get("summary") or "Website build").strip()
            html = sanitize_html_output(raw_html)
            if not html:
                return {"status": "error", "error": "Empty HTML provided."}, events, False
            validation = validate_html(html)
            ver = session.add_version(html, summary, validation)
            events.append({
                "type": "website_updated",
                "html": html,
                "version": ver["version"],
                "label": ver["label"],
                "validation": validation,
            })
            return {
                "status": "ok",
                "version": ver["version"],
                "bytes": len(html.encode("utf-8")),
                "lines": len(html.splitlines()),
                "validation_preview": {
                    "valid": validation["valid"],
                    "score": validation["score"],
                    "errors": validation["errors"],
                },
            }, events, False

        if name == "read_website":
            part = str(args.get("part") or "summary")
            excerpt = extract_html_part(session.current_html, part)
            return {
                "status": "ok",
                "part": part,
                "has_website": bool(session.current_html),
                "content": excerpt,
            }, events, False

        if name == "patch_website":
            if not session.current_html:
                return {
                    "status": "error",
                    "error": "No website exists yet. Call write_website first.",
                }, events, False

            search = str(args.get("search") or "")
            replace = str(args.get("replace") or "")
            description = str(args.get("description") or "Targeted update").strip()

            if not search:
                return {"status": "error", "error": "'search' snippet must not be empty."}, events, False

            if search not in session.current_html:
                return {
                    "status": "error",
                    "error": (
                        "Exact search snippet was not found in the current HTML. "
                        "Call read_website to inspect the exact text, or use write_website."
                    ),
                }, events, False

            updated_html = session.current_html.replace(search, replace, 1)
            validation = validate_html(updated_html)
            ver = session.add_version(updated_html, description, validation)
            events.append({
                "type": "website_updated",
                "html": updated_html,
                "version": ver["version"],
                "label": ver["label"],
                "validation": validation,
            })
            return {
                "status": "ok",
                "version": ver["version"],
                "description": description,
                "validation_preview": {
                    "valid": validation["valid"],
                    "score": validation["score"],
                    "errors": validation["errors"],
                },
            }, events, False

        if name == "validate_website":
            report = validate_html(session.current_html)
            session.last_validation = report
            return report, events, False

        return {"status": "error", "error": f"Unknown tool: {name}"}, events, False

    @staticmethod
    def _summarize_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Avoid flooding SSE logs with 20KB raw HTML strings inside tool_call args."""
        if name == "write_website":
            html = str(args.get("html") or "")
            return {
                "summary": args.get("summary", ""),
                "lines": len(html.splitlines()),
                "bytes": len(html.encode("utf-8")),
            }
        if name == "patch_website":
            return {
                "description": args.get("description", ""),
                "search_preview": str(args.get("search") or "")[:80],
            }
        return args

    @staticmethod
    def _summarize_result(name: str, result: dict[str, Any]) -> dict[str, Any]:
        """Keep SSE tool_result payload concise for UI rendering."""
        if name == "read_website":
            content = str(result.get("content") or "")
            return {
                "status": result.get("status"),
                "part": result.get("part"),
                "chars": len(content),
            }
        return result


# ---------------------------------------------------------------------------
# Legacy Compatibility Wrappers (for /api/clarify & /api/generate)
# ---------------------------------------------------------------------------

def run_clarify(prompt: str, api_key: str) -> list[str]:
    """Legacy Step 1 helper: return clarifying questions for a prompt."""
    system = (
        "Generate 4 to 6 concise clarifying questions for building a website based on the user's idea. "
        'Respond ONLY with JSON: {"questions": ["..."]}'
    )
    data = _call_gemini(
        api_key=api_key,
        contents=[{"role": "user", "parts": [{"text": f"Website idea: {prompt}"}]}],
        system_prompt=system,
        max_tokens=512,
    )
    raw = data["candidates"][0]["content"]["parts"][0].get("text", "").strip()
    raw = re.sub(r"^```[a-z]*\n?", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\n?```$", "", raw)
    try:
        parsed = json.loads(raw)
        if parsed.get("questions"):
            return parsed["questions"]
    except json.JSONDecodeError:
        pass
    questions = [line.strip().lstrip("-•*0123456789. ") for line in raw.splitlines() if "?" in line]
    if questions:
        return questions
    raise RuntimeError("Could not parse clarifying questions from model response.")


def run_generate(prompt: str, answers: str, api_key: str) -> str:
    """Legacy Step 2 helper: run the full agent and return final HTML."""
    agent = WebsiteAgent(api_key=api_key)
    session = AgentSession()
    combined = f"{prompt}\n\nAdditional preferences:\n{answers}"
    for _ in agent.run_turn_stream(session, combined, skip_questions=True):
        pass
    if not session.current_html:
        raise RuntimeError("Agent completed without generating website HTML.")
    return session.current_html
