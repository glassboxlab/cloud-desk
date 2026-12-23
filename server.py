#!/usr/bin/env python3
"""Cloud Desk: one local page for every coding agent you run.

    python3 server.py            # read this machine's Claude Code / Codex / Antigravity sessions
    python3 server.py --demo     # made-up data, for a first look or screenshots
    python3 server.py --port 8000 --no-open

Binds 127.0.0.1 only, and answers only requests addressed to localhost / 127.0.0.1.
Reads ~/.claude, ~/.codex and ~/.gemini read-only; its own state lives in ./data/.
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from clouddesk import __version__
from clouddesk.config import HERE, Config, Pricer, load_prices
from clouddesk.desk import Desk, LocalSource
from clouddesk.demo import DemoSource
from clouddesk.store import TodoError, TodoStore
from clouddesk.util import set_clock, today

INDEX = os.path.join(HERE, "index.html")
ALLOWED_HOST = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$")
DAY_RE = re.compile(r"^\d{4}-\d\d-\d\d$")


def real_day(s):
    """True for a date that exists and that the local clock can handle: not 2026-02-30, not year 0001."""
    if not DAY_RE.match(s) or not 1971 <= int(s[:4]) <= 9000:
        return False
    try:
        time.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


MAX_BODY = 64 * 1024


def host_ok(host):
    """Only requests addressed to this machine by name or loopback IP (blocks DNS-rebinding pages)."""
    return bool(ALLOWED_HOST.match(host or ""))


def origin_ok(origin):
    """A browser sends Origin on cross-site writes; only our own page may change to-dos."""
    if not origin:
        return True
    u = urlparse(origin)
    return u.scheme in ("http", "https") and host_ok(u.netloc)


class Handler(BaseHTTPRequestHandler):
    desk = None            # set by make_server
    server_version = "CloudDesk/" + __version__

    def log_message(self, fmt, *args):   # quiet: no request log
        pass

    # ------------------------------------------------------------ plumbing
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _err(self, code, msg):
        self._send(code, {"error": msg})

    def _guard(self, write=False):
        if not host_ok(self.headers.get("Host")):
            self._err(403, "forbidden host")
            return False
        if write:
            if not origin_ok(self.headers.get("Origin")):
                self._err(403, "forbidden origin")
                return False
            if self.command == "POST" and not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._err(415, "send application/json")
                return False
        return True

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise TodoError("bad Content-Length")
        if n < 0 or n > MAX_BODY:
            raise TodoError("body too large")
        try:
            d = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise TodoError("invalid JSON")
        if not isinstance(d, dict):
            raise TodoError("expected a JSON object")
        return d

    # ------------------------------------------------------------ routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._guard():
            return
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        path, desk = u.path, self.desk
        try:
            if path in ("/", "/index.html"):
                with open(INDEX, "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path == "/api/overview":
                return self._send(200, desk.overview())
            if path == "/api/live":
                return self._send(200, desk.live())
            if path == "/api/project":
                return self._send(200, desk.project(q.get("name", "")))
            if path.startswith("/api/session/"):
                s = desk.session(path[len("/api/session/"):])
                return self._send(200, s) if s else self._err(404, "no such session")
            if path == "/api/usage":
                days = q.get("days", "30")
                return self._send(200, desk.usage(int(days) if days.isdigit() else 30))
            if path == "/api/day":
                day = q.get("date") or today()
                return self._send(200, desk.day(day)) if real_day(day) else self._err(400, "date must be YYYY-MM-DD")
            if path == "/api/week":
                end = q.get("end") or today()
                return self._send(200, desk.week(end)) if DAY_RE.match(end) else self._err(400, "end must be YYYY-MM-DD")
            if path == "/api/search":
                return self._send(200, desk.search(q.get("q", "")[:200]))
            if path == "/api/note":
                n = desk.note(q.get("path", ""))
                return self._send(200, n) if n else self._err(404, "no such note")
            if path == "/api/todos":
                return self._send(200, {"todos": desk.store.all()})
            if path == "/api/health":
                return self._send(200, {"ok": True, "version": __version__})
            return self._err(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:   # never take the server down for one bad request
            print("cloud-desk: %s failed: %r" % (path, e), file=sys.stderr)
            self._err(500, "internal error")

    def do_POST(self):
        if not self._guard(write=True):
            return
        path, store = urlparse(self.path).path, self.desk.store
        try:
            if path == "/api/todos":
                return self._send(201, store.add(self._body()))
            m = re.match(r"^/api/todos/([\w-]{1,40})$", path)
            if m:
                t = store.update(m.group(1), self._body())
                return self._send(200, t) if t else self._err(404, "no such to-do")
            return self._err(404, "not found")
        except TodoError as e:
            self._err(400, str(e))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print("cloud-desk: POST %s failed: %r" % (path, e), file=sys.stderr)
            self._err(500, "internal error")

    def do_DELETE(self):
        if not self._guard(write=True):
            return
        m = re.match(r"^/api/todos/([\w-]{1,40})$", urlparse(self.path).path)
        if not m:
            return self._err(404, "not found")
        return self._send(200, {"ok": True}) if self.desk.store.delete(m.group(1)) else self._err(404, "no such to-do")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128            # the default of 5 refuses connections when several tabs load at once


def make_server(desk, port=0, host="127.0.0.1"):
    handler = type("BoundHandler", (Handler,), {"desk": desk})
    return Server((host, port), handler)


def build_desk(demo=False, cfg=None):
    cfg = cfg or Config()
    pricer = Pricer(load_prices())
    if demo:
        at = os.environ.get("CLOUD_DESK_DEMO_NOW", "")      # pin the demo clock, e.g. for repeatable screenshots
        if at:
            set_clock(float(at) if at.replace(".", "", 1).isdigit() else time.mktime(time.strptime(at, "%Y-%m-%dT%H:%M")))
        src = DemoSource()
        return Desk(src, TodoStore(seed=src.todo_seed), pricer, auto_done=False), cfg
    store = TodoStore(os.path.join(cfg.data_dir, "todos.json"))
    return Desk(LocalSource(cfg), store, pricer, auto_done=cfg.auto_done), cfg


def _background(desk):
    """Warm the scan at start (the first full read of big log folders takes a few seconds), then keep
    it fresh and turn finished agent sessions into done to-dos every minute."""
    while True:
        try:
            desk.refresh()
            desk.sync_done()
        except Exception as e:
            print("cloud-desk: sync failed: %r" % (e,), file=sys.stderr)
        time.sleep(60)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cloud Desk: a local dashboard for your coding agents.")
    ap.add_argument("--demo", action="store_true", help="serve made-up data instead of reading this machine")
    ap.add_argument("--port", type=int, default=None, help="port (default 7788, or CLOUD_DESK_PORT)")
    ap.add_argument("--no-open", action="store_true", help="do not open the page in your browser")
    ap.add_argument("--open", action="store_true", help=argparse.SUPPRESS)      # the default since 0.3
    ap.add_argument("--version", action="version", version="cloud-desk " + __version__)
    a = ap.parse_args(argv)
    desk, cfg = build_desk(a.demo)
    port = a.port if a.port is not None else cfg.port
    srv = None
    # a port you asked for is used as given; the default port steps up if another program holds it
    tries = [port] if a.port is not None or not port else range(port, port + 10)
    for p in tries:
        try:
            srv = make_server(desk, p)
            break
        except OSError as e:
            err = e
    if srv is None:
        sys.exit("cloud-desk: cannot listen on 127.0.0.1:%d (%s). Try --port." % (port, err.strerror or err))
    url = "http://127.0.0.1:%d/" % srv.server_address[1]
    mode = "demo data" if a.demo else "reading " + ", ".join(cfg.short(r) for r in cfg.roots)
    print("Cloud Desk %s on %s  (%s)  Ctrl+C to stop" % (__version__, url, mode), flush=True)
    if not a.demo:
        threading.Thread(target=_background, args=(desk,), daemon=True).start()
    if not a.no_open and not os.environ.get("CLOUD_DESK_NO_OPEN"):
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
