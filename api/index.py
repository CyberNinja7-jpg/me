"""Serverless entry point (Vercel). Read-only dashboard: no agent is attached, so builds are disabled.
The database lives in the temp directory, which is empty on a fresh instance. Run `python3 main.py --dashboard`
locally to see real data and to start builds."""
import os
import sys
import tempfile
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from interface.dashboard import Dashboard          # noqa: E402
from storage.database import Database              # noqa: E402

_dash = Dashboard(Database(os.path.join(tempfile.gettempdir(), "rahl_dashboard.db")),
                  workspace=tempfile.gettempdir())


class handler(BaseHTTPRequestHandler):
    def _serve(self, method):
        n = int(self.headers.get("Content-Length") or 0) if method == "POST" else 0
        code, ctype, data = _dash.respond(method, self.path, self.headers, self.rfile.read(min(n, 20000)) if n else b"")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in _dash.SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def log_message(self, *args):
        pass
