"""Read-only scanners for agent transcripts.

Each scanner turns one transcript file into a *session row*, the same shape for every tool:

    id, tool ("claude" | "codex" | "agy"), file, cwd, start, end (epoch ms),
    prompts, turns, title, first, last, models {model: turns}, branch,
    activity {day: prompts}, buckets {day: [5-min slots]},
    dayModelTok {day: {model: [input, output, cache write 5m, cache read, cache write 1h]}},
    auto (started by a script), working (agent mid-task, Codex/Antigravity only), sub (parent session of a subagent)

Parsing is *resumable*: a scan returns the byte offset it reached and the parser state, so when a
transcript grows only the appended lines are read. Nothing here writes outside Cloud Desk's own data folder.
"""
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict

from .util import (bucket_of, clean_prompt, day_of, first_sentences, iso_to_ms, is_human_turn, text_of)

CACHE_VERSION = 5
TOK_N = 5                  # input, output, cache write (5 min), cache read, cache write (1 h)
BIG_LINE = 200000          # longer lines are images / file dumps: only their timestamp is read
TS_RE = re.compile(rb'"(?:timestamp|created_at)"\s*:\s*"([^"]+)"')
FAST = "@fast"             # suffix of a model id whose turns ran in fast mode (priced higher)


def norm_model(m):
    """One id per model: 'anthropic/claude-opus-5.5' (a router's id) -> 'claude-opus-5-5'."""
    if not m or not isinstance(m, str):
        return ""
    m = m.strip()
    base = m.rsplit("/", 1)[-1]
    if base.startswith("claude-"):
        return re.sub(r"\[[^\]]*\]$", "", base).replace(".", "-")
    return m


def _new_row(sid, tool, path):
    return {"id": sid, "tool": tool, "file": path, "cwd": "", "start": None, "end": None, "prompts": 0, "turns": 0,
            "title": "", "first": "", "last": "", "models": Counter(), "branch": "", "activity": Counter(),
            "buckets": defaultdict(set), "dayModelTok": defaultdict(dict), "auto": False, "working": False,
            "asks": [], "firstTs": None, "sub": "", "parent": ""}


def _thaw(row):
    """A finished (JSON) row back into the working form, to continue parsing where it stopped."""
    r = dict(row)
    r["models"], r["activity"] = Counter(row.get("models") or {}), Counter(row.get("activity") or {})
    r["buckets"] = defaultdict(set, {d: set(v) for d, v in (row.get("buckets") or {}).items()})
    r["dayModelTok"] = defaultdict(dict, {d: {m: (list(v) + [0] * TOK_N)[:TOK_N] for m, v in mt.items()}
                                          for d, mt in (row.get("dayModelTok") or {}).items()})
    r["asks"] = list(row.get("asks") or [])
    r["title"] = ""
    return r


def _stamp(row, ms):
    if not ms:
        return None
    row["start"] = min(row["start"] or ms, ms)
    row["end"] = max(row["end"] or 0, ms)
    day = day_of(ms)
    row["buckets"][day].add(bucket_of(ms))
    return day


def _add_tok(row, day, model, v):
    v = [max(int(x), 0) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0 for x in v]
    if not day or not model or not any(v):
        return
    cur = row["dayModelTok"][day].setdefault(model, [0] * TOK_N)
    for i, x in enumerate(v[:TOK_N]):
        cur[i] += x


def _ask(row, ms, text, day):
    row["prompts"] += 1
    if not row["first"]:
        row["first"] = text[:400]
    row["last"] = text[:400]
    row["asks"] = (row["asks"] + [{"t": ms, "text": text[:400]}])[-8:]
    if day:
        row["activity"][day] += 1


def _finish(row):
    row = dict(row)
    row["models"] = dict(row["models"])
    row["activity"] = dict(row["activity"])
    row["buckets"] = {k: sorted(v) for k, v in row["buckets"].items()}
    row["dayModelTok"] = {d: dict(mt) for d, mt in row["dayModelTok"].items()}
    if not row["title"]:
        row["title"] = first_sentences(row["first"], 80) or "Untitled session"
    return row


class _Reader:
    """Complete lines of a file from a byte offset on; `off` ends up after the last line consumed.

    A last line without a newline is consumed only if it is already valid JSON (the writer may still be
    in the middle of it), so resuming from `off` never reads a line twice or half."""

    def __init__(self, path, off=0):
        self.path, self.off = path, off

    def __iter__(self):
        with open(self.path, "rb") as fh:
            fh.seek(self.off)
            for raw in fh:
                complete = raw.endswith(b"\n")
                if len(raw) > BIG_LINE:
                    if not complete:
                        return
                    self.off += len(raw)
                    yield None, raw
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    if not complete:
                        return
                    self.off += len(raw)
                    continue
                self.off += len(raw)
                if isinstance(d, dict):
                    yield d, None


