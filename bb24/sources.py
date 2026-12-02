"""Fetch news lists (RSS first, homepage links as fallback) and article pages."""
import datetime as dt
import email.utils
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from . import core

COMMON_FEEDS = ["feed/", "rss.xml", "feed/rss.xml", "rss", "feed", "rss/", "index.xml", "feeds/posts/default"]
NOISE_LINE = re.compile(r"(আরও পড়ুন|আরো পড়ুন|পড়ুন:|সংবাদটি শেয়ার|শেয়ার করুন|Read more|Copyright|কপিরাইট|সূত্র:|"
                        r"ছবি:|ফটো:|অনলাইন ডেস্ক|এই সংবাদটি|জানুন বিস্তারিত|ফলো করুন|সাবস্ক্রাইব|whatsapp|facebook|"
                        r"যোগাযোগ|বিজ্ঞাপন)", re.I)
BN_RE = re.compile(r"[ঀ-৿]")


def http_get(url, timeout=25, binary=False, referer=None):
    h = {"User-Agent": core.UA, "Accept-Language": "bn,en;q=0.8", "Accept": "*/*"}
    if referer:
        h["Referer"] = referer
    r = requests.get(url, headers=h, timeout=timeout, allow_redirects=True)
    r.raise_for_status()
    if binary:
        return r.content
    if not r.encoding or r.encoding.lower() in ("iso-8859-1", "ascii"):
        r.encoding = r.apparent_encoding or "utf-8"
    return r.text


def _parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=core.UTC)
        return d.astimezone(core.UTC)
    except Exception:
        pass
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=core.UTC)
        return d.astimezone(core.UTC)
    except Exception:
        return None


def parse_feed(text):
    soup = BeautifulSoup(text, "xml")
    items = []
    for it in soup.find_all(["item", "entry"]):
        title = it.find("title")
        link = it.find("link")
        href = None
        if link is not None:
            href = link.get("href") or link.get_text(strip=True)
        if not title or not href:
            continue
        date = it.find(["pubDate", "published", "updated", "dc:date"])
        img = None
        enc = it.find("enclosure")
        if enc is not None and "image" in (enc.get("type") or "image"):
            img = enc.get("url")
        mc = it.find("media:content") or it.find("media:thumbnail")
        if mc is not None and mc.get("url"):
            img = mc.get("url")
        items.append({"title": core.strip_tags(title.get_text()), "url": href.strip(),
                      "published": _parse_date(date.get_text() if date else None), "image": img})
    return items


def discover_feed(src):
    """Return a working feed URL or None."""
    base = src["url"]
    tried = []
    try:
        html = http_get(base)
        soup = BeautifulSoup(html, "lxml")
        for l in soup.find_all("link", rel=lambda v: v and "alternate" in v):
            t = (l.get("type") or "").lower()
            if "rss" in t or "atom" in t or "xml" in t:
                tried.append(urljoin(base, l.get("href", "")))
    except Exception as e:
        core.log("homepage fetch failed", src["id"], e)
    root = f"{urlparse(base).scheme}://{urlparse(base).netloc}/"
    for p in COMMON_FEEDS:
        tried.append(urljoin(root, p))
    seen = set()
    for u in tried:
        if u in seen or not u:
            continue
        seen.add(u)
        try:
            items = parse_feed(http_get(u, timeout=15))
            if len(items) >= 3:
                return u
        except Exception:
            continue
    return None


def homepage_items(src):
    base = src["url"]
    html = http_get(base)
    soup = BeautifulSoup(html, "lxml")
    host = urlparse(base).netloc.replace("www.", "")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        text = core.strip_tags(a.get_text(" "))
        if len(text) < 18 or len(BN_RE.findall(text)) < 8:
            continue
        url = urljoin(base, a["href"]).split("#")[0]
        pu = urlparse(url)
        if host not in pu.netloc.replace("www.", ""):
            continue
        segs = [s for s in pu.path.split("/") if s]
        if len(segs) < 2 and not re.search(r"\d{4,}", pu.path):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({"title": text, "url": url, "published": None, "image": None})
    return out[:60]


