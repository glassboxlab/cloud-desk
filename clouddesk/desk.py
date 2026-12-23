"""The data model behind every page: projects, live agents, usage, timeline, search, to-dos.

`Desk` builds the API answers from a *source*. `LocalSource` reads this machine; `demo.DemoSource`
serves made-up data with the same methods, so the UI cannot tell them apart."""
import os
import threading
import time
from collections import Counter, defaultdict

from . import gitnotes
from .sources import AGY_UNKNOWN, TOK_N, Scanner, agy_default_model, claude_live, claude_now, claude_steps
from .util import DAY_MS, day_of, day_start, first_sentences, now, shift_day, today

TOOLS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
LIVE_WINDOW_MS = 30 * 60 * 1000      # Codex / Antigravity: mid-task and active this recently = still running
IDLE_DONE_MS = 15 * 60 * 1000        # a session quiet this long (and not running) counts as finished


def _fold_subagents(row, subs):
    """Add the tokens and active time of a session's subagents to the session (copies, not in place)."""
    tok = {d: {m: list(v) for m, v in mt.items()} for d, mt in (row.get("dayModelTok") or {}).items()}
    buckets = {d: set(v) for d, v in (row.get("buckets") or {}).items()}
    for s in subs:
        for d, mt in (s.get("dayModelTok") or {}).items():
            for m, v in mt.items():
                cur = tok.setdefault(d, {}).setdefault(m, [0] * TOK_N)
                for i, x in enumerate(v[:TOK_N]):
                    cur[i] += x
        for d, b in (s.get("buckets") or {}).items():
            buckets.setdefault(d, set()).update(b)
        if s.get("start"):
            row["start"] = min(row["start"], s["start"])
            row["end"] = max(row["end"] or 0, s["end"] or 0)
    row["dayModelTok"] = tok
    row["buckets"] = {d: sorted(v) for d, v in buckets.items()}
    row["subagents"] = len(subs)


def _name_agy_model(row, fallback):
    """Antigravity turns logged without a model: price them as the session's own model, else `fallback`."""
    named = [m for m in (row.get("models") or {}) if m != AGY_UNKNOWN]
    model = max(named, key=row["models"].get) if named else fallback
    if not model:
        return
    tok = {}
    for d, mt in (row.get("dayModelTok") or {}).items():
        tok[d] = {m: list(v) for m, v in mt.items() if m != AGY_UNKNOWN}
        if AGY_UNKNOWN in mt:
            cur = tok[d].setdefault(model, [0] * TOK_N)
            for i, x in enumerate(mt[AGY_UNKNOWN][:TOK_N]):
                cur[i] += x
    row["dayModelTok"] = tok
    models = dict(row.get("models") or {})
    if AGY_UNKNOWN in models:
        models[model] = models.get(model, 0) + models.pop(AGY_UNKNOWN)
    row["models"] = models


