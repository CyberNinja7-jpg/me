"""Per-project facts and decisions."""
import time


class ProjectMemory:
    def __init__(self, db, project="default"):
        self.db = db
        self.project = project

    def remember(self, key, value, kind="fact"):
        self.db.execute("DELETE FROM memories WHERE project=? AND kind=? AND key=?",
                        (self.project, kind, key))
        self.db.execute("INSERT INTO memories (project, kind, key, value, created_at) VALUES (?,?,?,?,?)",
                        (self.project, kind, key, value, time.time()))

    def recall(self, key, kind="fact"):
        rows = self.db.query("SELECT value FROM memories WHERE project=? AND kind=? AND key=?",
                             (self.project, kind, key))
        return rows[0]["value"] if rows else None

    def forget(self, key, kind="fact"):
        self.db.execute("DELETE FROM memories WHERE project=? AND kind=? AND key=?",
                        (self.project, kind, key))

    def all(self, kind=None):
        if kind:
            return self.db.query("SELECT * FROM memories WHERE project=? AND kind=? ORDER BY id",
                                 (self.project, kind))
        return self.db.query("SELECT * FROM memories WHERE project=? ORDER BY id", (self.project,))

    def add_decision(self, text):
        self.remember(f"decision-{int(time.time() * 1000)}", text, kind="decision")

    def decisions(self):
        return [r["value"] for r in self.all("decision")]

    def search(self, query):
        words = [w for w in query.lower().split() if len(w) > 2]
        hits = []
        for r in self.all():
            blob = (r["key"] + " " + r["value"]).lower()
            score = sum(1 for w in words if w in blob)
            if score:
                hits.append((score, r))
        return [r for _, r in sorted(hits, key=lambda x: x[0], reverse=True)]
