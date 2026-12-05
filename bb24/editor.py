"""The 'newsroom brain': triage (editor), write (reporter), check (strict sub-editor)."""
import json
import re

from . import core, editorial, events, llm, sources

DIVISIONS = ["খুলনা বিভাগ", "ঢাকা বিভাগ", "চট্টগ্রাম বিভাগ", "রাজশাহী বিভাগ", "বরিশাল বিভাগ",
             "সিলেট বিভাগ", "রংপুর বিভাগ", "ময়মনসিংহ বিভাগ"]
REGIONS = DIVISIONS + ["জাতীয়", "আন্তর্জাতিক"]
TOPICS = ["জাতীয়", "আন্তর্জাতিক", "রাজনীতি", "খেলাধুলা", "বিনোদন", "প্রযুক্তি", "বাংলাদেশ"]
CATEGORIES = ["রাজনীতি", "অর্থনীতি", "অপরাধ-আদালত", "দুর্ঘটনা", "খেলাধুলা", "বিনোদন", "প্রযুক্তি", "স্বাস্থ্য",
              "শিক্ষা", "আঞ্চলিক", "আন্তর্জাতিক", "অন্যান্য"]

POLICY = core.read_text(core.CONF + "/policy_short.md")


def _system(extra=""):
    mem = core.memory_tail()
    s = POLICY
    if mem:
        s += "\n\nসম্পাদকের শেখানো পাঠ (এগুলো মেনে চলো):\n" + mem
    return s + ("\n\n" + extra if extra else "")


