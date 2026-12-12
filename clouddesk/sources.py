"""Read-only scanners for agent transcripts.

Each scanner turns one transcript file into a *session row*, the same shape for every tool:

    id, tool ("claude" | "codex" | "agy"), file, cwd, start, end (epoch ms),
    prompts, turns, title, first, last, models {model: turns}, branch,
    activity {day: prompts}, buckets {day: [5-min slots]}, dayModelTok {day: {model: [in, out, cache write, cache read]}},
    auto (started by a script), working (agent mid-task, Codex/Antigravity only)

Nothing here writes outside Cloud Desk's own data folder.
"""
import glob
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter, defaultdict

from .util import (bucket_of, clean_prompt, day_of, first_sentences, iso_to_ms, is_human_turn, text_of)

CACHE_VERSION = 3
BIG_LINE = 200000          # longer lines are images / file dumps: only their timestamp is read
TS_RE = re.compile(r'"(?:timestamp|created_at)"\s*:\s*"([^"]+)"')


def _new_row(sid, tool, path):
    return {"id": sid, "tool": tool, "file": path, "cwd": "", "start": None, "end": None, "prompts": 0, "turns": 0,
            "title": "", "first": "", "last": "", "models": Counter(), "branch": "", "activity": Counter(),
            "buckets": defaultdict(set), "dayModelTok": defaultdict(dict), "auto": False, "working": False, "asks": []}


def _stamp(row, ms):
    if not ms:
        return None
    row["start"] = min(row["start"] or ms, ms)
    row["end"] = max(row["end"] or 0, ms)
    day = day_of(ms)
    row["buckets"][day].add(bucket_of(ms))
    return day


def _add_tok(row, day, model, v):
    if not day or not model or not any(v):
        return
    cur = row["dayModelTok"][day].setdefault(model, [0, 0, 0, 0])
    for i in range(4):
        cur[i] += int(v[i] or 0)


def _ask(row, ms, text, day):
    row["prompts"] += 1
    if not row["first"]:
        row["first"] = text[:400]
    row["last"] = text[:400]
    row["asks"] = (row["asks"] + [{"t": ms, "text": text[:400]}])[-8:]
    if day:
        row["activity"][day] += 1


def _finish(row):
    row["models"] = dict(row["models"])
    row["activity"] = dict(row["activity"])
    row["buckets"] = {k: sorted(v) for k, v in row["buckets"].items()}
    row["dayModelTok"] = dict(row["dayModelTok"])
    if not row["title"]:
        row["title"] = first_sentences(row["first"], 80) or "Untitled session"
    return row


