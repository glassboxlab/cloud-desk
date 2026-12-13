"""Made-up projects, sessions, commits, notes and to-dos for `--demo` (screenshots never show real data).

Everything is generated from a fixed seed relative to the current time, so the demo always looks recent."""
import hashlib
import random
import time
import uuid

from .util import bucket_of, day_of, now as clock

PROJECTS = {
    "api-gateway": ["Add per-tenant rate limits", "Fix 502s on websocket upgrade", "Move auth checks into middleware",
                    "Write load test for /v2/orders", "Cache JWKS keys with TTL", "OpenAPI spec cleanup"],
    "ml-pipeline": ["Backfill features for March", "Speed up parquet writer", "Add drift monitor to nightly run",
                    "Retrain ranking model on new labels", "Fix leakage in train/test split", "Profile GPU memory in eval"],
    "web-dashboard": ["Dark mode for charts", "Virtualize the orders table", "Fix flaky Playwright login test",
                      "Migrate forms to new validation", "Empty states for new users", "Lighthouse pass on landing page"],
    "mobile-app": ["Offline queue for check-ins", "Push notification deep links", "Crash on Android 14 camera",
                   "Shrink app bundle", "Accessibility labels on onboarding"],
    "data-warehouse": ["dbt model for weekly retention", "Partition events table by day", "Fix duplicate rows in orders_fact",
                       "Document metric definitions"],
    "infra-terraform": ["Split staging and prod state", "Add alerting for queue depth", "Upgrade EKS node groups",
                        "Least-privilege IAM for CI"],
    "docs-site": ["Quickstart rewrite", "Search over API reference", "Fix broken links after rename"],
    "auth-service": ["Passkey sign-in", "Rotate signing keys without downtime", "Session revocation endpoint",
                     "Audit log for admin actions"],
}
WEIGHT = {"api-gateway": 9, "ml-pipeline": 8, "web-dashboard": 7, "mobile-app": 4, "data-warehouse": 4,
          "infra-terraform": 3, "docs-site": 2, "auth-service": 5}
TOOL_MODELS = {"claude": ["claude-opus-5-5", "claude-opus-5-5", "claude-sonnet-5-5"], "codex": ["gpt-6.2-sol"],
               "agy": ["gemini-4-neon"]}
FOLLOWUPS = ["Run the tests again and fix what fails", "Good. Now update the README section",
             "Can you also handle the empty case?", "Commit this with a clear message",
             "Show me the diff before you push", "Add a regression test for that bug",
             "Check the logs from the last run", "Make it faster, it takes 40 s now"]
STEPS = ["Reading {f}", "Editing {f}", "Running pytest -x", "Searching for {w}", "Running git diff --stat",
         "Editing {f}", "Running npm test", "Reading {f}"]
FILES = ["router.py", "limits.py", "train.py", "features.sql", "Table.tsx", "main.tf", "auth.go", "README.md",
         "handlers.ts", "config.yaml"]
TOPICS = ["rate limiter", "retry logic", "feature backfill", "chart theme", "login flow", "node pool",
          "metric docs", "key rotation", "offline queue", "parquet writer", "error pages", "CI cache"]
NEXT = {
    "api-gateway": ["Load-test the new limits at 2x peak", "Ask for review on the middleware PR",
                    "Add the 429 rate to the gateway dashboard", "Ship behind a feature flag"],
    "ml-pipeline": ["Re-run the nightly job and compare AUC", "Check GPU memory on the full eval set",
                    "Write up the label change for the team", "Delete the old feature snapshots"],
    "web-dashboard": ["Run Lighthouse again on mobile", "Ask design to check the empty states",
                      "Remove the old table component", "Ship behind a feature flag"],
    "mobile-app": ["Test on a real Android 14 device", "Submit the beta build to TestFlight",
                   "Check the crash rate after release", "Add the new strings for translation"],
    "data-warehouse": ["Rebuild the dbt docs site", "Compare row counts with the old table",
                       "Tell analytics about the new partitions", "Drop the duplicate staging table"],
    "infra-terraform": ["Run terraform plan against prod", "Add alert thresholds to the runbook",
                        "Drain the old node group", "Rotate the CI deploy key"],
    "docs-site": ["Fix the redirects for renamed pages", "Ask support to review the quickstart",
                  "Add search analytics", "Check links in the API reference"],
    "auth-service": ["Test passkeys on Safari and Firefox", "Write the key-rotation runbook",
                     "Ask security to review the revocation endpoint", "Ship behind a feature flag"],
}

