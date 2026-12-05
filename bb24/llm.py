"""Multi-provider LLM client (OpenAI-compatible APIs) with budgets and fallback.
Providers are listed in config/providers.json in priority order. A provider is
used only if its API key secret exists."""
import json
import re
import time

import requests

from . import core

_window = {}  # provider name -> [(ts, tokens)] for per-minute limit inside one run


class LLMError(Exception):
    pass


def _providers(task):
    out = []
    for p in core.conf("providers.json"):
        if task in p.get("tasks", []) and core.env(p["key_env"]) and all(core.env(e) for e in p.get("needs_env", [])):
            out.append(p)
    return out


def _usage(st, name):
    u = st["usage"].setdefault(name, {})
    today = core.now().strftime("%Y-%m-%d")  # UTC day (providers reset on UTC midnight)
    if u.get("day") != today:
        u.clear()
        u.update({"day": today, "req": 0, "tok": 0, "cool_until": None})
    return u


def budget_left(st, task="write"):
    """Rough share (0..1) of the best provider's daily token budget still free."""
    best = 0.0
    for p in _providers(task):
        u = _usage(st, p["name"])
        left = 1 - u["tok"] / max(1, p["tpd"])
        best = max(best, left)
    return best


def available(st, task):
    return [p for p in _providers(task) if _can_use(st, p)]


def _can_use(st, p):
    u = _usage(st, p["name"])
    if u["req"] >= p["rpd"] or u["tok"] >= p["tpd"]:
        return False
    cu = core.parse_iso(u.get("cool_until"))
    return not (cu and cu > core.now())


def _throttle(p, est_tokens):
    w = _window.setdefault(p["name"], [])
    t = time.time()
    w[:] = [(ts, n) for ts, n in w if t - ts < 60]
    used = sum(n for _, n in w)
    limit = p.get("tpm", 10 ** 9)
    if used + est_tokens > limit and w:
        wait = 61 - (t - w[0][0])
        if 0 < wait < 70:
            core.log(f"throttle {p['name']} sleeping {wait:.0f}s")
            time.sleep(wait)


def _content(user, images):
    if not images:
        return user
    import base64
    parts = [{"type": "text", "text": user}]
    for im in images:
        parts.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(im).decode()}})
    return parts


def _clean(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    return text


def parse_json(text):
    text = _clean(text)
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(text)
    except Exception:
        pass
    a, b = text.find("{"), text.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(text[a:b + 1])
        except Exception:
            pass
    a, b = text.find("["), text.rfind("]")
    if a != -1 and b > a:
        return json.loads(text[a:b + 1])
    raise ValueError("no JSON in reply")


def ask(st, task, system, user, max_tokens=2500, want_json=True, temperature=0.3, images=None):
    """Return parsed JSON (or text). Tries providers in order; raises LLMError."""
    last_err = "no provider with a key is configured"
    for p in _providers(task):
        if not _can_use(st, p):
            continue
        est = (len(system) + len(user)) // 2 + max_tokens + 1200 * len(images or [])
        if est > _usage(st, p["name"]).get("tpm_limit", p.get("tpm", 10 ** 9)):
            last_err = f"{p['name']}: request too large for its per-minute limit"
            continue
        _throttle(p, est)
        body = {"model": p["model"], "temperature": temperature, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": _content(user, images)}]}
        extra = dict(p.get("extra") or {})
        for attempt in range(2):
            b = dict(body)
            if attempt == 0:
                b.update(extra)
            try:
                r = requests.post(re.sub(r"\{(\w+)\}", lambda m: core.env(m.group(1)), p["base_url"]).rstrip("/") + "/chat/completions", json=b, timeout=120,
                                  headers={"Authorization": "Bearer " + core.env(p["key_env"]),
                                           "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
            except Exception as e:
                last_err = f"{p['name']}: {e}"
                break
            u = _usage(st, p["name"])
            if r.status_code == 200:
                try:
                    d = r.json()
                    text = d["choices"][0]["message"]["content"]
                    tok = (d.get("usage") or {}).get("total_tokens") or est
                except Exception as e:
                    last_err = f"{p['name']}: bad reply {e}"
                    break
                u["req"] += 1
                u["tok"] += tok
                _window.setdefault(p["name"], []).append((time.time(), tok))
                if not want_json:
                    return _clean(text)
                try:
                    return parse_json(text)
                except Exception as e:
                    last_err = f"{p['name']}: JSON parse failed"
                    core.log(last_err, (text or "")[:200])
                    break
            if r.status_code == 400 and attempt == 0 and extra:
                continue  # retry without provider-specific extras
            msg = r.text[:600]
            last_err = f"{p['name']}: HTTP {r.status_code} {msg[:200]}"
            if r.status_code == 413 or (r.status_code == 429 and "too large" in msg.lower()):
                m = re.search(r"Limit (\d+)", msg)
                if m:  # the provider told us its real per-request ceiling: remember it, skip big requests
                    u["tpm_limit"] = int(m.group(1)) - 200
                    break
            core.log(last_err)
            if r.status_code in (402, 403, 401):
                u["cool_until"] = core.iso(core.now() + core.dt.timedelta(hours=12))
            elif r.status_code == 429:
                day = "day" in msg.lower() or "daily" in msg.lower()
                mins = 360 if day else 2
                u["cool_until"] = core.iso(core.now() + core.dt.timedelta(minutes=mins))
            else:
                u["cool_until"] = core.iso(core.now() + core.dt.timedelta(minutes=5))
            break
    raise LLMError(last_err)
