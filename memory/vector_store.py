"""Embedding storage and similarity search (hashed bag-of-words, no dependencies)."""
import hashlib
import json
import math
import re


def embed(text, dims=256):
    vec = [0.0] * dims
    words = re.findall(r"[a-z0-9_]+", text.lower())
    grams = words + [a + "_" + b for a, b in zip(words, words[1:])]
    for g in grams:
        h = int(hashlib.md5(g.encode()).hexdigest(), 16)
        vec[h % dims] += 1.0 if (h >> 64) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec] if norm else vec


class VectorStore:
    def __init__(self, db, collection="default", dims=256):
        self.db = db
        self.collection = collection
        self.dims = dims

    def add(self, doc_id, text, meta=None):
        self.db.execute("DELETE FROM vectors WHERE collection=? AND doc_id=?", (self.collection, doc_id))
        self.db.execute(
            "INSERT INTO vectors (collection, doc_id, text, vector, meta) VALUES (?,?,?,?,?)",
            (self.collection, doc_id, text, json.dumps(embed(text, self.dims)), json.dumps(meta or {})))

    def delete(self, doc_id):
        self.db.execute("DELETE FROM vectors WHERE collection=? AND doc_id=?", (self.collection, doc_id))

    def count(self):
        return self.db.query("SELECT COUNT(*) AS n FROM vectors WHERE collection=?", (self.collection,))[0]["n"]

    def search(self, query, k=5, min_score=0.05):
        q = embed(query, self.dims)
        rows = self.db.query("SELECT doc_id, text, vector, meta FROM vectors WHERE collection=?",
                             (self.collection,))
        scored = []
        for r in rows:
            v = json.loads(r["vector"])
            score = sum(a * b for a, b in zip(q, v))
            if score >= min_score:
                scored.append({"score": round(score, 4), "doc_id": r["doc_id"], "text": r["text"],
                               "meta": json.loads(r["meta"] or "{}")})
        return sorted(scored, key=lambda x: x["score"], reverse=True)[:k]
