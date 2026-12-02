"""Bengali date helpers (Gregorian + Bangla calendar, Bengali digits)."""
import datetime as dt
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Dhaka")

BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
EN_MONTHS = ["জানুয়ারি", "ফেব্রুয়ারি", "মার্চ", "এপ্রিল", "মে", "জুন", "জুলাই",
             "আগস্ট", "সেপ্টেম্বর", "অক্টোবর", "নভেম্বর", "ডিসেম্বর"]
BN_MONTHS = ["বৈশাখ", "জ্যৈষ্ঠ", "আষাঢ়", "শ্রাবণ", "ভাদ্র", "আশ্বিন",
             "কার্তিক", "অগ্রহায়ণ", "পৌষ", "মাঘ", "ফাল্গুন", "চৈত্র"]


def bn(n) -> str:
    return str(n).translate(BN_DIGITS)


def now_dhaka() -> dt.datetime:
    return dt.datetime.now(TZ)


def _is_leap(y: int) -> bool:
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)


def bangla_date(d: dt.date, offset_days: int = 0):
    """Bangladesh revised (Bangla Academy) calendar.
    Year starts 14 April. First 5 months 31 days, the rest 30, Falgun 31 in a leap year.
    offset_days lets the owner shift the result by a day if it differs from the
    calendar he follows (settings.json -> bangla_date_offset)."""
    d = d + dt.timedelta(days=offset_days)
    start_year = d.year if d >= dt.date(d.year, 4, 14) else d.year - 1
    start = dt.date(start_year, 4, 14)
    bn_year = start_year - 593
    next_leap = _is_leap(start_year + 1)  # Falgun falls in the next Gregorian year
    lengths = [31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 31 if next_leap else 30, 30]
    days = (d - start).days
    for i, ln in enumerate(lengths):
        if days < ln:
            return days + 1, BN_MONTHS[i], bn_year
        days -= ln
    return days + 1, BN_MONTHS[-1], bn_year


def date_lines(d: dt.date = None, offset_days: int = 0):
    d = d or now_dhaka().date()
    line1 = f"{bn(d.day)} {EN_MONTHS[d.month - 1]} {bn(d.year)}"
    bd, bm, by = bangla_date(d, offset_days)
    line2 = f"{bn(bd)} {bm} {bn(by)}"
    return line1, line2


if __name__ == "__main__":
    print(date_lines(dt.date(2026, 10, 18)))
    print(date_lines())