# The sessions that are running in the demo: one waiting on a permission, one waiting for a reply, three at work.
LIVE = [
    {"project": "auth-service", "tool": "claude", "status": "needs-you", "ago": 2, "steps": 6,
     "title": "Session revocation endpoint", "ask": "Add the revoked_sessions table and wire up the endpoint",
     "step": "Bash: make migrate (needs approval)"},
    {"project": "web-dashboard", "tool": "claude", "status": "your-turn", "ago": 6, "steps": 22,
     "title": "Virtualize the orders table", "ask": "Make the orders table stay smooth with 10k rows",
     "reply": "All 128 tests pass and the table now renders 10k rows without jank.",
     "question": "Should I open the pull request?"},
    {"project": "api-gateway", "tool": "claude", "status": "working", "ago": 1, "steps": 14,
     "title": "Add per-tenant rate limits", "ask": "Run the tests again and fix what fails",
     "step": "Running pytest tests/test_limits.py -x", "plan": (3, 5, "Fix the burst-window test")},
    {"project": "ml-pipeline", "tool": "codex", "status": "working", "ago": 3, "steps": 9,
     "title": "Retrain ranking model on new labels", "ask": "Retrain on the new labels and compare AUC with last week",
     "step": "Running python train.py --labels v2", "plan": (2, 4, "Train on the new label set")},
    {"project": "docs-site", "tool": "agy", "status": "working", "ago": 1, "steps": 4,
     "title": "Quickstart rewrite", "ask": "Rewrite the quickstart so it fits on one screen",
     "step": "Editing docs/quickstart.md", "plan": (1, 3, "Draft the new install section")},
]


