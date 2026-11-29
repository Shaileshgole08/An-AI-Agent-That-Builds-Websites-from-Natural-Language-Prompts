"""
Unit and integration tests for WebCraft AI Website Builder Agent.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

import app as flask_app
from agent import AgentSession, WebsiteAgent
from tools import TOOL_DECLARATIONS, extract_html_part, sanitize_html_output, validate_html


VALID_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Aurora Coffee Roasters</title>
  <style>
    :root { --accent: #c96a3b; }
    body { margin: 0; font-family: sans-serif; }
    @media (max-width: 768px) { nav { display: none; } }
  </style>
</head>
<body>
  <header><nav><a href="#menu">Menu</a></nav></header>
  <main>
    <section id="hero"><h1>Aurora Coffee</h1></section>
    <section id="menu"><p>Fresh single-origin espresso.</p></section>
  </main>
  <footer><p>Portland, OR</p></footer>
  <script>
    const btn = document.querySelector('a');
    if (btn) { console.log("ready"); }
  </script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# tools.py tests
# ---------------------------------------------------------------------------

def test_validate_html_passes_valid_site():
    report = validate_html(VALID_HTML)
    assert report["valid"] is True
    assert report["score"] >= 90
    assert report["errors"] == []
    assert report["metrics"]["has_css"] is True
    assert report["metrics"]["has_js"] is True


def test_validate_html_catches_errors():
    broken = "<html><body><style>body { color: red; </style><p>Lorem ipsum dolor</p></body>"
    report = validate_html(broken)
    assert report["valid"] is False
    assert any("DOCTYPE" in e for e in report["errors"])
    assert any("</html>" in e for e in report["errors"])
    assert any("viewport" in e for e in report["errors"])
    assert any("CSS braces" in e for e in report["errors"])
    assert any("Lorem ipsum" in e for e in report["errors"])


def test_validate_html_catches_scroll_lock():
    locked = VALID_HTML.replace("body { margin: 0;", "body { overflow: hidden; margin: 0;")
    report = validate_html(locked)
    assert report["valid"] is False
    assert any("overflow: hidden" in e for e in report["errors"])


def test_ask_user_in_tool_declarations():
    names = {t["name"] for t in TOOL_DECLARATIONS}
    assert "ask_user" in names
    assert {"create_design_plan", "write_website", "patch_website", "validate_website"}.issubset(names)
    # Verify ask_user has the required parameters
    ask_user_tool = next(t for t in TOOL_DECLARATIONS if t["name"] == "ask_user")
    assert "reason" in ask_user_tool["parameters"]["properties"]
    assert "questions" in ask_user_tool["parameters"]["properties"]


def test_sanitize_html_output_strips_fences_and_preamble():
    raw = "Here is your code:\n```html\n<!DOCTYPE html><html><body>Hi</body></html>\n```"
    assert sanitize_html_output(raw) == "<!DOCTYPE html><html><body>Hi</body></html>"


def test_extract_html_part():
    assert "--accent" in extract_html_part(VALID_HTML, "css")
    assert "console.log" in extract_html_part(VALID_HTML, "js")
    assert "<title>Aurora Coffee Roasters</title>" in extract_html_part(VALID_HTML, "head")
    summary = extract_html_part(VALID_HTML, "summary")
    assert "Aurora Coffee" in summary
    assert "hero" in summary


# ---------------------------------------------------------------------------
# agent.py tests
# ---------------------------------------------------------------------------

def _gemini_response(parts: list[dict]) -> dict:
    return {"candidates": [{"content": {"role": "model", "parts": parts}}]}


def test_agent_multi_step_plan_write_validate_and_self_repair():
    bad_html = VALID_HTML.replace("Lorem", "x").replace("Fresh single-origin espresso.", "Lorem ipsum")
    responses = [
        # Step 1: plan (includes thoughtSignature to verify preservation)
        _gemini_response([{
            "thoughtSignature": "sig-plan-1",
            "functionCall": {
                "name": "create_design_plan",
                "args": {
                    "site_name": "Aurora Coffee",
                    "purpose": "Specialty coffee shop",
                    "aesthetic": "Warm Artisan",
                    "color_palette": ["#1E1B18 (bg)", "#C96A3B (accent)"],
                    "typography": "Playfair Display + Inter",
                    "sections": ["Hero", "Menu", "Footer"],
                },
            },
        }]),
        # Step 2: write website with accidental lorem ipsum
        _gemini_response([{
            "functionCall": {
                "name": "write_website",
                "args": {"html": bad_html, "summary": "Initial Aurora build"},
            },
        }]),
        # Step 3: validate
        _gemini_response([{
            "functionCall": {"name": "validate_website", "args": {}},
        }]),
        # Step 4: self-repair using patch_website
        _gemini_response([{
            "functionCall": {
                "name": "patch_website",
                "args": {
                    "search": "Lorem ipsum",
                    "replace": "Fresh single-origin espresso.",
                    "description": "Replace placeholder with real menu copy",
                },
            },
        }]),
        # Step 5: re-validate
        _gemini_response([{
            "functionCall": {"name": "validate_website", "args": {}},
        }]),
        # Step 6: final message
        _gemini_response([{"text": "Built Aurora Coffee website (v2) with clean validation!"}]),
    ]

    session = AgentSession()
    agent = WebsiteAgent(api_key="test-key")

    with patch("agent._call_gemini", side_effect=responses) as mock_call:
        events = list(agent.run_turn_stream(session, "Build a site for Aurora Coffee"))

    event_types = [e["type"] for e in events]
    assert "plan" in event_types
    assert event_types.count("website_updated") == 2
    assert "message" in event_types
    assert event_types[-1] == "done"

    assert len(session.versions) == 2
    assert "Lorem ipsum" not in session.current_html
    assert session.last_validation["valid"] is True

    # Verify thoughtSignature was preserved verbatim in session.history
    assert session.history[1]["parts"][0]["thoughtSignature"] == "sig-plan-1"
    assert mock_call.call_count == 6


def test_agent_ask_user_pause_and_skip():
    responses = [
        _gemini_response([{
            "functionCall": {
                "name": "ask_user",
                "args": {
                    "reason": "Need the business name and style.",
                    "questions": ["What is the site name?", "Preferred color scheme?"],
                },
            },
        }]),
        _gemini_response([{
            "functionCall": {
                "name": "write_website",
                "args": {"html": VALID_HTML, "summary": "Built after skip"},
            },
        }]),
        _gemini_response([{"text": "Done!"}]),
    ]

    session = AgentSession()
    agent = WebsiteAgent(api_key="test-key")

    with patch("agent._call_gemini", side_effect=responses):
        first_events = list(agent.run_turn_stream(session, "build me a website"))
        assert any(e["type"] == "questions" for e in first_events)
        assert session.pending_questions == ["What is the site name?", "Preferred color scheme?"]

        second_events = list(agent.run_turn_stream(session, "", skip_questions=True))
        assert any(e["type"] == "website_updated" for e in second_events)
        assert session.pending_questions is None
        assert session.current_html == VALID_HTML


def test_agent_captures_raw_html_text_fallback():
    responses = [
        _gemini_response([{"text": f"```html\n{VALID_HTML}\n```"}]),
    ]
    session = AgentSession()
    agent = WebsiteAgent(api_key="test-key")

    with patch("agent._call_gemini", side_effect=responses):
        events = list(agent.run_turn_stream(session, "Build Aurora Coffee site"))

    assert any(e["type"] == "website_updated" for e in events)
    assert session.current_html.startswith("<!DOCTYPE html>")


def test_agent_skip_questions_preserves_prompt_and_nudges_write():
    responses = [
        # Suppose model replies with text first without writing HTML
        _gemini_response([{"text": "Sure, I can build an e-commerce website!"}]),
        # After automatic nudge, model calls write_website
        _gemini_response([{
            "functionCall": {
                "name": "write_website",
                "args": {"html": VALID_HTML, "summary": "E-commerce storefront"},
            },
        }]),
        _gemini_response([{"text": "Your e-commerce website is live!"}]),
    ]
    session = AgentSession()
    agent = WebsiteAgent(api_key="test-key")

    with patch("agent._call_gemini", side_effect=responses):
        events = list(agent.run_turn_stream(session, "build e commerce website", skip_questions=True))

    # Original prompt must still be in session.history[0]
    assert "build e commerce website" in session.history[0]["parts"][0]["text"]
    assert any(e["type"] == "website_updated" for e in events)
    assert session.current_html == VALID_HTML


# ---------------------------------------------------------------------------
# app.py Flask endpoint tests
# ---------------------------------------------------------------------------

def test_flask_agent_chat_and_version_restore(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    flask_app.SESSIONS.clear()

    v1_html = VALID_HTML
    v2_html = VALID_HTML.replace("Aurora Coffee", "Aurora Roastery")

    responses_turn1 = [
        _gemini_response([{
            "functionCall": {
                "name": "write_website",
                "args": {"html": v1_html, "summary": "Initial v1"},
            },
        }]),
        _gemini_response([{"text": "v1 ready"}]),
    ]
    responses_turn2 = [
        _gemini_response([{
            "functionCall": {
                "name": "patch_website",
                "args": {
                    "search": "Aurora Coffee",
                    "replace": "Aurora Roastery",
                    "description": "Rename brand",
                },
            },
        }]),
        _gemini_response([{"text": "Renamed to Aurora Roastery"}]),
    ]

    client = flask_app.app.test_client()

    assert client.get("/").status_code == 200

    with patch("agent._call_gemini", side_effect=responses_turn1):
        res1 = client.post("/api/agent/chat", json={"message": "Build Aurora Coffee"})
        assert res1.status_code == 200
        body1 = res1.get_data(as_text=True)

    sse_events = [
        json.loads(line[6:])
        for line in body1.splitlines()
        if line.startswith("data: ")
    ]
    session_id = next(e["session_id"] for e in sse_events if e["type"] == "session")
    assert any(e["type"] == "website_updated" and e["version"] == 1 for e in sse_events)

    with patch("agent._call_gemini", side_effect=responses_turn2):
        res2 = client.post("/api/agent/chat", json={
            "session_id": session_id,
            "message": "Rename to Aurora Roastery",
        })
        assert res2.status_code == 200
        body2 = res2.get_data(as_text=True)

    assert "Renamed to Aurora Roastery" in body2

    preview_res = client.get(f"/preview/{session_id}")
    assert preview_res.status_code == 200
    assert "Aurora Roastery" in preview_res.get_data(as_text=True)

    restore_res = client.post(
        f"/api/agent/session/{session_id}/restore",
        json={"version": 1},
    )
    assert restore_res.status_code == 200
    assert restore_res.get_json()["version"] == 1

    preview_restored = client.get(f"/preview/{session_id}")
    assert "Aurora Roastery" not in preview_restored.get_data(as_text=True)
