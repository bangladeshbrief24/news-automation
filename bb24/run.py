"""One run of the newsroom: Telegram -> scan -> review queue -> post at most one item."""
import time
import datetime as dt
import sys
import traceback

from . import core, dates, editor, llm, photocard, publish, scheduler, sources, tg, telegram_bot


class Hold(Exception):
    def __init__(self, kind, reason):
        super().__init__(reason)
        self.kind, self.reason = kind, reason


def err(st, where, e):
    msg = f"{where}: {str(e)[:200]}"
    core.log("ERROR", msg)
    st["errors"] = (st["errors"] + [{"t": core.iso(core.now()), "m": msg}])[-15:]
    return msg


def alert(st, key, text, hours=6):
    """Telegram alert, at most once per `hours` per key."""
    al = st.setdefault("alerts", {})
    last = core.parse_iso(al.get(key))
    if last and core.now() - last < dt.timedelta(hours=hours):
        return
    al[key] = core.iso(core.now())
    tg.send("⚠️ " + text)


# ----------------------------------------------------------------- photo
def crop_for(st, settings, src):
    c = dict(settings.get("photo_crop_default", {}))
    for x in core.conf("sources.json"):
        if x["id"] == src["id"]:
            c.update(x.get("photo_crop", {}))
    c.update(st["controls"].get("photo_crops", {}).get(src["id"], {}))
    return c


def pick_photo(st, story, settings):
    urls = []
    if story.get("photo_override_url"):
        urls.append((story["photo_override_url"], {"id": "owner", "name": "আপনার পাঠানো"}))
    blocked = st["controls"].get("no_photo_sources", [])
    for s in story["sources"]:
        if s["id"] in blocked or not s.get("image"):
            continue
        urls.append((s["image"], s))
    why = []
    for u, s in urls:
        try:
            data = sources.download_image(u)
        except Exception as e:
            why.append(f"{s['name']}: ডাউনলোড হয়নি")
            continue
        ok, reason = photocard.photo_quality(data)
        if ok:
            if s["id"] != "owner":
                data = photocard.crop_bytes(data, crop_for(st, settings, s))
            return data, s
        why.append(f"{s['name']}: {reason}")
    raise Hold("photo", "; ".join(why) or "কোনো সূত্রে ছবি পাওয়া যায়নি")


# ----------------------------------------------------------------- prepare
def prepare(st, story, settings):
    """Write + check the article. Raises Hold(kind, reason) when a human must decide."""
    if story.get("draft"):
        return
    texts = editor.gather_texts(story)
    if not texts:
        raise Hold("review", "সূত্রের লেখা পড়া যায়নি")
    draft = editor.write(st, story, texts)
    checked = False
    if settings.get("strict_check", True) and llm.available(st, "check"):
        for attempt in range(2):
            ok, issues = editor.check(st, draft, texts)
            checked = True
            if ok:
                break
            core.decide(st, story["id"], "সম্পাদক আপত্তি", "; ".join(issues))
            if attempt == 0:
                draft = editor.revise(st, story, draft, "এই সমস্যাগুলো ঠিক করো: " + "; ".join(issues))
            else:
                story["draft"] = draft
                raise Hold("review", "কড়া সম্পাদকের আপত্তি: " + "; ".join(issues))
    if draft["unclear"]:
        story["draft"] = draft
        raise Hold("review", "সূত্রে অমিল/অস্পষ্টতা: " + "; ".join(draft["unclear"])[:200])
    if not checked and draft["added_facts"]:
        story["draft"] = draft
        raise Hold("review", "যাচাই চালানো যায়নি এবং বাড়তি তথ্য: " + "; ".join(draft["added_facts"])[:200])
    story["draft"] = draft
    story["labels"] = editor.build_labels(story, draft)


# ----------------------------------------------------------------- publishing one story to one page
def make_caption(st, settings, page, draft, ig=False, blog=None):
    head = core.clean_text(editor.apply_word_replace(draft["headline"], st))
    tags = list(settings.get("fixed_hashtags", [])) + page.get("extra_tags", []) + draft.get("hashtags", [])
    seen, out = set(), []
    for t in tags:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    out = out[: settings.get("max_hashtags", 5)]
    mid = "বিস্তারিত: bangladeshbrief24.blogspot.com" if ig else "বিস্তারিত কমেন্টে"
    return f"{head}\n\n{mid}\n\n{' '.join(out)}"


def build_card(st, settings, story, photo):
    d = story["draft"]
    l1, l2 = dates.date_lines(offset_days=settings.get("bangla_date_offset", 0))
    head = editor.apply_word_replace(d["headline"], st)
    hl = [editor.apply_word_replace(h, st) for h in d.get("highlights", [])]
    png = photocard.make_card(photo, head, hl, l1, l2, crop_edges=settings.get("crop_edges", 0.04))
    return photocard.to_jpeg(png)