def _lines(path):
    """(parsed dict | None, raw line) for each line; very long lines are not parsed."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if len(line) > BIG_LINE:
                yield None, line
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield d, line


def _big_line_ms(line):
    m = TS_RE.search(line[:4000]) or TS_RE.search(line[-4000:])
    return iso_to_ms(m.group(1)) if m else None


# ------------------------------------------------------------------ Claude Code (~/.claude/projects/*/*.jsonl)
def scan_claude(path):
    row = _new_row(os.path.basename(path)[:-6], "claude", path)
    titles = {}
    seen_msgs = set()
    for d, line in _lines(path):
        if d is None:
            _stamp(row, _big_line_ms(line))
            continue
        t = d.get("type")
        if t == "ai-title":
            titles["ai"] = d.get("aiTitle") or titles.get("ai")
        elif t == "custom-title":
            titles["custom"] = d.get("customTitle") or d.get("title") or titles.get("custom")
        elif t == "summary":
            titles.setdefault("summary", d.get("summary"))
        if t not in ("user", "assistant") or d.get("isSidechain"):
            continue
        ms = iso_to_ms(d.get("timestamp"))
        day = _stamp(row, ms)
        if d.get("cwd") and not row["cwd"]:
            row["cwd"] = d["cwd"]
        if d.get("gitBranch") and d["gitBranch"] != "HEAD":
            row["branch"] = d["gitBranch"]
        msg = d.get("message") or {}
        if t == "user":
            if not is_human_turn(d):
                continue
            p = clean_prompt(text_of(msg.get("content")))
            if not p:
                continue
            if row["prompts"] == 0:
                row["auto"] = d.get("entrypoint") == "sdk-cli"   # `claude -p` or an SDK script, not a person typing
            _ask(row, ms, p, day)
            continue
        model = msg.get("model")
        if not model or model == "<synthetic>":
            continue
        # one API reply can be split over several lines that repeat the same usage: count each message id once
        mid = msg.get("id")
        if mid and mid in seen_msgs:
            continue
        if mid:
            seen_msgs.add(mid)
        row["turns"] += 1
        row["models"][model] += 1
        u = msg.get("usage") or {}
        _add_tok(row, day, model, [u.get("input_tokens"), u.get("output_tokens"),
                                   u.get("cache_creation_input_tokens"), u.get("cache_read_input_tokens")])
    row["title"] = first_sentences(titles.get("custom") or titles.get("ai") or titles.get("summary") or "", 90)
    return _finish(row)


# ------------------------------------------------------------------ Codex (~/.codex/sessions/YYYY/MM/DD/*.jsonl)
_CODEX_SKIP = ("<", "# AGENTS.md", "The following is the Codex agent history")
_TOK_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "cache_write_input_tokens", "total_tokens")


def scan_codex(path):
    base = os.path.basename(path)
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", base)
    row = _new_row(m.group(1) if m else base[:-6], "codex", path)
    model, prev, done, imported = "codex", None, True, False
    for d, line in _lines(path):
        if d is None:
            _stamp(row, _big_line_ms(line))
            continue
        p = d.get("payload") or {}
        ms = iso_to_ms(d.get("timestamp"))
        day = _stamp(row, ms)
        kind, ptype = d.get("type"), p.get("type")
        if kind == "session_meta":
            row["cwd"] = p.get("cwd") or row["cwd"]
            row["id"] = p.get("id") or row["id"]
            row["auto"] = p.get("source") == "exec"
            branch = (p.get("git") or {}).get("branch") if isinstance(p.get("git"), dict) else None
            row["branch"] = branch or row["branch"]
        elif kind == "turn_context":
            model = p.get("model") or model
            row["cwd"] = row["cwd"] or p.get("cwd") or ""
        elif kind == "response_item" and ptype == "message" and p.get("role") == "user":
            t = " ".join(x.get("text", "") for x in p.get("content") or [] if isinstance(x, dict)).strip()
            if t and not t.startswith(_CODEX_SKIP):
                _ask(row, ms, clean_prompt(t), day)
        elif kind == "response_item" and ptype == "message" and p.get("role") == "assistant":
            row["turns"] += 1
            row["models"][model] += 1
        elif ptype == "task_started":
            done = False
            if str(p.get("turn_id") or "").startswith("external-import"):   # a Claude Code session copied in by Codex
                imported = True
        elif ptype in ("task_complete", "turn_aborted"):
            done = True
        elif ptype == "token_count":
            tot = ((p.get("info") or {}).get("total_token_usage")) or {}
            cur = [int(tot.get(k) or 0) for k in _TOK_KEYS]
            if prev is None or cur[4] < prev[4]:
                delta = cur
            else:
                delta = [a - b for a, b in zip(cur, prev)]
            prev = cur
            inp, cached, out, cw, total = delta
            if not (inp or out or cached or cw) and total > 0:
                inp = total          # some providers only report a total
            _add_tok(row, day, model, [max(inp - cached, 0), out, cw, cached])
    row["working"] = not done
    row["imported"] = imported
    return _finish(row)


# ------------------------------------------------------------------ Antigravity (~/.gemini/antigravity-cli)
def agy_summaries(gemini_dir):
    """conversation id -> {title, ws, status} from Antigravity's own index (opened read-only)."""
    db = os.path.join(gemini_dir, "antigravity-cli", "conversation_summaries.db")
    rows = {}
    if not os.path.exists(db):
        return rows
    try:
        con = sqlite3.connect("file:" + db + "?mode=ro&immutable=1", uri=True, timeout=1)
        try:
            for cid, title, ws, status in con.execute(
                    "select conversation_id, title, workspace_uris, status from conversation_summaries"):
                try:
                    ws = [u.replace("file://", "") for u in json.loads(ws or "[]")]
                except ValueError:
                    ws = []
                rows[cid] = {"title": title or "", "ws": ws, "status": status or ""}
        finally:
            con.close()
    except sqlite3.Error:
        pass
    return rows


def _agy_text(t):
    t = t or ""
    if "<USER_REQUEST>" in t:
        t = t.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
    return clean_prompt(t)


def scan_agy(path, summary=None):
    summary = summary or {}
    cid = path.split(os.sep + "brain" + os.sep, 1)[-1].split(os.sep, 1)[0]
    row = _new_row(cid, "agy", path)
    for d, line in _lines(path):
        if d is None:
            _stamp(row, _big_line_ms(line))
            continue
        ms = iso_to_ms(d.get("created_at"))
        day = _stamp(row, ms)
        if d.get("type") == "USER_INPUT" and d.get("source") == "USER_EXPLICIT":
            t = _agy_text(d.get("content"))
            if t:
                _ask(row, ms, t, day)
        elif d.get("type") == "PLANNER_RESPONSE":
            model = d.get("model") or "gemini"
            row["turns"] += 1
            row["models"][model] += 1
            _add_tok(row, day, model, [d.get("input_tokens"), d.get("output_tokens"), 0, d.get("cache_read_tokens")])
    row["cwd"] = (summary.get("ws") or [""])[0]
    row["title"] = first_sentences(summary.get("title") or "", 90)
    row["working"] = summary.get("status") == "CASCADE_RUN_STATUS_RUNNING"
    return _finish(row)