def _big_line_ms(raw):
    m = TS_RE.search(raw[:4000]) or TS_RE.search(raw[-4000:])
    return iso_to_ms(m.group(1).decode("ascii", "replace")) if m else None


def _tail(path, off, n=64):
    """The n bytes before `off` (to check that a file only grew since it was read)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, off - n))
            return fh.read(min(n, off)).hex()
    except OSError:
        return None


def _uid(u):
    return u.replace("-", "") if isinstance(u, str) and u else None


# ------------------------------------------------------------------ Claude Code (~/.claude/projects/*/*.jsonl)
def _claude_usage(u):
    """[input, output, cache write 5m, cache read, cache write 1h] of one Claude reply."""
    def n(x):
        return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0
    cw = n(u.get("cache_creation_input_tokens"))
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    w1h = n(cc.get("ephemeral_1h_input_tokens"))
    w5m = max(cw - w1h, n(cc.get("ephemeral_5m_input_tokens"))) if cc else cw
    return [n(u.get("input_tokens")), n(u.get("output_tokens")), w5m, n(u.get("cache_read_input_tokens")), w1h]


def _parse_claude(row, ctx, reader, skip, ids):
    titles = ctx.setdefault("titles", {})
    recent = ctx.setdefault("mids", [])          # message ids of the last replies (one reply spans several lines)
    for d, raw in reader:
        if d is None:
            _stamp(row, _big_line_ms(raw))
            continue
        t = d.get("type")
        if t == "ai-title":
            titles["ai"] = d.get("aiTitle") or titles.get("ai")
        elif t == "custom-title":
            titles["custom"] = d.get("customTitle") or d.get("title") or titles.get("custom")
        elif t == "summary":
            titles.setdefault("summary", d.get("summary"))
        if t not in ("user", "assistant"):
            continue
        ms = iso_to_ms(d.get("timestamp"))
        if ms and not row["firstTs"]:
            row["firstTs"] = ms
        uid = _uid(d.get("uuid"))
        if uid:
            ids.append(uid)
            if uid in skip:          # a line copied from another transcript (fork, resume, moved folder)
                continue
        side = bool(d.get("isSidechain"))
        day = _stamp(row, ms)
        if d.get("cwd") and not row["cwd"]:
            row["cwd"] = d["cwd"]
        if d.get("gitBranch") and d["gitBranch"] != "HEAD" and not side:
            row["branch"] = d["gitBranch"]
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        if t == "user":
            if side or not is_human_turn(d):
                continue
            p = clean_prompt(text_of(msg.get("content")))
            if not p:
                continue
            if row["prompts"] == 0:
                row["auto"] = d.get("entrypoint") == "sdk-cli"   # `claude -p` or an SDK script, not a person typing
            _ask(row, ms, p, day)
            continue
        model = norm_model(msg.get("model"))
        if not model or model == "<synthetic>":
            continue
        # one API reply can be split over several lines that repeat the same usage: count each message id once
        mid = msg.get("id")
        if mid:
            if mid in recent:
                continue
            recent.append(mid)
            del recent[:-64]
        u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        if u.get("speed") == "fast":
            model += FAST
        if not side:                 # subagent replies cost money but are not turns of this conversation
            row["turns"] += 1
            row["models"][model] += 1
        _add_tok(row, day, model, _claude_usage(u))
    row["title"] = first_sentences(titles.get("custom") or titles.get("ai") or titles.get("summary") or "", 90)


# ------------------------------------------------------------------ Codex (~/.codex/sessions/YYYY/MM/DD/*.jsonl)
_CODEX_SKIP = ("<", "# AGENTS.md", "The following is the Codex agent history")
_TOK_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "cache_write_input_tokens", "total_tokens")


def _parse_codex(row, ctx, reader, skip, ids):
    model, prev = ctx.get("model", "codex"), ctx.get("prev")
    done, imported = ctx.get("done", True), ctx.get("imported", False)
    for d, raw in reader:
        if d is None:
            _stamp(row, _big_line_ms(raw))
            continue
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        ms = iso_to_ms(d.get("timestamp"))
        day = _stamp(row, ms)
        kind, ptype = d.get("type"), p.get("type")
        if kind == "session_meta":
            if ctx.get("meta"):
                continue    # a thread started by another one opens with a copy of its history, session_meta included
            ctx["meta"] = True
            row["cwd"] = p.get("cwd") or row["cwd"]
            row["id"] = p.get("id") or row["id"]
            row["auto"] = p.get("source") == "exec"
            row["parent"] = str(p.get("parent_thread_id") or "")     # a subagent thread: counted in its parent
            branch = (p.get("git") or {}).get("branch") if isinstance(p.get("git"), dict) else None
            row["branch"] = branch or row["branch"]
            model = norm_model(p.get("model")) or model
        elif kind == "turn_context":
            model = norm_model(p.get("model")) or model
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
            info = p.get("info") if isinstance(p.get("info"), dict) else {}
            tot = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
            cur = [int(tot.get(k) or 0) for k in _TOK_KEYS]
            if not any(cur):
                continue
            # totals are cumulative: count the growth; a smaller total means a new counter (resumed session)
            delta = cur if prev is None or cur[4] < prev[4] else [a - b for a, b in zip(cur, prev)]
            prev = cur
            inp, cached, out, cw, total = delta
            if not (inp or out or cached or cw) and total > 0:
                inp = total          # some providers only report a total
            _add_tok(row, day, model, [max(inp - cached, 0), out, cw, cached, 0])
    ctx.update(model=model, prev=prev, done=done, imported=imported)
    row["working"] = not done
    row["imported"] = imported


# ------------------------------------------------------------------ Antigravity (~/.gemini/antigravity-cli)
AGY_UNKNOWN = "gemini"       # turns whose log line names no model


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
                except (ValueError, TypeError):
                    ws = []
                rows[cid] = {"title": title or "", "ws": ws, "status": status or ""}
        finally:
            con.close()
    except sqlite3.Error:
        pass
    return rows


def agy_default_model(gemini_dir):
    """The model chosen in Antigravity's settings ('Gemini 4 Neon (Medium)' -> 'gemini-4-neon-medium'), or ''."""
    try:
        with open(os.path.join(gemini_dir, "antigravity-cli", "settings.json")) as fh:
            name = json.load(fh).get("model") or ""
    except (OSError, ValueError, AttributeError):
        return ""
    return re.sub(r"[^a-z0-9.]+", "-", str(name).lower()).strip("-")


