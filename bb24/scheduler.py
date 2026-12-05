"""Page plans (daily quotas), the 'wave' rhythm and story-to-page selection.

Two independent clocks:
  MAIN clock    - a new story goes to the main page every 5-20 minutes (random), counted from the last
                  successful main post. It never waits for the regional queue.
  REGIONAL lane - a persistent FIFO queue, one job per story, one page at a time with 5-10 minutes
                  (random) between two regional posts; the next job starts when the current one is done.
Daily plans (total / regional / national / business) are reserved when a story is planned and refunded
if an item is cancelled."""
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


def start_story(st, settings):
    """Pick the best waiting story for the MAIN clock and plan which pages get it.
    Returns the story (story["main_kind"] is None when the main page is not eligible) or None."""
    story, targets = next_story(st, settings)
    if not story:
        return None
    keys = [p["key"] for p in pages()]
    own = [k for k in keys if k in targets and k not in ("main", "khulna")
           and (page_by_key(k).get("regions") or []) and story["region"] in page_by_key(k)["regions"]]
    first = [k for k in ["khulna"] if k in targets]
    rest = [k for k in keys if k in targets and k not in own and k not in first and k != "main"]
    reg = first + own + rest
    story["wave"] = True
    story["wave_at"] = core.iso(core.now())
    story["main_done"] = False
    story["main_kind"] = targets.get("main")
    story["reg_plan"] = [{"page": k, "kind": targets[k]} for k in reg]
    story.setdefault("planned_pages", []).extend((["main"] if story["main_kind"] else []) + reg)
    if story["main_kind"]:
        reserve(st, page_by_key("main"), story["main_kind"])
    return story


def release_story(st, story):
    """Undo start_story() (main post not made): refund the quota, make the story selectable again."""
    if story.get("main_kind") and "main" not in story.get("posted_pages", []):
        pg = page_by_key("main")
        if pg:
            refund(st, pg, story["main_kind"])
    story["wave"] = False
    story["main_kind"] = None
    story["reg_plan"] = []
    story["planned_pages"] = [k for k in story.get("planned_pages", [])
                              if k in story.get("posted_pages", []) or k in story.get("dry_pages", [])]


def create_regional_job(st, settings, story):
    """Put the story into the persistent FIFO regional queue (after the main page published)."""
    items = []
    for it in story.get("reg_plan", []):
        pg = page_by_key(it["page"])
        if not pg or not enabled(st, pg):
            continue
        if it["page"] in story.get("posted_pages", []) or it["page"] in story.get("dry_pages", []):
            continue
        if not room(st, pg, it["kind"]):
            continue
        reserve(st, pg, it["kind"])
        items.append({"page": it["page"], "kind": it["kind"]})
    story["reg_plan"] = []
    if not items:
        return None
    st["seq_job"] = st.get("seq_job", 0) + 1
    job = {"id": f"j{st['seq_job']}", "sid": story["id"],
           "headline": (story.get("draft") or {}).get("headline") or story["event"],
           "blog": story.get("blog"), "pending": items, "done": [], "failed": [], "tries": {},
           "created": core.iso(core.now()), "last_at": None, "status": "queued", "error": ""}
    idle = not st["regional"]
    st["regional"].append(job)
    if idle or not core.parse_iso(st.get("regional_next_at")):
        st["regional_next_at"] = core.iso(core.now() + dt.timedelta(minutes=regional_gap_minutes(settings)))
    return job


def drop_job(st, job, status, why=""):
    for it in job["pending"]:
        pg = page_by_key(it["page"])
        if pg:
            refund(st, pg, it["kind"])
    job["pending"] = []
    job["status"] = status
    job["error"] = why[:200]


def migrate_old_waves(st):
    """One-time: the old design kept per-page wave items; refund them, stories get planned again."""
    if not st.get("waves"):
        return
    for w in st["waves"]:
        pg = page_by_key(w["page"])
        if pg:
            refund(st, pg, w["kind"])
        sty = st["stories"].get(w["sid"])
        if sty:
            sty["wave"] = False
            sty["planned_pages"] = [k for k in sty.get("planned_pages", [])
                                    if k in sty.get("posted_pages", []) or k in sty.get("dry_pages", [])]
    st["waves"] = []


def regional_gap_minutes(settings):
    lo, hi = settings.get("regional_gap_minutes", [5, 10])
    return random.uniform(lo, hi)


def main_gap_minutes(st, settings):
    """Random 5-20 minutes (day) between two main-page posts. Never stretched by the daily quota: the quota
    is a ceiling, it must not override the main clock. Night hours (set in settings) are slower on purpose."""
    if in_night(settings):
        lo, hi = settings.get("gap_minutes_night", [30, 60])
    else:
        lo, hi = settings.get("gap_minutes_day", [5, 20])
    return random.uniform(lo, hi)

wave_gap_minutes = main_gap_minutes
