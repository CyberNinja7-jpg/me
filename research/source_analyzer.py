"""Judge source quality and relevance."""
import re
from dataclasses import dataclass
from urllib.parse import urlparse

HIGH = ("docs.python.org", "developer.mozilla.org", "readthedocs.io", "github.com", "wikipedia.org",
        "stackoverflow.com", "python.org", "nodejs.org", "rust-lang.org", "kernel.org", "arxiv.org")
LOW = ("pinterest.", "quora.com", "medium.com", "blogspot.", "wordpress.com")


@dataclass
class SourceScore:
    url: str
    reliability: float
    relevance: float
    total: float
    notes: str = ""


class SourceAnalyzer:
    @staticmethod
    def _domain(url):
        return (urlparse(url).netloc or "").lower()

    def reliability(self, url):
        d = self._domain(url)
        if d.endswith((".gov", ".edu")) or any(d.endswith(h) or h in d for h in HIGH):
            return 0.9
        if any(h in d for h in LOW):
            return 0.35
        if url.startswith("https://"):
            return 0.6
        return 0.45

    @staticmethod
    def _terms(text):
        return {w for w in re.findall(r"[a-z0-9_]{3,}", text.lower())}

    def relevance(self, query, text):
        q = self._terms(query)
        if not q:
            return 0.0
        words = re.findall(r"[a-z0-9_]{3,}", text.lower())
        if not words:
            return 0.0
        hits = sum(1 for w in set(words) if w in q)
        density = sum(1 for w in words if w in q) / len(words)
        return min(1.0, 0.7 * hits / len(q) + min(density * 10, 0.3))

    def score(self, url, text, query):
        rel = self.reliability(url)
        rv = self.relevance(query, text)
        notes = "trusted domain" if rel >= 0.9 else ("low-trust domain" if rel < 0.4 else "")
        return SourceScore(url, round(rel, 2), round(rv, 2), round(0.4 * rel + 0.6 * rv, 2), notes)

    def rank(self, sources, query):
        """sources: list of dicts with 'url' and 'text'. Returns list of (SourceScore, source) best first."""
        scored = [(self.score(s["url"], s.get("text", ""), query), s) for s in sources]
        return sorted(scored, key=lambda x: x[0].total, reverse=True)
