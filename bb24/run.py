"""One run of the newsroom: Telegram -> scan -> review queue -> post at most one item."""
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
def pick_photo(st, story):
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
    head = editor.apply_word_replace(draft["headline"], st)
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


def post_to_page(st, settings, story, page, kind, tokens):
    dry = st["controls"]["dry_run"]
    prepare(st, story, settings)
    photo, psrc = pick_photo(st, story)
    card = build_card(st, settings, story, photo)
    d = story["draft"]
    caption = make_caption(st, settings, page, d)
    if dry:
        note = (f"🧪 ড্রাই-রান (কিছু পোস্ট হয়নি)\nপেজ: {page['name']}  |  ধরন: {kind}\n"
                f"ছবির সূত্র: {psrc['name']}\nলেবেল: {', '.join(story.get('labels', []))}\n\n{caption}")
        tg.send_photo(card, note)
        story.setdefault("dry_pages", []).append(page["key"])
        scheduler.count_post(st, page, kind)
        core.decide(st, story["id"], "ড্রাই-রান", f"{page['name']} ({kind})")
        return True
    # ---- live
    token = tokens.get(page["id"])
    if not token:
        raise RuntimeError(f"{page['name']}: পেজ টোকেন পাওয়া যায়নি (FB_PAGES_RAW)")
    if not story.get("blog"):
        blog_photo = publish.cloud_upload(photo, "photo")
        content = publish.blog_html(d["headline"], d["paragraphs"], blog_photo,
                                    [s["name"] for s in story["sources"]], settings.get("blog_source_line", True))
        story["blog"] = publish.blogger_post(d["headline"], content, story["labels"])
        core.save_state(st)
    if not story.get("card_url"):
        story["card_url"] = publish.cloud_upload(card, "card")
    post_id = publish.fb_photo(page["id"], token, story["card_url"], caption)
    story.setdefault("posted_pages", []).append(page["key"])
    scheduler.count_post(st, page, kind)
    core.save_state(st)
    try:
        publish.fb_comment(post_id, token, "বিস্তারিত পড়ুন 👉 " + story["blog"])
    except Exception as e:
        err(st, f"কমেন্ট ব্যর্থ ({page['name']})", e)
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
        tg.send(f"✅ {page['name']}\n{d['headline']}\n{story['blog']}")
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
        if s["status"] in ("queued", "approved", "needs_review") and not scheduler._fresh(s, settings):
            s["status"] = "expired"
    # ---- post at most one item
    tokens = {} if ctl["dry_run"] else publish.page_tokens([p["id"] for p in pagelist])
    for page in scheduler.due_pages(st, settings):
        story, kind = scheduler.pick_story(st, settings, page)
        if not story:
            ps = scheduler.day_state(st, page)
            ps["next_at"] = core.iso(core.now() + dt.timedelta(minutes=12))
            continue
        try:
            post_to_page(st, settings, story, page, kind, tokens)
            scheduler.schedule_next(st, page, settings)
            st["last_global_post"] = core.iso(core.now())
            if not ctl["ramp_start"] and not ctl["dry_run"]:
                ctl["ramp_start"] = core.today_bd()
            break
        except Hold as h:
            if h.kind == "photo":
                send_photo_request(st, story, h.reason)
            else:
                send_review(st, story, h.reason)
            continue  # posting never stops: try the next page/story in the same run
        except llm.LLMError as e:
            err(st, "AI", e)
            alert(st, "llm", "AI সেবা এই মুহূর্তে কাজ করছে না (সীমা শেষ বা ত্রুটি)। কিছুক্ষণ পর নিজে আবার চেষ্টা করবে। /status দেখুন।", 3)
            ps = scheduler.day_state(st, page)
            ps["next_at"] = core.iso(core.now() + dt.timedelta(minutes=15))
            break
        except Exception as e:
            msg = err(st, f"পোস্ট ব্যর্থ ({page['name']})", e)
            core.log(traceback.format_exc())
            story.setdefault("fail", {})
            story["fail"][page["key"]] = story["fail"].get(page["key"], 0) + 1
            alert(st, "post:" + page["key"], f"পোস্ট ব্যর্থ — {msg}", 2)
            ps = scheduler.day_state(st, page)
            ps["next_at"] = core.iso(core.now() + dt.timedelta(minutes=10))
            break
    core.save_state(st)


def main():
    run(sys.argv[1:])


if __name__ == "__main__":
    main()
