"""Persist and reload sessions."""
import time
import uuid


class SessionStore:
    """Stores sessions and their message history in the database."""

    def __init__(self, db):
        self.db = db

    def create(self, goal):
        sid = uuid.uuid4().hex[:12]
        now = time.time()
        self.db.execute(
            "INSERT INTO sessions (id, goal, status, created_at, updated_at) VALUES (?,?,?,?,?)",
            (sid, goal, "running", now, now))
        return sid

    def set_status(self, session_id, status):
        self.db.execute("UPDATE sessions SET status=?, updated_at=? WHERE id=?",
                        (status, time.time(), session_id))

    def add_message(self, session_id, role, content):
        self.db.execute(
            "INSERT INTO messages (session_id, role, content, created_at) VALUES (?,?,?,?)",
            (session_id, role, content, time.time()))

    def messages(self, session_id):
        return self.db.query(
            "SELECT role, content, created_at FROM messages WHERE session_id=? ORDER BY id",
            (session_id,))

    def get(self, session_id):
        rows = self.db.query("SELECT * FROM sessions WHERE id=?", (session_id,))
        return rows[0] if rows else None

    def list_sessions(self, limit=20):
        return self.db.query("SELECT * FROM sessions ORDER BY created_at DESC LIMIT ?", (limit,))
