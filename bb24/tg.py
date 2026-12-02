"""Telegram Bot API helpers."""
import json

import requests

from . import core


def _url(method):
    return f"https://api.telegram.org/bot{core.env('TELEGRAM_BOT_TOKEN')}/{method}"


def chat_id():
    return core.env("TELEGRAM_CHAT_ID")


def call(method, **params):
    try:
        r = requests.post(_url(method), json=params, timeout=40)
        j = r.json()
    except Exception as e:
        core.log("telegram error", method, e)
        return None
    if not j.get("ok"):
        core.log("telegram not ok", method, str(j)[:200])
        return None
    return j["result"]


def kb(rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def send(text, buttons=None, reply_to=None):
    p = {"chat_id": chat_id(), "text": text[:4000], "disable_web_page_preview": True}
    if buttons:
        p["reply_markup"] = kb(buttons)
    if reply_to:
        p["reply_to_message_id"] = reply_to
    r = call("sendMessage", **p)
    return r["message_id"] if r else None


def send_photo(png_bytes, caption="", buttons=None):
    data = {"chat_id": chat_id(), "caption": caption[:1000]}
    if buttons:
        data["reply_markup"] = json.dumps(kb(buttons))
    try:
        r = requests.post(_url("sendPhoto"), data=data, files={"photo": ("card.jpg", png_bytes)}, timeout=60)
        j = r.json()
        return j["result"]["message_id"] if j.get("ok") else None
    except Exception as e:
        core.log("sendPhoto failed", e)
        return None


def edit_text(message_id, text, buttons=None):
    p = {"chat_id": chat_id(), "message_id": message_id, "text": text[:4000], "disable_web_page_preview": True}
    if buttons:
        p["reply_markup"] = kb(buttons)
    return call("editMessageText", **p)


def answer(cb_id, text=""):
    call("answerCallbackQuery", callback_query_id=cb_id, text=text[:150])


def updates(offset):
    return call("getUpdates", offset=offset, timeout=0, allowed_updates=["message", "callback_query"]) or []


def download(file_id):
    f = call("getFile", file_id=file_id)
    if not f:
        return None
    try:
        r = requests.get(f"https://api.telegram.org/file/bot{core.env('TELEGRAM_BOT_TOKEN')}/{f['file_path']}", timeout=60)
        return r.content if r.status_code == 200 else None
    except Exception:
        return None
