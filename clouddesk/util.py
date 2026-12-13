"""Small helpers shared by the scanners and the views."""
import calendar
import re
import time

DAY_MS = 86400 * 1000


_ISO = re.compile(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:[.,](\d+))?\s*(Z|z|[+-]\d\d:?\d\d)?")


def iso_to_ms(s):
    """An ISO-8601 time -> epoch milliseconds, or None.

    Accepts 'Z', '+08:00' / '-0500' offsets (no offset means UTC), any number of fraction digits,
    and plain epoch numbers in seconds or milliseconds, so a log-format change degrades gracefully."""
    if isinstance(s, (int, float)) and not isinstance(s, bool):
        return int(s if s > 1e11 else s * 1000) if s > 0 else None
    if not s or not isinstance(s, str):
        return None
    m = _ISO.match(s.strip())
    if not m:
        return None
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    try:
        t = calendar.timegm((int(y), int(mo), int(d), int(h), int(mi), int(sec), 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    ms = t * 1000 + (int((frac + "00")[:3]) if frac else 0)
    if tz and tz not in "Zz":
        sign = -1 if tz[0] == "-" else 1
        hh, mm = int(tz[1:3]), int(tz[-2:])
        ms -= sign * (hh * 60 + mm) * 60000
    return ms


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
    return time.strftime("%Y-%m-%d", time.localtime(now()))


_clock_offset = 0.0


def now():
    """Seconds since the epoch. Demo screenshots can shift it (CLOUD_DESK_DEMO_NOW); real mode never does."""
    return time.time() + _clock_offset


def set_clock(epoch_s):
    global _clock_offset
    _clock_offset = float(epoch_s) - time.time() if epoch_s else 0.0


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
    msg = d.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
        return False
    t = text_of(content).strip()
    return bool(t) and not t.startswith("<") and not t.startswith("Caveat:")