# ---------------------------------------------------------------- triage
def triage(st, settings, cids):
    """Group candidate headlines into events and judge them. Creates/updates stories."""
    if not cids:
        return 0
    created = 0
    fact = sources.factcheck_titles(st, limit=12)
    published = [s["event"] for s in st["stories"].values() if s.get("status") in ("published", "queued", "held", "approved")][-15:]
    kept = []
    for cid in cids:  # free local pass first: a headline of an event we already know costs no AI tokens
        c = st["candidates"].get(cid)
        if not c:
            continue
        verdict, eid, sim = events.match(st, c["title"], c.get("hint_region") or "জাতীয়")
        if verdict == "duplicate":
            events.attach(st, eid, [c["url"]])
            st["candidates"].pop(cid, None)
            core.log("pre-dedupe", c["title"][:50], round(sim, 2))
        else:
            kept.append(cid)
    cids = kept
    for i in range(0, len(cids), 25):
        batch = cids[i:i + 25]
        lines = []
        for n, cid in enumerate(batch, 1):
            c = st["candidates"][cid]
            hint = f" [এলাকা-ইঙ্গিত: {c['hint_region']}]" if c.get("hint_region") else ""
            lines.append(f"{n}|{c['source_name']}|{c['title']}{hint}")
        user = (
            "নিচে বিভিন্ন পোর্টালের নতুন শিরোনাম (নম্বর|পোর্টাল|শিরোনাম)। একই ঘটনার শিরোনাম একসঙ্গে গ্রুপ করো।\n"
            + "\n".join(lines)
            + "\n\nফ্যাক্ট-চেক সাইটের সাম্প্রতিক শিরোনাম (এগুলো গুজব/যাচাইকৃত বিষয়):\n" + "\n".join(fact)
            + "\n\nইতিমধ্যে প্রকাশিত/অপেক্ষমাণ ঘটনা:\n" + "\n".join(published)
            + "\n\nপ্রতিটি গ্রুপের জন্য JSON দাও। শুধু JSON, অন্য কিছু নয়:\n"
            '{"groups":[{"ids":[নম্বর,...],"event":"ঘটনার এক লাইন","region":"' + "|".join(REGIONS)
            + '","category":"' + "|".join(CATEGORIES) + '","business":true/false,"score":1-10,'
            '"routine":true/false,"sensitive":true/false,"sensitive_reason":"","rumor":true/false,'
            '"dup_published":true/false,"skip":true/false,"skip_reason":""}]}\n'
            "নিয়ম: score = সময়োপযোগিতা, প্রভাব, খুলনার প্রতি নৈকট্য ও পরিচিত ব্যক্তি/প্রতিষ্ঠান মিলিয়ে ১-১০ (ছোট/বিজ্ঞাপনী/প্রচারমূলক হলে ৩-এর নিচে)। "
            "region = ঘটনা কোথায় ঘটেছে (ঢাকা শহর ও আশপাশ=ঢাকা বিভাগ; সারা দেশের বিষয়=জাতীয়; বিদেশ=আন্তর্জাতিক)। "
            "business=true শুধু ব্যবসা-অর্থনীতি-বাজার-ব্যাংক-শিল্প বিষয়ে। routine=true মানে ঝুঁকিহীন নিয়মিত খবর (খেলার ফল, বিনোদন, প্রযুক্তি, অনুষ্ঠান, ত্রাণ-বিতরণ, ভর্তি/পরীক্ষা বিজ্ঞপ্তি, আবহাওয়া)। "
            "sensitive আটকে রাখার তালিকা নীতিমালার ৮ নম্বরে। ফ্যাক্ট-চেকে গুজব বলা হলে rumor=true। "
            "পুরোনো, বিজ্ঞাপন, ভিডিও-গ্যালারি, রাশিফল, প্রচারমূলক হলে skip=true।"
        )
        try:
            res = llm.ask(st, "triage", _system(), user, max_tokens=1600)
        except llm.LLMError as e:
            core.log("triage failed:", e)
            break
        for g in res.get("groups", []):
            try:
                ids = [batch[int(n) - 1] for n in g.get("ids", []) if 0 < int(n) <= len(batch)]
            except Exception:
                continue
            if not ids:
                continue
            cands = [st["candidates"][c] for c in ids]
            srcs = {}
            for c in cands:
                srcs.setdefault(c["source"], {"id": c["source"], "name": c["source_name"], "url": c["url"],
                                              "title": c["title"], "image": c.get("image"),
                                              "kind": c.get("kind", "news")})
            sid = core.sid_of("|".join(sorted(c["url"] for c in cands)))
            region = g.get("region") if g.get("region") in REGIONS else (cands[0].get("hint_region") or "জাতীয়")
            category = g.get("category") if g.get("category") in CATEGORIES else "অন্যান্য"
            try:
                score = int(g.get("score", 5))
            except Exception:
                score = 5
            story = {"id": sid, "event": str(g.get("event", cands[0]["title"]))[:200], "region": region,
                     "category": category, "business": bool(g.get("business")) or all(
                         s["kind"] == "business" for s in srcs.values()),
                     "score": max(1, min(10, score)), "routine": bool(g.get("routine")),
                     "sensitive": bool(g.get("sensitive")), "sensitive_reason": str(g.get("sensitive_reason", ""))[:160],
                     "sources": list(srcs.values()), "created": core.iso(core.now()), "status": "queued",
                     "posted_pages": [], "blog": None}
            story["n_sources"] = len(story["sources"])
            verdict, eid, esim = events.match(st, story["event"], region)
            if verdict == "duplicate":
                events.attach(st, eid, [x["url"] for x in story["sources"]])
                story["status"] = "dropped"
                core.decide(st, sid, "বাদ", f"একই ঘটনা আগেই আছে (ঘটনা {eid}, মিল {esim:.2f}): {story['event']}")
                if sid not in st["stories"]:
                    st["stories"][sid] = story
                published.append(story["event"])
                continue
            if verdict in ("update", "related"):
                story["event_ref"] = eid
                story["event_link"] = verdict
                core.decide(st, sid, "ঘটনা-মিল", f"{verdict} (ঘটনা {eid}, মিল {esim:.2f}): {story['event']}")
            if g.get("skip") or g.get("rumor") or g.get("dup_published"):
                why = "গুজব (ফ্যাক্ট-চেক)" if g.get("rumor") else ("আগেই প্রকাশিত" if g.get("dup_published") else g.get("skip_reason", "বাদ"))
                story["status"] = "dropped"
                core.decide(st, sid, "বাদ", why)
            elif story["score"] < settings.get("min_score_to_post", 4):
                story["status"] = "dropped"
                core.decide(st, sid, "বাদ", f"স্কোর কম ({story['score']}): {story['event']}")
            else:
                trusted = all(
                    any(x["id"] == s["id"] and x.get("trusted") for x in core.conf("sources.json"))
                    for s in story["sources"])
                relaxed = st["controls"].get("approval_mode", "relaxed") == "relaxed"
                single_ok = trusted and (story["routine"] or relaxed)
                if story["sensitive"]:
                    story["review_reason"] = "সংবেদনশীল: " + story["sensitive_reason"]
                    story["status"] = "needs_review"
                elif story["n_sources"] < 2 and not single_ok:
                    story["review_reason"] = "একটিমাত্র সূত্র"
                    story["status"] = "needs_review"
                if story["status"] == "needs_review":
                    rule = editorial.applicable_rule(st, story, editorial.reason_kind(story["review_reason"]))
                    if rule:
                        rule["uses"] += 1
                        story["rule_applied"] = rule["id"]
                        story["status"] = "queued" if rule["decision"] == "approve" else "dropped"
                        core.decide(st, sid, "নিয়ম প্রয়োগ", f"{rule['id']} ({rule['decision']}): {story['event']}")
                        tg_note = ("🔁 আগের নির্দেশ অনুযায়ী " + ("অনুমোদন" if rule["decision"] == "approve" else "বাদ")
                                   + f" (নিয়ম {rule['id']}): {story['event'][:80]} — বাতিল: /rule_off {rule['id']}")
                        try:
                            from . import tg
                            tg.send(tg_note)
                        except Exception:
                            pass
                core.decide(st, sid, story["status"], f"{story['event']} | সূত্র {story['n_sources']} | স্কোর {story['score']}")
            if sid not in st["stories"]:
                st["stories"][sid] = story
                created += 1
                if story["status"] != "dropped":
                    events.register(st, story, [x["url"] for x in story["sources"]])
            published.append(story["event"])
        for cid in batch:
            st["candidates"].pop(cid, None)
    return created


