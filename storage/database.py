"""SQLite connection, schema and light migrations."""
import sqlite3
import threading
from pathlib import Path

from config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, goal TEXT, status TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
    content TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, session_id TEXT, title TEXT, status TEXT,
    result TEXT, created_at REAL, updated_at REAL,
    agent TEXT, parent_id TEXT, depends_on TEXT, attempts INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, session_id TEXT,
    actor TEXT, action TEXT, detail TEXT, allowed INTEGER
);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT, kind TEXT,
    key TEXT, value TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS vectors (
    id INTEGER PRIMARY KEY AUTOINCREMENT, collection TEXT, doc_id TEXT,
    text TEXT, vector TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, ts REAL, label TEXT, state TEXT
);
CREATE TABLE IF NOT EXISTS executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, ts REAL, command TEXT, cwd TEXT,
    returncode INTEGER, duration REAL, cpu REAL, timed_out INTEGER, cancelled INTEGER,
    backend TEXT, network INTEGER, stdout TEXT, stderr TEXT
);
CREATE TABLE IF NOT EXISTS test_runs (
    id TEXT PRIMARY KEY, session_id TEXT, root TEXT, ts REAL, category TEXT, runner TEXT,
    command TEXT, env TEXT, duration REAL, exit_code INTEGER, status TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS test_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, name TEXT, description TEXT,
    category TEXT, status TEXT, duration REAL, evidence TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS index_files (
    root TEXT, path TEXT, hash TEXT, language TEXT, lines INTEGER, mtime REAL,
    summary TEXT, indexed_at REAL, PRIMARY KEY (root, path)
);
CREATE TABLE IF NOT EXISTS index_symbols (
    id INTEGER PRIMARY KEY AUTOINCREMENT, root TEXT, path TEXT, name TEXT, kind TEXT,
    line INTEGER, end_line INTEGER, signature TEXT, doc TEXT, parent TEXT
);
CREATE TABLE IF NOT EXISTS index_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT, root TEXT, path TEXT, module TEXT, target TEXT, line INTEGER
);
CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, ts REAL, sender TEXT, recipient TEXT,
    kind TEXT, topic TEXT, body TEXT, task_id TEXT, reply_to INTEGER
);
CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY, session_id TEXT, workflow_id TEXT, role TEXT, task_id TEXT, status TEXT,
    started REAL, ended REAL, steps INTEGER, error TEXT, summary TEXT, files TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_messages_session ON agent_messages(session_id);
CREATE INDEX IF NOT EXISTS idx_agent_runs_workflow ON agent_runs(workflow_id);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);
CREATE INDEX IF NOT EXISTS idx_vectors_collection ON vectors(collection);
CREATE INDEX IF NOT EXISTS idx_checkpoints_session ON checkpoints(session_id);
CREATE INDEX IF NOT EXISTS idx_results_run ON test_results(run_id);
CREATE INDEX IF NOT EXISTS idx_results_name ON test_results(name);
CREATE INDEX IF NOT EXISTS idx_symbols_root ON index_symbols(root, path);
CREATE INDEX IF NOT EXISTS idx_imports_root ON index_imports(root, path);
"""

# Columns added after the first release: (table, column, definition)
MIGRATIONS = [
    ("tasks", "agent", "TEXT"),
    ("tasks", "parent_id", "TEXT"),
    ("tasks", "depends_on", "TEXT"),
    ("tasks", "attempts", "INTEGER DEFAULT 0"),
    ("index_files", "meta", "TEXT"),
    ("index_symbols", "body_hash", "TEXT"),
]


class Database:
    """Thin thread-safe wrapper around sqlite3."""

    def __init__(self, path=None):
        path = str(path if path is not None else settings.DB_PATH)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()
        self._migrate()

    def _migrate(self):
        for table, column, definition in MIGRATIONS:
            cols = {r["name"] for r in self.query(f"PRAGMA table_info({table})")}
            if column not in cols:
                self.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def execute(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur.lastrowid

    def executemany(self, sql, rows):
        with self._lock:
            self.conn.executemany(sql, rows)
            self.conn.commit()

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def close(self):
        with self._lock:
            self.conn.close()