class DemoSource:
    demo = True

    def __init__(self, seed=7, now=None):
        self.now_ms = int((now or clock()) * 1000)
        rnd = random.Random(seed)
        self._now = {}
        self.rows, self._live, self._steps = self._sessions(rnd)
        self._commits = self._make_commits(rnd)
        self._notes = self._make_notes(rnd)
        self.todo_seed = self._make_todos()

    # ------------------------------------------------------------ generation
    def _sessions(self, rnd):
        names = list(PROJECTS)
        rows, steps = [], {}
        now = self.now_ms
        n = 0
        for back in range(34, -1, -1):
            day0 = time.mktime(time.localtime(now / 1000 - back * 86400)[:3] + (0, 0, 0, 0, 0, -1)) * 1000
            k = 0 if (back % 7 in (1, 2) and back > 2) else rnd.randint(2, 6)
            for _ in range(k):
                proj = rnd.choices(names, [WEIGHT[x] for x in names])[0]
                tool = rnd.choices(["claude", "codex", "agy"], [6, 3, 1.5])[0]
                start = day0 + rnd.randint(8 * 60, 21 * 60) * 60000
                dur = rnd.randint(12, 150) * 60000
                if start + dur > now:
                    continue
                rows.append(self._row(rnd, n, proj, tool, start, start + dur))
                n += 1
        live = {}
        for i, sc in enumerate(LIVE):
            start = now - rnd.randint(25, 70) * 60000
            r = self._row(rnd, 900 + i, sc["project"], sc["tool"], start, now - sc["ago"] * 60000)
            r["title"] = sc["title"]
            r["asks"][0]["text"] = r["first"] = sc["title"] + "."
            r["asks"][-1]["text"] = r["last"] = sc["ask"]
            rows.append(r)
            live[r["id"]] = {"status": sc["status"], "since": start}
            self._now[r["id"]] = sc
        for r in rows:
            steps[r["id"]] = self._make_steps(rnd, r)
        return rows, live, steps

    def _row(self, rnd, n, proj, tool, start, end):
        title = rnd.choice(PROJECTS[proj])
        prompts = rnd.randint(2, 18)
        model = rnd.choice(TOOL_MODELS[tool])
        tok = [rnd.randint(2, 9) * 1000 * prompts, rnd.randint(1, 5) * 1500 * prompts,
               rnd.randint(8, 30) * 1000 * prompts, rnd.randint(80, 500) * 1000 * prompts]
        tok.append(0)                       # Claude Code writes most of its cache with the 1-hour lifetime
        if tool == "claude":
            tok[2], tok[4] = tok[2] // 4, tok[2] - tok[2] // 4
        else:
            tok[2] = 0
        start, end = int(start), int(end)
        buckets = {}
        for t in range(start, end + 1, 5 * 60000):
            if rnd.random() < 0.85:
                buckets.setdefault(day_of(t), set()).add(bucket_of(t))
        asks = [{"t": start, "text": title + ". " + rnd.choice(["Keep the public API the same.", "Start with a failing test.",
                                                             "Read the notes in md-files first.", ""])}]
        for i in range(1, min(prompts, 6)):
            asks.append({"t": start + (end - start) * i // 6, "text": rnd.choice(FOLLOWUPS)})
        # spread prompts and tokens over the days the session touched (a session can cross midnight)
        days = sorted(buckets) or [day_of(start)]
        share = {d: max(1, prompts * len(buckets.get(d, ())) // max(1, sum(len(b) for b in buckets.values())))
                 for d in days}
        sid = str(uuid.UUID(hashlib.md5(b"cloud-desk-demo-%d" % n).hexdigest()))    # looks like a real session id
        return {"id": sid, "tool": tool, "file": "", "cwd": "~/code/" + proj, "project": proj,
                "root": "~/code/" + proj, "start": start, "end": end, "prompts": sum(share.values()),
                "turns": prompts * rnd.randint(3, 9), "title": title, "first": asks[0]["text"], "last": asks[-1]["text"],
                "models": {model: prompts * 4},
                "branch": rnd.choice(["main", "main", "feat/" + title.split()[0].lower(), "fix/" + proj.split("-")[0]]),
                "activity": share, "buckets": {d: sorted(b) for d, b in buckets.items()},
                "dayModelTok": {d: {model: [x * share[d] // prompts for x in tok]} for d in days},
                "auto": False, "working": False, "asks": asks}

    def _make_steps(self, rnd, r):
        out = []
        for a in r["asks"]:
            out.append({"k": "ask", "t": a["t"], "text": a["text"]})
            for _ in range(rnd.randint(2, 5)):
                lab = rnd.choice(STEPS).format(f=rnd.choice(FILES), w=rnd.choice(TOPICS))
                st = {"k": "tool", "t": a["t"] + 60000, "name": lab.split()[0], "label": lab}
                if rnd.random() < 0.08:
                    st["err"] = "Exit code 1: 2 tests failed"
                out.append(st)
            out.append({"k": "say", "t": a["t"] + 120000,
                        "text": rnd.choice(["Done. All tests pass.", "I changed two files and added a test.",
                                            "The fix is in; the flaky test was a race in the fixture.",
                                            "Here is the plan before I edit anything."])})
        sc = self._now.get(r["id"])
        if sc:                              # a running session ends where the Live page says it is
            last = max(i for i, st in enumerate(out) if st["k"] == "ask")
            out, t = out[:last + 1], r["end"]
            for lab in ("Reading " + rnd.choice(FILES), "Editing " + rnd.choice(FILES)):
                out.append({"k": "tool", "t": t - 60000, "name": lab.split()[0], "label": lab})
            if sc.get("step"):
                out.append({"k": "tool", "t": t, "name": sc["step"].split()[0], "label": sc["step"]})
            if sc.get("reply"):
                out.append({"k": "say", "t": t, "text": (sc["reply"] + " " + sc.get("question", "")).strip()})
        return {"steps": out, "total": len(out)}

    def _make_commits(self, rnd):
        out = []
        for r in self.rows:
            for _ in range(rnd.choice([0, 1, 1, 2, 3])):
                t = rnd.randint(int(r["start"]), int(r["end"]))
                out.append({"t": t, "hash": "%07x" % rnd.getrandbits(28), "project": r["project"],
                            "subject": rnd.choice([r["title"], "Test: " + r["title"].lower(),
                                        "Fix review comments on " + r["title"].lower()]),
                            "added": rnd.randint(4, 240), "removed": rnd.randint(0, 90)})
        out.sort(key=lambda c: c["t"])
        # Several sessions can share a title, so the same subject would show up
        # twice in a row on a card. Reword repeats without drawing more random
        # numbers, so the rest of the demo data stays the same.
        rewrites = ["Tidy up {}", "Docs for {}", "Address feedback on {}", "Follow-up to {}"]
        seen = {}
        for c in reversed(out):
            key = (c["project"], c["subject"])
            n = seen.get(key, 0)
            seen[key] = n + 1
            if n:
                base = c["subject"]
                c["subject"] = rewrites[(n - 1) % len(rewrites)].format(base[:1].lower() + base[1:])
        return out

    def _make_notes(self, rnd):
        notes = {}
        for proj, titles in PROJECTS.items():
            ps = sorted((r for r in self.rows if r["project"] == proj), key=lambda r: -r["end"])[:3]
            for r in ps:
                day = day_of(r["end"])
                slug = r["title"].lower().replace("/", " ").split()[:3]
                path = "~/code/%s/md-files/%s-%s.md" % (proj, day, "-".join(slug))
                nxt = rnd.sample(NEXT[proj], 3)
                text = ("# %s\n\ngoal: %s\ndone: first pass merged on branch %s\nverified: unit tests green, "
                        "manual check on staging\ngotcha: the fixture clock is UTC, the app is local time\n\n"
                        "## Next steps\n- %s\n- %s\n- [ ] %s\n" % (r["title"], r["title"].lower(), r["branch"],
                                                               nxt[0], nxt[1], nxt[2]))
                notes[path] = {"path": path, "name": path.rsplit("/", 1)[1], "title": r["title"], "t": r["end"],
                               "project": proj, "text": text}
        return notes

    def _make_todos(self):
        now = self.now_ms
        d = lambda n: day_of(now + n * 86400000)   # noqa: E731
        items = [
            ("Review the rate-limit PR before standup", "today", "api-gateway", d(0), False),
            ("Decide on drift threshold for the ranking model", "today", "ml-pipeline", d(1), False),
            ("Reply to design feedback on empty states", "today", "web-dashboard", "", False),
            ("Plan passkey rollout (10% first)", "week", "auth-service", d(4), False),
            ("Clean up old Terraform workspaces", "week", "infra-terraform", "", False),
            ("Write the retention metric doc", "week", "data-warehouse", d(-1), False),
            ("Try the new offline queue on a real phone", "later", "mobile-app", "", False),
            ("Quickstart: record a 30 s screencast", "later", "docs-site", "", False),
            ("Merge the JWKS cache change", "today", "api-gateway", "", True),
        ]
        out = []
        for i, (text, bucket, proj, due, done) in enumerate(items):
            out.append({"id": "t%02d" % i, "text": text, "bucket": bucket, "project": proj, "due": due, "done": done,
                        "doneAt": now - 3 * 3600000 if done else None, "created": now - (i + 1) * 7200000, "source": "you"})
        for j, r in enumerate(sorted((r for r in self.rows if r["id"] not in self._live), key=lambda r: -r["end"])[:4]):
            out.append({"id": "a%02d" % j, "text": r["title"], "bucket": "today", "project": r["project"], "due": "",
                        "done": True, "doneAt": r["end"], "created": r["end"], "source": r["tool"],
                        "agentKey": "%s:%s" % (r["tool"], r["id"])})
        return out

    # ------------------------------------------------------------ the source interface
    def sessions(self):
        return [dict(r) for r in self.rows]

    def live(self, rows):
        return dict(self._live)

    def now(self, row):
        sc = self._now.get(row["id"])
        if not sc:
            return {}
        out = {"ask": {"t": row["asks"][-1]["t"], "text": sc["ask"]}, "steps": sc["steps"]}
        if sc.get("step"):
            out["tool"] = {"t": row["end"], "label": sc["step"]}
        if sc.get("plan"):
            done, total, current = sc["plan"]
            out["plan"] = {"done": done, "total": total, "current": current}
        if sc.get("reply"):
            out["reply"] = {"t": row["end"], "lead": sc["reply"], "question": sc.get("question", "")}
        return out

    def steps(self, row):
        return self._steps.get(row["id"], {"steps": [], "total": 0})

    def repo(self, root):
        proj = root.rsplit("/", 1)[-1]
        cs = [c for c in self._commits if c["project"] == proj][-3:][::-1]
        return {"branch": "main", "dirty": len(proj) % 4, "commits": [{k: c[k] for k in ("t", "hash", "subject")} for c in cs]}

    def notes(self, root):
        proj = root.rsplit("/", 1)[-1]
        return sorted(({k: n[k] for k in ("path", "name", "title", "t")} for n in self._notes.values()
                       if n["project"] == proj), key=lambda n: -n["t"])

    def note_text(self, path):
        n = self._notes.get(path)
        return n["text"] if n else None

    def commits(self, t0, t1):
        return [dict(c) for c in self._commits if t0 * 1000 <= c["t"] < t1 * 1000]

    def notes_between(self, t0, t1):
        return sorted(({k: n[k] for k in ("path", "name", "title", "t", "project")} for n in self._notes.values()
                       if t0 * 1000 <= n["t"] < t1 * 1000), key=lambda n: n["t"])

    def short(self, path):
        return path