class Skip(Exception):
    pass


def _norm(t):
    import re
    return re.sub(r"[^\w]+", " ", core.clean_text(t or "")).strip().lower()


def _similar(a, b):
    import difflib
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.72


def already_on_page(st, page, token, headline):
    """True when this page already carries this news: checks our own log AND the page itself,
    so a restart that lost the state can never post the same news twice."""
    for h in st.setdefault("posted_log", {}).get(page["key"], []):
        if _similar(h, headline):
            return True
    if token:
        try:
            import requests
            r = requests.get(f"{publish.GRAPH}/{page['id']}/posts",
                             params={"fields": "message", "limit": 30, "access_token": token}, timeout=40)
            for it in r.json().get("data", []):
                if _similar((it.get("message") or "").split("\n")[0], headline):
                    return True
        except Exception as e:
            core.log("page duplicate check failed", e)
    return False


def post_to_page(st, settings, story, page, kind, tokens):
    dry = st["controls"]["dry_run"]
    prepare(st, story, settings)
    photo, psrc = pick_photo(st, story, settings)
    card = build_card(st, settings, story, photo)
    d = story["draft"]
    caption = make_caption(st, settings, page, d)
    if dry:
        note = (f"🧪 ড্রাই-রান (কিছু পোস্ট হয়নি)\nপেজ: {page['name']}  |  ধরন: {kind}\n"
                f"ছবির সূত্র: {psrc['name']}\nলেবেল: {', '.join(story.get('labels', []))}\n\n{caption}")
        tg.send_photo(card, note)
        story.setdefault("dry_pages", []).append(page["key"])
        core.decide(st, story["id"], "ড্রাই-রান", f"{page['name']} ({kind})")
        return True
    # ---- live
    token = tokens.get(page["id"])
    if not token:
        raise RuntimeError(f"{page['name']}: পেজ টোকেন পাওয়া যায়নি (FB_PAGES_RAW)")
    if already_on_page(st, page, token, d["headline"]):
        story.setdefault("posted_pages", []).append(page["key"])
        core.decide(st, story["id"], "ডুপ্লিকেট এড়ানো", f"{page['name']}-এ এই খবর আগেই আছে")
        raise Skip()
    if not story.get("blog"):
        blog_photo = publish.cloud_upload(photo, "photo")
        content = publish.blog_html(d["headline"], d["paragraphs"], blog_photo,
                                    [s["name"] for s in story["sources"]], settings.get("blog_source_line", True))
        story["blog"] = publish.blogger_post(d["headline"], content, story["labels"])
        core.save_state(st)
    if not story.get("card_url"):
        story["card_url"] = publish.cloud_upload(card, "card")
    post_id = publish.fb_photo(page["id"], token, story["card_url"], caption)
    if not post_id:
        raise RuntimeError(f"{page['name']}: ফেসবুক পোস্ট আইডি ফেরত দেয়নি, পোস্ট হয়েছে ধরা যাচ্ছে না")
    fb_link, published = publish.fb_check(post_id, token)
    story.setdefault("posted_pages", []).append(page["key"])
    story.setdefault("fb_links", {})[page["key"]] = fb_link
    log = st.setdefault("posted_log", {}).setdefault(page["key"], [])
    log.append(d["headline"])
    del log[:-60]
    core.save_state(st)
    core.mark_posted()
    comment_ok = True
    for attempt in range(2):
        try:
            publish.fb_comment(post_id, token, "বিস্তারিত পড়ুন 👉 " + story["blog"])
            comment_ok = True
            break
        except Exception as e:
            comment_ok = False
            err(st, f"কমেন্ট ব্যর্থ ({page['name']})", e)
            time.sleep(5)
    # Instagram (main page only)
    if page.get("instagram_id"):
        ig = st["ig_today"]
        if ig.get("day") != core.today_bd():
            ig.update({"day": core.today_bd(), "n": 0})
        if ig["n"] < settings.get("ig_daily_cap", 15):
            try:
                publish.ig_photo(page["instagram_id"], token, story["card_url"],
                                 make_caption(st, settings, page, d, ig=True))
                ig["n"] += 1
            except Exception as e:
                err(st, "Instagram ব্যর্থ", e)
    core.decide(st, story["id"], "পোস্ট", f"{page['name']} ({kind}) {story['blog']}")
    if st["controls"].get("notify_posts", True):
        note = (f"✅ {page['name']} — ফেসবুকে পোস্ট হয়েছে\n{d['headline']}\n\n"
                f"📘 ফেসবুক: {fb_link}\n📰 ব্লগার: {story['blog']}")
        if published is False:
            note += "\n⚠️ ফেসবুক বলছে পোস্টটি 'প্রকাশিত' নয় — অ্যাপ Development মোডে থাকলে এমন হয়"
        if not comment_ok:
            note += "\n⚠️ কমেন্টে ব্লগ লিঙ্ক বসেনি (কারণ /status-এ দেখুন)"
        if not tg.send_photo(card, note):
            tg.send(note)
    return True


