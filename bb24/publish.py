"""Outbound publishing: Cloudinary (image hosting), Blogger, Facebook pages, Instagram."""
import hashlib
import html
import json
import re
import time

import requests

from . import core

GRAPH = "https://graph.facebook.com"  # unversioned = app's default version


# ---------------------------------------------------------------- Cloudinary
def cloud_upload(data: bytes, name="img", folder="bb24"):
    cloud, key, secret = core.env("CLOUDINARY_CLOUD_NAME"), core.env("CLOUDINARY_API_KEY"), core.env("CLOUDINARY_API_SECRET")
    if not (cloud and key and secret):
        raise RuntimeError("Cloudinary secrets missing")
    ts = str(int(time.time()))
    public_id = f"{name}-{ts}"
    to_sign = f"folder={folder}&public_id={public_id}&timestamp={ts}{secret}"
    sig = hashlib.sha1(to_sign.encode()).hexdigest()
    r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/image/upload", timeout=90,
                      data={"api_key": key, "timestamp": ts, "folder": folder, "public_id": public_id, "signature": sig},
                      files={"file": ("img.jpg", data)})
    if r.status_code != 200:
        raise RuntimeError(f"Cloudinary {r.status_code}: {r.text[:150]}")
    return r.json()["secure_url"]


# ---------------------------------------------------------------- Blogger
def _blogger_token():
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "client_id": core.env("BLOGGER_CLIENT_ID"), "client_secret": core.env("BLOGGER_CLIENT_SECRET"),
        "refresh_token": core.env("BLOGGER_REFRESH_TOKEN"), "grant_type": "refresh_token"})
    if r.status_code != 200:
        raise RuntimeError(f"Blogger token {r.status_code}: {r.text[:150]}")
    return r.json()["access_token"]


def blog_html(headline, paragraphs, photo_url, source_names, show_source=True):
    esc = html.escape
    parts = ['<div style="font-family:inherit;line-height:1.85;font-size:18px;max-width:100%;overflow-wrap:break-word;">']
    if photo_url:
        parts.append(f'<div style="text-align:center;margin:0 0 14px;"><img src="{esc(photo_url)}" alt="{esc(headline)}" '
                     'style="width:100%;max-width:100%;height:auto;border-radius:6px;"/></div>')
    for p in paragraphs:
        parts.append(f'<p style="margin:0 0 14px;">{esc(p)}</p>')
    if show_source and source_names:
        parts.append('<p style="margin:18px 0 0;font-size:14px;color:#666;">সূত্র: ' + esc(", ".join(source_names)) + "</p>")
    parts.append("</div>")
    return "\n".join(parts)


def blogger_find(title, tok):
    """An existing post with exactly this title (so a lost state can never create a second blog post)."""
    try:
        r = requests.get(f"https://www.googleapis.com/blogger/v3/blogs/{core.env('BLOG_ID')}/posts/search",
                         params={"q": title, "maxResults": 5}, headers={"Authorization": "Bearer " + tok}, timeout=40)
        for it in r.json().get("items", []):
            if (it.get("title") or "").strip() == title.strip():
                return it.get("url")
    except Exception as e:
        core.log("blogger find failed", e)
    return None


def blogger_post(title, content, labels):
    tok = _blogger_token()
    old = blogger_find(title, tok)
    if old:
        return old
    r = requests.post(f"https://www.googleapis.com/blogger/v3/blogs/{core.env('BLOG_ID')}/posts/", timeout=60,
                      headers={"Authorization": "Bearer " + tok},
                      json={"kind": "blogger#post", "title": title, "content": content, "labels": labels})
    if r.status_code != 200:
        raise RuntimeError(f"Blogger {r.status_code}: {r.text[:200]}")
    return r.json()["url"]


# ---------------------------------------------------------------- Facebook
def page_tokens(page_ids):
    """Parse the FB_PAGES_RAW secret (pasted Graph Explorer output) -> {page_id: token}."""
    raw = core.env("FB_PAGES_RAW")
    raw = re.sub(r"\[([^\[\]{}\"]*)\]\(https?://[^)]*\)", r"\1", raw)  # markdown link artifacts
    out = {}
    try:
        data = json.loads(raw)
        for p in (data.get("data", data) if isinstance(data, dict) else data):
            if p.get("id") and p.get("access_token"):
                out[str(p["id"])] = p["access_token"]
    except Exception:
        pass
    if not out:  # fallback: find the {...} object around each token and read the page id inside it
        for m in re.finditer(r'"access_token"\s*:\s*"([^"]+)"', raw):
            pos = m.start()
            start, depth = 0, 0
            for i in range(pos, -1, -1):
                c = raw[i]
                if c == "}":
                    depth += 1
                elif c == "{":
                    if depth == 0:
                        start = i
                        break
                    depth -= 1
            end, depth = len(raw), 0
            for j in range(pos, len(raw)):
                c = raw[j]
                if c == "{":
                    depth += 1
                elif c == "}":
                    if depth == 0:
                        end = j
                        break
                    depth -= 1
            chunk = raw[start:end + 1]
            for pid in page_ids:
                if re.search(r'"id"\s*:\s*"%s"' % re.escape(pid), chunk):
                    out[pid] = m.group(1)
    return out


def _graph(path, token, data):
    d = dict(data)
    d["access_token"] = token
    r = requests.post(f"{GRAPH}/{path}", data=d, timeout=90)
    try:
        j = r.json()
    except Exception:
        j = {}
    if r.status_code != 200 or "error" in j:
        e = j.get("error", {})
        raise RuntimeError(f"Graph {r.status_code}: {e.get('message', r.text[:150])} (code {e.get('code')})")
    return j


def fb_photo(page_id, token, image_url, caption):
    j = _graph(f"{page_id}/photos", token, {"url": image_url, "caption": caption, "published": "true"})
    return j.get("post_id") or j.get("id")


def fb_check(post_id, token):
    """Ask Facebook about the post we just made. Returns (permalink, is_published)."""
    r = requests.get(f"{GRAPH}/{post_id}", params={"fields": "permalink_url,is_published", "access_token": token}, timeout=60)
    j = {}
    try:
        j = r.json()
    except Exception:
        pass
    if r.status_code != 200 or "error" in j:
        # photo ids sometimes refuse these fields; fall back to the plain link
        return f"https://www.facebook.com/{post_id}", None
    link = j.get("permalink_url") or ""
    if link.startswith("/"):
        link = "https://www.facebook.com" + link
    return link or f"https://www.facebook.com/{post_id}", j.get("is_published")


def fb_comment(post_id, token, message):
    return _graph(f"{post_id}/comments", token, {"message": message}).get("id")


def ig_photo(ig_id, token, image_url, caption):
    c = _graph(f"{ig_id}/media", token, {"image_url": image_url, "caption": caption})["id"]
    time.sleep(4)
    for _ in range(3):
        try:
            return _graph(f"{ig_id}/media_publish", token, {"creation_id": c}).get("id")
        except RuntimeError as e:
            if "not ready" in str(e).lower() or "9007" in str(e):
                time.sleep(6)
                continue
            raise
    raise RuntimeError("Instagram: media not ready")
