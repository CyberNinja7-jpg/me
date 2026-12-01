"""Append-only log of every agent action."""
import json
import time


class AuditLogger:
    """Writes audit entries to the database and, optionally, a JSONL file."""

    def __init__(self, db=None, path=None):
        self.db = db
        self.path = path

    def log(self, actor, action, detail="", allowed=True, session_id=None):
        entry = {"ts": time.time(), "session_id": session_id, "actor": actor,
                 "action": action, "detail": str(detail)[:2000], "allowed": bool(allowed)}
        if self.db is not None:
            self.db.execute(
                "INSERT INTO audit (ts, session_id, actor, action, detail, allowed) VALUES (?,?,?,?,?,?)",
                (entry["ts"], session_id, actor, action, entry["detail"], int(allowed)))
        if self.path:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
            except OSError:
                pass
        return entry

    def recent(self, n=20):
        if self.db is None:
            return []
        return self.db.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (n,))

    def denied(self, n=20):
        if self.db is None:
            return []
        return self.db.query("SELECT * FROM audit WHERE allowed=0 ORDER BY id DESC LIMIT ?", (n,))
