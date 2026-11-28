"""
agent/llm.py — LLM gateway for WebCraft AI
===========================================
Single place that talks to OpenRouter (or the MOCK).

AGENT CONCEPT — PERCEIVE:
  The agent "perceives" by reading the LLM's JSON reply.
  Every controller turn calls llm.decide(); content tools call llm.generate().

Key design decisions (stated for viva):
  • MOCK mode (LLM_MOCK=1): returns scripted replies from MOCK_SCRIPT so the
    whole agent loop runs fully offline during testing.
  • Simple dict cache keyed on (model, system[:80], user[:80]): avoids paying
    twice for identical calls during development. Never used in production
    (cache disabled when LLM_MOCK=0 and FLASK_ENV=production).
  • Token accounting: each call records prompt+completion tokens in a
    per-run budget so the controller can honour MAX_TOKENS_PER_RUN.
  • One fallback model: if the primary 429s more than 3 times, we try
    LLM_FALLBACK_MODEL before giving up.
"""

import json
import os
import re
import time
import hashlib
from typing import Optional

import httpx

# ── Config from environment ────────────────────────────────────────────────
API_URL          = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL    = "nvidia/nemotron-ultra-253b-v1:free"
FALLBACK_MODEL   = os.getenv("LLM_FALLBACK_MODEL", "mistralai/mistral-7b-instruct:free")
LLM_TIMEOUT      = int(os.getenv("LLM_TIMEOUT", "120"))
MOCK_MODE        = os.getenv("LLM_MOCK", "0") == "1"

# Simple in-process cache: { hash: response_text }
_CACHE: dict[str, str] = {}

# Per-run token budget tracking: { run_id: int }
_TOKEN_USAGE: dict[str, int] = {}
MAX_TOKENS_PER_RUN = int(os.getenv("MAX_TOKENS_PER_RUN", "80000"))

# ── MOCK script ───────────────────────────────────────────────────────────
# The controller calls the LLM repeatedly; each entry in MOCK_SCRIPT is
# returned once in order, then the last entry repeats.
MOCK_SCRIPT = [
    # Iteration 1 — agent decides to ask the user one question
    json.dumps({
        "thought": "I need a bit more info about the target audience before planning.",
        "tool": "ask_user",
        "args": {"questions": ["Who is the target audience for this website?"]}
    }),
    # Iteration 2 — after answer arrives, plan the site
    json.dumps({
        "thought": "I have enough context. I will plan a 3-page site now.",
        "tool": "plan_site",
        "args": {
            "requirements": {
                "business_type": "real estate agency",
                "tone": "professional",
                "pages": [
                    {"slug": "index",    "title": "Home",     "sections": ["hero","listings","about-preview","cta"]},
                    {"slug": "listings", "title": "Listings", "sections": ["hero","grid","filters"]},
                    {"slug": "contact",  "title": "Contact",  "sections": ["hero","form","map"]}
                ],
                "theme_intent": "modern, blue and white, clean typography",
                "contact_info": {"email": "info@realty.example.com", "phone": "555-0100"}
            }
        }
    }),
    # Iteration 3 — generate theme
    json.dumps({
        "thought": "Spec is ready. Generate shared CSS theme tokens next.",
        "tool": "generate_theme",
        "args": {"spec": {}}
    }),
    # Iteration 4 — generate index page
    json.dumps({
        "thought": "Theme done. Generate the home page.",
        "tool": "generate_page",
        "args": {"slug": "index"}
    }),
    # Iteration 5 — generate listings page
    json.dumps({
        "thought": "Home page done. Generate listings page.",
        "tool": "generate_page",
        "args": {"slug": "listings"}
    }),
    # Iteration 6 — generate contact page
    json.dumps({
        "thought": "Listings done. Generate contact page.",
        "tool": "generate_page",
        "args": {"slug": "contact"}
    }),
    # Iteration 7 — build preview and validate
    json.dumps({
        "thought": "All pages generated. Build preview and validate.",
        "tool": "build_preview",
        "args": {}
    }),
    # Iteration 8 — validate
    json.dumps({
        "thought": "Preview built. Running validator.",
        "tool": "validate_site",
        "args": {}
    }),
    # Iteration 9 — finish
    json.dumps({
        "thought": "Validation passed. Presenting the finished site.",
        "tool": "finish",
        "args": {"summary": "Built a 3-page real estate site: Home, Listings, Contact."}
    }),
]

