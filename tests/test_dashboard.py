import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from brain.response_engine import MockProvider
from config import settings
from core.agent import Agent
from interface.dashboard import Dashboard
from storage.database import Database


def _call(port, path, data=None, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST" if data is not None else "GET",
                                 data=json.dumps(data).encode() if data is not None else None, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class TestDashboard(unittest.TestCase):
    def serve(self, dash):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return srv.server_address[1]

    def test_empty_database_gives_honest_empty_state(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        s = Dashboard(db, workspace=tempfile.mkdtemp()).state()
        self.assertEqual(s["counts"]["workflows"], 0)
        self.assertEqual(len(s["agents"]), 11)                           # orchestrator + the ten agents
        self.assertTrue(all(a["runs"] == 0 for a in s["agents"]))
        self.assertFalse(s["can_build"])
        self.assertTrue(any("not implemented" in i["state"] for i in s["integrations"]))

    def test_state_never_contains_the_api_key(self):
        old = settings.API_KEY
        settings.API_KEY = "sk-secret-value-123"
        try:
            db = Database(":memory:")
            self.addCleanup(db.close)
            self.assertNotIn("sk-secret-value-123", json.dumps(Dashboard(db).state(), default=str))
        finally:
            settings.API_KEY = old

    def test_html_is_complete_and_uses_the_real_api(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        page = Dashboard(db).render_html()
        self.assertNotIn("__APP_JS__", page)
        self.assertIn("api/state", page)
        self.assertNotIn("UI Prototype", page)
        self.assertIn("Security Center", page)                           # the original navigation is kept

    def test_post_needs_the_custom_header_and_read_only_mode_refuses_builds(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        port = self.serve(Dashboard(db))
        self.assertEqual(_call(port, "/api/build", {"goal": "x"})[0], 403)
        self.assertEqual(_call(port, "/api/build", {"goal": "x"}, {"X-RAHL": "1"})[0], 501)
        self.assertEqual(_call(port, "/api/state")[0], 200)

    def test_build_from_the_dashboard_runs_the_real_workflow_and_shows_evidence(self):
        import main
        ws = tempfile.mkdtemp()
        db = Database(":memory:")
        self.addCleanup(db.close)
        agent = Agent(provider=MockProvider(responder=main._role_responder()), workspace=ws, preset="standard",
                      plan=False, db=db)
        dash = Dashboard(db, agent=agent)
        port = self.serve(dash)
        code, _ = _call(port, "/api/build", {"goal": "write calc.py with an add(a, b) function and test it"}, {"X-RAHL": "1"})
        self.assertEqual(code, 202)
        self.assertEqual(_call(port, "/api/build", {"goal": "again"}, {"X-RAHL": "1"})[0], 409)
        for _ in range(120):
            job = json.loads(_call(port, "/api/state")[1])["job"]
            if job["state"] != "running":
                break
            time.sleep(0.5)
        self.assertEqual(job["state"], "completed", job)
        s = json.loads(_call(port, "/api/state")[1])
        self.assertEqual(s["counts"]["workflows"], 1)
        self.assertGreaterEqual(s["counts"]["tests_passed"], 1)
        self.assertTrue(any(t["status"] == "failed" for t in s["test_runs"]))     # the failed run is shown, not hidden
        self.assertTrue(s["reports"] and s["reports"][0]["verdict"] == "COMPLETE")
        self.assertTrue((Path(ws) / "calc.py").exists())

    def test_token_protects_every_api_call(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        port = self.serve(Dashboard(db, token="correct-horse-battery"))
        self.assertEqual(_call(port, "/api/state")[0], 401)
        self.assertEqual(_call(port, "/api/state", headers={"X-RAHL-Token": "wrong"})[0], 401)
        self.assertEqual(_call(port, "/api/build", {"goal": "x"}, {"X-RAHL": "1"})[0], 401)
        self.assertEqual(_call(port, "/api/state", headers={"X-RAHL-Token": "correct-horse-battery"})[0], 200)
        self.assertEqual(_call(port, "/")[0], 200)                       # the page itself holds no data

    def test_serverless_entry_point_imports(self):
        import importlib
        mod = importlib.import_module("api.index")
        self.addCleanup(mod._dash.db.close)
        self.assertTrue(hasattr(mod, "handler"))


if __name__ == "__main__":
    unittest.main()
