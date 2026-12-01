"""Read and summarise documentation (local files, Python docs, URLs)."""
import pydoc
import re
from collections import Counter


class DocumentationReader:
    def __init__(self, policy=None, researcher=None):
        self.policy = policy
        self.researcher = researcher

    def read_local(self, path):
        if self.policy is None:
            raise RuntimeError("no policy configured")
        return self.policy.resolve_path(path).read_text(encoding="utf-8", errors="replace")

    def python_doc(self, name, max_chars=6000):
        """Plain-text pydoc for an importable module, class or function."""
        try:
            text = pydoc.render_doc(name, renderer=pydoc.plaintext)
        except Exception as e:
            return f"No documentation found for {name!r}: {e}"
        return text[:max_chars]

    def fetch_docs(self, url):
        if self.researcher is None:
            raise RuntimeError("no researcher configured")
        return self.researcher.fetch(url)

    @staticmethod
    def outline(text):
        """Headings from markdown or underlined text."""
        heads = []
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            m = re.match(r"^(#{1,6})\s+(.*)", ln)
            if m:
                heads.append((len(m.group(1)), m.group(2).strip()))
            elif i + 1 < len(lines) and ln.strip() and re.match(r"^(=+|-{3,})\s*$", lines[i + 1]):
                heads.append((1 if lines[i + 1].startswith("=") else 2, ln.strip()))
        return heads

    @staticmethod
    def summarize(text, max_sentences=5):
        """Extractive summary: highest-scoring sentences by word frequency, in original order."""
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n{2,}", text) if len(s.strip()) > 25]
        if len(sentences) <= max_sentences:
            return " ".join(sentences)
        stop = {"the", "and", "for", "that", "with", "this", "are", "was", "from", "you", "your", "can", "will", "has"}
        freq = Counter(w for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in stop)
        scored = [(sum(freq[w] for w in re.findall(r"[a-z]{3,}", s.lower())) / (len(s) ** 0.5), i, s)
                  for i, s in enumerate(sentences)]
        top = sorted(sorted(scored, reverse=True)[:max_sentences], key=lambda x: x[1])
        return " ".join(s for _, _, s in top)
