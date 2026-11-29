"""
Agent Tools & Static Website Validator for the Website Generator Agent.

Provides:
- Gemini function declarations (TOOL_DECLARATIONS)
- Tool execution handlers operating on an AgentSession state
- WebsiteValidator: pure-stdlib HTML/CSS/JS quality, responsiveness, and
  accessibility auditor so the agent can self-verify and fix issues.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any


# ---------------------------------------------------------------------------
# Gemini Function Declarations
# ---------------------------------------------------------------------------

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "ask_user",
        "description": (
            "Ask the user 3-4 smart, contextual clarifying questions tailored to their specific website request. "
            "ALWAYS call this FIRST on a new build request to personalize the design. "
            "Adapt questions to the prompt type:\n"
            "- E-commerce: brand name, product types, target audience, preferred style (modern/luxury/playful)\n"
            "- Portfolio: person's name, profession, preferred color mood, number of projects to showcase\n"
            "- Restaurant/Cafe: restaurant name, cuisine type, ambiance (cozy/upscale/casual), key sections needed\n"
            "- SaaS/Landing: product name, core value proposition, pricing model, CTA goal\n"
            "- Blog/Magazine: publication name, content focus, visual tone (editorial/minimal/bold)\n"
            "Include a question about brand/business name and visual style preference in every set."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "reason": {
                    "type": "STRING",
                    "description": "Brief explanation of why these questions will help create a better website.",
                },
                "questions": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "List of 3-4 specific, actionable clarifying questions. Each question should directly influence the design outcome.",
                },
            },
            "required": ["reason", "questions"],
        },
    },
    {
        "name": "create_design_plan",
        "description": (
            "Create or update the architectural and visual design plan before writing website code. "
            "Always call this before write_website on a new build."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "site_name": {
                    "type": "STRING",
                    "description": "Brand or website title.",
                },
                "purpose": {
                    "type": "STRING",
                    "description": "Core goal and target audience of the website.",
                },
                "aesthetic": {
                    "type": "STRING",
                    "description": "Visual style and tone (e.g. 'Editorial Minimalist', 'Modern Luxury Store', 'Warm Organic').",
                },
                "color_palette": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "List of 3-5 hex colors with roles, e.g. ['#0F172A (bg)', '#38BDF8 (accent)'].",
                },
                "typography": {
                    "type": "STRING",
                    "description": "Google Fonts pairing, e.g. 'Plus Jakarta Sans + Inter'.",
                },
                "sections": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Ordered list of page sections to implement.",
                },
                "interactive_features": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Interactive JS behaviors (e.g. 'Shopping cart drawer', 'Category filters', 'Mobile drawer menu').",
                },
            },
            "required": [
                "site_name",
                "purpose",
                "aesthetic",
                "color_palette",
                "typography",
                "sections",
            ],
        },
    },
    {
        "name": "write_website",
        "description": (
            "Write the complete, self-contained HTML5 website document (with embedded <style> and <script>). "
            "The output MUST be 300+ lines of rich, production-quality HTML/CSS/JS with ZERO placeholder text. "
            "Include: CSS custom properties in :root, Grid/Flexbox layouts, Google Fonts via @import, "
            "responsive @media queries, smooth scroll-behavior, working JavaScript interactivity "
            "(sticky navbar, mobile hamburger menu, scroll-reveal animations, and domain-specific features). "
            "Ensure body { min-height: 100vh; overflow-y: auto; overflow-x: hidden; }. "
            "After calling this, ALWAYS call validate_website to verify the generated code."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "html": {
                    "type": "STRING",
                    "description": "Complete, valid HTML5 document starting with <!DOCTYPE html>.",
                },
                "summary": {
                    "type": "STRING",
                    "description": "Short summary of what was built or updated in this version.",
                },
            },
            "required": ["html", "summary"],
        },
    },
    {
        "name": "read_website",
        "description": (
            "Inspect the currently generated website HTML before making targeted edits. "
            "You can request 'summary', 'head', 'css', 'body', 'js', or 'full'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "part": {
                    "type": "STRING",
                    "description": "Which part to inspect: 'summary', 'head', 'css', 'body', 'js', or 'full'.",
                },
            },
            "required": ["part"],
        },
    },
    {
        "name": "patch_website",
        "description": (
            "Apply a targeted search-and-replace edit to the existing website HTML. "
            "Preferred for follow-up modifications (changing colors, adding a section, fixing a bug) "
            "instead of rewriting the whole file. Always validate_website after patching."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "search": {
                    "type": "STRING",
                    "description": "Exact existing snippet in the current HTML to replace.",
                },
                "replace": {
                    "type": "STRING",
                    "description": "New replacement snippet.",
                },
                "description": {
                    "type": "STRING",
                    "description": "Short description of the change made.",
                },
            },
            "required": ["search", "replace", "description"],
        },
    },
    {
        "name": "validate_website",
        "description": (
            "Run automated static validation checks on the current website HTML (structure, "
            "responsiveness, CSS/JS integrity, accessibility, and content completeness). "
            "Always run this after write_website or patch_website and fix any reported errors."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        },
    },
]


# ---------------------------------------------------------------------------
# HTML Structural Parser & Validator
# ---------------------------------------------------------------------------

VOID_ELEMENTS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}


class _StructureParser(HTMLParser):
    """Lightweight HTML parser that tracks tags, attributes, and embedded blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.unclosed_mismatches: list[str] = []
        self.tags_seen: set[str] = set()
        self.has_lang = False
        self.has_viewport = False
        self.has_title = False
        self.title_text = ""
        self.images_missing_alt = 0
        self.total_images = 0
        self.style_blocks: list[str] = []
        self.script_blocks: list[str] = []
        self._in_tag: str | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        self.tags_seen.add(tag_l)
        attr_dict = {k.lower(): (v or "") for k, v in attrs}

        if tag_l == "html" and attr_dict.get("lang"):
            self.has_lang = True

        if tag_l == "meta" and attr_dict.get("name", "").lower() == "viewport":
            self.has_viewport = True

        if tag_l == "img":
            self.total_images += 1
            if "alt" not in attr_dict:
                self.images_missing_alt += 1

        if tag_l in ("style", "script", "title"):
            self._in_tag = tag_l
            self._buffer = []

        if tag_l not in VOID_ELEMENTS:
            self.stack.append(tag_l)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "title" and self._in_tag == "title":
            self.title_text = "".join(self._buffer).strip()
            self.has_title = bool(self.title_text)
            self._in_tag = None
        elif tag_l == "style" and self._in_tag == "style":
            self.style_blocks.append("".join(self._buffer))
            self._in_tag = None
        elif tag_l == "script" and self._in_tag == "script":
            self.script_blocks.append("".join(self._buffer))
            self._in_tag = None

        if tag_l in VOID_ELEMENTS:
            return

        if tag_l in self.stack:
            # Pop up to matching tag; note any unclosed inner tags
            while self.stack:
                top = self.stack.pop()
                if top == tag_l:
                    break
                self.unclosed_mismatches.append(f"<{top}> not closed before </{tag_l}>")

    def handle_data(self, data: str) -> None:
        if self._in_tag:
            self._buffer.append(data)


