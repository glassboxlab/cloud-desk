"""Tests: python3 -m unittest discover -s tests"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from clouddesk.config import Config, Pricer, load_prices          # noqa: E402
from clouddesk.desk import Desk, LocalSource                       # noqa: E402
from clouddesk.demo import DemoSource                              # noqa: E402
from clouddesk.gitnotes import next_steps                          # noqa: E402
from clouddesk.sources import (Scanner, claude_live, count_jobs, norm_model, scan_agy, scan_claude,  # noqa: E402
                               scan_codex, scan_file)
from clouddesk.util import iso_to_ms                               # noqa: E402
from clouddesk.store import TodoError, TodoStore                   # noqa: E402
from clouddesk.util import day_of                                  # noqa: E402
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
            cur = out.setdefault(model, [0] * len(v))
            for i in range(len(v)):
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

    def test_usage_counted_once_per_message_and_cache_lifetimes_split(self):
        # msg_1 spans two lines (counted once); its cache write is 1000 tokens for 5 min + 4000 for 1 h
        self.assertEqual(self.row["turns"], 2)
        self.assertEqual(total_tok(self.row)["claude-opus-5-5"], [1500, 500, 1000, 45000, 4000])

    def test_sidechain_costs_but_is_not_a_turn(self):
        # a subagent reply is billed, so its tokens count; it is not a turn or a model of the conversation
        self.assertEqual(total_tok(self.row)["claude-haiku-4-5"], [999999, 999999, 0, 0, 0])
        self.assertNotIn("claude-haiku-4-5", self.row["models"])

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
        self.assertEqual(total_tok(self.row), {"gpt-5-codex": [7000, 1500, 0, 9000, 0]})

    def test_not_working_after_task_complete(self):
        self.assertFalse(self.row["working"])


def write_lines(path, lines, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as fh:
        fh.write("".join((ln if isinstance(ln, str) else json.dumps(ln)) + "\n" for ln in lines))


def claude_line(n, kind, ts, text=None, mid=None, usage=None, **extra):
    d = {"uuid": "cccccccc-0000-4000-8000-%012d" % n, "type": kind, "timestamp": ts, "cwd": "/work/code/svc"}
    if kind == "user":
        d["message"] = {"role": "user", "content": text}
    else:
        d["message"] = {"id": mid or "m%d" % n, "model": "claude-opus-5-5", "role": "assistant",
                        "content": [{"type": "text", "text": text or "ok"}],
                        "usage": usage or {"input_tokens": 100, "output_tokens": 10}}
    d.update(extra)
    return d


class Incremental(unittest.TestCase):
    """A growing transcript is read from where the last scan stopped, with the same result as a full read."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_resume_equals_full_scan_for_every_cut(self):
        for src, tool in ((CLAUDE_F, "claude"), (CODEX_F, "codex")):
            with open(src, "rb") as fh:
                data = fh.read()
            full = scan_file(tool, src)["row"]
            f = os.path.join(self.tmp, os.path.basename(src))
            for cut in range(1, len(data), 97):
                with open(f, "wb") as fh:
                    fh.write(data[:cut])
                ent = scan_file(tool, f)
                with open(f, "wb") as fh:
                    fh.write(data)
                row = scan_file(tool, f, prev=ent)["row"]
                self.assertEqual({k: v for k, v in row.items() if k != "file"},
                                 {k: v for k, v in full.items() if k != "file"}, "%s cut at %d" % (tool, cut))

    def test_rewritten_file_is_read_again(self):
        f = os.path.join(self.tmp, "p", "s.jsonl")
        write_lines(f, [claude_line(1, "user", "2026-01-02T10:00:00Z", "first ask"),
                        claude_line(2, "assistant", "2026-01-02T10:00:05Z")])
        ent = scan_file("claude", f)
        write_lines(f, [claude_line(3, "user", "2026-01-02T11:00:00Z", "a different start"),
                        claude_line(4, "assistant", "2026-01-02T11:00:05Z"),
                        claude_line(5, "user", "2026-01-02T11:01:00Z", "and more")])
        row = scan_file("claude", f, prev=ent)["row"]
        self.assertEqual((row["prompts"], row["first"]), (2, "a different start"))

    def test_partial_last_line_waits_for_the_rest(self):
        f = os.path.join(self.tmp, "p", "s.jsonl")
        line = json.dumps(claude_line(1, "user", "2026-01-02T10:00:00Z", "hello there"))
        with open(f if os.makedirs(os.path.dirname(f)) is None else f, "w") as fh:
            fh.write(line[:40])
        ent = scan_file("claude", f)
        self.assertEqual((ent["off"], ent["row"]["prompts"]), (0, 0))
        with open(f, "a") as fh:
            fh.write(line[40:])           # complete, but still no newline: valid JSON, so it is read
        ent = scan_file("claude", f, prev=ent)
        self.assertEqual(ent["row"]["prompts"], 1)
        write_lines(f, [claude_line(2, "user", "2026-01-02T10:05:00Z", "second")], mode="a")
        self.assertEqual(scan_file("claude", f, prev=ent)["row"]["prompts"], 2)

    def test_scanner_reuses_cache_and_reads_appends(self):
        claude = os.path.join(self.tmp, "claude")
        f = os.path.join(claude, "projects", "-work-code-svc", "s1.jsonl")
        write_lines(f, [claude_line(1, "user", "2026-01-02T10:00:00Z", "start")])
        cfg = Config(data_dir=os.path.join(self.tmp, "data"),
                     env={"CLOUD_DESK_CLAUDE": claude, "CLOUD_DESK_CODEX": os.path.join(self.tmp, "none"),
                          "CLOUD_DESK_GEMINI": os.path.join(self.tmp, "none"), "CLOUD_DESK_ROOTS": "/work/code"})
        sc = Scanner(cfg)
        self.assertEqual(sc.scan()[0]["prompts"], 1)
        sc._save()
        write_lines(f, [claude_line(2, "user", "2026-01-02T10:05:00Z", "more")], mode="a")
        os.utime(f, (time.time() + 5, time.time() + 5))
        again = Scanner(cfg)                      # a restart: state comes from scan-cache.json
        self.assertEqual(again.files[f]["off"], len(json.dumps(claude_line(1, "user", "2026-01-02T10:00:00Z", "start"))) + 1)
        self.assertEqual(again.scan()[0]["prompts"], 2)
        self.assertEqual(again.counts, {"claude": 1})


