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
    # model to price Antigravity turns whose log names no model ("" = the model chosen in Antigravity's settings)
    "agyModel": "",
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
        self.agy_model = str(raw["agyModel"] or "")
        self.port = int(raw["port"])
        self.claude_dir = _expand(env.get("CLOUD_DESK_CLAUDE") or "~/.claude")
        self.codex_dir = _expand(env.get("CLOUD_DESK_CODEX") or "~/.codex")
        self.gemini_dir = _expand(env.get("CLOUD_DESK_GEMINI") or "~/.gemini")
        self.home = HOME

    TEMP_DIRS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")

    def project_of(self, cwd):
        """Group a working folder into (project name, project root).

        A folder under a root becomes the root's first-level child ("~/code/api/src" -> "api"),
        or second-level child for container folders; when roots nest, the deepest root wins.
        The home folder is "home", temp folders "scratch"."""
        if not cwd or not isinstance(cwd, str):
            return "unknown", ""
        cwd = cwd.rstrip(os.sep) or os.sep
        for root in sorted(self.roots, key=len, reverse=True):
            if cwd.startswith(root + os.sep) or (root == os.sep and cwd != os.sep):
                parts = cwd[len(root.rstrip(os.sep)) + 1:].split(os.sep)
                if parts[0] in self.containers and len(parts) > 1:
                    return parts[1], os.path.join(root, parts[0], parts[1])
                return parts[0], os.path.join(root, parts[0])
            if cwd == root:
                return os.path.basename(root) or root, root
        if cwd == self.home:
            return "home", self.home
        if any(cwd == t or cwd.startswith(t + os.sep) for t in self.TEMP_DIRS):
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
    """{model-id prefix: [input, output, cache write, cache read(, cache write 1h)]} in $ per 1M tokens.

    Entries whose key starts with "_" and malformed rows are ignored, so a hand edit cannot crash the server."""
    path = path or os.path.join(HERE, "prices.json")
    try:
        with open(path) as fh:
            models = json.load(fh).get("models", {})
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for k, v in models.items() if isinstance(models, dict) else ():
        if (isinstance(k, str) and not k.startswith("_") and isinstance(v, list) and 4 <= len(v) <= 5
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 for x in v)):
            out[k] = [float(x) for x in v]
    return out


FAST_SUFFIX = "@fast"     # sources.FAST: turns run in fast mode
FAST_MULTIPLIER = 2.0     # fast mode is billed at 2x the standard rates (Opus 5.5, Fable 5.2, Opus 5)


class Pricer:
    """Turns token counts into an estimated cost.

    Token vectors are [input, output, cache write 5 min, cache read, cache write 1 h]. A price row has
    four or five numbers; without a fifth, 1-hour cache writes cost 2x input (Anthropic's rule) when
    the model bills cache writes at all."""

    def __init__(self, table):
        self.table = table
        self._memo = {}

    def price(self, model):
        if model not in self._memo:
            name, mult = (model or ""), 1.0
            if name.endswith(FAST_SUFFIX):
                name, mult = name[:-len(FAST_SUFFIX)], FAST_MULTIPLIER
            # "anthropic/claude-opus-5.5" (a router's id) is priced like "claude-opus-5-5"
            base = name.rsplit("/", 1)[-1]
            names = (base, base.replace(".", "-"))
            best = max((k for k in self.table if any(n.startswith(k) for n in names)), key=len, default=None)
            p = self.table.get(best) if best else None
            if p:
                p = list(p) + ([p[0] * 2 if p[2] else 0.0] if len(p) == 4 else [])
                p = [x * mult for x in p]
            self._memo[model] = p
        return self._memo[model]

    def cost(self, model_tok):
        """{model: token vector} -> dollars. Models without a price count as 0."""
        usd = 0.0
        for model, v in (model_tok or {}).items():
            p = self.price(model)
            if p:
                usd += sum(a * b for a, b in zip(v, p)) / 1e6
        return usd