def _check_balanced_braces(code: str) -> int:
    """Return non-zero brace imbalance ignoring quoted strings and comments."""
    # Strip /* ... */ and // ... comments roughly
    cleaned = re.sub(r"/\*[\s\S]*?\*/", "", code)
    cleaned = re.sub(r"(^|\s)//.*$", "", cleaned, flags=re.MULTILINE)
    # Strip single/double/template strings
    cleaned = re.sub(r"`(?:\\.|[^`\\])*`", "", cleaned)
    cleaned = re.sub(r'"(?:\\.|[^"\\])*"', "", cleaned)
    cleaned = re.sub(r"'(?:\\.|[^'\\])*'", "", cleaned)
    return cleaned.count("{") - cleaned.count("}")


def validate_html(html: str) -> dict[str, Any]:
    """
    Validate a self-contained HTML website and return a structured audit report.
    """
    if not html or not html.strip():
        return {
            "valid": False,
            "score": 0,
            "errors": ["HTML is empty."],
            "warnings": [],
            "passed": [],
            "metrics": {},
        }

    errors: list[str] = []
    warnings: list[str] = []
    passed: list[str] = []

    stripped = html.strip()
    lower = stripped.lower()

    # 1. Doctype & root structure
    if lower.startswith("<!doctype html"):
        passed.append("Valid HTML5 DOCTYPE")
    else:
        errors.append("Document must start with <!DOCTYPE html>.")

    if "</html>" not in lower:
        errors.append("Missing closing </html> tag (output may have been truncated).")

    # 2. Parse HTML structure
    parser = _StructureParser()
    try:
        parser.feed(stripped)
        parser.close()
    except Exception as exc:
        errors.append(f"HTML parse failure: {exc}")

    if parser.has_lang:
        passed.append("<html lang> attribute present")
    else:
        warnings.append("Missing lang attribute on <html>.")

    if parser.has_viewport:
        passed.append("Responsive viewport meta tag present")
    else:
        errors.append("Missing <meta name='viewport' ...> for mobile responsiveness.")

    if parser.has_title:
        passed.append(f"Page title set: '{parser.title_text[:50]}'")
    else:
        warnings.append("Missing or empty <title> tag.")

    if parser.images_missing_alt > 0:
        warnings.append(f"{parser.images_missing_alt} <img> tag(s) missing alt attribute.")

    if len(parser.unclosed_mismatches) > 3:
        warnings.append(
            f"Found {len(parser.unclosed_mismatches)} tag nesting mismatches "
            f"(e.g. {parser.unclosed_mismatches[0]})."
        )

    # 3. Semantic sections
    semantic = [t for t in ("header", "nav", "main", "section", "footer") if t in parser.tags_seen]
    if len(semantic) >= 3:
        passed.append(f"Semantic landmarks used: {', '.join(semantic)}")
    else:
        warnings.append("Few semantic HTML landmarks (<header>, <nav>, <main>, <section>, <footer>).")

    # 4. CSS checks
    css_text = "\n".join(parser.style_blocks)
    if css_text.strip():
        passed.append("Embedded CSS present")
        if "@media" in css_text:
            passed.append("Responsive @media queries present")
        else:
            warnings.append("No @media queries found in CSS; verify mobile responsiveness.")
        if "--" in css_text:
            passed.append("CSS custom properties (variables) used")
        css_brace_diff = _check_balanced_braces(css_text)
        if css_brace_diff != 0:
            errors.append(f"Unbalanced CSS braces (diff={css_brace_diff}).")
        # Check for accidental scroll-locking on html or body
        if re.search(r"(?:^|[}\s,])(?:html|body)\s*\{[^}]*overflow(?:-y)?\s*:\s*hidden", css_text, re.IGNORECASE):
            errors.append("CSS sets overflow: hidden on html/body, which prevents page scrolling.")
    else:
        errors.append("No <style> block found; website is unstyled.")

    # 5. JS checks
    js_text = "\n".join(parser.script_blocks)
    if js_text.strip():
        js_brace_diff = _check_balanced_braces(js_text)
        if js_brace_diff != 0:
            errors.append(f"Unbalanced JavaScript braces (diff={js_brace_diff}).")
        else:
            passed.append("Embedded JavaScript syntax braces balanced")
    else:
        warnings.append("No interactive <script> logic found.")

    # 6. Placeholder check
    if "lorem ipsum" in lower:
        errors.append("Contains 'Lorem ipsum' placeholder text — replace with real content.")
    else:
        passed.append("No Lorem ipsum placeholder text")

    # Compute score (0-100)
    score = max(0, 100 - len(errors) * 20 - len(warnings) * 5)

    return {
        "valid": len(errors) == 0,
        "score": score,
        "errors": errors,
        "warnings": warnings,
        "passed": passed,
        "metrics": {
            "lines": len(stripped.splitlines()),
            "bytes": len(stripped.encode("utf-8")),
            "semantic_tags": semantic,
            "has_css": bool(css_text.strip()),
            "has_js": bool(js_text.strip()),
        },
    }


