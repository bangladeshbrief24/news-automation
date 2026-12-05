"""Behaviour tests with a fake clock and fake publishing (no network).
Run: python3 tests/queue_test.py"""
import copy, datetime as dt, json, os, random, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bb24 import core, run, scheduler, tg, events, editorial, editor, imagecheck, photocard, llm

tmp = tempfile.mkdtemp()
core.STATE_FILE = os.path.join(tmp, "state.json")
core.MEMORY_FILE = os.path.join(tmp, "memory.md")
os.environ.update({"GROQ_API_KEY": "x", "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "42"})
msgs = []
tg.send = lambda text, buttons=None, reply_to=None: (msgs.append(text) or 1)
tg.send_photo = lambda *a, **k: 1
BASE = dt.datetime(2026, 12, 5, 6, 0, tzinfo=dt.timezone.utc)  # 12:00 in Dhaka
clock = {"t": BASE}
core.now = lambda: clock["t"]
core.now_bd = lambda: clock["t"].astimezone(core.TZ)
random.seed(7)
passed = []


def ok(name, cond, extra=""):
    assert cond, f"FAIL {name} {extra}"
    passed.append(name)
    print("PASS", name, extra)


settings = core.conf("settings.json")
log = []  # (minute, page, sid)


def fake_post(st, settings, story, page, kind, tokens):
    story.setdefault("posted_pages", []).append(page["key"])
    story["blog"] = "https://b/x.html"
    log.append((int((clock["t"] - BASE).total_seconds() // 60), page["key"], story["id"]))
    return True


run.post_to_page = fake_post


def mk(st, sid, event, region, score, business=False, category="দুর্ঘটনা"):
    st["stories"][sid] = {"id": sid, "event": event, "region": region, "category": category, "business": business,
                          "score": score, "routine": True, "sensitive": False, "sources": [{"id": "x", "name": "x", "url": "u", "title": "t"}],
                          "created": core.iso(core.now()), "status": "queued", "posted_pages": [], "blog": None,
                          "draft": {"headline": event}}


def step(st):
    run.recover(st, settings)
    run.main_step(st, settings, {})
    run.regional_step(st, settings, {})


# ---------------------------------------------------------------- 1. two independent clocks
st = core.load_state()
st["controls"]["dry_run"] = False
st["controls"]["paused"] = False
mk(st, "A", "খুলনায় সিলিন্ডার বিস্ফোরণে তিনজন আহত", "খুলনা বিভাগ", 9)
mk(st, "B", "ঢাকায় মেট্রোরেল চালু নতুন সময়সূচি ঘোষণা", "ঢাকা বিভাগ", 8)
mk(st, "C", "সিলেটে বন্যায় ঘরবাড়ি পানির নিচে", "সিলেট বিভাগ", 7)
mk(st, "D", "রাজশাহীতে আম রপ্তানি শুরু", "রাজশাহী বিভাগ", 7)
for minute in range(0, 360):
    clock["t"] = BASE + dt.timedelta(minutes=minute)
    step(st)
    if minute == 40:  # simulated crash + restart: everything must come back from the saved state
        core.save_state(st)
        st = core.load_state()
        ok("state survives restart (queue persisted)", len(st["regional"]) >= 1, f"jobs={len(st['regional'])}")
main_posts = [(m, s) for m, p, s in log if p == "main"]
reg_posts = [(m, p, s) for m, p, s in log if p != "main"]
print("MAIN :", main_posts)
print("REG  :", reg_posts)
ok("all four stories reached main", {s for _, s in main_posts} == {"A", "B", "C", "D"})
gaps = [b[0] - a[0] for a, b in zip(main_posts, main_posts[1:])]
ok("main gaps are within 5..20 min (random)", all(5 <= g <= 21 for g in gaps) and len(set(gaps)) > 1, str(gaps))
rg = [b[0] - a[0] for a, b in zip(reg_posts, reg_posts[1:])]
ok("regional gaps are within 5..10 min (random)", all(5 <= g <= 11 for g in rg) and len(set(rg)) > 1, str(rg))
# FIFO: once a story's first regional post happened, no other story's regional post comes before its last one
order = []
for _, p, s in reg_posts:
    if not order or order[-1] != s:
        order.append(s)
ok("regional jobs are strictly FIFO and never interleaved", len(order) == len(set(order)), str(order))
ok("main did not wait for regional (B posted on main while A still in regional lane)",
   any(m_b < max(m for m, p, s in reg_posts if s == "A") for m_b, s in main_posts if s == "B"))
ok("no page got the same story twice", len({(p, s) for _, p, s in log}) == len(log))
ok("Khulna is first regional page for a Khulna story", [p for _, p, s in reg_posts if s == "A"][0] == "khulna")
ok("regional lane finished every job", not st["regional"] and st["regional_stats"]["done"] >= 3, str(st["regional_stats"]))
ok("stories end as published", all(st["stories"][k]["status"] == "published" for k in "ABCD"))

# ---------------------------------------------------------------- 1b. failure in regional lane never stops main
st = core.load_state()
st["regional"], st["main_next_at"], st["regional_next_at"] = [], None, None
mk(st, "E", "বরিশালে নৌকাডুবি", "বরিশাল বিভাগ", 9)
mk(st, "F", "চট্টগ্রাম বন্দরে কনটেইনার জট", "চট্টগ্রাম বিভাগ", 8)
def bad_post(st, settings, story, page, kind, tokens):
    if page["key"] != "main":
        raise RuntimeError("Graph 500: temporary error (code 2)")
    return fake_post(st, settings, story, page, kind, tokens)
run.post_to_page = bad_post
before = len([1 for m, p, s in log if p == "main"])
for minute in range(400, 560):
    clock["t"] = BASE + dt.timedelta(minutes=minute)
    step(st)
ok("main keeps publishing although every regional post fails", len([1 for m, p, s in log if p == "main"]) - before == 2)
ok("failed regional pages are recorded, not silently lost", st["regional_stats"]["failed"] >= 1, str(st["regional_stats"]))
ok("main story is not re-posted after regional failure", len([1 for m, p, s in log if p == "main" and s == "E"]) == 1)
run.post_to_page = fake_post

# ---------------------------------------------------------------- 2. error classes
ok("error classes", [run.classify_error(Exception(x)) for x in
   ["Graph 400: Error validating access token (code 190)", "Graph 400: rate (code 4)", "Graph 400: bad (code 100)", "timeout"]] == ["auth", "rate", "invalid", "temp"])

# ---------------------------------------------------------------- 3. event-level duplicates
st = core.load_state()
def reg(text, region="ঢাকা বিভাগ"):
    sty = {"id": core.sid_of(text), "event": text, "region": region, "category": "দুর্ঘটনা"}
    events.register(st, sty, [])
reg("ঢাকায় গ্যাস সিলিন্ডার বিস্ফোরণে দগ্ধ দুই নারীর মৃত্যু")
reg("জয়পুরহাটে বাস-থ্রি হুইলার সংঘর্ষে দুই নারী নিহত", "রাজশাহী বিভাগ")
cases = [
    ("same event, different headline", "রাজধানীতে সিলিন্ডার বিস্ফোরণে দগ্ধ দুই নারী মারা গেছেন", "ঢাকা বিভাগ", "duplicate"),
    ("same event, another site wording", "ঢাকায় ফ্রিজ কম্প্রেসর বিস্ফোরণে দুই নারী দগ্ধ", "ঢাকা বিভাগ", "duplicate"),
    ("genuine follow-up (arrest) is not swallowed", "ঢাকায় গ্যাস সিলিন্ডার বিস্ফোরণ: ব্যবসায়ী গ্রেপ্তার", "ঢাকা বিভাগ", "update"),
    ("different incident, same city", "ঢাকায় বহুতল ভবনে আগুনে পাঁচজন আহত", "ঢাকা বিভাগ", "new"),
    ("same accident type, other place stays separate", "খুলনায় বাস-থ্রি হুইলার সংঘর্ষে তিনজন নিহত", "খুলনা বিভাগ", "new"),
]
for name, text, region, want in cases:
    v, _, sim = events.match(st, text, region)
    ok("dedupe: " + name, v == want or (want == "new" and v == "related"), f"got {v} sim={sim:.2f}")

# ---------------------------------------------------------------- 4. editorial memory
st = core.load_state()
s1 = {"id": "s1", "event": "রংপুরে দুই দলের সংঘর্ষে ১০ জন আহত", "region": "রংপুর বিভাগ", "category": "রাজনীতি",
      "review_reason": "সংবেদনশীল: রাজনৈতিক সংঘর্ষ"}
editorial.record(st, s1, "approve")
ok("decision stored", len(st["editorial"]["decisions"]) == 1)
ok("no rule without the owner's explicit 'future' button", editorial.applicable_rule(st, s1, "sensitive") is None)
rule = editorial.make_rule(st, s1, "approve")
same = {"event": "রংপুরে দুই দলের সংঘর্ষে আহত ১২", "region": "রংপুর বিভাগ", "category": "রাজনীতি"}
ok("rule applies to the genuinely similar case", editorial.applicable_rule(st, same, "sensitive") is not None)
ok("rule does NOT apply to another region", editorial.applicable_rule(st, dict(same, region="ঢাকা বিভাগ"), "sensitive") is None)
ok("rule does NOT apply to another category", editorial.applicable_rule(st, dict(same, category="অপরাধ"), "sensitive") is None)
ok("rule does NOT apply to a different event", editorial.applicable_rule(st, {"event": "রংপুরে নির্বাচনী প্রার্থীর বিরুদ্ধে দুর্নীতির অভিযোগ", "region": "রংপুর বিভাগ", "category": "রাজনীতি"}, "sensitive") is None)
ok("fact-check/photo holds can never be turned into rules", editorial.make_rule(st, s1, "approve", "কড়া সম্পাদকের আপত্তি: x") is None)
ok("similar past decision is shown to the owner", "আগের একই ধরনের" in editorial.describe_similar(st, same, "সংবেদনশীল: রাজনৈতিক"))
editorial.revoke(st, rule["id"])
ok("revoked rule stops applying", editorial.applicable_rule(st, same, "sensitive") is None)
rule["active"] = True; rule["expires"] = core.iso(core.now() - dt.timedelta(days=1))
ok("expired rule stops applying", editorial.applicable_rule(st, same, "sensitive") is None)

# ---------------------------------------------------------------- 5. editorial validation
texts = [{"source": "s", "title": "খুলনায় বিস্ফোরণ", "text": "পুলিশ জানায়, সোনাডাঙ্গায় ৩ জন আহত হয়েছেন। ওসি বলেন, “ঘটনাটি তদন্ত করা হচ্ছে বলে জানান তিনি”।"}]
good = {"headline": "খুলনায় বিস্ফোরণে আহত তিনজন হাসপাতালে", "paragraphs": ["সোনাডাঙ্গায় ৩ জন আহত হয়েছেন।"]}
ok("validator accepts a faithful draft", editor.validate_draft(good, texts) == [], str(editor.validate_draft(good, texts)))
bad_num = {"headline": "খুলনায় বিস্ফোরণে আহত ৭ জন", "paragraphs": ["সোনাডাঙ্গায় ৭ জন আহত হয়েছেন।"]}
ok("validator rejects an invented number", any("সংখ্যা" in p for p in editor.validate_draft(bad_num, texts)))
bad_q = {"headline": "খুলনায় বিস্ফোরণে আহত তিনজন হাসপাতালে", "paragraphs": ["ওসি বলেন, “আমরা দোষীদের কঠোর শাস্তি দেব নিশ্চিতভাবেই”।"]}
ok("validator rejects an invented quotation", any("উদ্ধৃতি" in p for p in editor.validate_draft(bad_q, texts)))
ok("validator rejects emoji/over-long headline", len(editor.validate_draft({"headline": "খুলনায় 🔥 বিস্ফোরণ", "paragraphs": ["x"]}, texts)) >= 1)

# ---------------------------------------------------------------- 6. image gate
import io
from PIL import Image
def jpg(c): 
    b = io.BytesIO(); Image.new("RGB", (900, 600), c).save(b, "JPEG"); return b.getvalue()
imgs = {"u1": jpg((200, 0, 0)), "u2": jpg((0, 200, 0)), "u3": jpg((0, 0, 200))}
run.sources.download_image = lambda u: imgs[u]
reports = {}
def fake_inspect(st, data, headline):
    return reports.get(data[:0] or id(data)) if False else reports["cur"][len(reports["calls"])] if reports["calls"].append(1) is None else None
reports["calls"] = []
def inspect_by_color(st, data, headline):
    im = Image.open(io.BytesIO(data)).convert("RGB").getpixel((5, 5))
    return reports[tuple(c // 50 for c in im)]
imagecheck.inspect = inspect_by_color
reports[(4, 0, 0)] = {"has_logo_or_watermark": True, "branding_text": "OtherNews.com", "related_to_headline": True}
reports[(0, 4, 0)] = {"has_logo_or_watermark": False, "related_to_headline": True}
reports[(0, 0, 4)] = {"has_logo_or_watermark": False, "related_to_headline": False}
st = core.load_state()
story = {"id": "p1", "event": "e", "draft": {"headline": "h"}, "sources": [
    {"id": "a", "name": "A", "image": "u1"}, {"id": "b", "name": "B", "image": "u2"}]}
data, src = run.pick_photo(st, story, settings)
ok("branded image rejected, clean image of another source used", src["id"] == "b")
ok("accepted image is not cropped/painted over by default", data == imgs["u2"] or Image.open(io.BytesIO(data)).size == (900, 600))
story = {"id": "p2", "event": "e", "draft": {"headline": "h"}, "sources": [{"id": "a", "name": "A", "image": "u1"}, {"id": "c", "name": "C", "image": "u3"}]}
try:
    run.pick_photo(st, story, settings); ok("no clean image -> owner is asked", False)
except run.Hold as h:
    ok("no clean image (logo / unrelated) -> Hold('photo') asks the owner", h.kind == "photo", h.reason)
imagecheck.inspect = lambda *a, **k: None
story = {"id": "p3", "event": "e", "draft": {"headline": "h"}, "sources": [{"id": "a", "name": "A", "image": "u1"}]}
d, s_ = run.pick_photo(st, story, settings)
ok("vision unavailable -> image used but marked unchecked", story.get("photo_check") == "unchecked")
ok("verdict logic", imagecheck.verdict({"has_logo_or_watermark": True})[0] is False and imagecheck.verdict(None)[1] == "unchecked")

# ---------------------------------------------------------------- 7. text safety on the card
ok("hidden hyphen is normalised", core.clean_text("বাস‑থ্রি") == "বাস-থ্রি")
png = photocard.make_card(jpg((10, 10, 10)), "জয়পুরহাটে বাস‑থ্রি হুইলারের সংঘর্ষে দুই নারী নিহত", ["জয়পুরহাটে", "নারী নিহত"], "৫ ডিসেম্বর ২০২৬", "২১ অগ্রহায়ণ ১৪৩৩")
ok("card renders", len(png) > 1000)

# ---------------------------------------------------------------- 8. banner crop (the Dhaka Post case) + providers + headline polish
import numpy as np
rng = np.random.default_rng(3)
photo = rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)
banner = photo.copy(); banner[500:] = (29, 77, 99)          # solid teal strip with logo-like noise
banner[520:570, 40:160] = 255; banner[520:570, 560:760] = 240
b2 = io.BytesIO(); Image.fromarray(banner).save(b2, "JPEG")
found = photocard.find_banner(b2.getvalue())
ok("solid portal banner at the bottom is detected", "bottom" in found and 0.15 <= found["bottom"] <= 0.30, str(found))
cropped = Image.open(io.BytesIO(photocard.crop_bytes(b2.getvalue(), found)))
ok("banner is cropped away (picture still big enough)", cropped.size[1] < 510 and cropped.size[1] > 380, str(cropped.size))
b3 = io.BytesIO(); Image.fromarray(photo).save(b3, "JPEG")
ok("clean photo is left alone", photocard.find_banner(b3.getvalue()) == {})
imgs["ub"] = b2.getvalue()
imagecheck.inspect = lambda *a, **k: None
story = {"id": "p4", "event": "e", "draft": {"headline": "h"}, "sources": [{"id": "dp", "name": "ঢাকা পোস্ট", "image": "ub"}]}
d4, _ = run.pick_photo(st, story, settings)
ok("pick_photo removes the banner automatically", Image.open(io.BytesIO(d4)).size[1] < 510)
provs = core.conf("providers.json")
good = [p["name"] for p in provs if "write" in p["tasks"]]
ok("only strong models may write articles/headlines", set(good) == {"groq-gptoss-120b", "gemini-flash", "nvidia-gptoss-120b", "openrouter-gptoss-120b", "cloudflare-gptoss-120b", "cerebras", "mistral-small"}, str(good))
ok("weak models are limited to triage/check", all("write" not in p["tasks"] and "headline" not in p["tasks"] for p in provs if p["name"] in ("groq-gptoss-20b", "groq-qwen", "zai-glm-flash", "cohere-command")))
os.environ["NVIDIA_API_KEY"] = "k"; os.environ.pop("CLOUDFLARE_API_TOKEN", None)
names = [p["name"] for p in llm._providers("write")]
ok("providers appear only when their secret exists", "nvidia-gptoss-120b" in names and "cloudflare-gptoss-120b" not in names, str(names))
os.environ["CLOUDFLARE_API_TOKEN"] = "k"
ok("cloudflare needs its account id too", "cloudflare-gptoss-120b" not in [p["name"] for p in llm._providers("write")])
orig = llm.ask
llm.ask = lambda st, task, system, user, **k: {"headline": "ঢাকায় সিলিন্ডার বিস্ফোরণে দগ্ধ দুই নারীর মৃত্যু", "highlights": ["ঢাকায়", "দুই নারীর মৃত্যু"]} if task == "headline" else orig(st, task, system, user, **k)
dr = editor.polish_headline(st, {"headline": "ঢাকায় ফ্রিজ ... দগ্ধ দুই নারী মারা", "paragraphs": ["ক"], "highlights": []}, [])
llm.ask = orig
ok("headline polish replaces a broken headline and sets highlights", dr["headline"].endswith("মৃত্যু") and len(dr["highlights"]) == 2)
print(f"\nALL {len(passed)} CHECKS PASSED")
