"""
agent/validator.py — Rule-based HTML validator
===============================================
AGENT CONCEPT — OBSERVE:
  After the agent builds a site, validate_site() runs these checks.
  The report (errors + fix_hints) feeds back into the controller as
  an "observation", which the LLM uses to decide what to fix next.

  Returns a structured report:
  {
    "passed": bool,
    "score": 0-100,
    "errors": [{"page","rule","message","fix_hint"}, ...],
    "warnings": [...]
  }

WCAG contrast uses the relative-luminance formula from W3C.
"""

import re
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag


# ── WCAG contrast helpers ──────────────────────────────────────────────────

def _hex_to_rgb(hex_color: str) -> Optional[tuple[int, int, int]]:
    """Parse #rrggbb or #rgb to (r, g, b). Returns None on failure."""
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = h[0]*2 + h[1]*2 + h[2]*2
    if len(h) != 6:
        return None
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return None


def _relative_luminance(r: int, g: int, b: int) -> float:
    """WCAG 2.1 relative luminance."""
    def _c(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * _c(r) + 0.7152 * _c(g) + 0.0722 * _c(b)


def _contrast_ratio(c1: tuple, c2: tuple) -> float:
    l1 = _relative_luminance(*c1)
    l2 = _relative_luminance(*c2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _extract_theme_colors(assets_css: str) -> dict[str, Optional[tuple]]:
    """Parse CSS custom properties from assets.css for contrast check."""
    colors = {}
    for m in re.finditer(r"--(color-[\w-]+)\s*:\s*(#[0-9a-fA-F]{3,8})", assets_css):
        name, val = m.group(1), m.group(2)
        colors[name] = _hex_to_rgb(val)
    return colors


def _check_contrast(assets_css: str) -> list[dict]:
    """Check WCAG AA contrast (≥4.5) for text/background pairs."""
    errors = []
    colors = _extract_theme_colors(assets_css)
    text   = colors.get("color-text")
    bg     = colors.get("color-bg")
    if text and bg:
        ratio = _contrast_ratio(text, bg)
        if ratio < 4.5:
            errors.append({
                "page": "assets.css",
                "rule": "wcag-contrast",
                "message": f"Text/background contrast ratio {ratio:.2f} < 4.5 (WCAG AA)",
                "fix_hint": "Darken the text colour or lighten the background colour "
                            "in assets.css until the ratio is ≥4.5.",
            })
    return errors


# ── Per-page checks ──────────────��─────────────────────────────────────────

def _check_page(slug: str, html: str, spec: dict, all_slugs: set[str]) -> tuple[list, list]:
    """
    Run all per-page validation rules.
    Returns (errors, warnings) — each item is a dict with page/rule/message/fix_hint.
    """
    errors: list[dict] = []
    warnings: list[dict] = []

    def err(rule, msg, hint=""):
        errors.append({"page": slug, "rule": rule, "message": msg, "fix_hint": hint})

    def warn(rule, msg, hint=""):
        warnings.append({"page": slug, "rule": rule, "message": msg, "fix_hint": hint})

    if not html or not html.strip():
        err("empty-page", f"Page '{slug}' has no HTML content.",
            f"Call generate_page('{slug}') to generate this page.")
        return errors, warnings

    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception as e:
        err("parse-error", f"Could not parse HTML: {e}", "Fix syntax errors in the HTML.")
        return errors, warnings

    # ── Structural checks ──────────────────────────────────────────────────
    if not html.lower().startswith("<!doctype"):
        err("doctype", "Missing <!DOCTYPE html>",
            "Add <!DOCTYPE html> as the very first line.")

    if not soup.find("html"):
        err("html-tag", "Missing <html> element.")
    else:
        if not soup.find("html").get("lang"):
            warn("lang-attr", "<html> has no lang attribute.",
                 "Add lang=\"en\" (or appropriate language) to <html>.")

    head = soup.find("head")
    if not head:
        err("head-tag", "Missing <head> element.")
    else:
        if not head.find("meta", {"charset": True}):
            err("charset", "Missing <meta charset>.",
                "Add <meta charset=\"UTF-8\"> inside <head>.")
        if not head.find("title"):
            err("title", "Missing <title> tag.",
                "Add a descriptive <title> inside <head>.")
        vp = head.find("meta", {"name": "viewport"})
        if not vp:
            err("viewport", "Missing viewport meta tag.",
                "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">.")

    if not soup.find("body"):
        err("body-tag", "Missing <body> element.")

    # ── Heading hierarchy ──────────────────────────────────────────────────
    h1_tags = soup.find_all("h1")
    if len(h1_tags) == 0:
        err("h1-missing", "No <h1> found on the page.",
            "Add exactly one <h1> for the page title.")
    elif len(h1_tags) > 1:
        err("h1-multiple", f"Found {len(h1_tags)} <h1> tags; must be exactly one.",
            "Remove extra <h1> tags and demote them to <h2> or lower.")

    # Check heading order (no skipping levels)
    headings = soup.find_all(["h1","h2","h3","h4","h5","h6"])
    prev_level = 0
    for h in headings:
        level = int(h.name[1])
        if level > prev_level + 1 and prev_level != 0:
            warn("heading-order",
                 f"Heading level jumps from h{prev_level} to h{level}.",
                 f"Change <{h.name}> to <h{prev_level+1}> for proper hierarchy.")
        prev_level = level

    # ── Semantic landmarks ─────────────────────────────────────────────────
    if not soup.find("nav"):
        err("nav-missing", "No <nav> element found.",
            "Wrap the navigation links in a <nav id=\"main-nav\"> element.")
    if not soup.find("main"):
        err("main-missing", "No <main> element found.",
            "Wrap the page content in a <main> element.")
    if not soup.find("footer"):
        err("footer-missing", "No <footer> element found.",
            "Add a <footer> at the bottom of the page.")

    # ── Images ────────────────────────────────────────────────────────────
    for img in soup.find_all("img"):
        alt = img.get("alt", None)
        if alt is None:
            err("img-alt", f"<img> missing alt attribute (src={img.get('src','?')[:60]})",
                "Add a descriptive alt attribute to every <img> tag.")
        elif alt.strip() == "":
            warn("img-alt-empty",
                 f"<img> has empty alt (src={img.get('src','?')[:60]}). "
                 "Use alt=\"\" only for decorative images.",
                 "Add a descriptive alt text if the image conveys information.")

    # ── Internal links ────────────────────────────────────────────────────
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("#"):
            # Anchor link — check that the target id exists on this page
            target_id = href[1:]
            if target_id and not soup.find(id=target_id):
                warn("dead-anchor", f"Anchor {href} has no matching id on this page.",
                     f"Add id=\"{target_id}\" to the target element, or fix the href.")
        elif not href.startswith(("http", "mailto", "tel", "javascript")):
            # Internal page link — verify the slug exists
            linked_slug = href.replace(".html", "").split("/")[-1]
            if linked_slug and linked_slug not in all_slugs and linked_slug != "":
                err("dead-link",
                    f"Internal link '{href}' points to a page that does not exist.",
                    f"Fix the href to point to an existing page slug, or create '{linked_slug}'.")

    # ── Planned sections ──────────────────────────────────────────────────
    page_spec_list = spec.get("pages", [])
    this_page_spec = next((p for p in page_spec_list if p["slug"] == slug), None)
    if this_page_spec:
        for section_id in this_page_spec.get("sections", []):
            # Check by id attribute or by a heading that contains the section name
            if not soup.find(id=section_id):
                # Fuzzy match: look for a heading whose text contains the section slug
                label = section_id.replace("-", " ").lower()
                found = any(label in (h.get_text().lower()) for h in soup.find_all(["h1","h2","h3"]))
                if not found:
                    warn("section-missing",
                         f"Planned section '{section_id}' not found on page '{slug}'.",
                         f"Add <section id=\"{section_id}\"> to the page.")

    # ── No Lorem ipsum / placeholder text ─────────────────────────────────
    text_content = soup.get_text()
    if re.search(r"lorem ipsum", text_content, re.IGNORECASE):
        err("lorem-ipsum", "Page contains 'Lorem ipsum' placeholder text.",
            "Replace all Lorem ipsum with real content derived from the site spec.")
    if re.search(r"\bTODO\b", text_content):
        warn("todo-text", "Page contains 'TODO' text.",
             "Replace TODO placeholders with real content.")

    # ── Contact page form ─────────────────────────────────────────────────
    if slug in ("contact", "contact-us"):
        form = soup.find("form")
        if not form:
            err("contact-form", "Contact page has no <form>.",
                "Add a <form> with at least name, email, and message fields.")
        else:
            inputs = form.find_all(["input", "textarea"])
            for inp in inputs:
                inp_id = inp.get("id") or inp.get("name", "")
                label = form.find("label", {"for": inp_id}) if inp_id else None
                if not label:
                    warn("form-label",
                         f"Form input id='{inp_id}' has no associated <label>.",
                         f"Add <label for=\"{inp_id}\">...</label> before the input.")

    # ── Responsive check ──────────────────────────────────────────────────
    # Viewport is checked above. Also check for fixed widths > 100vw in inline styles.
    for tag in soup.find_all(True, style=True):
        style = tag.get("style", "")
        m = re.search(r"width\s*:\s*(\d+)px", style)
        if m and int(m.group(1)) > 1200:
            warn("fixed-width",
                 f"<{tag.name}> has fixed width {m.group(1)}px which may overflow on mobile.",
                 "Use max-width, percentages, or CSS variables instead of fixed px widths.")

    # CSS media query check (only for inline <style> blocks; assets.css checked separately)
    for style_tag in soup.find_all("style"):
        css = style_tag.string or ""
        if css.strip() and "@media" not in css:
            warn("no-media-query",
                 "Inline <style> block has no @media query.",
                 "Add at least one @media (max-width: 768px) breakpoint.")

    # ── Safety checks ─────────────────────────────────────────────────────
    for script in soup.find_all("script", src=True):
        src = script.get("src", "")
        from agent.guardrails import ALLOWED_SCRIPT_ORIGINS
        if not any(o in src for o in ALLOWED_SCRIPT_ORIGINS):
            err("unsafe-script",
                f"External script from disallowed origin: {src[:80]}",
                "Remove the script or move its CDN to the allow-list.")

    for tag in soup.find_all(True):
        for attr in ("onclick", "onload", "onerror"):
            val = tag.get(attr, "")
            if re.search(r"(fetch|XMLHttpRequest|eval\()", val):
                err("unsafe-handler",
                    f"<{tag.name}> {attr} contains a potentially unsafe call.",
                    f"Remove the {attr} handler or replace with a safe alternative.")

    # ── Tag balance (BeautifulSoup auto-closes, so detect obvious mismatch) ──
    # Count opening vs closing major tags
    for tag_name in ("div", "section", "article", "ul", "ol", "table"):
        opens  = len(re.findall(rf"<{tag_name}[\s>]", html, re.IGNORECASE))
        closes = len(re.findall(rf"</{tag_name}>", html, re.IGNORECASE))
        if opens != closes:
            warn("tag-balance",
                 f"<{tag_name}> count mismatch: {opens} open, {closes} close.",
                 f"Check for unclosed <{tag_name}> tags.")

    return errors, warnings


# ── Main validator entry point ─────────────────────────────────────────────

def validate_site(build_dir: Path, spec: dict) -> dict:
    """
    Run all checks on all pages in build_dir.

    build_dir is the sites/<project_id>/ directory.
    spec is the JSON spec dict (pages array, etc.).

    Returns:
      {"passed": bool, "score": int, "errors": [...], "warnings": [...]}
    """
    all_errors:   list[dict] = []
    all_warnings: list[dict] = []

    # Collect slug set for dead-link checking
    spec_slugs = {p["slug"] for p in spec.get("pages", [])}

    # Check assets.css contrast
    assets_css_path = build_dir / "assets.css"
    assets_css = ""
    if assets_css_path.exists():
        assets_css = assets_css_path.read_text(encoding="utf-8", errors="ignore")
        all_errors.extend(_check_contrast(assets_css))
    else:
        all_warnings.append({
            "page": "assets.css",
            "rule": "assets-missing",
            "message": "assets.css not found in build directory.",
            "fix_hint": "Call generate_theme() to create shared CSS.",
        })

    # Check each planned page exists and is valid
    for page_spec in spec.get("pages", []):
        slug  = page_spec["slug"]
        fname = f"{slug}.html"
        fpath = build_dir / fname

        if not fpath.exists():
            all_errors.append({
                "page": slug,
                "rule": "page-missing",
                "message": f"Page file '{fname}' not found in build directory.",
                "fix_hint": f"Call generate_page('{slug}') to create this page.",
            })
            continue

        html = fpath.read_text(encoding="utf-8", errors="ignore")
        page_errors, page_warnings = _check_page(slug, html, spec, spec_slugs)
        all_errors.extend(page_errors)
        all_warnings.extend(page_warnings)

    # Score: start at 100, deduct per error (3 pts) and warning (1 pt)
    score = max(0, 100 - len(all_errors) * 3 - len(all_warnings) * 1)
    passed = len(all_errors) == 0

    return {
        "passed":   passed,
        "score":    score,
        "errors":   all_errors,
        "warnings": all_warnings,
    }
