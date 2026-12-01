"""Checkpoints: durable snapshots of a run so it can be paused, resumed or recovered after a crash."""
import json
import time


class CheckpointStore:
    def __init__(self, db, keep=15):
        self.db = db
        self.keep = keep

    def save(self, session_id, label, state):
        cid = self.db.execute(
            "INSERT INTO checkpoints (session_id, ts, label, state) VALUES (?,?,?,?)",
            (session_id, time.time(), label, json.dumps(state, default=str)))
        self._prune(session_id)
        return cid

    def _prune(self, session_id):
        self.db.execute(
            "DELETE FROM checkpoints WHERE session_id=? AND id NOT IN "
            "(SELECT id FROM checkpoints WHERE session_id=? ORDER BY id DESC LIMIT ?)",
            (session_id, session_id, self.keep))

    def latest(self, session_id):
        rows = self.db.query("SELECT * FROM checkpoints WHERE session_id=? ORDER BY id DESC LIMIT 1", (session_id,))
        return self._load(rows[0]) if rows else None

    def get(self, checkpoint_id):
        rows = self.db.query("SELECT * FROM checkpoints WHERE id=?", (checkpoint_id,))
        return self._load(rows[0]) if rows else None

    def list(self, session_id):
        return self.db.query("SELECT id, ts, label FROM checkpoints WHERE session_id=? ORDER BY id", (session_id,))

    @staticmethod
    def _load(row):
        return {"id": row["id"], "ts": row["ts"], "label": row["label"], "state": json.loads(row["state"])}
