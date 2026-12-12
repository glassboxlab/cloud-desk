"""The to-do list: a JSON file in the data folder (or memory only, for --demo and tests)."""
import json
import os
import re
import threading
import time
import uuid

BUCKETS = ("today", "week", "later")
_DATE = re.compile(r"^\d{4}-\d\d-\d\d$")


class TodoError(ValueError):
    pass


def _clean(fields, partial):
    out = {}
    if "text" in fields or not partial:
        text = re.sub(r"\s+", " ", str(fields.get("text") or "")).strip()
        if not text:
            raise TodoError("text is required")
        out["text"] = text[:500]
    if "bucket" in fields or not partial:
        b = fields.get("bucket") or "today"
        if b not in BUCKETS:
            raise TodoError("bucket must be one of " + ", ".join(BUCKETS))
        out["bucket"] = b
    if "project" in fields or not partial:
        out["project"] = re.sub(r"\s+", " ", str(fields.get("project") or "")).strip()[:80]
    if "due" in fields or not partial:
        due = fields.get("due") or ""
        if due and not _DATE.match(str(due)):
            raise TodoError("due must be YYYY-MM-DD")
        out["due"] = due
    if "done" in fields:
        out["done"] = bool(fields["done"])
    return out


class TodoStore:
    def __init__(self, path=None, seed=None):
        self.path = path
        self.lock = threading.Lock()
        self.state = {"todos": [], "agentSeen": []}
        if path:
            try:
                with open(path) as fh:
                    d = json.load(fh)
                if isinstance(d, dict):
                    self.state.update(d)
            except (OSError, ValueError):
                pass
        if seed:
            self.state["todos"] = [dict(t) for t in seed]

    def _save(self):
        if not self.path:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = "%s.%d.tmp" % (self.path, os.getpid())
        with open(tmp, "w") as fh:
            json.dump(self.state, fh, indent=1)
        os.replace(tmp, self.path)

    def all(self):
        with self.lock:
            return [dict(t) for t in self.state["todos"]]

    def add(self, fields):
        item = _clean(fields, partial=False)
        now = int(time.time() * 1000)
        item.update(id=uuid.uuid4().hex[:10], created=now, done=bool(fields.get("done")),
                    doneAt=now if fields.get("done") else None, source="you")
        with self.lock:
            self.state["todos"].append(item)
            self._save()
        return dict(item)

    def update(self, tid, fields):
        change = _clean(fields, partial=True)
        with self.lock:
            for t in self.state["todos"]:
                if t["id"] == tid:
                    if "done" in change and change["done"] != t.get("done"):
                        t["doneAt"] = int(time.time() * 1000) if change["done"] else None
                    t.update(change)
                    self._save()
                    return dict(t)
        return None

    def delete(self, tid):
        with self.lock:
            n = len(self.state["todos"])
            self.state["todos"] = [t for t in self.state["todos"] if t["id"] != tid]
            if len(self.state["todos"]) != n:
                self._save()
                return True
        return False

    def add_agent_done(self, key, text, project, done_at, tool):
        """Add a finished agent session as a done to-do, once per key (even if the person deletes it later)."""
        with self.lock:
            if key in self.state["agentSeen"]:
                return False
            self.state["agentSeen"] = (self.state["agentSeen"] + [key])[-2000:]
            self.state["todos"].append({"id": uuid.uuid4().hex[:10], "text": text[:300], "bucket": "today",
                                        "project": project or "", "due": "", "done": True, "doneAt": int(done_at),
                                        "created": int(done_at), "source": tool, "agentKey": key})
            self._save()
            return True