# ------------------------------------------------------------------ all of them, cached by (size, mtime)
class Scanner:
    """Scans every transcript once, then only files whose size or mtime changed.

    The parsed rows are kept in memory and in `<data>/scan-cache.json`, so a restart is fast."""

    RESCAN_EVERY = 15   # a file that is being written is re-read at most this often (seconds)

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.cache_f = os.path.join(cfg.data_dir, "scan-cache.json")
        self.files = {}
        self.dirty_since = 0.0
        self.saved_at = 0.0
        try:
            with open(self.cache_f) as fh:
                c = json.load(fh)
            if c.get("v") == CACHE_VERSION:
                self.files = c.get("files", {})
        except (OSError, ValueError):
            pass

    def _sources(self):
        c = self.cfg
        out = [(f, "claude") for f in glob.glob(os.path.join(c.claude_dir, "projects", "*", "*.jsonl"))]
        out += [(f, "codex") for f in glob.glob(os.path.join(c.codex_dir, "sessions", "*", "*", "*", "*.jsonl"))]
        out += [(f, "agy") for f in glob.glob(os.path.join(c.gemini_dir, "antigravity-cli", "brain", "*",
                                                           ".system_generated", "logs", "transcript.jsonl"))]
        return out

    def scan(self):
        with self.lock:
            return self._scan()

    def _scan(self):
        now = time.time()
        summ = None
        seen, rows = set(), []
        for path, tool in self._sources():
            try:
                st = os.stat(path)
            except OSError:
                continue
            seen.add(path)
            ent = self.files.get(path)
            extra = ""
            if tool == "agy":
                if summ is None:
                    summ = agy_summaries(self.cfg.gemini_dir)
                cid = path.split(os.sep + "brain" + os.sep, 1)[-1].split(os.sep, 1)[0]
                s = summ.get(cid, {})
                extra = "|%s|%s|%s" % (s.get("title"), s.get("status"), ",".join(s.get("ws") or []))
            key = "%d:%d%s" % (st.st_size, int(st.st_mtime), extra)
            fresh = ent and ent["k"] == key
            recent = ent and now - ent.get("at", 0) < self.RESCAN_EVERY and ent["k"].split("|")[0] != key.split("|")[0]
            if not fresh and not recent:
                try:
                    if tool == "claude":
                        row = scan_claude(path)
                    elif tool == "codex":
                        row = scan_codex(path)
                    else:
                        cid = path.split(os.sep + "brain" + os.sep, 1)[-1].split(os.sep, 1)[0]
                        row = scan_agy(path, summ.get(cid))
                except OSError as e:
                    print("cloud-desk: could not read %s: %s" % (path, e), file=sys.stderr)
                    continue
                ent = {"k": key, "at": now, "row": row}
                self.files[path] = ent
                self.dirty_since = self.dirty_since or now
            if ent:
                rows.append(ent["row"])
        for path in list(self.files):
            if path not in seen:
                del self.files[path]
                self.dirty_since = self.dirty_since or now
        # write the cache at most once a minute (and right after the first full scan)
        if self.dirty_since and (not self.saved_at or now - self.saved_at > 60):
            self._save()
        return rows

    def _save(self):
        os.makedirs(self.cfg.data_dir, exist_ok=True)
        tmp = "%s.%d.tmp" % (self.cache_f, os.getpid())
        try:
            with open(tmp, "w") as fh:
                json.dump({"v": CACHE_VERSION, "files": self.files}, fh, separators=(",", ":"))
            os.replace(tmp, self.cache_f)
            self.saved_at, self.dirty_since = time.time(), 0.0
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass


# ------------------------------------------------------------------ what is running right now
def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False


def claude_live(claude_dir):
    """Running Claude Code sessions: sessionId -> {pid, status, cwd, since}. Claude Code keeps one small
    file per running process in ~/.claude/sessions/<pid>.json; a dead pid means the session is closed."""
    out = {}
    for f in glob.glob(os.path.join(claude_dir, "sessions", "*.json")):
        try:
            with open(f) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not d.get("sessionId") or not _pid_alive(d.get("pid")):
            continue
        raw = d.get("status") or "unknown"
        status = {"busy": "working", "shell": "working", "waiting": "needs-you", "idle": "your-turn"}.get(raw, raw)
        out[d["sessionId"]] = {"pid": d.get("pid"), "status": status, "cwd": d.get("cwd") or "",
                               "since": d.get("startedAt"), "statusSince": d.get("statusUpdatedAt")}
    return out