def _agy_text(t):
    t = t if isinstance(t, str) else ""
    if "<USER_REQUEST>" in t:
        t = t.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
    return clean_prompt(t)


def _parse_agy(row, ctx, reader, skip, ids):
    model = ctx.get("model") or AGY_UNKNOWN
    for d, raw in reader:
        if d is None:
            _stamp(row, _big_line_ms(raw))
            continue
        ms = iso_to_ms(d.get("created_at"))
        day = _stamp(row, ms)
        if d.get("type") == "USER_INPUT" and d.get("source") == "USER_EXPLICIT":
            t = _agy_text(d.get("content"))
            if t:
                _ask(row, ms, t, day)
        elif d.get("type") == "PLANNER_RESPONSE":
            model = norm_model(d.get("model")) or model      # a line without a model ran on the last one named
            row["turns"] += 1
            row["models"][model] += 1
            _add_tok(row, day, model, [d.get("input_tokens"), d.get("output_tokens"), 0, d.get("cache_read_tokens"), 0])
    ctx["model"] = model


def _agy_id(path):
    return path.split(os.sep + "brain" + os.sep, 1)[-1].split(os.sep, 1)[0]


def _apply_agy_summary(row, summary):
    summary = summary or {}
    row["cwd"] = (summary.get("ws") or [""])[0]
    row["title"] = first_sentences(summary.get("title") or "", 90)
    row["working"] = summary.get("status") == "CASCADE_RUN_STATUS_RUNNING"


# ------------------------------------------------------------------ one file, from scratch or resumed
def _sub_parent(path):
    """Parent session id of a Claude Code subagent transcript (<session>/subagents/agent-x.jsonl), else ''."""
    parts = path.split(os.sep)
    return parts[-3] if len(parts) >= 3 and parts[-2] == "subagents" else ""


def _initial_id(tool, path):
    base = os.path.basename(path)
    if tool == "codex":
        m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", base)
        return m.group(1) if m else base[:-6]
    if tool == "agy":
        return _agy_id(path)
    return base[:-6]


