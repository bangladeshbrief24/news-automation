"""Build the Facebook photocard from the owner's template with Pillow.
No AI image generation, no AI logo: photo + headline + date only."""
import io
import os
from PIL import Image, ImageDraw, ImageFont, ImageOps

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(BASE, "assets", "template.png")
FONT = os.path.join(BASE, "assets", "Ekush-Regular.ttf")

# Geometry measured from the owner's 1024x1024 template.
PHOTO_BOX = (160, 217, 900, 595)          # x0, y0, x1, y1 (photo window)
DATE_BOX = (172, 108, 442, 176)           # inside the red box
HEAD_BOX = (40, 690, 984, 895)            # headline area
WHITE = (255, 255, 255)
YELLOW = (255, 214, 10)
DATE_COLOR = (255, 255, 255)


def _font(size):
    return ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.RAQM)


def _cover(img, size, crop_edges=0.0):
    """Fill `size` with the photo (centre crop). crop_edges trims a % of every edge
    first, which removes corner logos/watermarks of source portals."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    if crop_edges > 0:
        w, h = img.size
        dx, dy = int(w * crop_edges), int(h * crop_edges)
        img = img.crop((dx, dy, w - dx, h - dy))
    return ImageOps.fit(img, size, method=Image.LANCZOS, centering=(0.5, 0.4))


def _text_w(draw, text, font):
    return draw.textlength(text, font=font)


_CMAP = None


def _supported(text):
    """Drop characters the Ekush font cannot draw (they would appear as empty boxes)."""
    global _CMAP
    text = core_clean(text)
    if _CMAP is None:
        try:
            from fontTools.ttLib import TTFont
            _CMAP = set(TTFont(FONT).getBestCmap().keys())
        except Exception:
            _CMAP = False
    if not _CMAP:
        return text
    keep = []
    for ch in text:
        o = ord(ch)
        if o in _CMAP or ch in " \u200c\u200d":
            keep.append(ch)
        elif ch.isspace():
            keep.append(" ")
    return "".join(keep)


def core_clean(text):
    from . import core
    return core.clean_text(text)


def _tokens(headline, highlights):
    """Split headline into words, marking those inside a highlighted phrase."""
    words = headline.split()
    strip = lambda t: t.strip(",.;:!?।\"'‘’“”-–—()")
    clean = [strip(w) for w in words]
    marks = [False] * len(words)
    for phrase in highlights or []:
        pw = [strip(x) for x in phrase.split()]
        if not pw:
            continue
        for i in range(len(words) - len(pw) + 1):
            if clean[i:i + len(pw)] == pw:
                for j in range(i, i + len(pw)):
                    marks[j] = True
                break
    if not any(marks) and words:
        import difflib
        for phrase in highlights or []:
            pw = [strip(x) for x in phrase.split()]
            n = len(pw)
            if not n:
                continue
            best, bi = 0.0, -1
            for i in range(0, len(words) - n + 1):
                r = difflib.SequenceMatcher(None, " ".join(clean[i:i + n]), " ".join(pw)).ratio()
                if r > best:
                    best, bi = r, i
            if best >= 0.6:
                for j in range(bi, bi + n):
                    marks[j] = True
    limit = max(2, int(len(words) * 0.5))
    if sum(marks) > limit:  # too much yellow looks wrong: keep the first marked words only
        seen = 0
        for i, m in enumerate(marks):
            if m:
                seen += 1
                if seen > limit:
                    marks[i] = False
    if not any(marks) and len(words) >= 4:
        # fallback like the owner's samples: the place (first word) + the closing key words
        marks[0] = True
        for j in range(max(1, len(words) - 2), len(words)):
            marks[j] = True
    return list(zip(words, marks))


def _wrap(draw, toks, font, max_w):
    lines, cur = [], []
    for w, m in toks:
        trial = " ".join(x for x, _ in cur + [(w, m)])
        if cur and _text_w(draw, trial, font) > max_w:
            lines.append(cur)
            cur = [(w, m)]
        else:
            cur.append((w, m))
    if cur:
        lines.append(cur)
    return lines


def _balance(draw, toks, font, max_w, n_lines):
    """Greedy wrap, then try to even out line widths when we have 2-3 lines."""
    lines = _wrap(draw, toks, font, max_w)
    if len(lines) != 2:
        return lines
    best, best_diff = lines, 10 ** 9
    for k in range(1, len(toks)):
        a, b = toks[:k], toks[k:]
        wa = _text_w(draw, " ".join(x for x, _ in a), font)
        wb = _text_w(draw, " ".join(x for x, _ in b), font)
        if max(wa, wb) <= max_w and abs(wa - wb) < best_diff:
            best, best_diff = [a, b], abs(wa - wb)
    return best


def _draw_line(draw, line, font, cx, y, bold=1):
    space = _text_w(draw, " ", font)
    widths = [_text_w(draw, w, font) for w, _ in line]
    total = sum(widths) + space * (len(line) - 1)
    x = cx - total / 2
    for (w, m), ww in zip(line, widths):
        draw.text((x, y), w, font=font, fill=YELLOW if m else WHITE,
                  stroke_width=bold, stroke_fill=YELLOW if m else WHITE)
        x += ww + space


def make_card(photo_bytes, headline, highlights=None, date_line1="", date_line2="",
              crop_edges=0.03):
    """Return PNG bytes of the finished 1024x1024 photocard."""
    card = Image.open(TEMPLATE).convert("RGBA")
    canvas = Image.new("RGBA", card.size, (0, 0, 0, 255))
    canvas.alpha_composite(card)
    canvas = canvas.convert("RGB")

    # photo goes on top of the template window
    x0, y0, x1, y1 = PHOTO_BOX
    photo = _cover(Image.open(io.BytesIO(photo_bytes)), (x1 - x0, y1 - y0), crop_edges)
    canvas.paste(photo, (x0, y0))

    d = ImageDraw.Draw(canvas)

    # date box (two lines, centred)
    bx0, by0, bx1, by1 = DATE_BOX
    f = _font(29)
    for i, text in enumerate([date_line1, date_line2]):
        if not text:
            continue
        w = _text_w(d, text, f)
        d.text(((bx0 + bx1) / 2 - w / 2, by0 + 2 + i * 33), text, font=f,
               fill=DATE_COLOR)

    # headline: biggest font that fits in <= 3 lines
    hx0, hy0, hx1, hy1 = HEAD_BOX
    headline = _supported(headline).strip()
    highlights = [_supported(h).strip() for h in (highlights or []) if h]
    toks = _tokens(headline, highlights)
    chosen = None
    for size in range(64, 33, -2):
        font = _font(size)
        lines = _balance(d, toks, font, hx1 - hx0, 2)
        line_h = int(size * 1.42)
        if len(lines) <= 3 and len(lines) * line_h <= (hy1 - hy0):
            chosen = (font, lines, line_h)
            break
    if chosen is None:  # very long headline: smallest size, cut to 3 lines
        font = _font(34)
        lines = _wrap(d, toks, font, hx1 - hx0)[:3]
        chosen = (font, lines, int(34 * 1.42))
    font, lines, line_h = chosen
    total_h = len(lines) * line_h
    y = hy0 + ((hy1 - hy0) - total_h) / 2
    for line in lines:
        _draw_line(d, line, font, (hx0 + hx1) / 2, y)
        y += line_h

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def to_jpeg(png_bytes, quality=90):
    im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


def photo_quality(photo_bytes, min_side=500):
    """Cheap local check. Returns (ok, reason)."""
    try:
        im = Image.open(io.BytesIO(photo_bytes))
        w, h = im.size
    except Exception:
        return False, "ছবি খোলা যায়নি"
    if min(w, h) < min_side:
        return False, f"ছবি ছোট ({w}x{h})"
    if w / h < 0.6 or w / h > 2.6:
        return False, f"ছবির অনুপাত অস্বাভাবিক ({w}x{h})"
    return True, ""


def crop_bytes(data, crop):
    """Trim fractions of each edge (top/bottom/left/right) - removes portal logo strips and corner marks.
    Returns JPEG bytes."""
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    w, h = im.size
    l, t = int(w * crop.get("left", 0)), int(h * crop.get("top", 0))
    r, b = int(w * crop.get("right", 0)), int(h * crop.get("bottom", 0))
    if w - l - r > 200 and h - t - b > 200:
        im = im.crop((l, t, w - r, h - b))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92, optimize=True)
    return out.getvalue()


def find_banner(data):
    """Detect a flat lower-third / top strip that news portals burn into pictures (logo + slogan on a solid band).
    Returns crop fractions like {"bottom": 0.18} (empty dict = nothing found). Only solid horizontal bands with a
    sharp edge, touching the picture's top or bottom, and with a real photo above them, are reported."""
    import numpy as np
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im.thumbnail((360, 360))
    a = np.asarray(im).astype(int)
    h, w, _ = a.shape
    if h < 80 or w < 80:
        return {}
    med = np.median(a, axis=1)                                  # row median colour
    frac = (np.abs(a - med[:, None, :]).sum(axis=2) < 36).mean(axis=1)   # share of pixels close to it

    def scan(order):
        """order: row indices walking from the edge inwards. Returns band size in rows."""
        ref = None
        n, gap = 0, 0
        for i in order:
            if n == 0:
                if frac[i] < 0.45:
                    return 0
                ref = med[i]
            if frac[i] >= 0.42 and np.abs(med[i] - ref).sum() < 45:
                n += 1
                gap = 0
            else:
                gap += 1
                if gap > 2:
                    n -= (gap - 1)
                    break
            if n > h * 0.38:
                return 0
        return max(n, 0)

    out = {}
    for name, order in (("bottom", range(h - 1, h // 2, -1)), ("top", range(0, h // 2))):
        n = scan(order)
        if n < max(6, h * 0.045):
            continue
        edge = (h - 1 - n) if name == "bottom" else n
        inner = range(max(0, edge - 12), edge) if name == "bottom" else range(edge + 1, min(h, edge + 13))
        inner = [i for i in inner if 0 <= i < h]
        if not inner:
            continue
        ref_c = med[h - 1] if name == "bottom" else med[0]
        textured = np.mean([frac[i] for i in inner]) < 0.40       # a real photo, not one more flat area
        sharp = np.abs(med[inner[0] if name == "bottom" else inner[0]] - ref_c).sum() > 40
        if textured and sharp:
            out[name] = round(min(0.40, (n + max(3, 0.03 * h)) / h), 3)
    return out
