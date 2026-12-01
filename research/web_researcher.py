"""Search the web and read pages (standard library only)."""
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from research.source_analyzer import SourceAnalyzer

UA = "Mozilla/5.0 (compatible; RAHL/1.0)"


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self):
        super().__init__()
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "pre"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html):
    p = _TextExtractor()
    try:
        p.feed(html)
    except Exception:
        pass
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


class _DDGParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results, self._cur, self._mode = [], None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "") or ""
        if tag == "a" and "result__a" in cls:
            self._cur = {"title": "", "url": self._unwrap(a.get("href", "")), "snippet": ""}
            self.results.append(self._cur)
            self._mode = "title"
        elif "result__snippet" in cls and self._cur is not None:
            self._mode = "snippet"

    def handle_endtag(self, tag):
        if tag in ("a", "td", "div", "span"):
            self._mode = None

    def handle_data(self, data):
        if self._cur is not None and self._mode:
            self._cur[self._mode] += data

    @staticmethod
    def _unwrap(href):
        if "uddg=" in href:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            return urllib.parse.unquote(q.get("uddg", [href])[0])
        return "https:" + href if href.startswith("//") else href


class WebResearcher:
    def __init__(self, timeout=20, analyzer=None):
        self.timeout = timeout
        self.analyzer = analyzer or SourceAnalyzer()

    def fetch_raw(self, url):
        if not url.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            raw = r.read(2_000_000)
            charset = r.headers.get_content_charset() or "utf-8"
            ctype = r.headers.get("Content-Type", "")
        return raw.decode(charset, errors="replace"), ctype

    def fetch(self, url):
        body, ctype = self.fetch_raw(url)
        return html_to_text(body) if "html" in ctype.lower() or body.lstrip()[:1] == "<" else body

    def search(self, query, n=5):
        url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
        try:
            body, _ = self.fetch_raw(url)
        except (urllib.error.URLError, OSError, ValueError):
            return []
        parser = _DDGParser()
        parser.feed(body)
        out = []
        for r in parser.results:
            r = {k: re.sub(r"\s+", " ", v).strip() for k, v in r.items()}
            if r["url"] and r["title"]:
                out.append(r)
        return out[:n]

    def research(self, query, n=3):
        """Search, fetch the top pages and return them ranked by quality and relevance."""
        sources = []
        for r in self.search(query, n + 2):
            try:
                text = self.fetch(r["url"])
            except Exception:
                continue
            sources.append({"url": r["url"], "title": r["title"], "text": text[:20000]})
            if len(sources) >= n + 1:
                break
        ranked = self.analyzer.rank(sources, query)
        return [{"score": sc, **src} for sc, src in ranked[:n]]
