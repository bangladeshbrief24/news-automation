"""Telegram control panel: commands, buttons, approvals, photo replies."""
import re

from . import editorial, core, editor, llm, publish, scheduler, tg

BN = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

HELP = (
    "📋 কমান্ড তালিকা\n"
    "/status — এখনকার অবস্থা\n"
    "/pages — পেজ চালু/বন্ধ (বোতাম)\n"
    "/plan — প্রতি পেজের দৈনিক পরিকল্পনা\n"
    "/set খুলনা 15 12 3 — পেজের দৈনিক সংখ্যা: মোট, আঞ্চলিক, জাতীয় (চাইলে চতুর্থ সংখ্যা ব্যবসা)\n"
    "   উদাহরণ: /set khulna total=20 regional=16 national=4   |   /set main 30   |   /set dhaka reset\n"
    "/rules — শেখানো নিয়মের তালিকা   /rule_off r3 — একটি নিয়ম বাতিল\n"
    "/pause — সব পোস্ট বন্ধ   /resume — আবার চালু\n"
    "/live — সত্যিকারের পোস্ট চালু   /dry — শুধু পরীক্ষা (কিছু পোস্ট হবে না)\n"
    "/scan — এখনই নতুন খবর খোঁজা\n"
    "/nophoto জামুনা — ওই সূত্রের ছবি আর নেওয়া হবে না   /photook জামুনা — আবার নেওয়া হবে\n"
    "/crop npbnews 3 17 — ওই সূত্রের ছবির ওপর ৩% ও নিচ থেকে ১৭% ছেঁটে ফেলা (লোগো-পট্টি সরাতে); ডিফল্টে ফিরতে /crop npbnews reset\n"
    "/word লাশ=মরদেহ — ক্যাপশনে শব্দ বদলের নিয়ম যোগ\n"
    "/notify on|off — প্রতি পোস্টের জানান দেওয়া\n"
    "/approval relaxed|strict — একক সূত্রের খবরেও অনুমতি চাইবে (strict) নাকি নির্ভরযোগ্য সূত্র হলে নিজে দেবে (relaxed)\n"
    "/sources — কোন সূত্র কীভাবে পড়া হচ্ছে\n"
    "/new — নিজের খবর লেখানো (শীঘ্রই)"
)


def _num(s):
    return int(str(s).translate(BN))


def find_page(token):
    token = token.strip().lower()
    alias = {"খুলনা": "khulna", "ঢাকা": "dhaka", "রাজশাহী": "rajshahi", "সিলেট": "sylhet", "বরিশাল": "barisal",
             "চট্টগ্রাম": "chattogram", "মূল": "main", "মেইন": "main", "ব্যবসা": "business", "বিজনেস": "business"}
    token = alias.get(token, token)
    for p in scheduler.pages():
        if p["key"] == token or token in p["name"].lower().replace(" ", ""):
            return p
    return None


