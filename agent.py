"""
Website Generator Agent — calls OpenRouter API (OpenAI-compatible).

Flow:
1. run_clarify(prompt, api_key)  → returns list of 6 clarifying questions
2. run_generate(prompt, answers, api_key) → returns full self-contained HTML
"""

import json
import re
import time
import httpx

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

OPENROUTER_MODEL   = "nvidia/nemotron-ultra-253b-v1:free"
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
REQUEST_TIMEOUT    = 120  # seconds

# ---------------------------------------------------------------------------
# Core API call
# ---------------------------------------------------------------------------

def _call_openrouter(api_key: str, system: str, user: str, max_tokens: int = 2048) -> str:
    """Call OpenRouter chat completions and return the text response."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:5000",
        "X-Title": "WebCraft AI",
    }
    payload = {
        "model": OPENROUTER_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.7,
    }

    max_retries = 4
    for attempt in range(max_retries):
        response = httpx.post(
            OPENROUTER_API_URL,
            headers=headers,
            json=payload,
            timeout=REQUEST_TIMEOUT,
        )

        if response.status_code == 200:
            data = response.json()
            try:
                return data["choices"][0]["message"]["content"]
            except (KeyError, IndexError) as e:
                raise RuntimeError(f"Unexpected OpenRouter response shape: {data}") from e

        # Rate limit or server overload — back off and retry
        if response.status_code in (429, 503, 502):
            if attempt < max_retries - 1:
                time.sleep(3 * (attempt + 1))
                continue

        try:
            err = response.json().get("error", {})
            msg = err.get("message") if isinstance(err, dict) else str(err)
        except Exception:
            msg = response.text

        raise RuntimeError(
            f"OpenRouter API error {response.status_code}: {msg}"
        )

    raise RuntimeError("OpenRouter API unavailable after all retries — please try again shortly.")


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

CLARIFY_SYSTEM = """You are an expert web designer and developer assistant.
Your job is to understand exactly what kind of website the user wants before building it.

When given a website idea, generate exactly 6 specific, helpful clarifying questions.
These questions should cover:
- Primary purpose and goal of the website
- Target audience
- Preferred color scheme or brand colors
- Key sections or pages needed (e.g. Hero, About, Services, Portfolio, Contact)
- Specific features (contact form, gallery, booking, animations, etc.)
- Style/tone (modern, minimal, bold, corporate, playful, elegant, dark, etc.)

Respond ONLY with a valid JSON object — no extra text, no markdown fences:
{
  "questions": [
    "Question 1?",
    "Question 2?",
    "Question 3?",
    "Question 4?",
    "Question 5?",
    "Question 6?"
  ]
}"""

GENERATE_SYSTEM = """You are an elite full-stack web developer and UI/UX designer.
Build a stunning, fully functional single-file website based on the user's requirements.

STRICT RULES:
1. Output ONLY raw HTML — absolutely NO markdown fences, NO explanation text, NO comments outside the HTML.
2. The file must be completely self-contained: all CSS inside <style> tags, all JS inside <script> tags.
3. Use modern CSS: custom properties (CSS variables), flexbox/grid, smooth transitions, hover effects.
4. The website must be fully responsive (mobile-first with media queries).
5. Include: a sticky navigation bar, hero section, at least 3 content sections relevant to the topic, and a footer.
6. Use beautiful typography — import from Google Fonts (e.g. Inter, Poppins, Playfair Display).
7. Add subtle CSS animations: fade-in on scroll (using IntersectionObserver), hover effects, smooth scrolling.
8. Make it visually impressive — use gradients, box-shadows, glassmorphism or neumorphism where appropriate.
9. All sections must have real, meaningful content (not "Lorem ipsum") based on the user's answers.
10. The very first character of your response MUST be < (the opening of <!DOCTYPE html>).
11. Navigation links must smoothly scroll to their sections.
12. Add a working mobile hamburger menu.
13. Use a cohesive color palette that matches the user's requested style/industry."""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def run_clarify(prompt: str, api_key: str) -> list[str]:
    """Step 1: return 6 clarifying questions for the given website prompt."""
    raw = _call_openrouter(
        api_key=api_key,
        system=CLARIFY_SYSTEM,
        user=f"Website idea: {prompt}",
        max_tokens=600,
    )

    raw = raw.strip()
    # Strip markdown fences if the model added them
    raw = re.sub(r"^```[a-z]*\n?", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\n?```$", "", raw)

    try:
        data = json.loads(raw)
        questions = data.get("questions", [])
        if questions:
            return questions
    except json.JSONDecodeError:
        pass

    # Fallback: extract lines containing "?"
    questions = [
        line.strip().lstrip("-•*0123456789. ")
        for line in raw.split("\n")
        if "?" in line
    ]
    if questions:
        return questions[:6]

    raise RuntimeError("Could not parse clarifying questions from model response.")


def run_generate(prompt: str, answers: str, api_key: str) -> str:
    """Step 2: return the full self-contained HTML website."""
    user_msg = (
        f"Website description: {prompt}\n\n"
        f"User's answers to clarifying questions:\n{answers}\n\n"
        "Generate the complete website HTML now. "
        "Remember: output ONLY raw HTML starting with <!DOCTYPE html>. "
        "No markdown, no explanation — just the HTML."
    )

    html = _call_openrouter(
        api_key=api_key,
        system=GENERATE_SYSTEM,
        user=user_msg,
        max_tokens=12000,
    )

    html = html.strip()

    # Strip any accidental markdown fences
    html = re.sub(r"^```[a-z]*\n?", "", html, flags=re.IGNORECASE)
    html = re.sub(r"\n?```$", "", html)

    # Find the actual start of the HTML document
    idx = html.lower().find("<!doctype")
    if idx == -1:
        idx = html.lower().find("<html")
    if idx != -1:
        html = html[idx:]

    return html