_mock_index = 0   # advances each time decide() is called in MOCK mode

# ── Sample HTML returned by MOCK for generate_page ────────────────────────
MOCK_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Mock Page</title>
<link rel="stylesheet" href="../assets.css">
</head>
<body>
<nav id="main-nav"><a href="index.html">Home</a> <a href="listings.html">Listings</a> <a href="contact.html">Contact</a></nav>
<main>
  <section id="hero"><h1>Welcome to Mock Realty</h1><p>Find your dream home today.</p></section>
  <section id="listings"><h2>Featured Listings</h2><p>Browse our current properties.</p></section>
  <section id="about-preview"><h2>About Us</h2><p>We are a trusted real estate agency.</p></section>
  <section id="cta"><h2>Ready to Move?</h2><p>Contact us today.</p><a href="contact.html">Get in Touch</a></section>
</main>
<footer><p>&copy; 2026 Mock Realty. All rights reserved.</p></footer>
</body>
</html>"""

MOCK_CONTACT_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Contact — Mock Realty</title>
<link rel="stylesheet" href="../assets.css">
</head>
<body>
<nav id="main-nav"><a href="index.html">Home</a> <a href="listings.html">Listings</a> <a href="contact.html">Contact</a></nav>
<main>
  <section id="hero"><h1>Contact Us</h1></section>
  <section id="form">
    <form action="/contact" method="post">
      <label for="name">Name</label><input id="name" name="name" type="text" required>
      <label for="email">Email</label><input id="email" name="email" type="email" required>
      <label for="message">Message</label><textarea id="message" name="message" required></textarea>
      <button type="submit">Send</button>
    </form>
  </section>
</main>
<footer><p>&copy; 2026 Mock Realty.</p></footer>
</body>
</html>"""

MOCK_CSS = """:root {
  --color-primary: #1a56db;
  --color-bg: #ffffff;
  --color-text: #111827;
  --font-heading: 'Inter', sans-serif;
  --font-body: 'Inter', sans-serif;
}
body { font-family: var(--font-body); background: var(--color-bg); color: var(--color-text); margin: 0; }
nav { background: var(--color-primary); padding: 1rem; }
nav a { color: #fff; margin-right: 1rem; text-decoration: none; }
h1,h2,h3 { font-family: var(--font-heading); }
section { padding: 2rem; }
footer { background: #111; color: #fff; padding: 1rem; text-align: center; }
@media (max-width: 768px) { nav { flex-direction: column; } }
"""


