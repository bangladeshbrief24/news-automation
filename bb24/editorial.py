"""Persistent editorial decision memory (learned from the owner's Telegram decisions).

Safety rules (on purpose narrow):
 * every decision is stored (what, why, example, date) and SHOWN to the owner when a similar case comes up;
 * a decision becomes an automatic RULE only when the owner presses the explicit "future" button;
 * a rule applies only to the same reason-kind + same category + same region + similar event wording, and it
   expires after 30 days; a different event/allegation/region always asks again;
 * only 'sensitive' and 'single-source' holds can be ruled - fact-check failures and photo problems never are;
 * rules can be listed (/rules) and revoked (/rule_off r3) at any time."""
from . import core, events

RULE_DAYS = 30
MIN_SIM = 0.30


def reason_kind(reason):
    r = reason or ""
    if r.startswith("সংবেদনশীল"):
        return "sensitive"
    if r.startswith("একটিমাত্র সূত্র"):
        return "single_source"
    return "other"


def _ed(st):
    return st.setdefault("editorial", {"decisions": [], "rules": [], "seq": 0})


def _next(st, prefix):
    ed = _ed(st)
    ed["seq"] = ed.get("seq", 0) + 1
    return f"{prefix}{ed['seq']}"


def record(st, story, decision, reason=""):
    ed = _ed(st)
    d = {"id": _next(st, "d"), "kind": reason_kind(reason or story.get("review_reason") or story.get("hold_reason")),
         "category": story.get("category"), "region": story.get("region"), "decision": decision,
         "reason": (reason or story.get("review_reason") or story.get("hold_reason") or "")[:160],
         "example": story.get("event", "")[:140], "tokens": sorted(events.tokens(story.get("event", ""))),
         "t": core.iso(core.now()), "active": True}
    ed["decisions"].append(d)
    del ed["decisions"][:-200]
    return d


def similar(st, story, kind, limit=2):
    tk = events.tokens(story.get("event", ""))
    out = []
    for d in reversed(_ed(st)["decisions"]):
        if not d.get("active") or d["kind"] != kind or d["category"] != story.get("category"):
            continue
        sim = events.similarity(tk, set(d["tokens"]))
        if sim >= 0.2:
            out.append((sim, d))
    out.sort(key=lambda x: -x[0])
    return [d for _, d in out[:limit]]


def make_rule(st, story, decision, reason=""):
    kind = reason_kind(reason or story.get("review_reason") or story.get("hold_reason"))
    if kind == "other":
        return None
    ed = _ed(st)
    r = {"id": _next(st, "r"), "kind": kind, "category": story.get("category"), "region": story.get("region"),
         "decision": decision, "tokens": sorted(events.tokens(story.get("event", ""))),
         "example": story.get("event", "")[:140], "created": core.iso(core.now()),
         "expires": core.iso(core.now() + core.dt.timedelta(days=RULE_DAYS)), "active": True, "uses": 0}
    ed["rules"].append(r)
    return r


def applicable_rule(st, story, kind):
    if kind == "other":
        return None
    tk = events.tokens(story.get("event", ""))
    for r in reversed(_ed(st)["rules"]):
        if not r.get("active") or r["kind"] != kind or r["category"] != story.get("category") \
                or r["region"] != story.get("region"):
            continue
        exp = core.parse_iso(r.get("expires"))
        if exp and exp < core.now():
            r["active"] = False
            continue
        if events.similarity(tk, set(r["tokens"])) >= MIN_SIM:
            return r
    return None


def revoke(st, rid):
    for r in _ed(st)["rules"]:
        if r["id"] == rid and r.get("active"):
            r["active"] = False
            return r
    return None


def describe_similar(st, story, reason):
    ds = similar(st, story, reason_kind(reason))
    if not ds:
        return ""
    lines = ["\n📚 আগের একই ধরনের সিদ্ধান্ত:"]
    for d in ds:
        what = "✅ অনুমোদন করেছিলেন" if d["decision"] == "approve" else "❌ বাতিল করেছিলেন"
        lines.append(f"• {what}: {d['example']}")
    lines.append("এবারের ঘটনা আলাদা হতে পারে, তাই নতুন করে জিজ্ঞেস করছি।")
    return "\n".join(lines)


def rules_text(st):
    ed = _ed(st)
    act = [r for r in ed["rules"] if r.get("active")]
    out = ["📚 চালু নিয়ম (শুধু আপনার 'ভবিষ্যতে' বোতামে তৈরি, ৩০ দিন মেয়াদ):"]
    if not act:
        out.append("• কোনো নিয়ম নেই")
    for r in act:
        what = "অনুমোদন" if r["decision"] == "approve" else "বাদ"
        out.append(f"• {r['id']} [{what}] {r['category']} / {r['region']} — উদাহরণ: {r['example'][:60]} (ব্যবহার {r['uses']}) — বাতিল: /rule_off {r['id']}")
    out.append(f"\nমোট সংরক্ষিত সিদ্ধান্ত: {len(ed['decisions'])}")
    return "\n".join(out)