# ---------------------------------------------------------------- write
def _valid_tag(t):
    t = re.sub(r"[^\w#ঀ-৿]", "", str(t).replace(" ", ""))
    if not t:
        return None
    if not t.startswith("#"):
        t = "#" + t
    return t if 3 <= len(t) <= 30 else None


def gather_texts(story, n=2):
    texts = []
    for s in story["sources"][:n]:
        try:
            a = sources.fetch_article(s["url"])
        except Exception as e:
            core.log("article fetch failed", s["url"], e)
            continue
        if len(a["text"]) < 120:
            continue
        s["image"] = a.get("image") or s.get("image")
        texts.append({"source": s["name"], "title": a["title"] or s["title"], "text": a["text"][:2200]})
    return texts


def write(st, story, texts, instruction=None):
    src = "\n\n".join(f"### সূত্র: {t['source']}\nশিরোনাম: {t['title']}\n{t['text']}" for t in texts)
    user = (
        f"ঘটনা: {story['event']}\nএলাকা: {story['region']}\n\n{src}\n\n"
        + (f"সম্পাদকের বিশেষ নির্দেশ: {instruction}\n\n" if instruction else "")
        + "উপরের সূত্র থেকে নিজের ভাষায় নতুন করে সংবাদ লেখো। শুধু JSON দাও:\n"
        '{"headline":"৭-১১ শব্দের পূর্ণাঙ্গ সংবাদ-শিরোনাম (শিরোনাম-নীতিমালা মেনে)","highlights":["শিরোনাম থেকে হুবহু ২-৩টি অংশ: ১) স্থান বা মূল বিষয় (১ শব্দ), ২) মূল ঘটনা/ফল/সংখ্যা (১-৩ শব্দ); শিরোনামের অর্ধেকের বেশি নয়"],'
        '"paragraphs":["৭-১১টি অনুচ্ছেদ, প্রতিটি ২-৪ বাক্য; সূত্রের সব তথ্য নিয়ে মোট ২৫০-৪৫০ শব্দ (সূত্র ছোট হলে সূত্রে যতটুকু আছে ততটুকুই)"],'
        '"topic_labels":["' + "|".join(TOPICS) + ' থেকে ১-৩টি"],'
        '"hashtags":["ঘটনার সঙ্গে মেলে এমন ২টি হ্যাশট্যাগ (স্থান/প্রতিষ্ঠান/বিষয়), স্পেস ছাড়া"],'
        '"added_facts":["সূত্রে নেই অথচ লেখায় এসেছে এমন কিছু থাকলে এখানে, নইলে খালি"],'
        '"unclear":["সূত্রগুলোর মধ্যে অমিল বা অস্পষ্ট তথ্য, নইলে খালি"],'
        '"image_has_logo_risk":false}\n'
        "সূত্রগুলোর বাক্য হুবহু নেবে না। সূত্রের সঙ্গে সংখ্যা, নাম, স্থান, সময় মিলিয়ে নিও। "
        "সূত্রে যা নেই তা লিখলে added_facts-এ অবশ্যই জানাবে। "
        "শিরোনাম অবশ্যই ছাপা পত্রিকার মতো ব্যাকরণসম্মত পূর্ণাঙ্গ হবে (নিচের নীতিমালা দেখো), কথ্য বা ভাঙা বাক্য নয়। "
        "সংবাদ লিখবে দৈনিক পত্রিকার মতো উল্টো পিরামিডে: ১ম অনুচ্ছেদে সবচেয়ে গুরুত্বপূর্ণ তথ্য (কী, কোথায়, কখন, কে, কেন), "
        "তারপর বিস্তারিত বিবরণ, প্রত্যক্ষদর্শী/কর্মকর্তার বক্তব্য (সূত্রে যা আছে ও কার বক্তব্য উল্লেখসহ), পটভূমি, সর্বশেষ অবস্থা বা পরবর্তী পদক্ষেপ। "
        "প্রতিটি সংখ্যা, নাম, পদবি, স্থান, সময় সূত্রের সঙ্গে হুবহু মিলবে। কোনো তথ্য নিজে যোগ করবে না, শুধু সূত্রের তথ্য সুন্দর করে সাজাবে।"
    )
    res = llm.ask(st, "write", _system(), user, max_tokens=2600, temperature=0.4)
    paras = [core.strip_tags(p) for p in res.get("paragraphs", []) if core.strip_tags(p)]
    if not res.get("headline") or not paras:
        raise llm.LLMError("write: empty draft")
    return {
        "headline": core.clean_text(core.strip_tags(res["headline"])).strip(" .।"),
        "highlights": [core.clean_text(h) for h in res.get("highlights", []) if isinstance(h, str)][:3],
        "paragraphs": [core.clean_text(p) for p in paras],
        "topic_labels": [t for t in res.get("topic_labels", []) if t in TOPICS][:3],
        "hashtags": [x for x in (_valid_tag(t) for t in res.get("hashtags", [])) if x][:2],
        "added_facts": [a for a in res.get("added_facts", []) if a],
        "unclear": [a for a in res.get("unclear", []) if a],
    }


