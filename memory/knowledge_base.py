"""Long-lived reference knowledge, chunked and searchable."""
import re

from memory.vector_store import VectorStore


class KnowledgeBase:
    def __init__(self, db, collection="knowledge", chunk_chars=800):
        self.store = VectorStore(db, collection)
        self.chunk_chars = chunk_chars

    def _chunks(self, text):
        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        chunks, cur = [], ""
        for p in paras:
            if cur and len(cur) + len(p) > self.chunk_chars:
                chunks.append(cur)
                cur = ""
            cur = (cur + "\n\n" + p).strip()
            while len(cur) > self.chunk_chars * 2:
                chunks.append(cur[:self.chunk_chars])
                cur = cur[self.chunk_chars:]
        if cur:
            chunks.append(cur)
        return chunks

    def add_document(self, title, text, source=None):
        chunks = self._chunks(text)
        for i, c in enumerate(chunks):
            self.store.add(f"{title}#{i}", c, {"title": title, "source": source, "chunk": i})
        return len(chunks)

    def ingest_file(self, path, title=None):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return self.add_document(title or str(path), f.read(), source=str(path))

    def search(self, query, k=3):
        return self.store.search(query, k)
