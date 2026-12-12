"""Tests: python3 -m unittest discover -s tests"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from clouddesk.config import Config, Pricer, load_prices          # noqa: E402
from clouddesk.desk import Desk, LocalSource                       # noqa: E402
from clouddesk.demo import DemoSource                              # noqa: E402
from clouddesk.gitnotes import next_steps                          # noqa: E402
from clouddesk.sources import scan_claude, scan_codex              # noqa: E402
from clouddesk.store import TodoError, TodoStore                   # noqa: E402
from server import host_ok, make_server, origin_ok                 # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures")
CLAUDE_F = os.path.join(FIX, "claude", "projects", "-work-code-api-gateway", "11111111-2222-3333-4444-555555555555.jsonl")
CODEX_F = os.path.join(FIX, "codex", "sessions", "2026", "01", "02",
                       "rollout-2026-01-02T11-00-00-0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000.jsonl")


def fixture_config(data_dir):
    env = {"CLOUD_DESK_ROOTS": "/work/code", "CLOUD_DESK_CLAUDE": os.path.join(FIX, "claude"),
           "CLOUD_DESK_CODEX": os.path.join(FIX, "codex"), "CLOUD_DESK_GEMINI": os.path.join(FIX, "missing-gemini")}
    return Config(data_dir=data_dir, env=env)


def total_tok(row):
    out = {}
    for mt in row["dayModelTok"].values():
        for model, v in mt.items():
            cur = out.setdefault(model, [0, 0, 0, 0])
            for i in range(4):
                cur[i] += v[i]
    return out


class ParseClaude(unittest.TestCase):
    def setUp(self):
        self.row = scan_claude(CLAUDE_F)

    def test_counts_only_human_prompts(self):
        # the tool result, the /clear command echo and the sidechain are not prompts
        self.assertEqual(self.row["prompts"], 2)
        self.assertTrue(self.row["first"].startswith("Add per-tenant rate limits"))
        self.assertEqual(self.row["last"], "Now add a test for the 429 response")

    def test_metadata(self):
        self.assertEqual(self.row["id"], "11111111-2222-3333-4444-555555555555")
        self.assertEqual(self.row["title"], "Per-tenant rate limits")
        self.assertEqual(self.row["cwd"], "/work/code/api-gateway/src")
        self.assertEqual(self.row["branch"], "feat/limits")
        self.assertFalse(self.row["auto"])
        self.assertEqual(self.row["tool"], "claude")

    def test_usage_counted_once_per_message_and_no_sidechain(self):
        self.assertEqual(self.row["turns"], 2)
        self.assertEqual(total_tok(self.row), {"claude-opus-5-5": [1500, 500, 5000, 45000]})

    def test_time_range(self):
        self.assertLess(self.row["start"], self.row["end"])
        self.assertEqual(self.row["end"] - self.row["start"], 6 * 60 * 1000 + 31 * 1000)


class ParseCodex(unittest.TestCase):
    def setUp(self):
        self.row = scan_codex(CODEX_F)

    def test_prompts_and_meta(self):
        self.assertEqual(self.row["id"], "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000")
        self.assertEqual(self.row["prompts"], 2)   # the injected environment context is skipped
        self.assertEqual(self.row["cwd"], "/work/code/ml-pipeline")
        self.assertEqual(self.row["title"], "Speed up the parquet writer")

    def test_token_deltas(self):
        # cumulative totals become deltas; the repeated event adds nothing; cached input is billed as cache read
        self.assertEqual(total_tok(self.row), {"gpt-5-codex": [7000, 1500, 0, 9000]})

    def test_not_working_after_task_complete(self):
        self.assertFalse(self.row["working"])


class ProjectGrouping(unittest.TestCase):
    def test_roots_containers_home_scratch(self):
        cfg = Config(data_dir=tempfile.mkdtemp(), env={"CLOUD_DESK_ROOTS": "/work/code:/srv/repos"},
                     overrides={"containers": ["experiments"]})
        self.assertEqual(cfg.project_of("/work/code/api-gateway/src/deep"), ("api-gateway", "/work/code/api-gateway"))
        self.assertEqual(cfg.project_of("/srv/repos/web"), ("web", "/srv/repos/web"))
        self.assertEqual(cfg.project_of("/work/code/experiments/probe-a/x"),
                         ("probe-a", "/work/code/experiments/probe-a"))
        self.assertEqual(cfg.project_of(cfg.home)[0], "home")
        self.assertEqual(cfg.project_of("/tmp/abc")[0], "scratch")
        self.assertEqual(cfg.project_of("/opt/elsewhere/tool"), ("tool", "/opt/elsewhere/tool"))
        self.assertEqual(cfg.project_of(None)[0], "unknown")

    def test_local_source_groups_fixture_sessions(self):
        tmp = tempfile.mkdtemp()
        try:
            desk = Desk(LocalSource(fixture_config(tmp)), TodoStore(), Pricer(load_prices()))
            names = {p["name"]: p for p in desk.overview()["projects"]}
            self.assertEqual(set(names), {"api-gateway", "ml-pipeline"})
            self.assertEqual(names["api-gateway"]["tools"], {"claude": 1})
            self.assertEqual(names["ml-pipeline"]["tools"], {"codex": 1})
            self.assertTrue(os.path.exists(os.path.join(tmp, "scan-cache.json")))
            day = desk.day("2026-01-02") if time.strftime("%Y-%m-%d", time.localtime(1767351600)) == "2026-01-02" else None
            if day:
                self.assertEqual(day["totals"]["sessions"], 2)
        finally:
            shutil.rmtree(tmp)


class Cost(unittest.TestCase):
    def test_longest_prefix_wins(self):
        p = Pricer({"claude-opus": [1, 1, 1, 1], "claude-opus-5-5": [4, 20, 5, 0.2]})
        self.assertEqual(p.price("claude-opus-5-5-20261201"), [4, 20, 5, 0.2])
        self.assertEqual(p.price("claude-opus-4"), [1, 1, 1, 1])
        self.assertIsNone(p.price("mystery-model"))
        self.assertEqual(p.price("anthropic/claude-opus-5.5"), [4, 20, 5, 0.2])
        self.assertEqual(Pricer({"gemini-2.5-pro": [1, 2, 0, 0]}).price("gemini-2.5-pro"), [1, 2, 0, 0])

    def test_session_cost(self):
        p = Pricer({"claude-opus-5-5": [4.0, 20.0, 5.0, 0.20]})
        self.assertAlmostEqual(p.cost(total_tok(scan_claude(CLAUDE_F))), 0.05, places=6)
        self.assertEqual(p.cost({"unknown": [10 ** 6] * 4}), 0)

    def test_shipped_prices_parse(self):
        table = load_prices()
        self.assertIn("claude-opus-5-5", table)
        self.assertTrue(all(len(v) == 4 for v in table.values()))


class Notes(unittest.TestCase):
    def test_next_steps(self):
        text = ("# Handoff\n\ngoal: ship limits\nnext: load-test at 2x peak\n\n## Done\n- wrote the middleware\n\n"
                "## Next steps\n- ask for review\n1. delete old keys\n- [x] finished thing\n\n## Notes\n- not a step\n"
                "- [ ] stray unchecked box\n")
        self.assertEqual(next_steps(text), ["load-test at 2x peak", "ask for review", "delete old keys",
                                            "stray unchecked box"])


class Todos(unittest.TestCase):
    def test_store_roundtrip(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "todos.json")
            s = TodoStore(path)
            t = s.add({"text": "  write   tests ", "bucket": "week", "project": "api", "due": "2026-01-05"})
            self.assertEqual(t["text"], "write tests")
            s.update(t["id"], {"done": True})
            again = TodoStore(path).all()[0]
            self.assertTrue(again["done"])
            self.assertIsNotNone(again["doneAt"])
            self.assertRaises(TodoError, s.add, {"text": ""})
            self.assertRaises(TodoError, s.add, {"text": "x", "bucket": "someday"})
            self.assertRaises(TodoError, s.update, t["id"], {"due": "tomorrow"})
            self.assertTrue(s.delete(t["id"]))
            self.assertFalse(s.delete(t["id"]))
        finally:
            shutil.rmtree(tmp)

    def test_agent_done_once(self):
        s = TodoStore()
        self.assertTrue(s.add_agent_done("claude:abc", "Fix bug", "api", 1000, "claude"))
        self.assertFalse(s.add_agent_done("claude:abc", "Fix bug", "api", 1000, "claude"))
        s.delete(s.all()[0]["id"])
        self.assertFalse(s.add_agent_done("claude:abc", "Fix bug", "api", 1000, "claude"))   # deleted stays deleted
        self.assertEqual(s.all(), [])

    def test_sync_done_adds_finished_sessions(self):
        src = DemoSource()
        desk = Desk(src, TodoStore(), Pricer(load_prices()))
        n = desk.sync_done()
        self.assertGreater(n, 0)
        self.assertEqual(desk.sync_done(), 0)
        live = set(src.live(None))
        self.assertTrue(all(t["done"] and t["agentKey"].split(":", 1)[1] not in live for t in desk.store.all()))


    def test_week_lists_each_finished_task_once(self):
        src = DemoSource()
        desk = Desk(src, TodoStore(), Pricer(load_prices()))
        now = src.now_ms
        desk.store.add_agent_done("claude:a", "Fix login", "api", now - 3600000, "claude")
        desk.store.add_agent_done("codex:b", "Fix login", "api", now - 7200000, "codex")
        texts = [(t["text"], t["project"]) for t in desk.week()["done"]]
        self.assertEqual(texts.count(("Fix login", "api")), 1)
        self.assertEqual(len(texts), len(set(texts)))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = DemoSource()
        cls.desk = Desk(src, TodoStore(seed=src.todo_seed), Pricer(load_prices()), auto_done=False)
        cls.srv = make_server(cls.desk, 0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": "127.0.0.1:%d" % self.port}
        if body is not None:
            h["Content-Type"] = "application/json"
            body = json.dumps(body)
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data)
        except ValueError:
            return r.status, data

    def test_host_check(self):
        self.assertTrue(host_ok("localhost:7788"))
        self.assertTrue(host_ok("127.0.0.1"))
        self.assertFalse(host_ok("evil.example:7788"))
        self.assertFalse(host_ok("127.0.0.1.evil.example"))
        self.assertFalse(host_ok(""))
        self.assertEqual(self.req("GET", "/api/overview", headers={"Host": "attacker.example"})[0], 403)
        self.assertEqual(self.req("GET", "/", headers={"Host": "localhost:%d" % self.port})[0], 200)

    def test_origin_and_content_type_on_writes(self):
        self.assertTrue(origin_ok(None))
        self.assertFalse(origin_ok("https://evil.example"))
        st, _ = self.req("POST", "/api/todos", {"text": "x"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/api/todos", body="text=x",
                  headers={"Host": "127.0.0.1", "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(c.getresponse().status, 415)
        c.close()

    def test_todo_api(self):
        st, t = self.req("POST", "/api/todos", {"text": "Ship it", "bucket": "later", "project": "docs-site"},
                         headers={"Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(st, 201)
        st, t2 = self.req("POST", "/api/todos/" + t["id"], {"done": True, "text": "Ship it today"})
        self.assertEqual((st, t2["done"], t2["text"]), (200, True, "Ship it today"))
        self.assertEqual(self.req("POST", "/api/todos", {"text": ""})[0], 400)
        self.assertEqual(self.req("POST", "/api/todos/nope", {"done": True})[0], 404)
        ids = [x["id"] for x in self.req("GET", "/api/todos")[1]["todos"]]
        self.assertIn(t["id"], ids)
        self.assertEqual(self.req("DELETE", "/api/todos/" + t["id"])[0], 200)
        self.assertEqual(self.req("DELETE", "/api/todos/" + t["id"])[0], 404)

    def test_read_endpoints(self):
        st, ov = self.req("GET", "/api/overview")
        self.assertEqual(st, 200)
        self.assertTrue(ov["demo"])
        self.assertEqual(len(ov["projects"]), 8)
        self.assertEqual(self.req("GET", "/api/live")[1]["sessions"][0]["live"]["status"], "needs-you")
        u = self.req("GET", "/api/usage?days=7")[1]
        self.assertEqual(len(u["days"]), 7)
        self.assertGreater(u["total"]["cost"], 0)
        self.assertEqual(len(self.req("GET", "/api/week")[1]["days"]), 7)
        self.assertEqual(self.req("GET", "/api/day?date=bad")[0], 400)
        self.assertTrue(self.req("GET", "/api/search?q=rate+limits")[1]["sessions"])
        sid = ov["sessions"][0]["id"]
        self.assertTrue(self.req("GET", "/api/session/" + sid)[1]["steps"]["steps"])
        self.assertEqual(self.req("GET", "/api/session/nope")[0], 404)
        self.assertEqual(len(self.req("GET", "/api/project?name=api-gateway")[1]["sessions"]), ov["projects"][0]["sessions"])
        note = ov["projects"][0]["note"]["path"]
        self.assertIn("Next steps", self.req("GET", "/api/note?path=" + note.replace("~", "%7E"))[1]["text"])
        self.assertEqual(self.req("GET", "/api/note?path=/etc/passwd")[0], 404)


class NoteSandbox(unittest.TestCase):
    def test_local_source_only_serves_notes_under_roots(self):
        tmp = tempfile.mkdtemp()
        try:
            proj = os.path.join(tmp, "code", "demo-proj", "md-files")
            os.makedirs(proj)
            with open(os.path.join(proj, "2026-01-02-x.md"), "w") as fh:
                fh.write("# X\n")
            with open(os.path.join(tmp, "secret.md"), "w") as fh:
                fh.write("# secret\n")
            src = LocalSource(Config(data_dir=os.path.join(tmp, "data"), env={"CLOUD_DESK_ROOTS": os.path.join(tmp, "code")}))
            self.assertEqual(src.note_text(os.path.join(proj, "2026-01-02-x.md")), "# X\n")
            self.assertIsNone(src.note_text(os.path.join(tmp, "secret.md")))
            self.assertIsNone(src.note_text(os.path.join(proj, "..", "..", "..", "secret.md")))
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
