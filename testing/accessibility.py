"""Accessibility scanner for HTML (static checks; it cannot judge colour contrast or real screen-reader behaviour)."""
import re
from html.parser import HTMLParser
from pathlib import Path


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.issues, self.ids, self.labels_for, self.fields = [], {}, set(), []
        self.headings, self.has_title, self.title_text, self.lang, self.viewport = [], False, "", None, False
        self._stack, self._text = [], {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        ln = self.getpos()[0]
        self._stack.append((tag, ln, a))
        self._text[len(self._stack) - 1] = ""
        if tag == "html":
            self.lang = a.get("lang")
        if tag == "meta" and a.get("name") == "viewport":
            self.viewport = True
        if "id" in a:
            if a["id"] in self.ids:
                self.issues.append((ln, "duplicate-id", f"id '{a['id']}' is used more than once"))
            self.ids[a["id"]] = ln
        if tag == "img" and "alt" not in a:
            self.issues.append((ln, "img-alt", "<img> has no alt attribute"))
        if tag == "label" and a.get("for"):
            self.labels_for.add(a["for"])
        if tag in ("input", "select", "textarea") and a.get("type") not in ("hidden", "submit", "button", "reset", "image"):
            self.fields.append((ln, a))
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.headings.append((ln, int(tag[1])))
        if a.get("tabindex", "0").lstrip("-").isdigit() and int(a.get("tabindex", "0")) > 0:
            self.issues.append((ln, "tabindex", "positive tabindex breaks the natural keyboard order"))
        if tag == "title":
            self.has_title = True

    def handle_data(self, data):
        for k in self._text:
            self._text[k] += data
        if self._stack and self._stack[-1][0] == "title":
            self.title_text += data

    def handle_endtag(self, tag):
        for i in range(len(self._stack) - 1, -1, -1):
            t, ln, a = self._stack[i]
            if t == tag:
                text = self._text.pop(i, "").strip()
                if tag in ("a", "button") and not text and not (a.get("aria-label") or a.get("title") or a.get("aria-labelledby")):
                    if not (a.get("type") == "submit" and a.get("value")):
                        self.issues.append((ln, f"{tag}-name", f"<{tag}> has no accessible name (text, aria-label or title)"))
                if tag == "a" and a.get("href") in ("#", "") and "onclick" not in a and "role" not in a:
                    self.issues.append((ln, "link-target", "link has no real destination"))
                del self._stack[i:]
                break


class AccessibilityScanner:
    def __init__(self, policy):
        self.policy = policy

    def scan_html(self, rel, html):
        c = _Collector()
        c.feed(html)
        out = list(c.issues)
        if "<html" in html.lower() and not c.lang:
            out.append((1, "html-lang", "<html> has no lang attribute"))
        if "<html" in html.lower() and (not c.has_title or not c.title_text.strip()):
            out.append((1, "page-title", "page has no <title>"))
        if "<html" in html.lower() and not c.viewport:
            out.append((1, "viewport", "no viewport meta tag (poor mobile rendering)"))
        for ln, a in c.fields:
            if not (a.get("id") in c.labels_for or a.get("aria-label") or a.get("aria-labelledby") or a.get("title")):
                out.append((ln, "form-label", "form control has no associated label"))
        prev = 0
        for ln, level in c.headings:
            if prev and level > prev + 1:
                out.append((ln, "heading-order", f"heading jumps from h{prev} to h{level}"))
            prev = level
        return [f"{rel}:{ln} {rule}: {msg}" for ln, rule, msg in sorted(out)]

    def scan(self, path="."):
        base = self.policy.resolve_path(path)
        files = [base] if base.is_file() else [p for p in base.rglob("*") if p.suffix in (".html", ".htm") and ".rahl" not in p.parts]
        issues = []
        for p in files:
            issues += self.scan_html(self.policy.relative(p), p.read_text(encoding="utf-8", errors="replace"))
        head = f"Scanned {len(files)} HTML file(s): {len(issues)} issue(s)."
        return head + ("\n" + "\n".join(issues[:50]) if issues else "\nNo issues from the static checks (colour contrast and real assistive-technology use are not tested).")