def check(st, draft, texts):
    """Strict sub-editor: compare draft with sources. Returns (ok, issues)."""
    src = "\n\n".join(f"### {t['source']}\n{t['text'][:1800]}" for t in texts)
    user = (
        "তুমি কড়া সাব-এডিটর। সূত্র ও খসড়া মিলিয়ে দেখো।\n\nসূত্র:\n" + src
        + "\n\nখসড়া শিরোনাম: " + draft["headline"] + "\nখসড়া:\n" + "\n".join(draft["paragraphs"])
        + "\n\nশুধু JSON: {\"pass\":true/false,\"issues\":[\"সমস্যা\"]}\n"
        "pass=false হবে যদি: খসড়ায় এমন তথ্য/নাম/সংখ্যা/সময়/স্থান থাকে যা সূত্রে নেই বা সূত্রের সঙ্গে মেলে না; "
        "অভিযোগকে নিশ্চিত তথ্য বলা হয়; শিরোনাম লেখার সঙ্গে না মিললে; শিরোনাম ভাঙা, অসম্পূর্ণ, ব্যাকরণ-ভুল বা অস্বাভাবিক হলে (যেমন 'দগ্ধ দুই নারী মারা'; ঠিক রূপ: 'দগ্ধ দুই নারীর মৃত্যু'); সূত্রের বাক্য প্রায় হুবহু কপি; "
        "ভুক্তভোগীর পরিচয় প্রকাশ। ছোটখাটো শব্দ-পছন্দ নিয়ে আপত্তি নয়।"
    )
    res = llm.ask(st, "check", _system(), user, max_tokens=900, temperature=0.1)
    return bool(res.get("pass")), [str(i) for i in res.get("issues", [])][:5]


