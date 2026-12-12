"""Where Cloud Desk looks for things.

Everything has a default; override with environment variables or `data/config.json`
(see `config.example.json`). Environment variables win over the file.

    CLOUD_DESK_ROOTS     project roots, separated by ':' (default ~/code)
    CLOUD_DESK_PORT      port (default 7788)
    CLOUD_DESK_DATA      folder for Cloud Desk's own state (default ./data)
    CLOUD_DESK_CLAUDE    Claude Code folder   (default ~/.claude)
    CLOUD_DESK_CODEX     Codex folder         (default ~/.codex)
    CLOUD_DESK_GEMINI    Gemini / Antigravity (default ~/.gemini)
"""
import json
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")

DEFAULTS = {
    "roots": ["~/code"],
    # folders under a root that hold several projects: group one level deeper (e.g. "experiments")
    "containers": [],
    # name of the per-project folder that holds handoff notes
    "notesDir": "md-files",
    # turn finished agent sessions into done to-dos
    "autoDoneTodos": True,
    # sessions whose working folder contains one of these strings are ignored
    "ignore": [],
    "port": 7788,
}


def _expand(p):
    return os.path.abspath(os.path.expanduser(p)).rstrip(os.sep) or os.sep


class Config:
    def __init__(self, data_dir=None, env=None, overrides=None):
        env = os.environ if env is None else env
        self.data_dir = _expand(data_dir or env.get("CLOUD_DESK_DATA") or os.path.join(HERE, "data"))
        raw = dict(DEFAULTS)
        try:
            with open(os.path.join(self.data_dir, "config.json")) as fh:
                raw.update({k: v for k, v in json.load(fh).items() if k in DEFAULTS})
        except (OSError, ValueError, AttributeError):
            pass
        raw.update(overrides or {})
        if env.get("CLOUD_DESK_ROOTS"):
            raw["roots"] = [r for r in env["CLOUD_DESK_ROOTS"].split(os.pathsep) if r]
        if env.get("CLOUD_DESK_PORT", "").isdigit():
            raw["port"] = int(env["CLOUD_DESK_PORT"])
        self.roots = [_expand(r) for r in raw["roots"]]
        self.containers = set(raw["containers"] or [])
        self.notes_dir = raw["notesDir"] or "md-files"
        self.auto_done = bool(raw["autoDoneTodos"])
        self.ignore = [s for s in raw["ignore"] or [] if s]
        self.port = int(raw["port"])
        self.claude_dir = _expand(env.get("CLOUD_DESK_CLAUDE") or "~/.claude")
        self.codex_dir = _expand(env.get("CLOUD_DESK_CODEX") or "~/.codex")
        self.gemini_dir = _expand(env.get("CLOUD_DESK_GEMINI") or "~/.gemini")
        self.home = HOME

    def project_of(self, cwd):
        """Group a working folder into (project name, project root).

        A folder under a root becomes the root's first-level child ("~/code/api/src" -> "api"),
        or second-level child for container folders. The home folder is "home", temp folders "scratch"."""
        if not cwd:
            return "unknown", ""
        cwd = cwd.rstrip(os.sep) or os.sep
        for root in self.roots:
            if cwd.startswith(root + os.sep):
                parts = cwd[len(root) + 1:].split(os.sep)
                if parts[0] in self.containers and len(parts) > 1:
                    return parts[1], os.path.join(root, parts[0], parts[1])
                return parts[0], os.path.join(root, parts[0])
            if cwd == root:
                return os.path.basename(root), root
        if cwd == self.home:
            return "home", self.home
        if cwd.startswith(("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")):
            return "scratch", cwd
        return os.path.basename(cwd) or cwd, cwd

    def ignored(self, cwd):
        return any(s in (cwd or "") for s in self.ignore)

    def short(self, path):
        """A path with the home folder written as ~ (for display)."""
        if path and (path == self.home or path.startswith(self.home + os.sep)):
            return "~" + path[len(self.home):]
        return path


def load_prices(path=None):
    """{model-id prefix: [input, output, cache write, cache read]} in $ per 1M tokens."""
    path = path or os.path.join(HERE, "prices.json")
    try:
        with open(path) as fh:
            return json.load(fh).get("models", {})
    except (OSError, ValueError):
        return {}


class Pricer:
    def __init__(self, table):
        self.table = table
        self._memo = {}

    def price(self, model):
        if model not in self._memo:
            # "anthropic/claude-opus-5.5" (a router's id) is priced like "claude-opus-5-5"
            base = model.rsplit("/", 1)[-1]
            names = (base, base.replace(".", "-"))
            best = max((k for k in self.table if any(n.startswith(k) for n in names)), key=len, default=None)
            self._memo[model] = self.table.get(best) if best else None
        return self._memo[model]

    def cost(self, model_tok):
        """{model: [in, out, cache write, cache read]} -> dollars. Models without a price count as 0."""
        usd = 0.0
        for model, v in (model_tok or {}).items():
            p = self.price(model)
            if p:
                usd += sum(a * b for a, b in zip(v, p)) / 1e6
        return usd
