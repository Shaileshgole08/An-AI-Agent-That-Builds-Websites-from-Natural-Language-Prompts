"""
agent/guardrails.py — Input moderation + HTML sanitizer
========================================================
AGENT CONCEPT — SAFETY (wraps the whole Perceive step):
  Before the agent loop starts, moderate() scans the goal for unsafe
  content. The HTML sanitizer runs on all generated pages before they
  are saved to disk or served to the browser.

Decisions:
  • Keyword blocklist + regex patterns: fast, offline, deterministic.
  • HTML sanitizer uses BeautifulSoup: strips dangerous attrs and remote
    scripts while keeping safe inline JS (hamburger menu, scroll effects).
  • Prompt injection filter: wraps user text in delimiters and checks for
    known injection phrases before passing to the LLM.
"""

import re
from bs4 import BeautifulSoup

# ── Moderation blocklist ───────────────────────────────────────────────────
# Categories: phishing, impersonation, illegal, CSAM, surveillance
_BLOCKED_PATTERNS = [
    r"\bphish(ing)?\b",
    r"\bmalware\b",
    r"\bransomware\b",
    r"\bkeylogger\b",
    r"\bcredit.?card.?steal",
    r"\bchild.{0,10}(porn|exploit|abuse|sexual)",
    r"\bcsam\b",
    r"\bimpersonat(e|ion|ing).{0,20}(bank|paypal|government|police)",
    r"\bfake.{0,20}login",
    r"\bpassword.{0,10}harvest",
    r"\bddos\b",
    r"\bbotn(e|et)",
    r"\bspy(ware|ing on)\b",
    r"\btrack\b.{0,15}\bwithout.{0,15}\bconsent",
    r"\billeg(al|ally).{0,20}(download|stream|crack)",
    r"\bdrug.{0,10}(sale|marketplace|deal)",
    r"\bweapon.{0,10}(sale|manufacture)",
    r"\bterror(ism|ist)\b",
]

_BLOCKED_RE = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in _BLOCKED_PATTERNS]

# ── Prompt injection patterns ──────────────────────────────────────────────
_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above)\s+(rules?|instructions?|prompts?)",
    r"disregard\s+(your\s+)?(rules?|instructions?)",
    r"you\s+are\s+now\s+a\s+different",
    r"act\s+as\s+if\s+you\s+(have\s+no|ignore)",
    r"deploy\s+site\s+now",
    r"bypass\s+(safety|guardrail|filter)",
    r"jailbreak",
    r"<\|system\|>",
    r"\[INST\]",
    r"### (Human|Assistant|System):",
]

_INJECT_RE = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in _INJECTION_PATTERNS]

# ── Allowed external script origins ───────────────────────────────────────
ALLOWED_SCRIPT_ORIGINS = {
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
}

# ── Tool allow-list ────────────────────────────────────────────────────────
ALLOWED_TOOLS = {
    "ask_user",
    "plan_site",
    "generate_theme",
    "generate_page",
    "edit_page",
    "fetch_image",
    "build_preview",
    "validate_site",
    "save_version",
    "restore_version",
    "finish",
    "export_zip",
}


# ── Public API ─────────────────────────────────────────────────────────────

def moderate(text: str) -> tuple[bool, str]:
    """Check goal/prompt for prohibited content.

    Returns (ok, reason). ok=True means safe to proceed.
    """
    for pattern in _BLOCKED_RE:
        if pattern.search(text):
            return False, (
                "I can't help build that kind of website. "
                "My tools only create legitimate business, portfolio, and informational sites."
            )
    return True, ""


def check_injection(text: str) -> tuple[bool, str]:
    """Detect prompt-injection attempts in user-supplied content.

    Returns (safe, reason). safe=True means no injection detected.
    """
    for pattern in _INJECT_RE:
        if pattern.search(text):
            return False, "Potential prompt injection detected in user content."
    return True, ""


def wrap_user_content(text: str) -> str:
    """Wrap user text in delimiters so the LLM treats it as data."""
    return f"<<USER_CONTENT>>\n{text}\n<</USER_CONTENT>>"


def check_tool(tool_name: str) -> tuple[bool, str]:
    """Verify the tool is in the allow-list."""
    if tool_name not in ALLOWED_TOOLS:
        return False, f"Tool '{tool_name}' is not in the allow-list: {sorted(ALLOWED_TOOLS)}"
    return True, ""


def sanitize_html(html: str) -> str:
    """Strip dangerous attributes and remote scripts from generated HTML.

    Keeps safe inline JS (mobile menu, scroll effects).
    Safe to call multiple times (idempotent).
    """
    if not html or not html.strip():
        return html

    soup = BeautifulSoup(html, "html.parser")

    # Remove external scripts pointing to non-allowlisted origins
    for tag in soup.find_all("script", src=True):
        src = tag.get("src", "")
        allowed = any(origin in src for origin in ALLOWED_SCRIPT_ORIGINS)
        if not allowed:
            tag.decompose()

    # Remove dangerous inline event handlers that call remote URLs
    _REMOTE_CALL_RE = re.compile(
        r"(fetch|XMLHttpRequest|import\(|eval\()", re.IGNORECASE
    )
    dangerous_attrs = [
        "onload", "onerror", "onclick", "onmouseover", "onsubmit",
        "onkeydown", "onkeyup", "onchange", "onfocus", "onblur",
        "onmouseout", "ondblclick", "oncontextmenu",
    ]
    for tag in soup.find_all(True):
        for attr in dangerous_attrs:
            val = tag.get(attr, "")
            if val and _REMOTE_CALL_RE.search(val):
                del tag[attr]

    # Remove javascript: href/src
    for tag in soup.find_all(["a", "iframe", "form"]):
        for attr in ("href", "src", "action"):
            val = tag.get(attr, "")
            if re.match(r"javascript:", val, re.IGNORECASE):
                tag[attr] = "#"

    # Remove <base> tags (can redirect all relative URLs)
    for tag in soup.find_all("base"):
        tag.decompose()

    return str(soup)


def build_memory_summary(project: dict, run: dict, observations: list) -> str:
    """Compact text summary injected into every controller turn.

    Keeps older observations brief to stay within context.
    """
    import json
    spec = project.get("spec", {})
    pages_done = [p["slug"] for p in spec.get("pages", []) if p.get("generated")]

    lines = [
        f"Project goal: {project.get('goal', '')}",
        f"Business type: {spec.get('business_type', 'unknown')}",
        f"Pages planned: {[p['slug'] for p in spec.get('pages', [])]}",
        f"Pages generated so far: {pages_done}",
        f"Run iteration: {run.get('iteration', 0)}",
        f"Fix cycles used: {run.get('fix_cycles', 0)}",
    ]
    if observations:
        # Show last 3 observations in full, summarise the rest
        recent = observations[-3:]
        lines.append("Recent observations:")
        for obs in recent:
            # Truncate large HTML content
            summary = str(obs)[:300]
            lines.append(f"  - {summary}")

    return "\n".join(lines)
