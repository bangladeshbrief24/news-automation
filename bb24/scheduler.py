"""Page plans (daily quotas), posting rhythm and story-to-page selection."""
import datetime as dt
import random

from . import core
from .editor import DIVISIONS


def pages():
    return core.conf("pages.json")


def page_by_key(key):
    return next((p for p in pages() if p["key"] == key), None)


def enabled(st, page):
    return st["controls"]["pages_enabled"].get(page["key"], True)


def is_week1(st):
    rs = st["controls"].get("ramp_start")
    if not rs:
        return True
    try:
        d0 = dt.date.fromisoformat(rs)
    except Exception:
        return True
    return (core.now_bd().date() - d0).days < 7


def plan(st, page):
    """Daily plan for a page: dict(total, regional, national, business). None = no split."""
    ov = st["controls"]["plans"].get(page["key"], {})
    total = ov.get("total") or (page["cap_week1"] if is_week1(st) else page["cap_after"])
    if page.get("business_only"):
        return {"total": total, "regional": None, "national": None, "business": total}
    business = ov.get("business", page.get("business", 0) or 0)
    share = page.get("national_share")
    if page.get("regions") and share is not None:
        national = ov.get("national", max(1, round(total * share)))
        regional = ov.get("regional", max(0, total - national))
    else:
        national = ov.get("national")
        regional = ov.get("regional")
    return {"total": total, "regional": regional, "national": national, "business": business}


def day_state(st, page):
    ps = st["pages"].setdefault(page["key"], {})
    today = core.today_bd()
    if ps.get("day") != today:
        ps.update({"day": today, "posted": {"total": 0, "regional": 0, "national": 0, "business": 0, "any": 0}})
    ps.setdefault("next_at", None)
    return ps


def in_night(settings):
    lo, hi = settings.get("night_hours", [1, 6])
    h = core.now_bd().hour
    return lo <= h < hi


def schedule_next(st, page, settings, first=False):
    ps = day_state(st, page)
    p = plan(st, page)
    if first:
        gap = random.uniform(1, 25) + 3 * random.random() * 5
    elif in_night(settings):
        lo, hi = settings.get("gap_minutes_night", [30, 60])
        gap = random.uniform(lo, hi)
    else:
        lo, hi = settings.get("gap_minutes_day", [5, 20])
        left = max(1, p["total"] - ps["posted"]["total"])
        now = core.now_bd()
        end = now.replace(hour=23, minute=59, second=0, microsecond=0)
        awake_min = max(30, (end - now).total_seconds() / 60 - 300 * (1 if now.hour < 1 else 0))
        base = min(120, max(lo, awake_min / left))
        gap = max(lo, random.uniform(0.6 * base, 1.4 * base))
    ps["next_at"] = core.iso(core.now() + dt.timedelta(minutes=gap))


def due_pages(st, settings):
    out = []
    for page in pages():
        if not enabled(st, page):
            continue
        ps = day_state(st, page)
        if ps["posted"]["total"] >= plan(st, page)["total"]:
            continue
        nxt = core.parse_iso(ps.get("next_at"))
        if nxt is None:
            schedule_next(st, page, settings, first=True)
            continue
        if nxt <= core.now():
            out.append((nxt, page))
    out.sort(key=lambda x: x[0])
    return [p for _, p in out]


def _fresh(story, settings):
    t = core.parse_iso(story.get("created"))
    return t and core.now() - t <= dt.timedelta(hours=settings.get("story_max_age_hours", 16))


def classify(page, story):
    """Which quota bucket would this story fill on this page? None = not suitable."""
    if page.get("business_only"):
        return "business" if story.get("business") else None
    regions = page.get("regions")
    if story.get("business"):
        if page.get("business"):
            return "business"
        if regions and story["region"] in regions:
            return "regional"
        return None
    if not regions:
        return "any"
    if story["region"] in regions:
        return "regional"
    return "national"


def pick_story(st, settings, page):
    """Choose the best waiting story for this page, respecting its daily plan."""
    p = plan(st, page)
    ps = day_state(st, page)
    pools = {}
    for s in st["stories"].values():
        if s.get("status") not in ("queued", "approved") or not _fresh(s, settings):
            continue
        if page["key"] in s.get("posted_pages", []) or page["key"] in s.get("dry_pages", []):
            continue
        if s.get("fail", {}).get(page["key"], 0) >= 3:
            continue
        kind = classify(page, s)
        if kind is None:
            continue
        if kind == "national":
            # other divisions' local news needs to be a very big story to lead on another region's page
            need = 9 if s["region"] in DIVISIONS else settings.get("national_lead_min_score", 7)
            if s["score"] < need:
                continue
        pools.setdefault(kind, []).append(s)

    def key(s):
        return (1 if s.get("status") == "approved" else 0, s["score"], s.get("created", ""))

    def room(kind):
        cap = p.get(kind) if kind != "any" else None
        return cap is None or ps["posted"].get(kind, 0) < cap

    best = {}
    for kind, lst in pools.items():
        if room(kind) and lst:
            best[kind] = max(lst, key=key)
    if not best:
        return None, None
    if len(best) == 1:
        k = next(iter(best))
        return best[k], k
    # several kinds possible: use the kind that is furthest behind its plan; approved stories first
    appr = [k for k, s in best.items() if s.get("status") == "approved"]
    if appr:
        k = appr[0]
        return best[k], k

    def behind(kind):
        cap = p.get(kind)
        if not cap:
            return 0.5
        return ps["posted"].get(kind, 0) / cap

    k = min(best, key=behind)
    return best[k], k


def count_post(st, page, kind):
    ps = day_state(st, page)
    ps["posted"]["total"] += 1
    ps["posted"][kind] = ps["posted"].get(kind, 0) + 1