def status_text(st, settings):
    c = st["controls"]
    lines = [("⏸ বিরতিতে" if c["paused"] else "▶️ চালু") + " | " + ("🧪 ড্রাই-রান (কিছু পোস্ট হচ্ছে না)" if c["dry_run"] else "🔴 লাইভ")]
    lines.append("সপ্তাহ: " + ("১ম (কম সংখ্যা)" if scheduler.is_week1(st) else "২য় থেকে (পূর্ণ সংখ্যা)"))
    now = core.now()
    hhmm = lambda k: (core.parse_iso(st.get(k)).astimezone(core.TZ).strftime("%H:%M") if core.parse_iso(st.get(k)) else "-")
    lines.append(f"🅰️ মেইন পেজ: শেষ পোস্ট {hhmm('main_last_at')} | পরের পোস্ট ≈ {hhmm('main_next_at')}")
    q = st["regional"]
    cur = q[0] if q else None
    lines.append(f"🅱️ আঞ্চলিক সারি: অপেক্ষমাণ কাজ {len(q)} | পরের আঞ্চলিক পোস্ট ≈ {hhmm('regional_next_at')}")
    if cur:
        lines.append(f"   এখন চলছে: {cur['headline'][:50]} — হয়েছে {len(cur['done'])}, বাকি {len(cur['pending'])}"
                     + (f", ব্যর্থ {len(cur['failed'])}" if cur["failed"] else ""))
    rs = st.get("regional_stats", {})
    lines.append(f"   সম্পূর্ণ {rs.get('done', 0)} | ব্যর্থ {rs.get('failed', 0)} | সময়সীমা-পার {rs.get('expired', 0)}")
    for p in scheduler.pages():
        ps = scheduler.day_state(st, p)
        pl = scheduler.plan(st, p)
        on = "✅" if scheduler.enabled(st, p) else "⛔"
        lines.append(f"{on} {p['name']}: {ps['posted']['total']}/{pl['total']}")
    stories = st["stories"].values()
    cnt = lambda s: sum(1 for x in stories if x["status"] == s)
    lines.append(f"\nঅপেক্ষমাণ খবর: {cnt('queued') + cnt('approved')} | আপনার উত্তরের অপেক্ষায়: {cnt('held') + cnt('held_photo')} | পর্যালোচনা-সারি: {cnt('needs_review')}")
    lines.append("\nAI ব্যবহার (আজ, UTC):")
    for pr in core.conf("providers.json"):
        if not core.env(pr["key_env"]):
            continue
        u = st["usage"].get(pr["name"], {})
        if u.get("day") == now.strftime("%Y-%m-%d"):
            cool = core.parse_iso(u.get("cool_until"))
            cs = f" ⏳বিরতি {cool.astimezone(core.TZ).strftime('%H:%M')} পর্যন্ত" if cool and cool > now else ""
            lines.append(f"• {pr['name']}: {u['req']} রিকোয়েস্ট, {u['tok']//1000}k টোকেন{cs}")
        else:
            lines.append(f"• {pr['name']}: আজ ব্যবহার হয়নি")
    if st["errors"]:
        lines.append("\nশেষ ত্রুটি:\n" + "\n".join("• " + e["m"][:140] for e in st["errors"][-3:]))
    return "\n".join(lines)


def plan_text(st):
    out = ["📅 দৈনিক পরিকল্পনা (মোট | আঞ্চলিক | জাতীয় | ব্যবসা):"]
    for p in scheduler.pages():
        pl = scheduler.plan(st, p)
        f = lambda v: "-" if v is None else str(v)
        out.append(f"{p['key']}: {pl['total']} | {f(pl['regional'])} | {f(pl['national'])} | {f(pl['business'])}  — {p['name']}")
    out.append("\nবদলাতে: /set khulna 15 12 3  (মোট, আঞ্চলিক, জাতীয়)")
    return "\n".join(out)


def pages_keyboard(st):
    rows = []
    for p in scheduler.pages():
        on = scheduler.enabled(st, p)
        rows.append([(("✅ " if on else "⛔ ") + p["name"], "pg:" + p["key"])])
    return rows


def cmd_set(st, args):
    if not args:
        return "ব্যবহার: /set khulna 15 12 3  অথবা /set khulna total=20 regional=16 national=4"
    page = find_page(args[0])
    if not page:
        return "পেজ চিনতে পারিনি। /plan দেখুন (খুলনা, ঢাকা, main, business...)।"
    ov = st["controls"]["plans"].setdefault(page["key"], {})
    rest = args[1:]
    if rest and rest[0].lower() in ("reset", "রিসেট"):
        st["controls"]["plans"].pop(page["key"], None)
        return f"{page['name']}: আগের ডিফল্ট পরিকল্পনায় ফিরেছে।"
    names = ["total", "regional", "national", "business"]
    pos = 0
    try:
        for tok in rest:
            if "=" in tok:
                k, v = tok.split("=", 1)
                k = {"মোট": "total", "আঞ্চলিক": "regional", "জাতীয়": "national", "ব্যবসা": "business"}.get(k, k)
                if k in names:
                    ov[k] = _num(v)
            else:
                if pos < 4:
                    ov[names[pos]] = _num(tok)
                pos += 1
    except Exception:
        return "সংখ্যা বুঝতে পারিনি। উদাহরণ: /set khulna 15 12 3"
    pl = scheduler.plan(st, page)
    return f"{page['name']}: মোট {pl['total']}, আঞ্চলিক {pl['regional']}, জাতীয় {pl['national']}, ব্যবসা {pl['business']}"


def go_live(st):
    st["controls"]["dry_run"] = False
    st["controls"]["ramp_start"] = None
    st["waves"] = []
    st["next_wave_at"] = None
    st["main_next_at"] = None
    st["regional"] = []
    st["regional_next_at"] = None
    for s in st["stories"].values():
        s["dry_pages"] = []
        s["wave"] = False
        s["planned_pages"] = []
        if s["status"] == "published":
            s["status"] = "queued"
    for p in scheduler.pages():
        ps = scheduler.day_state(st, p)
        ps["posted"] = {"total": 0, "regional": 0, "national": 0, "business": 0, "any": 0}