# ----------------------------------------------------------------- holds / reviews
def preview_text(story, reason):
    d = story.get("draft")
    srcs = "\n".join(f"• {s['name']}: {s['url']}" for s in story["sources"])
    body = ""
    if d:
        body = f"\n\n📰 {d['headline']}\n\n" + "\n\n".join(d["paragraphs"][:3])
    return f"🟡 আপনার সিদ্ধান্ত দরকার\nকারণ: {reason}\nবিভাগ: {story['region']} | স্কোর {story['score']}{body}\n\nসূত্র:\n{srcs}"


def send_review(st, story, reason):
    buttons = [[("✅ পোস্ট করুন", f"ok:{story['id']}"), ("✏️ সম্পাদনা", f"ed:{story['id']}"),
                ("❌ বাতিল", f"no:{story['id']}")]]
    mid = tg.send(preview_text(story, reason), buttons)
    story["status"] = "held"
    story["held_at"] = core.iso(core.now())
    story["review_msg"] = mid
    story["hold_reason"] = reason
    core.decide(st, story["id"], "অনুমতির জন্য আটকানো", reason)


def send_photo_request(st, story, reason):
    mid = tg.send(
        f"📷 ভালো ছবি দরকার\n{story['draft']['headline'] if story.get('draft') else story['event']}\nকারণ: {reason}\n\n"
        "এই মেসেজে রিপ্লাই করে ছবি পাঠান (ফাইল হিসেবে পাঠালে মান ভালো থাকে)। ছবির ক্যাপশনে নতুন শিরোনাম লিখলে সেটাই ব্যবহার হবে।",
        [[("❌ বাতিল", f"no:{story['id']}")]])
    st["pending_msgs"][str(mid)] = {"sid": story["id"], "type": "photo"}
    story["status"] = "held_photo"
    story["held_at"] = core.iso(core.now())
    core.decide(st, story["id"], "ছবির জন্য আটকানো", reason)


def process_reviews(st, settings):
    held = [s for s in st["stories"].values() if s["status"] in ("held", "held_photo")]
    # reminders / expiry
    for s in held:
        t = core.parse_iso(s.get("held_at"))
        if not t:
            continue
        age = core.now() - t
        if age > dt.timedelta(hours=settings.get("review_expire_hours", 3)):
            s["status"] = "expired"
            core.decide(st, s["id"], "মেয়াদ শেষ", "উত্তর আসেনি")
            if s.get("review_msg"):
                tg.edit_text(s["review_msg"], "⌛ মেয়াদ শেষ, বাদ দেওয়া হয়েছে: " + s["event"])
        elif age > dt.timedelta(hours=settings.get("review_reminder_hours", 2)) and not s.get("reminded"):
            s["reminded"] = True
            tg.send("⏰ মনে করিয়ে দিচ্ছি: এখনো উত্তর বাকি — " + s["event"], reply_to=s.get("review_msg"))
    held = [s for s in held if s["status"] in ("held", "held_photo")]
    if len(held) >= settings.get("max_pending_reviews", 6):
        return
    for s in sorted((x for x in st["stories"].values() if x["status"] == "needs_review"),
                    key=lambda x: -x["score"]):
        try:
            try:
                prepare(st, s, settings)
                reason = s.get("review_reason", "পর্যালোচনা")
            except Hold as h:
                reason = h.reason
            send_review(st, s, reason)
        except llm.LLMError as e:
            err(st, "review-draft", e)
        break  # one per run