class LocalSource:
    """Reads ~/.claude, ~/.codex, ~/.gemini and the project folders. Read-only."""

    demo = False

    def __init__(self, cfg):
        self.cfg = cfg
        self.scanner = Scanner(cfg)
        self.assumed = {}

    def sessions(self):
        """Session rows with project and root. Subagent transcripts are folded into their parent session,
        Codex copies of Claude Code sessions are dropped, and every row gets a unique id."""
        cfg, firsts, out, ids = self.cfg, set(), [], set()
        rows = self.scanner.scan()
        subs = defaultdict(list)
        codex_file = {r["id"]: r["file"] for r in rows if r["tool"] == "codex" and not r.get("parent")}
        for r in rows:
            if r.get("parent"):           # a Codex subagent thread: its tokens go to the session that started it
                if r["parent"] in codex_file:
                    subs[codex_file[r["parent"]]].append(r)
            elif r.get("sub"):
                parent = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(r["file"]))), r["sub"] + ".jsonl")
                subs[parent].append(r)
            elif r["tool"] == "claude" and r["first"]:
                firsts.add(r["first"][:80])
        agy_model = None
        for r in rows:
            if r.get("sub") or r.get("parent") or not r.get("start") or not r.get("prompts"):
                continue
            if r.get("imported") or (r["tool"] == "codex" and r["first"][:80] in firsts):
                continue   # Codex can import Claude Code sessions; count them once
            if cfg.ignored(r.get("cwd")):
                continue
            row = dict(r)
            if r["file"] in subs:
                _fold_subagents(row, subs[r["file"]])
            if r["tool"] == "agy" and any(AGY_UNKNOWN in mt for mt in (r.get("dayModelTok") or {}).values()):
                if agy_model is None:
                    agy_model = cfg.agy_model or agy_default_model(cfg.gemini_dir)
                _name_agy_model(row, agy_model)
            if row["id"] in ids:          # the same transcript copied into two project folders
                row["id"] = "%s~%d" % (row["id"], len(ids))
            ids.add(row["id"])
            row["project"], row["root"] = cfg.project_of(r.get("cwd"))
            out.append(row)
        self.assumed = {AGY_UNKNOWN: agy_model} if agy_model else {}
        return out

    def describe(self):
        """Where transcripts are looked for and how many were found (for the first-run screen)."""
        cfg, n = self.cfg, self.scanner.counts
        return {"roots": [cfg.short(r) for r in cfg.roots],
                "sources": [{"tool": "claude", "dir": cfg.short(os.path.join(cfg.claude_dir, "projects")),
                             "files": n.get("claude", 0)},
                            {"tool": "codex", "dir": cfg.short(os.path.join(cfg.codex_dir, "sessions")),
                             "files": n.get("codex", 0)},
                            {"tool": "agy", "dir": cfg.short(os.path.join(cfg.gemini_dir, "antigravity-cli")),
                             "files": n.get("agy", 0)}]}

    def live(self, rows):
        """{session id: {status, since}} for sessions running now."""
        out = {}
        for sid, info in claude_live(self.cfg.claude_dir).items():
            out[sid] = {"status": info["status"], "since": info.get("since"), "statusSince": info.get("statusSince"),
                        "bg": info.get("bg", 0)}
        t = now() * 1000
        for r in rows:
            if r["tool"] != "claude" and r.get("working") and t - (r["end"] or 0) < LIVE_WINDOW_MS:
                out[r["id"]] = {"status": "working", "since": r["start"]}
        return out

    def now(self, row):
        if row["tool"] == "claude":
            return claude_now(row["file"])
        ask = (row.get("asks") or [None])[-1]
        return {"ask": {"t": ask["t"], "text": first_sentences(ask["text"], 200)}} if ask else {}

    def steps(self, row):
        if row["tool"] == "claude":
            return claude_steps(row["file"], self.cfg.home)
        return {"steps": [{"k": "ask", "t": a["t"], "text": a["text"]} for a in row.get("asks") or []],
                "total": row.get("prompts", 0), "partial": True}

    def repo(self, root):
        if not root or root == self.cfg.home or not any(root.startswith(r) for r in self.cfg.roots):
            return None
        return gitnotes.repo_info(root)

    def notes(self, root):
        if not root or root == self.cfg.home or not any(root.startswith(r) for r in self.cfg.roots):
            return []
        # sessions run in a projects root itself (say ~/code) must not borrow the notes of the projects in it
        holds_projects = root.rstrip(os.sep) in {r.rstrip(os.sep) for r in self.cfg.roots} or \
            os.path.basename(root.rstrip(os.sep)) in self.cfg.containers
        return gitnotes.notes_for(root, self.cfg.notes_dir, nested=not holds_projects)

    def note_text(self, path):
        """Text of a note, only if it is a .md file inside a notes folder under a project root."""
        real = os.path.realpath(path or "")
        ok = (real.endswith(".md") and os.sep + self.cfg.notes_dir + os.sep in real
              and any(real.startswith(os.path.realpath(r) + os.sep) for r in self.cfg.roots))
        return gitnotes.read_text(real) if ok and os.path.isfile(real) else None

    def commits(self, t0, t1):
        cfg = self.cfg
        out, seen = [], set()
        for c in gitnotes.commits_between(gitnotes.find_repos(cfg.roots, cfg.containers), t0, t1):
            key = (c["t"], c["hash"], c["subject"])
            if key in seen:               # a second clone or a worktree of the same repository
                continue
            seen.add(key)
            c = dict(c)
            c["project"] = cfg.project_of(c.pop("repo"))[0]
            out.append(c)
        return out

    def notes_between(self, t0, t1):
        cfg = self.cfg
        out = []
        for n in gitnotes.notes_between(cfg.roots, cfg.notes_dir, t0, t1, cfg.containers):
            n["project"] = cfg.project_of(os.path.dirname(os.path.dirname(n["path"])))[0]
            out.append(n)
        return out

    def short(self, path):
        return self.cfg.short(path)


