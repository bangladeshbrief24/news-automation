"""Image safety gate. We never search the web for pictures: the only candidates are the article's own
image from its source portal, or a photo the owner sent. Before using a source image we ask a vision model:
 - does it carry another outlet's logo / watermark / banner / copyright text?
 - is it related to the news (not an advert, screenshot, unrelated stock picture)?
A branded image is REJECTED (never cropped or painted over to hide who owns it); the next source's image is
tried, and if none is clean the owner is asked for a photo. If no vision model is reachable the image is used
but logged as 'unchecked'."""
import io

from PIL import Image

from . import core, llm

SYSTEM = "You inspect news photos for a newsroom. Answer only with the requested JSON."


def _small(data, side=768):
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((side, side))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=80)
    return out.getvalue()


def inspect(st, data, headline):
    """Return a report dict, or None when the check could not be run."""
    if not llm.available(st, "vision"):
        return None
    user = (
        "News headline (Bengali): " + headline + "\n"
        "Look at the photo. Reply with JSON only: "
        '{"has_logo_or_watermark":true/false,"branding_text":"visible outlet name/website/logo text or empty",'
        '"has_text_overlay":true/false,"is_advert_or_screenshot":true/false,'
        '"related_to_headline":true/false,"shows_identifiable_person_closeup":true/false}. '
        "has_logo_or_watermark is true if ANY news-outlet logo, channel bug, website URL, watermark or "
        "copyright notice is visible anywhere, even small or semi-transparent. related_to_headline is false for "
        "adverts, unrelated stock pictures or a clearly different scene."
    )
    try:
        res = llm.ask(st, "vision", SYSTEM, user, max_tokens=300, temperature=0.0, images=[_small(data)])
    except Exception as e:
        core.log("vision check failed", e)
        return None
    if not isinstance(res, dict):
        return None
    return {k: res.get(k) for k in ("has_logo_or_watermark", "branding_text", "has_text_overlay",
                                    "is_advert_or_screenshot", "related_to_headline", "shows_identifiable_person_closeup")}


def verdict(rep):
    """(ok, reason) for a report."""
    if rep is None:
        return True, "unchecked"
    if rep.get("has_logo_or_watermark"):
        return False, "অন্য সংস্থার লোগো/ওয়াটারমার্ক: " + str(rep.get("branding_text") or "")[:40]
    if rep.get("is_advert_or_screenshot"):
        return False, "বিজ্ঞাপন/স্ক্রিনশট"
    if rep.get("related_to_headline") is False:
        return False, "ছবি খবরের সঙ্গে সম্পর্কিত নয়"
    return True, "checked"