def command(st, settings, text):
    parts = text.strip().split()
    cmd = parts[0].split("@")[0].lower()
    args = parts[1:]
    c = st["controls"]
    if cmd in ("/start", "/help"):
        tg.send(HELP)
    elif cmd == "/status":
        tg.send(status_text(st, settings))
    elif cmd == "/pause":
        c["paused"] = True
        tg.send("⏸ সব পোস্ট বন্ধ। আবার চালু করতে /resume")
    elif cmd == "/resume":
        c["paused"] = False
        tg.send("▶️ আবার চালু।")
    elif cmd == "/dry":
        c["dry_run"] = True
        tg.send("🧪 ড্রাই-রান মোড: কিছুই পোস্ট হবে না, শুধু এখানে দেখাবে।")
    elif cmd == "/live":
        tg.send("⚠️ সত্যিই লাইভ করবেন? এরপর Blogger, Facebook ও Instagram-এ সত্যিকারের পোস্ট যাবে।",
                [[("✅ হ্যাঁ, লাইভ", "live_yes"), ("❌ না", "live_no")]])
    elif cmd == "/pages":
        tg.send("📄 পেজ চালু/বন্ধ করতে নামে চাপুন:", pages_keyboard(st))
    elif cmd == "/rules":
        tg.send(editorial.rules_text(st))
    elif cmd == "/rule_off":
        r = editorial.revoke(st, args[0]) if args else None
        tg.send(f"✅ নিয়ম {r['id']} বাতিল। এই ধরনের খবরে আবার আপনার কাছে জিজ্ঞেস করা হবে।" if r else "এই নম্বরের চালু নিয়ম পাইনি। /rules দেখুন।")
    elif cmd == "/plan":
        tg.send(plan_text(st))
    elif cmd == "/set":
        tg.send(cmd_set(st, args))
    elif cmd == "/scan":
        st["last_scan"] = None
        tg.send("🔎 পরের রানে নতুন খবর খোঁজা হবে।")
    elif cmd == "/approval":
        c["approval_mode"] = "strict" if args and args[0].lower() == "strict" else "relaxed"
        tg.send("অনুমতির নিয়ম: " + c["approval_mode"] + (" (একক সূত্র হলেই জিজ্ঞেস করবে)" if c["approval_mode"] == "strict" else " (নির্ভরযোগ্য সূত্রের সাধারণ খবর নিজে ছাপবে; সংবেদনশীলে সবসময় জিজ্ঞেস করবে)"))
    elif cmd == "/notify":
        c["notify_posts"] = bool(args and args[0].lower() in ("on", "চালু", "yes"))
        tg.send("🔔 প্রতি পোস্টের জানান: " + ("চালু" if c["notify_posts"] else "বন্ধ"))
    elif cmd in ("/nophoto", "/photook"):
        if not args:
            tg.send("সূত্রের নাম লিখুন, যেমন /nophoto jamuna")
            return
        want = args[0].lower()
        src = next((s for s in core.conf("sources.json") if want == s["id"] or want in s["name"].lower()), None)
        if not src:
            tg.send("এই সূত্র চিনতে পারিনি। /sources দেখুন।")
            return
        lst = c["no_photo_sources"]
        if cmd == "/nophoto" and src["id"] not in lst:
            lst.append(src["id"])
        if cmd == "/photook" and src["id"] in lst:
            lst.remove(src["id"])
        tg.send(f"ছবি নেওয়া হবে না এমন সূত্র: {', '.join(lst) or 'কেউ নেই'}")
    elif cmd == "/crop":
        if len(args) < 2:
            tg.send("ব্যবহার: /crop npbnews 3 17  (ওপর% নিচ%, চাইলে বাঁ% ডান%ও)। রিসেট: /crop npbnews reset")
            return
        want = args[0].lower()
        src = next((x for x in core.conf("sources.json") if want == x["id"] or want in x["name"].lower()), None)
        if not src:
            tg.send("এই সূত্র চিনতে পারিনি। /sources দেখুন।")
            return
        if args[1].lower() in ("reset", "রিসেট"):
            c["photo_crops"].pop(src["id"], None)
            tg.send("ডিফল্ট ছাঁটাইয়ে ফিরেছে।")
            return
        try:
            v = [min(40, max(0, _num(x))) / 100 for x in args[1:5]]
        except Exception:
            tg.send("সংখ্যা বুঝতে পারিনি। উদাহরণ: /crop npbnews 3 17")
            return
        names = ["top", "bottom", "left", "right"]
        c["photo_crops"][src["id"]] = {names[i]: v[i] for i in range(len(v))}
        tg.send(f"✅ {src['name']}-এর ছবি থেকে ছাঁটা হবে: " + ", ".join(f"{n} {int(x*100)}%" for n, x in c["photo_crops"][src["id"]].items()))
    elif cmd == "/word":
        m = re.match(r"/word\s+(.+?)=(.+)", text.strip(), re.S)
        if not m:
            tg.send("ব্যবহার: /word লাশ=মরদেহ")
            return
        c["word_replace_extra"][m.group(1).strip()] = m.group(2).strip()
        tg.send("✅ নিয়ম যোগ হয়েছে। এখন: " + ", ".join(f"{a}→{b}" for a, b in c["word_replace_extra"].items()))
    elif cmd == "/sources":
        fs = st.get("source_feeds", {})
        lines = []
        for s in core.conf("sources.json"):
            m = fs.get(s["id"])
            lines.append(f"• {s['name']}: " + ("RSS ✅" if isinstance(m, str) else ("হোমপেজ থেকে" if m else "এখনো পরীক্ষা হয়নি")))
        tg.send("\n".join(lines))
    elif cmd == "/new":
        tg.send("✍️ নিজের লেখা খবর বানানোর সুবিধা পরের ধাপে যোগ হচ্ছে।")
    else:
        tg.send("কমান্ডটি চিনিনি। /help দেখুন।")