def _snippet(text, i, before=60, after=140):
    """A one-line excerpt around position i that starts and ends on word boundaries."""
    a, b = max(0, i - before), min(len(text), i + after)
    if a > 0:
        sp = text.find(" ", a, i)
        a = sp + 1 if sp >= 0 else a
    if b < len(text):
        sp = text.rfind(" ", i, b)
        b = sp if sp > i else b
    return ("… " if a > 0 else "") + first_sentences(text[a:b], 400) + (" …" if b < len(text) else "")


def _billed(v):
    """Tokens that count toward 'tokens': input, output and cache writes (cache reads are listed apart)."""
    return v[0] + v[1] + v[2] + (v[4] if len(v) > 4 else 0)


class Desk:
    def __init__(self, source, store, pricer, auto_done=True):
        self.src, self.store, self.pricer = source, store, pricer
        self.auto_done = auto_done
        self._lock = threading.Lock()
        self._ov = (0.0, None)
        self._notes_cache = {}

    # ------------------------------------------------------------ sessions with cost
    def _rows(self, ttl=3.0):
        with self._lock:
            t, v = self._ov
            if v is not None and time.time() - t < ttl:
                return v
            rows = self.src.sessions()
            for r in rows:
                r["dayCost"] = {d: self.pricer.cost(mt) for d, mt in (r.get("dayModelTok") or {}).items()}
                r["cost"] = round(sum(r["dayCost"].values()), 4)
                r["tokens"] = sum(_billed(v) for mt in (r.get("dayModelTok") or {}).values() for v in mt.values())
                r["model"] = max(r["models"], key=r["models"].get) if r.get("models") else ""
            live = self.src.live(rows)
            v = (rows, live)
            self._ov = (time.time(), v)
            return v

    def refresh(self):
        """Re-read changed transcripts now (the background thread calls this so pages never wait on a scan)."""
        return self._rows(ttl=0)

    @staticmethod
    def _light(r, live=None):
        return {"id": r["id"], "tool": r["tool"], "title": r["title"], "project": r["project"], "start": r["start"],
                "end": r["end"], "prompts": r["prompts"], "turns": r.get("turns", 0), "model": r.get("model", ""),
                "branch": r.get("branch", ""), "cost": round(r.get("cost", 0), 2), "tokens": r.get("tokens", 0),
                "auto": bool(r.get("auto")), "live": live}

    # ------------------------------------------------------------ Projects
    def overview(self):
        rows, live = self._rows()
        todos = self.store.all()
        projects = {}
        t14 = shift_day(today(), -13)
        for r in rows:
            p = projects.setdefault(r["project"], {
                "name": r["project"], "root": r["root"], "sessions": 0, "tools": Counter(), "prompts": 0,
                "first": r["start"], "last": 0, "lastTitle": "", "cost": 0.0, "tokens": 0, "live": 0, "working": 0,
                "activity": Counter(), "branch": ""})
            p["sessions"] += 1
            p["tools"][r["tool"]] += 1
            p["prompts"] += r["prompts"]
            p["cost"] += r["cost"]
            p["tokens"] += r["tokens"]
            p["first"] = min(p["first"], r["start"])
            if (r["end"] or 0) > p["last"]:
                p["last"], p["lastTitle"], p["branch"] = r["end"], r["title"], r.get("branch") or p["branch"]
            if r["id"] in live:
                p["live"] += 1
                p["working"] += live[r["id"]]["status"] == "working"
            for d, n in (r.get("activity") or {}).items():
                if d >= t14:
                    p["activity"][d] += n
        out = []
        for p in projects.values():
            notes = self.src.notes(p["root"])
            newest = None
            if notes:
                n = notes[0]
                text = self._note_text(n["path"])
                newest = {"path": n["path"], "name": n["name"], "title": n["title"], "t": n["t"],
                          "next": gitnotes.next_steps(text or "")}
            p.update(tools=dict(p["tools"]), cost=round(p["cost"], 2), activity=dict(p["activity"]),
                     repo=self.src.repo(p["root"]), note=newest, notes=len(notes),
                     rootShort=self.src.short(p["root"]),
                     openTodos=sum(1 for t in todos if t.get("project") == p["name"] and not t.get("done")))
            out.append(p)
        out.sort(key=lambda p: (p["live"] > 0, p["last"]), reverse=True)
        recent = sorted(rows, key=lambda r: r["end"] or 0, reverse=True)[:400]
        return {"now": int(now() * 1000), "demo": bool(getattr(self.src, "demo", False)),
                "projects": out, "sessions": [self._light(r, live.get(r["id"])) for r in recent],
                "live": len(live), "tools": TOOLS,
                "setup": self.src.describe() if hasattr(self.src, "describe") else None}

    def _note_text(self, path):
        try:
            key = (path, os.path.getmtime(path)) if not getattr(self.src, "demo", False) else (path, 0)
        except OSError:
            return ""
        if key not in self._notes_cache:
            if len(self._notes_cache) > 500:
                self._notes_cache.clear()
            self._notes_cache[key] = self.src.note_text(path) or ""
        return self._notes_cache[key]

    def note(self, path):
        text = self.src.note_text(path)
        if text is None:
            return None
        title = next((ln[2:].strip() for ln in text.splitlines()[:30] if ln.startswith("# ")), os.path.basename(path))
        return {"path": path, "short": self.src.short(path), "title": title, "text": text,
                "next": gitnotes.next_steps(text)}

    # ------------------------------------------------------------ Live
    def live(self):
        rows, live = self._rows(ttl=2.0)
        by_id = {r["id"]: r for r in rows}
        out = []
        for sid, info in live.items():
            r = by_id.get(sid)
            if not r:
                continue
            item = self._light(r, info)
            item["now"] = self.src.now(r)
            out.append(item)
        order = {"needs-you": 0, "your-turn": 1, "working": 2}
        out.sort(key=lambda x: (order.get(x["live"]["status"], 3), -(x["end"] or 0)))
        return {"now": int(now() * 1000), "sessions": out}

    def project(self, name):
        rows, live = self._rows()
        ss = sorted((r for r in rows if r["project"] == name), key=lambda r: -(r["end"] or 0))
        notes = self.src.notes(ss[0]["root"])[:12] if ss else []
        return {"name": name, "sessions": [self._light(r, live.get(r["id"])) for r in ss],
                "notes": [{"path": n["path"], "name": n["name"], "title": n["title"], "t": n["t"]} for n in notes]}

    def session(self, sid):
        rows, live = self._rows()
        r = next((x for x in rows if x["id"] == sid), None)
        if not r:
            return None
        out = self._light(r, live.get(sid))
        out.update(first=r["first"], last=r["last"], models=r.get("models", {}), cwd=self.src.short(r.get("cwd", "")),
                   subagents=r.get("subagents", 0),
                   activity=r.get("activity", {}), steps=self.src.steps(r))
        return out

    # ------------------------------------------------------------ Usage
    def usage(self, days=30):
        days = max(1, min(int(days), 365))
        end = today()
        start = shift_day(end, -(days - 1))
        rows, _ = self._rows()
        by_day = {shift_day(start, i): {"day": shift_day(start, i), "cost": 0.0, "tokens": 0, "sessions": 0}
                  for i in range(days)}
        by_proj, by_model, by_tool = defaultdict(lambda: [0.0, 0, 0]), defaultdict(lambda: [0.0, 0, 0, 0, 0, 0]), \
            defaultdict(lambda: [0.0, 0, 0])
        unpriced = Counter()
        for r in rows:
            touched = False
            for d, mt in (r.get("dayModelTok") or {}).items():
                if d < start or d > end:
                    continue
                touched = True
                for model, v in mt.items():
                    c = self.pricer.cost({model: v})
                    tok = _billed(v)
                    by_day[d]["cost"] += c
                    by_day[d]["tokens"] += tok
                    by_proj[r["project"]][0] += c
                    by_proj[r["project"]][1] += tok
                    m = by_model[model]
                    m[0] += c
                    m[1] += v[0]
                    m[2] += v[1]
                    m[3] += v[2] + (v[4] if len(v) > 4 else 0)
                    m[4] += v[3]
                    by_tool[r["tool"]][0] += c
                    by_tool[r["tool"]][1] += tok
                    if not self.pricer.price(model):
                        unpriced[model] += tok
            if touched or any(start <= d <= end for d in (r.get("activity") or {})):
                for d in (r.get("activity") or {}):
                    if d in by_day:
                        by_day[d]["sessions"] += 1
                by_proj[r["project"]][2] += 1
                by_tool[r["tool"]][2] += 1
        ser = lambda c: round(c, 2)   # noqa: E731
        return {
            "days": [dict(v, cost=ser(v["cost"])) for v in by_day.values()],
            "projects": sorted(({"name": k, "cost": ser(v[0]), "tokens": v[1], "sessions": v[2]} for k, v in by_proj.items()),
                               key=lambda x: (-x["cost"], -x["tokens"])),
            "models": sorted(({"name": k, "cost": ser(v[0]), "input": v[1], "output": v[2], "cacheWrite": v[3],
                               "cacheRead": v[4], "priced": bool(self.pricer.price(k))} for k, v in by_model.items()),
                             key=lambda x: (-x["cost"], -x["output"])),
            "tools": sorted(({"name": k, "label": TOOLS.get(k, k), "cost": ser(v[0]), "tokens": v[1], "sessions": v[2]}
                             for k, v in by_tool.items()), key=lambda x: -x["cost"]),
            "total": {"cost": ser(sum(v["cost"] for v in by_day.values())),
                      "tokens": sum(v["tokens"] for v in by_day.values())},
            "unpriced": [m for m, _ in unpriced.most_common()],
            "assumed": dict(getattr(self.src, "assumed", None) or {}),
            "range": [start, end]}

    # ------------------------------------------------------------ Timeline
    def _day_sessions(self, rows, day):
        out = []
        for r in rows:
            b = (r.get("buckets") or {}).get(day)
            n = (r.get("activity") or {}).get(day, 0)
            if not b and not n:
                continue
            item = self._light(r)
            item.update(dayPrompts=n, dayCost=round((r.get("dayCost") or {}).get(day, 0), 2),
                        minutes=len(b or []) * 5, slots=b or [])
            out.append(item)
        out.sort(key=lambda x: (x["slots"] or [0])[0])
        return out

    def day(self, day):
        rows, _ = self._rows()
        t0 = day_start(day)
        t1 = day_start(shift_day(day, 1))
        sessions = self._day_sessions(rows, day)
        commits = self.src.commits(t0, t1)
        notes = self.src.notes_between(t0, t1)
        done = [t for t in self.store.all() if t.get("done") and t.get("doneAt") and day_of(t["doneAt"]) == day]
        slots = set()
        for s in sessions:
            slots.update(s["slots"])
        for s in sessions:
            del s["slots"]
        return {"day": day, "sessions": sessions, "commits": commits, "notes": notes, "done": done,
                "totals": {"minutes": len(slots) * 5, "sessions": len(sessions),
                           "prompts": sum(s["dayPrompts"] for s in sessions),
                           "cost": round(sum(s["dayCost"] for s in sessions), 2), "commits": len(commits),
                           "added": sum(c["added"] for c in commits), "removed": sum(c["removed"] for c in commits),
                           "notes": len(notes), "done": len(done)},
                "hours": self._hours(sessions, rows, day)}

    @staticmethod
    def _hours(sessions, rows, day):
        """Active 5-minute slots per hour, split by project (for the day strip)."""
        by_id = {r["id"]: r for r in rows}
        hours = defaultdict(Counter)
        for s in sessions:
            for b in (by_id[s["id"]].get("buckets") or {}).get(day, []):
                hours[b // 12][s["project"]] += 1
        return {str(h): dict(c) for h, c in hours.items()}

    def week(self, end=None):
        end = end or today()
        start = shift_day(end, -6)
        rows, _ = self._rows()
        t0, t1 = day_start(start), day_start(shift_day(end, 1))
        commits = self.src.commits(t0, t1)
        notes = self.src.notes_between(t0, t1)
        todos = self.store.all()
        days, proj_min, proj_prompts = [], Counter(), Counter()
        for i in range(7):
            d = shift_day(start, i)
            ss = self._day_sessions(rows, d)
            slots = set()
            for s in ss:
                slots.update(s["slots"])
                proj_min[s["project"]] += s["minutes"]
                proj_prompts[s["project"]] += s["dayPrompts"]
            days.append({"day": d, "minutes": len(slots) * 5, "sessions": len(ss),
                         "prompts": sum(s["dayPrompts"] for s in ss), "cost": round(sum(s["dayCost"] for s in ss), 2),
                         "commits": sum(1 for c in commits if day_of(c["t"]) == d),
                         "notes": sum(1 for n in notes if day_of(n["t"]) == d),
                         "done": sum(1 for t in todos if t.get("done") and t.get("doneAt") and day_of(t["doneAt"]) == d)})
        done = sorted((t for t in todos if t.get("done") and t.get("doneAt") and start <= day_of(t["doneAt"]) <= end),
                      key=lambda t: -t["doneAt"])
        seen, uniq = set(), []          # one line per task: an agent can finish the same task in several sessions
        for t in done:
            key = ((t.get("text") or "").strip().lower(), t.get("project") or "")
            if key not in seen:
                seen.add(key)
                uniq.append(t)
        done = uniq
        tot = {k: sum(d[k] for d in days) for k in ("minutes", "sessions", "prompts", "commits", "notes", "done")}
        tot["cost"] = round(sum(d["cost"] for d in days), 2)
        tot["activeDays"] = sum(1 for d in days if d["minutes"])
        return {"start": start, "end": end, "days": days, "totals": tot,
                "projects": [{"name": k, "minutes": v, "prompts": proj_prompts[k]} for k, v in proj_min.most_common(8)],
                "done": done[:12], "notes": sorted(notes, key=lambda n: -n["t"])[:8]}

    # ------------------------------------------------------------ Search
    def search(self, q, limit=30):
        words = [w for w in (q or "").lower().split() if w]
        if not words:
            return {"q": q, "sessions": [], "notes": [], "todos": []}
        hit = lambda *parts: all(w in " ".join(p or "" for p in parts).lower() for w in words)   # noqa: E731
        rows, live = self._rows()
        sessions = [self._light(r, live.get(r["id"])) for r in sorted(rows, key=lambda r: -(r["end"] or 0))
                    if hit(r["title"], r["project"], r.get("first"), r.get("last"), r.get("branch"))][:limit]
        notes, seen = [], set()
        for p in self.overview()["projects"]:
            for n in self.src.notes(p["root"]):
                if n["path"] in seen:
                    continue
                seen.add(n["path"])
                text = self._note_text(n["path"])
                if hit(n["title"], n["name"], p["name"], text):
                    i = (text or "").lower().find(words[0])
                    snip = _snippet(text, i) if i >= 0 else ""
                    notes.append({"path": n["path"], "title": n["title"], "project": p["name"], "t": n["t"], "snippet": snip})
        notes.sort(key=lambda n: -n["t"])
        todos = [t for t in self.store.all() if hit(t.get("text"), t.get("project"))]
        return {"q": q, "sessions": sessions, "notes": notes[:limit], "todos": todos[:limit]}

    # ------------------------------------------------------------ To-dos
    def sync_done(self, now_ms=None):
        """Finished agent sessions of the last day become done to-dos (once each). Returns how many were added."""
        if not self.auto_done:
            return 0
        now_ms = now_ms or int(now() * 1000)
        rows, live = self._rows(ttl=5)
        added = 0
        for r in rows:
            end = r.get("end") or 0
            if r.get("auto") or r["id"] in live or now_ms - end < IDLE_DONE_MS or now_ms - end > DAY_MS:
                continue
            if r["prompts"] < 2 and r.get("turns", 0) < 5:
                continue
            if self.store.add_agent_done("%s:%s" % (r["tool"], r["id"]), r["title"], r["project"], end, r["tool"]):
                added += 1
        return added