_PARSERS = {"claude": _parse_claude, "codex": _parse_codex, "agy": _parse_agy}


def scan_file(tool, path, prev=None, skip=(), summary=None):
    """Parse a transcript into an entry {off, tail, row, ctx, ids, skip}.

    With `prev` (this file's earlier entry) only the bytes appended since are read, provided the file
    still starts with what was read before and the skip set is unchanged; otherwise it starts over.
    `skip` holds line ids that belong to another transcript (copied history), which are not counted."""
    skip = sorted(set(skip))
    resume = (prev and prev.get("skip", []) == skip and prev.get("off") is not None
              and prev.get("tail") is not None and _tail(path, prev["off"]) == prev["tail"])
    if resume:
        row, ctx, ids, off = _thaw(prev["row"]), json.loads(json.dumps(prev.get("ctx") or {})), \
            list(prev.get("ids") or []), prev["off"]
    else:
        row, ctx, ids, off = _new_row(_initial_id(tool, path), tool, path), {}, [], 0
        row["sub"] = _sub_parent(path) if tool == "claude" else ""
    reader = _Reader(path, off)
    _PARSERS[tool](row, ctx, reader, set(skip), ids)
    if tool == "agy":
        _apply_agy_summary(row, summary)
    return {"off": reader.off, "tail": _tail(path, reader.off), "row": _finish(row), "ctx": ctx, "ids": ids,
            "skip": skip}


def scan_claude(path, skip=()):
    return scan_file("claude", path, skip=skip)["row"]


def scan_codex(path):
    return scan_file("codex", path)["row"]


def scan_agy(path, summary=None):
    return scan_file("agy", path, summary=summary)["row"]