class CopiedHistory(unittest.TestCase):
    """Claude Code can copy a conversation into a new transcript (fork, resume, moved folder)."""

    def test_copied_lines_count_once(self):
        tmp = tempfile.mkdtemp()
        try:
            claude = os.path.join(tmp, "claude")
            base = [claude_line(1, "user", "2026-01-02T10:00:00Z", "build the parser"),
                    claude_line(2, "assistant", "2026-01-02T10:00:30Z")]
            write_lines(os.path.join(claude, "projects", "-work-code-svc", "orig.jsonl"), base)
            write_lines(os.path.join(claude, "projects", "-work-code-svc", "fork.jsonl"),
                        base + [claude_line(3, "user", "2026-01-03T09:00:00Z", "now add tests"),
                                claude_line(4, "assistant", "2026-01-03T09:00:20Z")])
            cfg = Config(data_dir=os.path.join(tmp, "data"),
                         env={"CLOUD_DESK_CLAUDE": claude, "CLOUD_DESK_CODEX": os.path.join(tmp, "none"),
                              "CLOUD_DESK_GEMINI": os.path.join(tmp, "none"), "CLOUD_DESK_ROOTS": "/work/code"})
            rows = {r["id"]: r for r in LocalSource(cfg).sessions()}
            self.assertEqual((rows["orig"]["prompts"], rows["fork"]["prompts"]), (1, 1))
            self.assertEqual(rows["fork"]["first"], "now add tests")
            self.assertEqual(sum(sum(v[0] for mt in r["dayModelTok"].values() for v in mt.values())
                                 for r in rows.values()), 200)
            self.assertNotIn(day_of(iso_to_ms("2026-01-02T10:00:00Z")), rows["fork"]["buckets"])
        finally:
            shutil.rmtree(tmp)