def revise(st, story, draft, instruction):
    """Apply the owner's edit instruction (or fix issues) to an existing draft."""
    user = (
        "বর্তমান খসড়া:\nশিরোনাম: " + draft["headline"] + "\n" + "\n".join(draft["paragraphs"])
        + "\n\nনির্দেশ: " + instruction
        + "\n\nনির্দেশ অনুযায়ী বদলাও, কিন্তু নতুন কোনো তথ্য যোগ করবে না। শুধু JSON (আগের কাঠামোয়): "
        '{"headline":"","highlights":[],"paragraphs":[],"hashtags":[]}'
    )
    res = llm.ask(st, "write", _system(), user, max_tokens=2600, temperature=0.2)
    new = dict(draft)
    if res.get("headline"):
        new["headline"] = core.clean_text(core.strip_tags(res["headline"])).strip(" .।")
    if res.get("paragraphs"):
        new["paragraphs"] = [core.clean_text(core.strip_tags(p)) for p in res["paragraphs"] if core.strip_tags(p)]
    if res.get("highlights"):
        new["highlights"] = [core.clean_text(h) for h in res["highlights"] if isinstance(h, str)][:3]
    tags = [x for x in (_valid_tag(t) for t in res.get("hashtags", [])) if x][:2]
    if tags:
        new["hashtags"] = tags
    return new


def build_labels(story, draft):
    labels = ["সর্বশেষ", "আজকের খবর"]
    labels += draft.get("topic_labels", [])
    if story["region"] in DIVISIONS:
        labels.append(story["region"])
    labels.append("আন্তর্জাতিক" if story["region"] == "আন্তর্জাতিক" else "বাংলাদেশ")
    if story["score"] >= 8:
        labels.append("শিরোনাম")
    out = []
    for l in labels:
        if l not in out:
            out.append(l)
    return out


def apply_word_replace(text, st):
    rep = dict(core.conf("word_replace.json"))
    rep.update(st["controls"].get("word_replace_extra", {}))
    for a, b in rep.items():
        if a.startswith("_"):
            continue
        text = text.replace(a, b)
    return text


# ---------------------------------------------------------------- programmatic validation (no AI)
_BN_DIG = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_NUM_WORDS = {"এক": "1", "একজন": "1", "দুই": "2", "দুজন": "2", "তিন": "3", "তিনজন": "3", "চার": "4", "পাঁচ": "5",
              "ছয়": "6", "সাত": "7", "আট": "8", "নয়": "9", "দশ": "10", "এগারো": "11", "বারো": "12", "তেরো": "13",
              "চৌদ্দ": "14", "পনেরো": "15", "ষোলো": "16", "সতেরো": "17", "আঠারো": "18", "উনিশ": "19", "বিশ": "20",
              "ত্রিশ": "30", "চল্লিশ": "40", "পঞ্চাশ": "50", "একশ": "100", "শত": "100", "হাজার": "1000", "লাখ": "100000"}


