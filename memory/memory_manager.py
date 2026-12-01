"""Unified access to project memory, vector recall and the knowledge base."""
from memory.knowledge_base import KnowledgeBase
from memory.project_memory import ProjectMemory
from memory.vector_store import VectorStore


class MemoryManager:
    def __init__(self, db, project="default"):
        self.db = db
        self.project = ProjectMemory(db, project)
        self.vectors = VectorStore(db, f"memory:{project}")
        self.knowledge = KnowledgeBase(db)

    def remember(self, key, value):
        self.project.remember(key, value)
        self.vectors.add(key, f"{key}: {value}", {"kind": "fact"})
        return f"Remembered '{key}'."

    def recall(self, query, k=4):
        seen, out = set(), []
        for r in self.project.search(query)[:k]:
            seen.add(r["key"])
            out.append(f"{r['key']}: {r['value']}")
        for hit in self.vectors.search(query, k):
            if hit["doc_id"] not in seen:
                seen.add(hit["doc_id"])
                out.append(hit["text"])
        for hit in self.knowledge.search(query, 2):
            out.append(hit["text"][:400])
        return out[:k + 2]

    def recall_text(self, query):
        return "\n".join(f"- {x}" for x in self.recall(query)) or "Nothing relevant remembered."

    def context_for(self, goal):
        items = self.recall(goal, 4)
        return "\n".join(f"- {x[:300]}" for x in items)

    def record_run(self, goal, outcome, success=True):
        key = "run: " + goal[:60]
        self.project.remember(key, ("OK: " if success else "FAILED: ") + outcome[:300], kind="run")
        self.vectors.add(key, f"{goal} -> {outcome[:300]}", {"kind": "run", "success": success})