# ------------------------------------------------------------------ all of them, cached
class Scanner:
    """Scans every transcript once, then only what was appended to files that changed.

    The parsed rows and parser states are kept in memory and in `<data>/scan-cache.json`, so a
    restart is fast. Claude Code lines copied between transcripts are counted in one of them only."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.cache_f = os.path.join(cfg.data_dir, "scan-cache.json")
        self.files = {}
        self.dirty_since = 0.0
        self.saved_at = 0.0
        self.counts = {}
        self._checked = False
        try:
            with open(self.cache_f) as fh:
                c = json.load(fh)
            if isinstance(c, dict) and c.get("v") == CACHE_VERSION and isinstance(c.get("files"), dict):
                self.files = c["files"]
        except (OSError, ValueError):
            pass

    def sources(self):
        c = self.cfg
        proj = os.path.join(c.claude_dir, "projects")
        out = [(f, "claude") for f in glob.glob(os.path.join(proj, "*", "*.jsonl"))]
        out += [(f, "claude") for f in glob.glob(os.path.join(proj, "*", "*", "subagents", "*.jsonl"))]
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
        seen, changed = set(), False
        counts = Counter()
        for path, tool in self.sources():
            try:
                st = os.stat(path)
            except OSError:
                continue
            seen.add(path)
            counts[tool] += 1
            ent = self.files.get(path)
            key, s = "%d:%d" % (st.st_size, st.st_mtime_ns // 1000000), None
            if tool == "agy":
                if summ is None:
                    summ = agy_summaries(self.cfg.gemini_dir)
                s = summ.get(_agy_id(path), {})
                key += "|%s|%s|%s" % (s.get("title"), s.get("status"), ",".join(s.get("ws") or []))
            if ent and ent.get("k") == key:
                continue
            try:
                new = scan_file(tool, path, prev=ent, skip=(ent or {}).get("skip", ()), summary=s)
            except OSError as e:
                print("cloud-desk: could not read %s: %s" % (path, e), file=sys.stderr)
                continue
            except Exception as e:      # an unexpected log format: skip this file, keep the rest
                print("cloud-desk: could not parse %s: %r" % (path, e), file=sys.stderr)
                self.files.pop(path, None)
                continue
            new.update(k=key, tool=tool)
            self.files[path] = new
            changed = True
        for path in list(self.files):
            if path not in seen:
                del self.files[path]
                changed = True
        if changed or not self._checked:
            changed |= self._dedupe()
            self._checked = True
        if changed:
            self.dirty_since = self.dirty_since or now
        self.counts = dict(counts)
        # write the cache at most once a minute (and right after the first full scan)
        if self.dirty_since and (not self.saved_at or now - self.saved_at > 60):
            self._save()
        return [e["row"] for e in self.files.values()]

    def _dedupe(self):
        """Give each Claude Code line to one transcript: the one that starts first (then the shorter one).
        Files that hold lines owned elsewhere are re-read without them. Returns True if any was re-read."""
        owner = {}
        claude = [(p, e) for p, e in self.files.items() if e.get("tool") == "claude" and e.get("ids")]
        for path, e in claude:
            rank = (e["row"].get("firstTs") or float("inf"), len(e["ids"]), path)
            for u in e["ids"]:
                cur = owner.get(u)
                if cur is None or rank < cur:
                    owner[u] = rank
        redone = False
        for path, e in claude:
            skip = sorted({u for u in e["ids"] if owner[u][2] != path})
            if skip != e.get("skip", []):
                try:
                    new = scan_file("claude", path, skip=skip)
                except OSError:
                    continue
                new.update(k=e["k"], tool="claude")
                self.files[path] = new
                redone = True
        return redone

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


_JOBS = {"t": 0.0, "v": {}}


def count_jobs(ps_out):
    """{parent pid: running shell commands}, from `ps -axo ppid=,command=` output. Claude Code starts every
    Bash command through a file in its shell-snapshots folder, which tells them apart from other children."""
    out = Counter()
    for ln in ps_out.splitlines():
        ppid, _, cmd = ln.strip().partition(" ")
        if ppid.isdigit() and "/shell-snapshots/" in cmd:
            out[int(ppid)] += 1
    return dict(out)


def background_jobs():
    """count_jobs() of this machine, one `ps` call kept for 3 s. Empty where there is no `ps` (Windows)."""
    if time.time() - _JOBS["t"] > 3:
        try:
            res = subprocess.run(["ps", "-axo", "ppid=,command="], capture_output=True, text=True, errors="replace",
                                 timeout=5)
            _JOBS["v"] = count_jobs(res.stdout)
        except (OSError, subprocess.SubprocessError):
            _JOBS["v"] = {}
        _JOBS["t"] = time.time()
    return _JOBS["v"]


def claude_live(claude_dir, jobs=None):
    """Running Claude Code sessions: sessionId -> {pid, status, cwd, since}. Claude Code keeps one small
    file per running process in ~/.claude/sessions/<pid>.json; a dead pid means the session is closed.

    A session that ended its turn but left commands running continues by itself when they finish, so it
    counts as working, with `bg` = how many are still running."""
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
        bg = 0
        if raw in ("idle", "shell"):
            bg = (background_jobs() if jobs is None else jobs).get(d.get("pid"), 0)
            status = "working" if bg else status
        out[d["sessionId"]] = {"pid": d.get("pid"), "status": status, "cwd": d.get("cwd") or "",
                               "since": d.get("startedAt"), "statusSince": d.get("statusUpdatedAt"), "bg": bg}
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
    name = str(name or "")
    inp = inp if isinstance(inp, dict) else {}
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
        if not isinstance(d, dict) or d.get("isSidechain"):
            continue
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        ts = iso_to_ms(d.get("timestamp"))
        if d.get("type") == "user" and is_human_turn(d):
            p = clean_prompt(text_of(msg.get("content")))
            if p:
                last_ask, last_text, last_tool, steps = {"t": ts, "text": first_sentences(p, 200)}, None, None, []
        elif d.get("type") == "assistant":
            content = msg.get("content")
            for c in content if isinstance(content, list) else []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and isinstance(c.get("text"), str) and c["text"].strip():
                    last_text = {"t": ts, "text": c["text"]}
                elif c.get("type") == "tool_use":
                    name, inp = str(c.get("name") or ""), c.get("input") if isinstance(c.get("input"), dict) else {}
                    if name == "TodoWrite":
                        plan = [x for x in inp.get("todos") or [] if isinstance(x, dict)] or None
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
    for d, _ in _Reader(path):
        if d is None or d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
            continue
        t = iso_to_ms(d.get("timestamp")) or 0
        msg = d.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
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
            if c.get("type") == "text" and isinstance(c.get("text"), str) and c["text"].strip():
                steps.append({"k": "say", "t": t, "text": clip(c["text"].strip(), 400)})
            elif c.get("type") == "tool_use" and c.get("name") not in ("ToolSearch",):
                label = tool_label(c.get("name", ""), c.get("input"))
                if home:
                    label = label.replace(home, "~")
                by_tool[c.get("id")] = len(steps)
                steps.append({"k": "tool", "t": t, "name": c.get("name", ""), "label": clip(label, 200)})
    return {"steps": steps[-cap:], "total": len(steps)}