def _numbers(text):
    t = (text or "").translate(_BN_DIG)
    nums = set(n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", t))
    for w, d in _NUM_WORDS.items():
        if w in (text or ""):
            nums.add(d)
    return nums


def _norm_q(t):
    return re.sub(r"[\s\u200c\u200d]+", " ", core.clean_text(t or "")).strip()


def validate_draft(draft, texts):
    """Deterministic checks on top of the AI sub-editor. Returns a list of problems (empty = fine)."""
    problems = []
    src_all = " ".join(t["title"] + " " + t["text"] for t in texts)
    src_nums = _numbers(src_all)
    head = draft["headline"]
    n_words = len(head.split())
    if n_words < 4 or n_words > 14:
        problems.append(f"শিরোনাম {n_words} শব্দের (৪-১৪ হওয়া উচিত)")
    if re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", head) or "?" in head or "!" in head:
        problems.append("শিরোনামে ইমোজি/প্রশ্নবোধক/বিস্ময়চিহ্ন")
    body = head + " " + " ".join(draft["paragraphs"])
    extra = sorted(n for n in _numbers(body) - src_nums if not (len(n) == 4 and n.startswith(("20", "19"))))
    digits_in_draft = set(re.findall(r"\d[\d,]*", body.translate(_BN_DIG)))
    extra = [n for n in extra if n in {d.replace(",", "") for d in digits_in_draft}]
    if extra:
        problems.append("সূত্রে নেই এমন সংখ্যা: " + ", ".join(extra[:5]))
    srcq = _norm_q(src_all)
    for q in re.findall(r"[“\"‘]([^”\"’]{12,200})[”\"’]", " ".join(draft["paragraphs"])):
        if _norm_q(q) not in srcq:
            problems.append("সূত্রে হুবহু নেই এমন উদ্ধৃতি: " + q[:50])
            break
    return problems


HEAD_EXAMPLES = (
    "গাইবান্ধায় পৌঁছেছেন প্রধানমন্ত্রী তারেক রহমান\n"
    "ঢাকায় সিলিন্ডার বিস্ফোরণে দগ্ধ দুই নারীর মৃত্যু\n"
    "রূপসার নৈহাটিতে মধ্যরাতে যুবককে গুলি করে হত্যা\n"
    "রাজবাড়ীতে এক স্কুলে ৩২ জন পরীক্ষা দিয়ে পাস মাত্র ১ জন\n"
    "যশোরে ট্রাকের ধাক্কায় মোটরসাইকেল আরোহী নিহত\n"
    "খুলনায় নদীতে ডুবে দুই শিশুর মৃত্যু\n"
    "সাতক্ষীরায় ১০ কেজি গাঁজাসহ দুজন গ্রেপ্তার\n"
    "পার্বত্য চট্টগ্রাম শান্তিচুক্তি নিয়ে বৈঠকে বসছে সরকার\n"
    "ডলারের দাম কমেছে, রিজার্ভ বেড়েছে\n"
    "সিলেটে বন্যায় পানিবন্দী ৫০ হাজার মানুষ"
)


def polish_headline(st, draft, texts):
    """Second, small pass by the strongest model only: fix word order/grammar so the headline reads like a
    printed newspaper headline, and pick the yellow words. Never changes facts."""
    user = (
        "বর্তমান শিরোনাম: " + draft["headline"] + "\n\nসংবাদের শুরু:\n" + "\n".join(draft["paragraphs"][:2])[:700]
        + "\n\nভালো বাংলা সংবাদ-শিরোনামের উদাহরণ:\n" + HEAD_EXAMPLES
        + "\n\nকাজ: শিরোনামটি যাচাই করো। শব্দগঠন, ক্রম, বিভক্তি (-য়, -ে, -র) ও ক্রিয়ার রূপ ঠিক আছে কি না দেখো। "
        "ঠিক থাকলে অপরিবর্তিত রাখো; ভুল বা অস্বাভাবিক হলে সংবাদের তথ্য না বদলে ৭-১১ শব্দে স্বাভাবিক পত্রিকার ভাষায় নতুন করে লেখো। "
        "highlights: শিরোনাম থেকে হুবহু ২টি অংশ (১. স্থান/মূল বিষয় ১ শব্দ, ২. মূল ঘটনা/সংখ্যা ১-৩ শব্দ)। শুধু JSON: "
        '{"headline":"","highlights":["",""],"was_ok":true}'
    )
    try:
        res = llm.ask(st, "headline", _system(), user, max_tokens=400, temperature=0.2)
    except llm.LLMError:
        return draft
    if not isinstance(res, dict):
        return draft
    h = core.clean_text(core.strip_tags(res.get("headline") or "")).strip(" .।")
    if h and 4 <= len(h.split()) <= 14:
        draft["headline"] = h
    hl = [core.clean_text(x) for x in (res.get("highlights") or []) if isinstance(x, str) and x.strip()][:3]
    if hl:
        draft["highlights"] = hl
    return draft