class Subagents(unittest.TestCase):
    def test_subagent_tokens_fold_into_parent(self):
        tmp = tempfile.mkdtemp()
        try:
            src = LocalSource(fixture_config(tmp))
            rows = src.sessions()
            self.assertEqual(len([r for r in rows if r["tool"] == "claude"]), 1)
            row = next(r for r in rows if r["tool"] == "claude")
            self.assertEqual(row["subagents"], 1)
            self.assertEqual(total_tok(row)["claude-haiku-5-5"], [2000, 100, 0, 0, 0])
            self.assertEqual(row["prompts"], 2)          # the subagent's task is not a prompt of yours
            self.assertEqual(src.scanner.counts["claude"], 2)
        finally:
            shutil.rmtree(tmp)


class CodexSubagents(unittest.TestCase):
    """A Codex thread started by another thread: own session_meta, then a copy of the parent's history."""

    def test_thread_keeps_its_id_and_folds_into_parent(self):
        def msg(ts, role, text):
            return {"type": "response_item", "timestamp": ts,
                    "payload": {"type": "message", "role": role, "content": [{"text": text}]}}

        def tok(ts, total):
            return {"type": "event_msg", "timestamp": ts, "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": total, "cached_input_tokens": 0, "output_tokens": 0,
                                      "reasoning_output_tokens": 0, "total_tokens": total}}}}

        def meta(ts, sid, **extra):
            return {"type": "session_meta", "timestamp": ts,
                    "payload": dict({"id": sid, "cwd": "/work/code/svc", "source": "cli"}, **extra)}
        tmp = tempfile.mkdtemp()
        try:
            day = os.path.join(tmp, "codex", "sessions", "2026", "01", "02")
            parent = [meta("2026-01-02T10:00:00Z", "parent-1"), msg("2026-01-02T10:00:01Z", "user", "review the parser"),
                      msg("2026-01-02T10:00:20Z", "assistant", "on it"), tok("2026-01-02T10:00:21Z", 1000)]
            write_lines(os.path.join(day, "rollout-parent.jsonl"), parent)
            child = os.path.join(day, "rollout-child.jsonl")
            write_lines(child, [meta("2026-01-02T10:01:00Z", "child-1", parent_thread_id="parent-1",
                                     source={"subagent": {}})] + parent[:3]
                        + [msg("2026-01-02T10:01:05Z", "assistant", "checked"), tok("2026-01-02T10:01:06Z", 300)])
            row = scan_codex(child)
            self.assertEqual((row["id"], row["parent"]), ("child-1", "parent-1"))
            cfg = Config(data_dir=os.path.join(tmp, "data"),
                         env={"CLOUD_DESK_CLAUDE": os.path.join(tmp, "none"), "CLOUD_DESK_CODEX": os.path.join(tmp, "codex"),
                              "CLOUD_DESK_GEMINI": os.path.join(tmp, "none"), "CLOUD_DESK_ROOTS": "/work/code"})
            rows = LocalSource(cfg).sessions()
            self.assertEqual([r["id"] for r in rows], ["parent-1"])
            self.assertEqual((rows[0]["prompts"], rows[0]["subagents"]), (1, 1))
            self.assertEqual(sum(v[0] for mt in rows[0]["dayModelTok"].values() for v in mt.values()), 1300)
        finally:
            shutil.rmtree(tmp)


class Antigravity(unittest.TestCase):
    def test_turns_without_a_model_use_the_last_named_one(self):
        tmp = tempfile.mkdtemp()
        try:
            f = os.path.join(tmp, "brain", "conv-1", ".system_generated", "logs", "transcript.jsonl")
            write_lines(f, [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-01-02T10:00:00Z",
                 "content": "<USER_REQUEST>Add a CLI flag</USER_REQUEST><ctx>noise</ctx>"},
                {"type": "PLANNER_RESPONSE", "created_at": "2026-01-02T10:00:05Z", "input_tokens": 100,
                 "output_tokens": 10, "cache_read_tokens": 50},
                {"type": "PLANNER_RESPONSE", "created_at": "2026-01-02T10:00:09Z", "model": "gemini-4-neon-high",
                 "input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 50},
                {"type": "PLANNER_RESPONSE", "created_at": "2026-01-02T10:00:12Z", "input_tokens": 1, "output_tokens": 1}])
            row = scan_agy(f, {"title": "CLI flag", "ws": ["/work/code/cli"], "status": "CASCADE_RUN_STATUS_RUNNING"})
            self.assertEqual((row["id"], row["prompts"], row["first"], row["cwd"]), ("conv-1", 1, "Add a CLI flag", "/work/code/cli"))
            self.assertTrue(row["working"])
            self.assertEqual(total_tok(row), {"gemini": [100, 10, 0, 50, 0], "gemini-4-neon-high": [101, 11, 0, 50, 0]})
            from clouddesk.desk import _name_agy_model
            r = dict(row)
            _name_agy_model(r, "gemini-4-neon-medium")
            self.assertEqual(total_tok(r), {"gemini-4-neon-high": [201, 21, 0, 100, 0]})
            r = dict(row, models={"gemini": 3}, dayModelTok={"2026-01-02": {"gemini": [5, 1, 0, 0, 0]}})
            _name_agy_model(r, "gemini-4-neon-medium")
            self.assertEqual(r["models"], {"gemini-4-neon-medium": 3})
        finally:
            shutil.rmtree(tmp)


