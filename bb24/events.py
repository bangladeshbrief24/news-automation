"""Event-level duplicate detection: one real-world incident = one event record, kept across restarts.

No embeddings or extra services: a cheap fingerprint (normalised word set + numbers) with a similarity
threshold, plus a follow-up detector so genuine new developments (arrest, verdict, rising death toll)
are NOT swallowed as duplicates."""
import re

from . import core

WINDOW_HOURS = 72
DUP_SIM = 0.62            # >= this: same event, already handled
RELATED_SIM = 0.38        # between RELATED_SIM and DUP_SIM: same story-line, only a real update may pass
UPDATE_WORDS = ("গ্রেপ্তার", "গ্রেফতার", "আটক", "মামলা", "রায়", "রিমান্ড", "জামিন", "মৃত্যু বেড়ে", "বেড়ে", "শনাক্ত",
                "নিহতের সংখ্যা", "তদন্ত কমিটি", "প্রতিবাদ", "ক্ষতিপূরণ", "ময়নাতদন্ত", "দাফন", "সংবাদ সম্মেলন", "নতুন তথ্য")
STOP = set("এবং ও এর এই সেই একটি এক করে হয়ে হয়েছে হয় থেকে জন্য সঙ্গে সাথে ওপর উপর নিয়ে দিয়ে পর আগে বলে "
           "কর্তৃক কিন্তু তবে আরও আর না নয় যে যার যাকে তাঁর তার তাদের জানা গেছে খবর".split())
_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_SUFFIX = ("গুলো", "গুলি", "দের", "েরা", "রা", "কে", "তে", "য়", "ে", "র", "য়ে", "ের", "টি", "টা", "ও")


def _stem(w):
    for suf in _SUFFIX:
        if w.endswith(suf) and len(w) - len(suf) >= 2:
            return w[: -len(suf)]
    return w


def tokens(text):
    t = core.clean_text(text or "").translate(_DIGITS).lower()
    out = set()
    for w in re.findall(r"[\w]+", t):
        if w in STOP or len(w) < 2:
            continue
        out.add(_stem(w))
    return out


def similarity(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    # overlap coefficient softened by Jaccard: short headlines still match their longer twins
    return 0.5 * inter / len(a | b) + 0.5 * inter / min(len(a), len(b))


def _fresh(ev):
    t = core.parse_iso(ev.get("created"))
    return bool(t) and core.now() - t <= core.dt.timedelta(hours=WINDOW_HOURS)


def match(st, text, region):
    """Classify a new story against stored events -> (verdict, event_id, similarity).
    verdict: new | duplicate | update | related"""
    tk = tokens(text)
    best, bid = 0.0, None
    for eid, ev in st["events"].items():
        if not _fresh(ev):
            continue
        sim = similarity(tk, set(ev["tokens"]))
        if ev.get("region") != region and ev.get("region") not in ("জাতীয়",) and region != "জাতীয়":
            sim *= 0.7  # different place: needs a much stronger text match
        if sim > best:
            best, bid = sim, eid
    if bid is None or best < RELATED_SIM:
        return "new", None, best
    is_update = any(w in text for w in UPDATE_WORDS) and not any(w in st["events"][bid]["headline"] for w in UPDATE_WORDS if w in text)
    if best >= DUP_SIM and not is_update:
        return "duplicate", bid, best
    if is_update:
        return "update", bid, best
    return "related", bid, best


def register(st, story, urls=()):
    eid = story["id"]
    st["events"][eid] = {"tokens": sorted(tokens(story["event"])), "headline": story["event"][:200],
                         "region": story.get("region"), "category": story.get("category"),
                         "created": core.iso(core.now()), "urls": list(urls)[:12], "updates": [], "status": "seen"}
    prune(st)
    return eid


def attach(st, eid, urls, note=""):
    ev = st["events"].get(eid)
    if not ev:
        return
    for u in urls:
        if u not in ev["urls"]:
            ev["urls"].append(u)
    ev["urls"] = ev["urls"][:20]
    if note:
        ev["updates"].append({"t": core.iso(core.now()), "note": note[:160]})
        ev["updates"] = ev["updates"][-8:]


def prune(st):
    for eid in list(st["events"]):
        if not _fresh(st["events"][eid]):
            st["events"].pop(eid, None)