def handle_edit(st, settings, text):
    from . import run as R
    sid = st["awaiting_edit"]
    st["awaiting_edit"] = None
    story = st["stories"].get(sid)
    if not story or not story.get("draft"):
        tg.send("সম্পাদনার জন্য খসড়া খুঁজে পাইনি।")
        return
    old = story["draft"]["headline"]
    try:
        story["draft"] = editor.revise(st, story, story["draft"], text)
    except llm.LLMError as e:
        tg.send("AI এখন সাড়া দিচ্ছে না, একটু পরে আবার ✏️ চাপুন।")
        st["awaiting_edit"] = sid
        return
    new = story["draft"]["headline"]
    if new != old:
        core.remember(f'সম্পাদক শিরোনাম বদলেছেন: "{old}" → "{new}"')
    story["labels"] = editor.build_labels(story, story["draft"])
    R.send_review(st, story, "আপনার সম্পাদনার পর নতুন খসড়া")


def handle_photo(st, settings, msg, info):
    story = st["stories"].get(info["sid"])
    if not story:
        return
    fid = None
    if msg.get("photo"):
        fid = msg["photo"][-1]["file_id"]
    elif msg.get("document"):
        fid = msg["document"]["file_id"]
    data = tg.download(fid) if fid else None
    if not data:
        tg.send("ছবিটা নামাতে পারিনি (২০MB-র বেশি হলে ছোট করে পাঠান)।")
        return
    try:
        story["photo_override_url"] = publish.cloud_upload(data, "owner")
    except Exception as e:
        tg.send("ছবি রাখা গেল না: " + str(e)[:100])
        return
    cap = (msg.get("caption") or "").strip()
    if cap and story.get("draft"):
        story["draft"]["headline"] = cap
        core.remember(f'ছবির সঙ্গে সম্পাদক নতুন শিরোনাম দিয়েছেন: "{cap}"')
    story["status"] = "approved" if story.get("review_reason") else "queued"
    tg.send("✅ ছবি পেয়েছি, পরের রানে পোস্ট হবে।")