# ---------------------------------------------------------------------------
# HTML Clean-up Helper
# ---------------------------------------------------------------------------

def sanitize_html_output(raw: str) -> str:
    """Strip accidental markdown fences or preamble before <!DOCTYPE html>."""
    html = raw.strip()
    html = re.sub(r"^```[a-z]*\n?", "", html, flags=re.IGNORECASE)
    html = re.sub(r"\n?```$", "", html).strip()

    idx = html.lower().find("<!doctype")
    if idx == -1:
        idx = html.lower().find("<html")
    if idx > 0:
        html = html[idx:]
    return html


def extract_html_part(html: str, part: str) -> str:
    """Return a slice or summary of the HTML so the agent can inspect without blowing context."""
    if not html:
        return "(No website generated yet.)"

    part = (part or "summary").lower().strip()
    if part == "full":
        return html if len(html) <= 30000 else html[:30000] + "\n<!-- ...truncated... -->"

    if part == "head":
        m = re.search(r"<head[\s\S]*?</head>", html, re.IGNORECASE)
        return m.group(0) if m else "(No <head> found)"

    if part == "css":
        blocks = re.findall(r"<style[^>]*>([\s\S]*?)</style>", html, re.IGNORECASE)
        return "\n\n".join(blocks) if blocks else "(No <style> block found)"

    if part == "js":
        blocks = re.findall(r"<script[^>]*>([\s\S]*?)</script>", html, re.IGNORECASE)
        return "\n\n".join(blocks) if blocks else "(No <script> block found)"

    if part == "body":
        m = re.search(r"<body[\s\S]*?</body>", html, re.IGNORECASE)
        body = m.group(0) if m else html
        # Strip inline <script> inside body for readability
        body = re.sub(r"<script[^>]*>[\s\S]*?</script>", "<script>/* ... */</script>", body, flags=re.IGNORECASE)
        return body

    # Default: summary
    lines = html.splitlines()
    headings = re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", html, re.IGNORECASE | re.DOTALL)
    clean_headings = [re.sub(r"<[^>]+>", "", h).strip() for h in headings][:12]
    ids = re.findall(r'id=["\']([^"\']+)["\']', html)
    return (
        f"Lines: {len(lines)}, Bytes: {len(html.encode('utf-8'))}\n"
        f"Section/Element IDs: {', '.join(ids[:20]) or 'none'}\n"
        f"Headings: {', '.join(clean_headings) or 'none'}"
    )