# ----------------------------------------------------------------- main
def run(argv):
    settings = core.conf("settings.json")
    st = core.load_state()
    pagelist = scheduler.pages()
    if not core.env("TELEGRAM_BOT_TOKEN"):
        core.log("TELEGRAM_BOT_TOKEN missing")
    try:
        telegram_bot.handle_updates(st, settings)
    except Exception as e:
        err(st, "telegram", e)
        core.log(traceback.format_exc())
    try:
        process_reviews(st, settings)
    except Exception as e:
        err(st, "reviews", e)

    ctl = st["controls"]
    if ctl["paused"]:
        core.save_state(st)
        return
    # ---- scan
    try:
        last = core.parse_iso(st.get("last_scan"))
        if last is None or core.now() - last >= dt.timedelta(minutes=settings.get("scan_interval_minutes", 20)) or "--scan" in argv:
            st["last_scan"] = core.iso(core.now())
            added = sources.scan(st, settings)
            core.log("scan added", len(added))
            if added:
                n = editor.triage(st, settings, [c for c in added if c in st["candidates"]])
                core.log("stories created", n)
    except Exception as e:
        err(st, "scan", e)
        core.log(traceback.format_exc())
    # ---- expire old stories
    for s in st["stories"].values():
        if s["status"] in ("queued", "approved", "needs_review") and not scheduler.fresh(s, settings):
            s["status"] = "expired"
    # ---- waves: create a new one every 5-20 minutes, then post the due items page by page
    if ctl["dry_run"]:
        tokens = {}
    else:
        tokens = publish.page_tokens([p["id"] for p in pagelist])
    nxt = core.parse_iso(st.get("next_wave_at"))
    if nxt is None or nxt <= core.now():
        if len(st["waves"]) > 12:
            st["next_wave_at"] = core.iso(core.now() + dt.timedelta(minutes=3))
        else:
            story = scheduler.make_wave(st, settings)
            if story:
                core.decide(st, story["id"], "ওয়েভ শুরু", f"{story['event']} → {', '.join(story['planned_pages'])}")
                st["next_wave_at"] = core.iso(core.now() + dt.timedelta(minutes=scheduler.wave_gap_minutes(st, settings)))
            else:
                st["next_wave_at"] = core.iso(core.now() + dt.timedelta(minutes=4))
    due = sorted((w for w in st["waves"] if core.parse_iso(w["at"]) <= core.now()), key=lambda w: w["at"])
    for w in due[:3]:
        story = st["stories"].get(w["sid"])
        page = scheduler.page_by_key(w["page"])
        if st["controls"]["paused"]:
            break
        if not story or not page or story["status"] not in ("queued", "approved") or not scheduler.enabled(st, page):
            st["waves"].remove(w)
            if page:
                scheduler.refund(st, page, w["kind"])
            continue
        try:
            post_to_page(st, settings, story, page, w["kind"], tokens)
            st["waves"].remove(w)
            st["last_global_post"] = core.iso(core.now())
            if not ctl["ramp_start"] and not ctl["dry_run"]:
                ctl["ramp_start"] = core.today_bd()
            core.save_state(st)
        except Skip:
            st["waves"].remove(w)
            scheduler.refund(st, page, w["kind"])
            core.save_state(st)
        except Hold as h:
            scheduler.cancel_story_items(st, story["id"])
            if h.kind == "photo":
                send_photo_request(st, story, h.reason)
            else:
                send_review(st, story, h.reason)
        except llm.LLMError as e:
            err(st, "AI", e)
            alert(st, "llm", "AI সেবা এই মুহূর্তে কাজ করছে না (সীমা শেষ বা ত্রুটি)। কিছুক্ষণ পর নিজে আবার চেষ্টা করবে। /status দেখুন।", 3)
            w["at"] = core.iso(core.now() + dt.timedelta(minutes=10))
            break
        except Exception as e:
            msg = err(st, f"পোস্ট ব্যর্থ ({page['name']})", e)
            core.log(traceback.format_exc())
            if "code 190" in str(e) or "access token" in str(e).lower():
                ctl["paused"] = True
                alert(st, "fbtoken", "ফেসবুকের পেজ-টোকেনের মেয়াদ শেষ বা ভুল। সব পোস্ট থামিয়ে দিয়েছি। FB_PAGES_RAW নতুন করে বানিয়ে GitHub secret বদলান, তারপর /resume দিন।", 6)
                break
            w["tries"] = w.get("tries", 0) + 1
            if w["tries"] >= 3:
                st["waves"].remove(w)
                scheduler.refund(st, page, w["kind"])
                story.setdefault("fail", {})[page["key"]] = 3
                alert(st, "post:" + page["key"], f"পোস্ট ব্যর্থ, এই খবর এই পেজে বাদ — {msg}", 2)
            else:
                w["at"] = core.iso(core.now() + dt.timedelta(minutes=8))
    # a story with nothing left to post is finished
    for s in st["stories"].values():
        if s.get("wave") and s["status"] in ("queued", "approved") and not any(w["sid"] == s["id"] for w in st["waves"]):
            s["status"] = "published"
    core.save_state(st)


def main():
    run(sys.argv[1:])


if __name__ == "__main__":
    main()
