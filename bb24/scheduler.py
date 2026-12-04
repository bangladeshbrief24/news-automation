"""Page plans (daily quotas), the 'wave' rhythm and story-to-page selection.

Rhythm: the network publishes one story "wave" every 5-20 minutes. A wave starts on the
main page and then flows page after page (3-8 min apart). Waves overlap, so the stream is
continuous. Daily plans (total / regional / national / business) are reserved when a wave
is created and refunded if an item is cancelled."""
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
    return ps


def in_night(settings):
    lo, hi = settings.get("night_hours", [1, 6])
    return lo <= core.now_bd().hour < hi


def fresh(story, settings):
    t = core.parse_iso(story.get("created"))
    return bool(t) and core.now() - t <= dt.timedelta(hours=settings.get("story_max_age_hours", 16))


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
    return "regional" if story["region"] in regions else "national"


def room(st, page, kind):
    p = plan(st, page)
    ps = day_state(st, page)
    if ps["posted"]["total"] >= p["total"]:
        return False
    cap = p.get(kind) if kind != "any" else None
    return cap is None or ps["posted"].get(kind, 0) < cap


def reserve(st, page, kind):
    ps = day_state(st, page)
    ps["posted"]["total"] += 1
    ps["posted"][kind] = ps["posted"].get(kind, 0) + 1


def refund(st, page, kind):
    ps = day_state(st, page)
    ps["posted"]["total"] = max(0, ps["posted"]["total"] - 1)
    ps["posted"][kind] = max(0, ps["posted"].get(kind, 0) - 1)


def eligible_kind(st, settings, page, story):
    if not enabled(st, page):
        return None
    key = page["key"]
    if key in story.get("planned_pages", []) or key in story.get("posted_pages", []) or key in story.get("dry_pages", []):
        return None
    if story.get("fail", {}).get(key, 0) >= 3:
        return None
    kind = classify(page, story)
    if kind is None:
        return None
    if kind == "national":
        # another division's local news needs to be a very big story to lead on this page
        need = 9 if story["region"] in DIVISIONS else settings.get("national_lead_min_score", 7)
        if story["score"] < need:
            return None
    return kind if room(st, page, kind) else None


def next_story(st, settings):
    best, best_targets, best_key = None, None, None
    for s in st["stories"].values():
        if s.get("status") not in ("queued", "approved") or s.get("wave") or not fresh(s, settings):
            continue
        targets = {}
        for pg in pages():
            k = eligible_kind(st, settings, pg, s)
            if k:
                targets[pg["key"]] = k
        if not targets:
            continue
        key = (1 if s.get("status") == "approved" else 0,
               s["score"] + (1.5 if s["region"] == "খুলনা বিভাগ" else 0), s.get("created", ""))
        if best_key is None or key > best_key:
            best, best_targets, best_key = s, targets, key
    return best, best_targets


def make_wave(st, settings):
    """Create the page-by-page posting plan for the best waiting story. Returns the story or None."""
    story, targets = next_story(st, settings)
    if not story:
        return None
    order = []
    keys = [p["key"] for p in pages()]
    for k in ["main", "khulna"]:
        if k in targets:
            order.append(k)
    for k in keys:  # the page of the story's own region next
        pg = page_by_key(k)
        if k in targets and k not in order and pg.get("regions") and story["region"] in pg["regions"]:
            order.append(k)
    for k in keys:  # then everyone else in the order of pages.json
        if k in targets and k not in order:
            order.append(k)
    lo, hi = settings.get("wave_page_gap_minutes", [3, 8])
    t = core.now()
    for i, key in enumerate(order):
        if i > 0:
            t += dt.timedelta(minutes=random.uniform(lo, hi))
        st["waves"].append({"sid": story["id"], "page": key, "kind": targets[key], "at": core.iso(t), "tries": 0})
        reserve(st, page_by_key(key), targets[key])
    story["wave"] = True
    story.setdefault("planned_pages", []).extend(order)
    return story


def cancel_story_items(st, sid):
    keep = []
    for w in st["waves"]:
        if w["sid"] == sid:
            pg = page_by_key(w["page"])
            if pg:
                refund(st, pg, w["kind"])
        else:
            keep.append(w)
    st["waves"] = keep
    s = st["stories"].get(sid)
    if s:
        s["wave"] = False
        s["planned_pages"] = [k for k in s.get("planned_pages", []) if k in s.get("posted_pages", []) or k in s.get("dry_pages", [])]


def wave_gap_minutes(st, settings):
    if in_night(settings):
        lo, hi = settings.get("gap_minutes_night", [30, 60])
        return random.uniform(lo, hi)
    lo, hi = settings.get("gap_minutes_day", [5, 20])
    main = page_by_key("main")
    left = max(0, plan(st, main)["total"] - day_state(st, main)["posted"]["total"]) if main else 0
    now = core.now_bd()
    end = now.replace(hour=23, minute=59, second=0, microsecond=0)
    awake = max(20.0, (end - now).total_seconds() / 60)
    if left <= 0:
        return random.uniform(lo, hi)
    spread = awake / left
    if spread <= hi:
        return random.uniform(lo, hi)  # plenty of quota: normal 5-20 min rhythm
    return max(lo, min(45.0, random.uniform(0.7, 1.3) * spread))  # scarce quota: spread over the day