def tail_lines(path, nbytes=400000):
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - nbytes))
        data = fh.read().decode("utf-8", "replace")
    lines = data.splitlines()
    return lines[1:] if size > nbytes else lines


def tool_label(name, inp):
    """A short human description of one tool call."""
    inp = inp or {}
    if inp.get("description"):
        return str(inp["description"])[:120]
    fp = inp.get("file_path") or inp.get("notebook_path")
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit") and fp:
        return "Editing " + os.path.basename(fp)
    if name == "Read" and fp:
        return "Reading " + os.path.basename(fp)
    if name in ("Grep", "Glob"):
        return "Searching for " + str(inp.get("pattern", ""))[:40]
    if name == "Bash":
        return "Running " + str(inp.get("command", "")).split("\n")[0][:60]
    if name == "WebSearch":
        return "Searching the web: " + str(inp.get("query", ""))[:50]
    if name in ("Agent", "Task"):
        return "Helper agent: " + str(inp.get("prompt", ""))[:50]
    return name.replace("mcp__", "").replace("__", " · ")


def claude_now(path):
    """What a Claude session is doing: the last ask, the last tool step, its plan, the lead of its last reply."""
    last_ask, last_text, last_tool, plan, steps = None, None, None, None, []
    try:
        lines = tail_lines(path)
    except OSError:
        return {}
    for line in lines:
        if '"user"' not in line and '"assistant"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain"):
            continue
        msg = d.get("message") or {}
        ts = iso_to_ms(d.get("timestamp"))
        if d.get("type") == "user" and is_human_turn(d):
            p = clean_prompt(text_of(msg.get("content")))
            if p:
                last_ask, last_text, last_tool, steps = {"t": ts, "text": first_sentences(p, 200)}, None, None, []
        elif d.get("type") == "assistant":
            for c in msg.get("content") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and c.get("text", "").strip():
                    last_text = {"t": ts, "text": c["text"]}
                elif c.get("type") == "tool_use":
                    name, inp = c.get("name", ""), c.get("input") or {}
                    if name == "TodoWrite":
                        plan = inp.get("todos")
                    elif name != "ToolSearch":
                        last_tool = {"t": ts, "label": tool_label(name, inp)}
                        steps.append(last_tool["label"])
    out = {"ask": last_ask, "steps": len(steps), "recent": steps[-3:]}
    if last_tool:
        out["tool"] = last_tool
    if last_text:
        t = last_text["text"].strip()
        qs = [q.strip() for q in re.findall(r"[^.!?\n]*\?", t) if len(q.strip()) > 12]
        out["reply"] = {"t": last_text["t"], "lead": first_sentences(t.split("\n\n")[0], 240),
                        "question": first_sentences(qs[-1], 200) if qs else None}
    if plan:
        cur = next((x for x in plan if x.get("status") == "in_progress"), None) or {}
        out["plan"] = {"done": sum(1 for x in plan if x.get("status") == "completed"), "total": len(plan),
                       "current": cur.get("activeForm") or cur.get("content")}
    return out


def claude_steps(path, home="", cap=300):
    """The ordered asks, replies and tool calls of one Claude transcript (for the session panel)."""
    steps, by_tool = [], {}
    clip = lambda x, n: x if len(x) <= n else x[:n - 1] + "…"   # noqa: E731
    for d, _ in _lines(path):
        if d is None or d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
            continue
        t = iso_to_ms(d.get("timestamp")) or 0
        content = (d.get("message") or {}).get("content")
        if d["type"] == "user":
            if is_human_turn(d):
                p = clean_prompt(text_of(content))
                if p:
                    steps.append({"k": "ask", "t": t, "text": clip(p, 500)})
                continue
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("is_error"):
                    i = by_tool.get(c.get("tool_use_id"))
                    if i is not None:
                        r = c.get("content")
                        r = r if isinstance(r, str) else " ".join(
                            x.get("text", "") for x in (r or []) if isinstance(x, dict))
                        steps[i]["err"] = clip(r.strip(), 300) or "error"
            continue
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text" and c.get("text", "").strip():
                steps.append({"k": "say", "t": t, "text": clip(c["text"].strip(), 400)})
            elif c.get("type") == "tool_use" and c.get("name") not in ("ToolSearch",):
                label = tool_label(c.get("name", ""), c.get("input"))
                if home:
                    label = label.replace(home, "~")
                by_tool[c.get("id")] = len(steps)
                steps.append({"k": "tool", "t": t, "name": c.get("name", ""), "label": clip(label, 200)})
    return {"steps": steps[-cap:], "total": len(steps)}
