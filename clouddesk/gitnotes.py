"""Git state and markdown handoff notes of project folders (read-only)."""
import glob
import os
import re
import subprocess
import time

_cache = {}


def _memo(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = fn()
    _cache[key] = (time.time(), v)
    return v


def git(path, *args, timeout=5):
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", path, *args], capture_output=True, text=True,
                              timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def repo_info(path):
    """Branch, uncommitted file count and the last three commits of the git repo at `path` (None if not a repo)."""
    def build():
        if not path or not os.path.isdir(path) or not os.path.exists(os.path.join(path, ".git")):
            return None
        log = git(path, "log", "-3", "--no-merges", "--format=%ct\x1f%h\x1f%s")
        commits = []
        for ln in log.splitlines():
            ct, h, subj = (ln.split("\x1f", 2) + ["", ""])[:3]
            if ct.isdigit():
                commits.append({"t": int(ct) * 1000, "hash": h, "subject": subj[:140]})
        dirty = len([x for x in git(path, "status", "--porcelain").splitlines() if x.strip()])
        return {"branch": git(path, "rev-parse", "--abbrev-ref", "HEAD"), "dirty": dirty, "commits": commits}
    return _memo(("repo", path), 60, build)


def find_repos(roots, containers=()):
    """Git repos one (or, inside container folders, two) levels under each root."""
    def build():
        out = set()
        for root in roots:
            for g in glob.glob(os.path.join(root, "*", ".git")):
                out.add(os.path.dirname(g))
            for c in containers:
                for g in glob.glob(os.path.join(root, c, "*", ".git")):
                    out.add(os.path.dirname(g))
        return sorted(out)
    return _memo(("repos", tuple(roots), tuple(containers)), 120, build)


def commits_between(repos, t0, t1):
    """Commits (all branches, no merges) in [t0, t1) epoch seconds: [{t, hash, subject, repo, added, removed}]."""
    def build():
        out = []
        for r in repos:
            res = git(r, "log", "--all", "--no-merges", "--since=@%d" % t0, "--until=@%d" % t1,
                      "--format=%ct\x1f%h\x1f%s", "--shortstat", timeout=8)
            cur = None
            for ln in res.splitlines():
                if "\x1f" in ln:
                    ct, h, subj = (ln.split("\x1f", 2) + ["", ""])[:3]
                    if not ct.isdigit():
                        continue
                    cur = {"t": int(ct) * 1000, "hash": h, "subject": subj[:160], "repo": r, "added": 0, "removed": 0}
                    out.append(cur)
                elif cur and "changed" in ln:
                    a, d = re.search(r"(\d+) insertion", ln), re.search(r"(\d+) deletion", ln)
                    cur["added"], cur["removed"] = int(a.group(1)) if a else 0, int(d.group(1)) if d else 0
        out.sort(key=lambda c: c["t"])
        return out
    return _memo(("commits", tuple(repos), int(t0), int(t1)), 120, build)


def note_title(path):
    try:
        with open(path, errors="replace") as fh:
            for i, line in enumerate(fh):
                if line.startswith("# "):
                    return line[2:].strip()
                if i > 30:
                    break
    except OSError:
        pass
    return os.path.basename(path)


def notes_for(root, notes_dir="md-files", limit=8, nested=True):
    """The project's notes (newest first by file name, which starts with a date, then by mtime).

    `nested` also reads notes one folder down (a project with sub-packages). It is off for a folder
    whose children are projects of their own."""
    if not root or not os.path.isdir(root):
        return []
    files = set(glob.glob(os.path.join(root, notes_dir, "*.md")))
    if nested:
        files |= set(glob.glob(os.path.join(root, "*", notes_dir, "*.md")))
    out = []
    for f in files:
        try:
            out.append({"path": f, "name": os.path.basename(f), "title": note_title(f),
                        "t": int(os.path.getmtime(f) * 1000)})
        except OSError:
            pass
    out.sort(key=lambda n: (n["name"][:10] if re.match(r"\d{4}-\d\d-\d\d", n["name"]) else "", n["t"]), reverse=True)
    return out[:limit]


NEXT_RE = re.compile(r"(next|open|to-?do|remaining|follow.?up|pending|blocked)", re.I)


def _md_clean(t):
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"[*_`]+", "", t)
    return re.sub(r"\s+", " ", t).strip()


def next_steps(text, limit=6):
    """'Next steps' of a note: bullets under a Next/Open/To-do heading, unchecked '[ ]' boxes, and
    'next:' lines of a terse keyed log."""
    out, in_sec, sec_level = [], False, 0
    for ln in text.splitlines():
        h = re.match(r"^(#{1,6})\s+(.*)", ln)
        if h:
            lvl = len(h.group(1))
            if lvl > 1 and NEXT_RE.search(h.group(2)):
                in_sec, sec_level = True, lvl
            elif in_sec and lvl <= sec_level:
                in_sec = False
            continue
        box = re.match(r"^\s*[-*] \[ \]\s+(.*)", ln)
        keyed = re.match(r"^\s*(?:[-*]\s+)?(?:next|todo|blocked)\s*:\s*(.+)", ln, re.I)
        item = re.match(r"^\s{0,3}(?:[-*]|\d+[.)])\s+(?!\[[xX]\])(.*)", ln)
        txt = box.group(1) if box else keyed.group(1) if keyed else item.group(1) if (in_sec and item) else None
        if txt:
            txt = _md_clean(txt)
            if len(txt) > 3 and txt not in out:
                out.append(txt[:220] + ("…" if len(txt) > 220 else ""))
        if len(out) >= limit:
            break
    return out


def read_text(path, limit=200000):
    try:
        with open(path, errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def notes_between(roots, notes_dir, t0, t1, containers=()):
    """Notes written or changed in [t0, t1) epoch seconds, or whose file name starts with that day."""
    day = time.strftime("%Y-%m-%d", time.localtime(t0 + 1))
    pats = []
    for root in roots:
        pats += [os.path.join(root, "*", notes_dir, "*.md"), os.path.join(root, "*", "*", notes_dir, "*.md")]
    out = []
    for f in {f for p in pats for f in glob.glob(p)}:
        try:
            mt = os.path.getmtime(f)
        except OSError:
            continue
        named = os.path.basename(f).startswith(day) if t1 - t0 <= 86400 + 3600 else False
        if t0 <= mt < t1 or named:
            out.append({"path": f, "name": os.path.basename(f), "title": note_title(f), "t": int(mt * 1000)})
    out.sort(key=lambda n: n["t"])
    return out