def list_source(st, src):
    feeds = st.setdefault("source_feeds", {})
    mode = feeds.get(src["id"])
    items = []
    if mode is None or (isinstance(mode, dict) and mode.get("retry_at") and core.parse_iso(mode["retry_at"]) < core.now()):
        u = discover_feed(src)
        feeds[src["id"]] = u if u else {"homepage": True, "retry_at": core.iso(core.now() + dt.timedelta(hours=24))}
        mode = feeds[src["id"]]
    try:
        if isinstance(mode, str):
            items = parse_feed(http_get(mode))
        else:
            items = homepage_items(src)
    except Exception as e:
        core.log("list failed", src["id"], e)
        feeds.pop(src["id"], None)
        return []
    return items


def scan(st, settings):
    """Collect new candidate headlines from news/business sources. Returns count added."""
    max_age = dt.timedelta(hours=settings.get("story_max_age_hours", 16))
    added = []
    for src in core.conf("sources.json"):
        if src.get("kind") == "factcheck":
            continue
        for it in list_source(st, src):
            url = it["url"]
            if url in st["seen"]:
                continue
            if it["published"] and core.now() - it["published"] > max_age:
                st["seen"][url] = core.iso(core.now())
                continue
            st["seen"][url] = core.iso(core.now())
            cid = core.sid_of(url)
            st["candidates"][cid] = {"id": cid, "url": url, "title": it["title"], "source": src["id"],
                                     "source_name": src["name"], "hint_region": src.get("hint_region"),
                                     "kind": src.get("kind", "news"), "image": it.get("image"),
                                     "added": core.iso(core.now())}
            added.append(cid)
    limit = settings.get("max_new_candidates_per_scan", 45)
    if len(added) > limit:  # keep newest, mark the rest as seen only
        for cid in added[: len(added) - limit]:
            st["candidates"].pop(cid, None)
        added = added[len(added) - limit:]
    return added


def factcheck_titles(st, limit=25):
    titles = []
    for src in core.conf("sources.json"):
        if src.get("kind") != "factcheck":
            continue
        try:
            items = list_source(st, src)
        except Exception:
            items = []
        titles += [i["title"] for i in items[:15]]
    return titles[:limit]


def _clean_text(text):
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\b[\w.-]+\.(com|net|org|tv|bd|news)(\.bd)?\b", "", text, flags=re.I)
    return re.sub(r"[ \t]+", " ", text).strip()


def fetch_article(url):
    html = http_get(url)
    soup = BeautifulSoup(html, "lxml")
    title = ""
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        title = og["content"].strip()
    elif soup.title:
        title = soup.title.get_text(strip=True)
    image = None
    for prop in ("og:image", "twitter:image"):
        m = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if m and m.get("content"):
            image = urljoin(url, m["content"])
            break
    published = None
    for key in ("article:published_time", "datePublished"):
        m = soup.find("meta", property=key) or soup.find("meta", attrs={"itemprop": key})
        if m and m.get("content"):
            published = _parse_date(m["content"])
            break
    for tag in soup(["script", "style", "nav", "footer", "aside", "form", "noscript", "header", "figure"]):
        tag.decompose()
    box = soup.find("article") or soup.find(attrs={"itemprop": "articleBody"})
    if box is None:
        best, best_n = None, 0
        for div in soup.find_all(["div", "section"]):
            n = sum(len(p.get_text()) for p in div.find_all("p", recursive=False))
            if n > best_n:
                best, best_n = div, n
        box = best or soup
    paras = []
    for p in box.find_all("p"):
        t = core.strip_tags(p.get_text(" "))
        if len(t) < 35 or NOISE_LINE.search(t) or len(BN_RE.findall(t)) < 10:
            continue
        paras.append(_clean_text(t))
    return {"url": url, "title": title, "text": "\n".join(paras), "image": image, "published": published}


def download_image(url, referer=None):
    return http_get(url, binary=True, referer=referer or url)
