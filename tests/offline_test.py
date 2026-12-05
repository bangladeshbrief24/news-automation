"""Offline smoke test with fake network/LLM/Telegram. Run: python3 tests/offline_test.py"""
import io, json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image
from bb24 import core, sources, llm, tg, run, telegram_bot, publish, editor

tmp = tempfile.mkdtemp()
core.STATE_FILE = os.path.join(tmp, "state.json")
core.MEMORY_FILE = os.path.join(tmp, "memory.md")
os.environ.update({"GROQ_API_KEY": "x", "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "42"})

def jpg(w=900, h=600):
    b = io.BytesIO(); Image.new("RGB", (w, h), (80, 120, 160)).save(b, "JPEG"); return b.getvalue()

FEED = """<rss><channel>%s</channel></rss>"""
import email.utils, time
def item(t, u): return f"<item><title>{t}</title><link>{u}</link><pubDate>{email.utils.formatdate(time.time()-600)}</pubDate></item>"
ARTICLE = "<html><head><meta property='og:image' content='https://x.com/p.jpg'><meta property='og:title' content='T'></head><body><article>%s</article></body></html>"
PARA = "<p>খুলনার সোনাডাঙ্গা এলাকায় আজ সকালে একটি গ্যাসের সিলিন্ডার বিস্ফোরণে তিনজন আহত হয়েছেন বলে জানিয়েছে পুলিশ।</p>"

def fake_get(url, timeout=25, binary=False, referer=None):
    if binary: return jpg()
    if url.endswith("feed/"):
        return FEED % (item("খুলনায় গ্যাস সিলিন্ডার বিস্ফোরণে আহত ৩", "https://khulnagazette.com/a1") +
                       item("সংসদ নির্বাচনের তফসিল ঘোষণা আজ", "https://prothomalo.com/a2") +
                       item("ঢাকায় মেট্রোরেলে নতুন সময়সূচি", "https://prothomalo.com/a3"))
    if "/a" in url: return ARTICLE % (PARA * 3)
    return "<html></html>"
sources.http_get = fake_get

calls = []
def fake_ask(st, task, system, user, max_tokens=2000, want_json=True, temperature=0.3, images=None):
    calls.append(task)
    if task == "triage":
        return {"groups": [
            {"ids": [1], "event": "খুলনায় সিলিন্ডার বিস্ফোরণ", "region": "খুলনা বিভাগ", "category": "দুর্ঘটনা", "business": False, "score": 8, "routine": True, "sensitive": False, "rumor": False, "skip": False},
            {"ids": [2], "event": "তফসিল ঘোষণা", "region": "জাতীয়", "category": "রাজনীতি", "business": False, "score": 9, "routine": False, "sensitive": True, "sensitive_reason": "রাজনৈতিক", "rumor": False, "skip": False},
            {"ids": [3], "event": "মেট্রোরেল সময়সূচি", "region": "ঢাকা বিভাগ", "category": "আঞ্চলিক", "business": False, "score": 7, "routine": True, "sensitive": False, "rumor": False, "skip": False}]}
    if task == "write":
        return {"headline": "খুলনায় সিলিন্ডার বিস্ফোরণে আহত তিনজন হাসপাতালে", "highlights": ["সিলিন্ডার বিস্ফোরণে"],
                "paragraphs": ["পুলিশ জানিয়েছে, সোনাডাঙ্গায় বিস্ফোরণে তিনজন আহত।", "তাঁদের চিকিৎসা চলছে।"],
                "topic_labels": ["বাংলাদেশ"], "hashtags": ["#খুলনা", "#সোনাডাঙ্গা"], "added_facts": [], "unclear": []}
    if task == "check":
        return {"pass": True, "issues": []}
llm.ask = fake_ask

sent = []
tg.send = lambda text, buttons=None, reply_to=None: (sent.append(("msg", text, buttons)) or len(sent))
tg.send_photo = lambda b, caption="", buttons=None: (sent.append(("photo", caption, len(b))) or len(sent))
tg.edit_text = lambda *a, **k: sent.append(("edit", a))
tg.answer = lambda *a, **k: None
queue = []
tg.updates = lambda off: [queue.pop(0)] if queue else []

def upd(i, text=None, cb=None):
    if cb: return {"update_id": i, "callback_query": {"id": "c", "data": cb, "message": {"message_id": 9, "chat": {"id": 42}}}}
    return {"update_id": i, "message": {"chat": {"id": 42}, "text": text}}

# 1st run: scan + triage, pages get first schedule
queue.append(upd(1, "/status"))
run.run([])
st = core.load_state()
print("stories:", {s["event"][:20]: s["status"] for s in st["stories"].values()})
assert any(s["status"] == "needs_review" for s in st["stories"].values())
# make all pages due
for i in range(8):
    st = core.load_state()
    st["main_next_at"] = "2020-01-01T00:00:00Z"
    st["regional_next_at"] = "2020-01-01T00:00:00Z"
    core.save_state(st)
    run.run([])
kinds = [s[0] for s in sent]
print("sent kinds:", kinds)
print([s[1][:60] for s in sent if s[0] == "photo"])
assert "photo" in kinds, "no dry-run card was produced"
rev = [s for s in sent if s[0] == "msg" and "সিদ্ধান্ত" in s[1]]
assert rev, "no review message"
sid = [k for k, v in st["stories"].items() if v["status"] == "held"][0]
queue.append(upd(2, cb="ed:" + sid)); run.run([])
queue.append(upd(3, "শিরোনাম ছোট করুন")); run.run([])
queue.append(upd(4, cb="ok:" + sid)); run.run([])
st = core.load_state()
print("after approve:", st["stories"][sid]["status"], "| calls:", {c: calls.count(c) for c in set(calls)})
queue.append(upd(5, "/set khulna 20 15 5")); queue.append(upd(6, "/plan")); run.run([]); run.run([])
print([m[1] for m in sent if m[0] == "msg"][-3:])
print("OFFLINE TEST OK")
