"""Small helpers shared by the scanners and the views."""
import calendar
import re
import time

DAY_MS = 86400 * 1000


def iso_to_ms(s):
    """'2026-01-02T03:04:05.678Z' (UTC) -> epoch milliseconds, or None."""
    if not s or not isinstance(s, str):
        return None
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")) * 1000
    except ValueError:
        return None


def day_of(ms):
    """Local calendar day 'YYYY-MM-DD' of an epoch-ms time."""
    return time.strftime("%Y-%m-%d", time.localtime(ms / 1000))


def bucket_of(ms):
    """Index of the 5-minute slot of the local day an epoch-ms time falls in (0..287)."""
    lt = time.localtime(ms / 1000)
    return (lt.tm_hour * 60 + lt.tm_min) // 5


def day_start(day):
    """Epoch seconds of local midnight that starts 'YYYY-MM-DD'."""
    return time.mktime(time.strptime(day, "%Y-%m-%d"))


def today():
    return time.strftime("%Y-%m-%d")


def shift_day(day, n):
    """'YYYY-MM-DD' moved by n days (DST-safe: goes through local noon)."""
    t = day_start(day) + 12 * 3600 + n * 86400
    return time.strftime("%Y-%m-%d", time.localtime(t))


def text_of(content):
    """Plain text of a message 'content' that is either a string or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def clean_prompt(t):
    """Strip XML-ish wrappers and collapse whitespace."""
    t = re.sub(r"<[^>]+>", " ", t or "")
    return re.sub(r"\s+", " ", t).strip()


def first_sentences(t, n=220):
    """A one-line preview of markdown-ish text, cut at a word boundary."""
    t = re.sub(r"[`*_#>|]+", "", t or "")
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def is_human_turn(d):
    """True for a Claude Code 'user' line typed by a person (not a tool result, meta line or command echo)."""
    if d.get("isMeta") or d.get("toolUseResult") is not None:
        return False
    origin = d.get("origin")
    if isinstance(origin, dict):
        return origin.get("kind") == "human"
    content = (d.get("message") or {}).get("content")
    if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
        return False
    t = text_of(content).strip()
    return bool(t) and not t.startswith("<") and not t.startswith("Caveat:")