class LogDrift(unittest.TestCase):
    """Odd or newer log lines must never crash a scan or produce nonsense numbers."""

    def test_times(self):
        self.assertEqual(iso_to_ms("2026-01-02T03:04:05Z"), 1767323045000)
        self.assertEqual(iso_to_ms("2026-01-02T03:04:05.678Z"), 1767323045678)
        self.assertEqual(iso_to_ms("2026-01-02T03:04:05.123456789Z"), 1767323045123)
        self.assertEqual(iso_to_ms("2026-01-02T11:04:05+08:00"), 1767323045000)
        self.assertEqual(iso_to_ms("2026-01-01T22:04:05-0500"), 1767323045000)
        self.assertEqual(iso_to_ms("2026-01-02 03:04:05"), 1767323045000)
        self.assertEqual(iso_to_ms(1767323045), 1767323045000)
        self.assertEqual(iso_to_ms(1767323045000), 1767323045000)
        for bad in (None, "", "yesterday", "2026-13-45T99:00:00Z", True, [], {}):
            self.assertIsNone(iso_to_ms(bad), bad)

    def test_odd_lines(self):
        tmp = tempfile.mkdtemp()
        try:
            f = os.path.join(tmp, "p", "s.jsonl")
            write_lines(f, [
                "[1, 2, 3]", "null", "\"a string\"", "{broken",
                {"type": "user", "timestamp": "2026-01-02T10:00:00Z", "message": "not a dict"},
                {"type": "user", "timestamp": 12, "message": {"content": [None, 3, {"type": "text", "text": "real ask"}]}},
                {"type": "assistant", "timestamp": "2026-01-02T10:00:01Z",
                 "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": "12", "output_tokens": None,
                                                                    "cache_creation": "x", "cache_read_input_tokens": -5}}},
                {"type": "assistant", "timestamp": "2026-01-02T10:00:02Z", "message": {"model": 7, "usage": []}},
                {"type": "assistant", "timestamp": "2026-01-02T10:00:03Z",
                 "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 2, "speed": "fast"}}},
                "x" * 250000])
            row = scan_claude(f)
            self.assertEqual(row["prompts"], 1)
            self.assertEqual(total_tok(row), {"claude-opus-5-5@fast": [10, 2, 0, 0, 0]})
            codex = os.path.join(tmp, "rollout-x.jsonl")
            write_lines(codex, [{"type": "session_meta", "payload": "nope"},
                                {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
                                {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": []}}}])
            self.assertEqual(scan_codex(codex)["prompts"], 0)
        finally:
            shutil.rmtree(tmp)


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
        self.assertEqual(cfg.project_of("/tmpfoo/bar")[0], "bar")      # not a temp folder

    def test_nested_roots_deepest_wins(self):
        cfg = Config(data_dir=tempfile.mkdtemp(), env={"CLOUD_DESK_ROOTS": "/work:/work/code"})
        self.assertEqual(cfg.project_of("/work/code/api/src"), ("api", "/work/code/api"))
        self.assertEqual(cfg.project_of("/work/notes/x"), ("notes", "/work/notes"))

    def test_local_source_groups_fixture_sessions(self):
        tmp = tempfile.mkdtemp()
        try:
            desk = Desk(LocalSource(fixture_config(tmp)), TodoStore(), Pricer(load_prices()))
            names = {p["name"]: p for p in desk.overview()["projects"]}
            self.assertEqual(set(names), {"api-gateway", "ml-pipeline"})
            self.assertEqual(names["api-gateway"]["tools"], {"claude": 1})
            self.assertEqual(names["ml-pipeline"]["tools"], {"codex": 1})
            self.assertTrue(os.path.exists(os.path.join(tmp, "scan-cache.json")))
            setup = desk.overview()["setup"]
            self.assertEqual({s["tool"]: s["files"] for s in setup["sources"]}, {"claude": 2, "codex": 1, "agy": 0})
            self.assertEqual(setup["roots"], ["/work/code"])
            day = desk.day("2026-01-02") if time.strftime("%Y-%m-%d", time.localtime(1767351600)) == "2026-01-02" else None
            if day:
                self.assertEqual(day["totals"]["sessions"], 2)
        finally:
            shutil.rmtree(tmp)


class BackgroundCommands(unittest.TestCase):
    PS = ("  501 /bin/zsh -c source /Users/x/.claude/shell-snapshots/snapshot-zsh-1.sh && eval 'npm run build'\n"
          "  501 /bin/bash -c source /Users/x/.claude/shell-snapshots/snapshot-bash-2.sh && eval 'sleep 60'\n"
          "  501 node mcp-server.js\n  777 /bin/zsh -l\nnot a process line\n\n")

    def test_count_jobs(self):
        self.assertEqual(count_jobs(self.PS), {501: 2})
        self.assertEqual(count_jobs(""), {})

    def test_idle_session_with_running_commands_is_still_working(self):
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, "sessions"))
            pid = os.getpid()                       # a pid that is certainly alive

            def status(raw, jobs):
                with open(os.path.join(tmp, "sessions", "1.json"), "w") as fh:
                    json.dump({"sessionId": "s", "pid": pid, "status": raw}, fh)
                info = claude_live(tmp, jobs)["s"]
                return info["status"], info["bg"]
            self.assertEqual(status("idle", {pid: 2}), ("working", 2))
            self.assertEqual(status("idle", {}), ("your-turn", 0))
            self.assertEqual(status("shell", {pid: 1}), ("working", 1))
            self.assertEqual(status("busy", {pid: 1}), ("working", 0))          # an ordinary foreground command
            self.assertEqual(status("waiting", {pid: 1}), ("needs-you", 0))     # a question beats a background job
        finally:
            shutil.rmtree(tmp)


class Commits(unittest.TestCase):
    def test_a_commit_in_two_clones_counts_once(self):
        tmp = tempfile.mkdtemp()
        try:
            code = os.path.join(tmp, "code")
            one, two = os.path.join(code, "one"), os.path.join(code, "two")
            os.makedirs(one)
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
            ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
            for cmd in (["git", "-C", one, "init", "-q"],
                        ["git", "-C", one] + ident + ["commit", "-q", "--allow-empty", "-m", "first"],
                        ["git", "clone", "-q", one, two]):
                subprocess.run(cmd, check=True, env=env, capture_output=True)
            src = LocalSource(Config(data_dir=os.path.join(tmp, "data"), env={"CLOUD_DESK_ROOTS": code}))
            t = int(time.time())
            self.assertEqual([c["subject"] for c in src.commits(t - 3600, t + 3600)], ["first"])
        finally:
            shutil.rmtree(tmp)


class Cost(unittest.TestCase):
    def test_longest_prefix_wins(self):
        p = Pricer({"claude-opus": [1, 1, 1, 1], "claude-opus-5-5": [4, 20, 5, 0.2]})
        # a fifth price (1-hour cache write) defaults to 2x input, or 0 where cache writes are not billed
        self.assertEqual(p.price("claude-opus-5-5-20261201"), [4, 20, 5, 0.2, 8])
        self.assertEqual(p.price("claude-opus-4"), [1, 1, 1, 1, 2])
        self.assertIsNone(p.price("mystery-model"))
        self.assertEqual(p.price("anthropic/claude-opus-5.5"), [4, 20, 5, 0.2, 8])
        self.assertEqual(Pricer({"gemini-2.5-pro": [1, 2, 0, 0]}).price("gemini-2.5-pro"), [1, 2, 0, 0, 0])
        self.assertEqual(Pricer({"x": [1, 2, 3, 4, 5]}).price("x-1"), [1, 2, 3, 4, 5])

    def test_fast_mode_costs_double(self):
        p = Pricer({"claude-opus-5-5": [4, 20, 5, 0.2]})
        self.assertEqual(p.price("claude-opus-5-5@fast"), [8, 40, 10, 0.4, 16])

    def test_session_cost(self):
        # 1500 in x $4 + 500 out x $20 + 1000 5-min writes x $5 + 45000 reads x $0.20 + 4000 1-hour writes x $8
        p = Pricer({"claude-opus-5-5": [4.0, 20.0, 5.0, 0.20]})
        self.assertAlmostEqual(p.cost(total_tok(scan_claude(CLAUDE_F))), 0.062, places=6)
        self.assertEqual(p.cost({"unknown": [10 ** 6] * 5}), 0)

    def test_bad_price_rows_are_ignored(self):
        tmp = tempfile.mkdtemp()
        try:
            f = os.path.join(tmp, "prices.json")
            with open(f, "w") as fh:
                json.dump({"models": {"ok": [1, 2, 3, 4], "short": [1, 2], "text": ["a", 1, 2, 3], "_note": [1, 1, 1, 1],
                                      "neg": [-1, 1, 1, 1]}}, fh)
            self.assertEqual(load_prices(f), {"ok": [1, 2, 3, 4]})
            with open(f, "w") as fh:
                fh.write("[1, 2")
            self.assertEqual(load_prices(f), {})
        finally:
            shutil.rmtree(tmp)

    def test_model_ids_normalized(self):
        self.assertEqual(norm_model("anthropic/claude-opus-5.5"), "claude-opus-5-5")
        self.assertEqual(norm_model("claude-sonnet-5-5[1m]"), "claude-sonnet-5-5")
        self.assertEqual(norm_model("gemini-2.5-pro"), "gemini-2.5-pro")
        self.assertEqual(norm_model(None), "")

    def test_shipped_prices_parse(self):
        table = load_prices()
        self.assertIn("claude-opus-5-5", table)
        self.assertTrue(all(len(v) == 4 for v in table.values()))
        # without rows of their own, the 5.6 models would fall back to the dearer "claude-opus-5" / "claude-sonnet-5"
        p = Pricer(table)
        self.assertEqual(p.price("claude-opus-5-6"), [4, 20, 5, 0.2, 8])
        self.assertEqual(p.price("claude-sonnet-5-6"), [2, 10, 2.5, 0.1, 4])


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

    def test_bad_dates_are_refused(self):
        for d in ("bad", "9999-99-99", "2026-02-30", "0001-01-01", "2026-1-1"):
            self.assertEqual(self.req("GET", "/api/day?date=" + d)[0], 400, d)
        self.assertEqual(self.req("GET", "/api/day?date=2026-02-28")[0], 200)

    def test_many_tabs_at_once(self):
        with ThreadPoolExecutor(40) as ex:
            got = list(ex.map(lambda _: self.req("GET", "/api/live")[0], range(400)))
        self.assertEqual(set(got), {200})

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

    def test_bad_bodies(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.putrequest("POST", "/api/todos", skip_host=True)
        for k, v in (("Host", "127.0.0.1"), ("Content-Type", "application/json"), ("Content-Length", "abc")):
            c.putheader(k, v)
        c.endheaders()
        self.assertEqual(c.getresponse().status, 400)
        c.close()
        self.assertEqual(self.req("POST", "/api/todos", ["not", "an", "object"])[0], 400)
        self.assertEqual(self.req("GET", "/api/usage?days=-3")[0], 200)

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
        self.assertEqual(u["assumed"], {})
        self.assertIsNone(ov["setup"])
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


class DemoLive(unittest.TestCase):
    def test_running_sessions_say_what_they_wait_for(self):
        src = DemoSource()
        desk = Desk(src, TodoStore(seed=src.todo_seed), Pricer(load_prices()), auto_done=False)
        live = desk.live()["sessions"]
        by = {}
        for s in live:
            by.setdefault(s["live"]["status"], []).append(s)
        self.assertEqual(sorted(by), ["needs-you", "working", "your-turn"])
        self.assertEqual([s["live"]["status"] for s in live][:2], ["needs-you", "your-turn"])   # waiting ones first
        self.assertIn("needs approval", by["needs-you"][0]["now"]["tool"]["label"])
        self.assertTrue(by["your-turn"][0]["now"]["reply"]["question"].endswith("?"))
        self.assertTrue(all(s["now"]["plan"]["done"] < s["now"]["plan"]["total"] for s in by["working"]))
        self.assertEqual(len({s["title"] for s in live}), len(live))          # no card repeats another
        self.assertEqual({s["tool"] for s in live}, {"claude", "codex", "agy"})
        # the step list of a running session ends on the step the Live page shows
        s = by["needs-you"][0]
        self.assertEqual(desk.session(s["id"])["steps"]["steps"][-1]["label"], s["now"]["tool"]["label"])

    def test_project_lists_its_notes(self):
        src = DemoSource()
        desk = Desk(src, TodoStore(), Pricer(load_prices()), auto_done=False)
        p = desk.project("api-gateway")
        self.assertTrue(p["sessions"] and p["notes"])
        self.assertEqual([n["t"] for n in p["notes"]], sorted((n["t"] for n in p["notes"]), reverse=True))
        self.assertIsNotNone(desk.note(p["notes"][0]["path"]))
        self.assertEqual(desk.project("no-such-project"), {"name": "no-such-project", "sessions": [], "notes": []})


class Startup(unittest.TestCase):
    def test_default_port_steps_up_when_taken_but_a_chosen_port_does_not(self):
        import io
        import socket
        import server
        from unittest import mock
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        opened, real = [], server.make_server

        def one_shot(desk, p):
            srv = real(desk, p)
            srv.serve_forever = lambda: None          # start, print the address, stop
            return srv
        try:
            with mock.patch.object(server, "make_server", one_shot), \
                    mock.patch.object(server.webbrowser, "open", opened.append), \
                    mock.patch.dict(os.environ, {"CLOUD_DESK_PORT": str(port)}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                os.environ.pop("CLOUD_DESK_NO_OPEN", None)
                server.main(["--demo", "--no-open"])
                self.assertNotIn(":%d/" % port, out.getvalue())
                self.assertIn("http://127.0.0.1:", out.getvalue())
                with self.assertRaises(SystemExit):
                    server.main(["--demo", "--no-open", "--port", str(port)])
            self.assertEqual(opened, [])                # --no-open never opens a browser
        finally:
            busy.close()


class DemoClock(unittest.TestCase):
    def test_demo_can_run_at_a_pinned_time(self):
        from clouddesk import util
        t = time.mktime((2026, 3, 4, 15, 30, 0, 0, 0, -1))
        try:
            util.set_clock(t)
            self.assertEqual(util.today(), "2026-03-04")
            src = DemoSource()
            self.assertEqual(src.now_ms // 1000, int(t))
            self.assertTrue(all(r["end"] <= src.now_ms for r in src.rows))
        finally:
            util.set_clock(None)
        self.assertLess(abs(util.now() - time.time()), 1)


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

    def test_a_projects_root_does_not_borrow_its_projects_notes(self):
        tmp = tempfile.mkdtemp()
        try:
            code = os.path.join(tmp, "code")
            for d, name in ((os.path.join(code, "md-files"), "2026-01-01-root.md"),
                            (os.path.join(code, "api", "md-files"), "2026-01-02-api.md"),
                            (os.path.join(code, "api", "pkg", "md-files"), "2026-01-03-pkg.md")):
                os.makedirs(d)
                with open(os.path.join(d, name), "w") as fh:
                    fh.write("# %s\n" % name)
            src = LocalSource(Config(data_dir=os.path.join(tmp, "data"), env={"CLOUD_DESK_ROOTS": code}))
            self.assertEqual([n["name"] for n in src.notes(code)], ["2026-01-01-root.md"])
            self.assertEqual([n["name"] for n in src.notes(os.path.join(code, "api"))],
                             ["2026-01-03-pkg.md", "2026-01-02-api.md"])
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
