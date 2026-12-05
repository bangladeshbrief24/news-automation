"""Shared helpers: paths, config, state, logging, time."""
import datetime as dt
import hashlib
import json
import os
import random
import re
import sys
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(BASE, "config")
STATE_DIR = os.path.join(BASE, "state")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
MEMORY_FILE = os.path.join(STATE_DIR, "memory.md")
TZ = ZoneInfo("Asia/Dhaka")
UTC = dt.timezone.utc

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def jload(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def jsave(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def conf(name):
    return jload(os.path.join(CONF, name), [] if name.endswith("s.json") else {})


def read_text(path, default=""):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return default


def now() -> dt.datetime:
    return dt.datetime.now(UTC)


def now_bd() -> dt.datetime:
    return dt.datetime.now(TZ)


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    if not s:
        return None
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except Exception:
        return None


def today_bd() -> str:
    return now_bd().strftime("%Y-%m-%d")


def sid_of(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def env(name, default=""):
    return os.environ.get(name, default).strip()


DEFAULT_STATE = {
    "controls": {"paused": False, "dry_run": True, "pages_enabled": {}, "plans": {},
                 "no_photo_sources": [], "word_replace_extra": {}, "ramp_start": None,
                 "notify_posts": True, "approval_mode": "relaxed", "photo_crops": {}},
    "tg_offset": 0,
    "seen": {},
    "candidates": {},
    "stories": {},
    "pages": {},
    "usage": {},
    "last_scan": None,
    "last_global_post": None,
    "pending_msgs": {},
    "awaiting_edit": None,
    "ig_today": {"day": "", "n": 0},
    "decisions": [],
    "errors": [],
    "waves": [],
    "posted_log": {},
    "next_wave_at": None,
    "main_next_at": None,
    "main_last_at": None,
    "regional": [],
    "regional_next_at": None,
    "regional_stats": {"done": 0, "failed": 0, "expired": 0},
    "events": {},
    "editorial": {"decisions": [], "rules": [], "seq": 0},
    "source_feeds": {},
}


def load_state():
    st = jload(STATE_FILE, None) or {}
    for k, v in DEFAULT_STATE.items():
        if k not in st:
            st[k] = json.loads(json.dumps(v))
    for k, v in DEFAULT_STATE["controls"].items():
        st["controls"].setdefault(k, json.loads(json.dumps(v)))
    return st


def save_state(st):
    # trim growing structures
    seen = st["seen"]
    if len(seen) > 4000:
        for u, _ in sorted(seen.items(), key=lambda kv: kv[1])[: len(seen) - 3000]:
            seen.pop(u, None)
    st["decisions"] = st["decisions"][-250:]
    cutoff = now() - dt.timedelta(hours=48)
    for sid in list(st["stories"]):
        s = st["stories"][sid]
        t = parse_iso(s.get("created"))
        if t and t < cutoff and s.get("status") in ("published", "dropped", "expired"):
            st["stories"].pop(sid, None)
    for cid in list(st["candidates"]):
        t = parse_iso(st["candidates"][cid].get("added"))
        if t and t < cutoff:
            st["candidates"].pop(cid, None)
    jsave(STATE_FILE, st)


def decide(st, sid, what, why):
    st["decisions"].append({"t": iso(now()), "story": sid, "what": what, "why": why[:300]})
    log("DECISION", sid, what, why[:120])


def remember(line: str):
    """Append one learning line to the memory file (public repo: no private details)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(MEMORY_FILE, "a", encoding="utf-8") as f:
        f.write(f"- {today_bd()}: {line.strip()}\n")


def memory_tail(n=12):
    lines = [l for l in read_text(MEMORY_FILE).splitlines() if l.strip()]
    return "\n".join(lines[-n:])


_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2015\u2043\u058a\ufe58\ufe63\uff0d"), "-")
_DROP = dict.fromkeys(map(ord, "\u00ad\u200b\u2060\ufeff\u200e\u200f\u202a\u202b\u202c\u202d\u202e"), None)
_SPACES = dict.fromkeys(map(ord, "\u00a0\u2007\u2009\u200a\u202f\u3000"), " ")


def clean_text(s):
    """Replace look-alike hyphens and remove invisible/odd characters (they show as boxes on the photocard)."""
    if not s:
        return s
    return str(s).translate(_DASHES).translate(_DROP).translate(_SPACES)


POST_FLAG = "/tmp/bb24_posted"


def mark_posted():
    """Tell the workflow loop that something was published, so it commits the state right away."""
    try:
        open(POST_FLAG, "w").close()
    except Exception:
        pass


def jitter(lo, hi):
    return random.uniform(lo, hi)


def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()