# ── Core API call ──────────────────────────────────────────────────────────
def _call(
    api_key: str,
    system: str,
    user: str,
    max_tokens: int = 2048,
    temperature: float = 0.7,
    model: Optional[str] = None,
    run_id: Optional[str] = None,
    use_cache: bool = True,
) -> str:
    """Raw HTTP call to OpenRouter with retry and fallback.

    Returns the assistant text content.
    """
    model = model or os.getenv("LLM_MODEL", DEFAULT_MODEL)

    # Cache lookup (dev only)
    cache_key = None
    if use_cache:
        raw = f"{model}|{system[:100]}|{user[:100]}|{max_tokens}"
        cache_key = hashlib.md5(raw.encode()).hexdigest()
        if cache_key in _CACHE:
            return _CACHE[cache_key]

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:5000",
        "X-Title": "WebCraft AI",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }

    models_to_try = [model, FALLBACK_MODEL]
    for m_idx, current_model in enumerate(models_to_try):
        payload["model"] = current_model
        for attempt in range(4):
            try:
                resp = httpx.post(API_URL, headers=headers, json=payload,
                                  timeout=LLM_TIMEOUT)
            except httpx.TimeoutException:
                if attempt < 3:
                    time.sleep(5)
                    continue
                raise RuntimeError("LLM request timed out after all retries")

            if resp.status_code == 200:
                data = resp.json()
                try:
                    text = data["choices"][0]["message"]["content"]
                except (KeyError, IndexError) as e:
                    raise RuntimeError(f"Unexpected LLM response: {data}") from e

                # Token accounting
                usage = data.get("usage", {})
                tokens = usage.get("total_tokens", max_tokens // 2)
                if run_id:
                    _TOKEN_USAGE[run_id] = _TOKEN_USAGE.get(run_id, 0) + tokens

                if cache_key:
                    _CACHE[cache_key] = text
                return text

            if resp.status_code in (429, 502, 503):
                wait = 3 * (attempt + 1) * (2 ** m_idx)
                if attempt < 3:
                    time.sleep(wait)
                    continue

            # Non-retryable or exhausted retries on this model
            break

    raise RuntimeError(f"LLM unavailable after retries on {models_to_try}")


# ── Public interface ───────────────────────────────────────────────────────

def decide(
    api_key: str,
    system: str,
    user: str,
    run_id: Optional[str] = None,
) -> str:
    """Controller turn: returns raw text that should be JSON action.

    PERCEIVE step — the agent observes the current state and decides
    the next action. Must return {"thought":..., "tool":..., "args":{...}}.
    """
    global _mock_index
    if MOCK_MODE:
        idx = min(_mock_index, len(MOCK_SCRIPT) - 1)
        _mock_index += 1
        return MOCK_SCRIPT[idx]

    return _call(api_key, system, user,
                 max_tokens=512, temperature=0.3,
                 run_id=run_id, use_cache=False)


def generate(
    api_key: str,
    system: str,
    user: str,
    max_tokens: int = 12000,
    run_id: Optional[str] = None,
) -> str:
    """Content generation turn: returns large text (HTML, CSS).

    ACT step — the agent produces the actual artefact.
    Separated from decide() so the controller JSON never carries big HTML.
    """
    if MOCK_MODE:
        # Pick mock content based on hints in the user message
        if "contact" in user.lower():
            return MOCK_CONTACT_HTML
        if "css" in user.lower() or "theme" in user.lower() or "assets" in user.lower():
            return MOCK_CSS
        return MOCK_HTML

    return _call(api_key, system, user,
                 max_tokens=max_tokens, temperature=0.7,
                 run_id=run_id, use_cache=False)


def tokens_used(run_id: str) -> int:
    """Return total tokens consumed by this run."""
    return _TOKEN_USAGE.get(run_id, 0)


def over_token_budget(run_id: str) -> bool:
    """True if this run has exceeded MAX_TOKENS_PER_RUN."""
    return tokens_used(run_id) >= MAX_TOKENS_PER_RUN


def reset_mock():
    """Reset mock index — called between test cases."""
    global _mock_index
    _mock_index = 0


def parse_action(raw: str) -> dict:
    """Robustly parse the LLM's JSON action reply.

    Strips markdown fences, finds the first {...} block, retries once
    with a correction message on failure.

    Returns dict with keys: thought, tool, args
    Raises ValueError on parse failure (caller sends this back as observation).
    """
    text = raw.strip()

    # Strip markdown fences
    text = re.sub(r"^```[a-z]*\n?", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\n?```$", "", text.strip())

    # Find first complete JSON object
    brace = text.find("{")
    if brace != -1:
        # Walk to find matching closing brace
        depth = 0
        for i, ch in enumerate(text[brace:], brace):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    text = text[brace:i + 1]
                    break

    try:
        action = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"Could not parse JSON action: {e}\nRaw: {raw[:200]}")

    # Normalise
    if "tool" not in action or "args" not in action:
        raise ValueError(f"Action missing 'tool' or 'args': {action}")

    action.setdefault("thought", "")
    return action