def callback(st, settings, cq):
    from . import run as R
    data = cq.get("data", "")
    mid = cq["message"]["message_id"]
    tg.answer(cq["id"], "পেয়েছি")
    if data == "live_yes":
        go_live(st)
        tg.edit_text(mid, "🔴 লাইভ চালু। এখন থেকে সত্যিকারের পোস্ট যাবে। বন্ধ করতে /pause বা /dry")
        return
    if data == "live_no":
        tg.edit_text(mid, "ঠিক আছে, ড্রাই-রানেই থাকছে।")
        return
    if data.startswith("pg:"):
        p = scheduler.page_by_key(data[3:])
        if p:
            pe = st["controls"]["pages_enabled"]
            pe[p["key"]] = not pe.get(p["key"], True)
        tg.edit_text(mid, "📄 পেজ চালু/বন্ধ করতে নামে চাপুন:", pages_keyboard(st))
        return
    kind, _, sid = data.partition(":")
    story = st["stories"].get(sid)
    if not story:
        tg.edit_text(mid, "এই খবরটি আর নেই (মেয়াদ শেষ হয়েছে)।")
        return
    if kind in ("okr", "nor"):
        reason = story.get("review_reason") or story.get("hold_reason") or ""
        if kind == "okr" and not story.get("draft"):
            tg.edit_text(mid, "খসড়া নেই, পোস্ট করা গেল না।")
            return
        rule = editorial.make_rule(st, story, "approve" if kind == "okr" else "reject", reason)
        editorial.record(st, story, "approve" if kind == "okr" else "reject", reason)
        if kind == "okr":
            story["status"] = "approved"
            story["labels"] = story.get("labels") or editor.build_labels(story, story["draft"])
        else:
            story["status"] = "dropped"
        core.decide(st, sid, "অনুমোদন+নিয়ম" if kind == "okr" else "বাতিল+নিয়ম", rule["id"] if rule else "নিয়ম হয়নি")
        txt = ("✅ অনুমোদিত" if kind == "okr" else "❌ বাতিল") + ": " + story["event"]
        txt += (f"\n📚 নিয়ম {rule['id']} তৈরি (শুধু একই ধরন/বিভাগ/এলাকার অনুরূপ খবরে, ৩০ দিন)। বাতিল: /rule_off {rule['id']}"
                if rule else "\nℹ️ এই ধরনের কারণে নিয়ম বানানো যায় না, শুধু এই খবরের সিদ্ধান্ত রাখা হলো।")
        tg.edit_text(mid, txt)
        return
    if kind == "ok":
        if not story.get("draft"):
            tg.edit_text(mid, "খসড়া নেই, পোস্ট করা গেল না।")
            return
        story["status"] = "approved"
        story["labels"] = story.get("labels") or editor.build_labels(story, story["draft"])
        tg.edit_text(mid, "✅ অনুমোদিত — পরের রানে পোস্ট হবে:\n" + story["draft"]["headline"])
        core.decide(st, sid, "অনুমোদন", "সম্পাদক")
        editorial.record(st, story, "approve")
        core.remember(f"অনুমোদিত ({story['category']}, {story.get('review_reason') or story.get('hold_reason', '')[:60]})")
    elif kind == "no":
        story["status"] = "dropped"
        tg.edit_text(mid, "❌ বাতিল: " + story["event"])
        core.decide(st, sid, "বাতিল", "সম্পাদক")
        editorial.record(st, story, "reject")
        core.remember(f"বাতিল ({story['category']}, {story.get('review_reason') or story.get('hold_reason', '')[:60]}): {story['event'][:60]}")
    elif kind == "ed":
        st["awaiting_edit"] = sid
        tg.send("✏️ কী বদলাতে চান? এই মেসেজের পরের মেসেজে লিখুন। যেমন:\n• শিরোনাম বদলে ... করুন\n• ৩য় অনুচ্ছেদ বাদ দিন\n• আরও ছোট করুন")


def handle_updates(st, settings):
    owner = str(tg.chat_id())
    ups = tg.updates(st["tg_offset"])
    for u in ups:
        st["tg_offset"] = u["update_id"] + 1
        try:
            if "callback_query" in u:
                cq = u["callback_query"]
                if str(cq["message"]["chat"]["id"]) != owner:
                    continue
                callback(st, settings, cq)
                continue
            msg = u.get("message")
            if not msg or str(msg["chat"]["id"]) != owner:
                continue
            reply = (msg.get("reply_to_message") or {}).get("message_id")
            info = st["pending_msgs"].get(str(reply)) if reply else None
            if (msg.get("photo") or msg.get("document")) and info and info["type"] == "photo":
                handle_photo(st, settings, msg, info)
                continue
            text = (msg.get("text") or "").strip()
            if text.startswith("/"):
                command(st, settings, text)
            elif text and st.get("awaiting_edit"):
                handle_edit(st, settings, text)
            elif text:
                tg.send("বুঝতে পারিনি। /help দেখুন।")
        except Exception as e:
            core.log("update handling error", e)
            tg.send("⚠️ একটি নির্দেশ প্রক্রিয়া করতে গিয়ে ত্রুটি: " + str(e)[:120])
