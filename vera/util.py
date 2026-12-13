"""Small, pure helpers shared by the composer and the conversation handler."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional

IST = timezone(timedelta(hours=5, minutes=30))

# The dataset's "today" (brief last updated 2026-04-26; IPL trigger is dated that day).
# Used only when the caller gives no `now`.
DEFAULT_NOW = datetime(2026, 4, 26, 10, 0, tzinfo=IST)

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ----------------------------------------------------------------- dict access
def g(d: Any, *path: str, default: Any = None) -> Any:
    """Safe nested get: g(m, "identity", "name")."""
    cur = d
    for p in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(p)
        if cur is None:
            return default
    return cur


# ------------------------------------------------------------------ formatting
def inr(value: Any) -> str:
    """4999 -> '₹4,999'; 124999 -> '₹1,24,999' (Indian grouping)."""
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return f"₹{value}"
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if n < 0 else "") + "₹" + s


def num(value: Any) -> str:
    """2410 -> '2,410'."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return str(value)
    if n.is_integer():
        return f"{int(n):,}"
    return f"{n:,.1f}"


def pct(frac: Any, signed: bool = False) -> str:
    """0.18 -> '18%'; -0.5 -> '50%' (or '-50%' / '+18%' when signed)."""
    try:
        f = float(frac)
    except (TypeError, ValueError):
        return str(frac)
    v = round(abs(f) * 100, 1)
    s = f"{int(v)}" if float(v).is_integer() else f"{v}"
    if signed:
        return ("+" if f >= 0 else "−") + s + "%"
    return s + "%"


def ctr_pct(ctr: Any) -> str:
    try:
        return f"{float(ctr) * 100:.1f}%"
    except (TypeError, ValueError):
        return str(ctr)


def humanize(token: Any) -> str:
    """'delivery_late' -> 'delivery late'; '6_month_cleaning' -> '6-month cleaning'."""
    s = str(token or "").strip()
    s = re.sub(r"(\d+)_(month|week|day|mo)", r"\1-\2", s)
    return s.replace("_", " ").strip()


def join_list(items: Iterable[str], conj: str = "and") -> str:
    items = [i for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + f" {conj} " + items[-1]


# ----------------------------------------------------------------------- dates
def parse_dt(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    v = value.strip()
    try:
        if len(v) == 10:
            d = date.fromisoformat(v)
            return datetime(d.year, d.month, d.day, tzinfo=IST)
        if v.endswith("Z"):
            v = v[:-1] + "+00:00"
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def fmt_date(value: Any, with_weekday: bool = False) -> str:
    """'2026-12-15' -> '15 Dec 2026' (weekday optional: 'Sat 2 May')."""
    dt = parse_dt(value) if not isinstance(value, datetime) else value
    if not dt:
        return str(value)
    dt = dt.astimezone(IST)
    if with_weekday:
        return f"{WEEKDAYS[dt.weekday()]} {dt.day} {MONTHS[dt.month - 1]}"
    return f"{dt.day} {MONTHS[dt.month - 1]} {dt.year}"


def fmt_time(value: Any) -> str:
    """'2026-04-26T19:30:00+05:30' -> '7:30pm' (IST)."""
    dt = parse_dt(value)
    if not dt:
        return ""
    dt = dt.astimezone(IST)
    h = dt.hour % 12 or 12
    suffix = "am" if dt.hour < 12 else "pm"
    return f"{h}{suffix}" if dt.minute == 0 else f"{h}:{dt.minute:02d}{suffix}"


def days_between(a: Any, b: Any) -> Optional[int]:
    da = a if isinstance(a, datetime) else parse_dt(a)
    db = b if isinstance(b, datetime) else parse_dt(b)
    if not da or not db:
        return None
    return (db.astimezone(IST).date() - da.astimezone(IST).date()).days


def month_in_range(month: int, month_range: str) -> bool:
    """Does month (1-12) fall in a seasonal range like 'Nov-Feb', 'Jan', 'Feb 14'?"""
    names = {m.lower(): i + 1 for i, m in enumerate(MONTHS)}
    toks = re.findall(r"[A-Za-z]{3}", month_range or "")
    idx = [names[t.lower()] for t in toks if t.lower() in names]
    if not idx:
        return False
    if len(idx) == 1:
        return month == idx[0]
    start, end = idx[0], idx[-1]
    if start <= end:
        return start <= month <= end
    return month >= start or month <= end


# ------------------------------------------------------------------- language
HINGLISH_MARKERS = {
    "hai", "hain", "kya", "nahi", "nahin", "haan", "han", "karo", "karein", "kar", "mujhe",
    "aap", "aapka", "aapki", "accha", "acha", "theek", "thik", "bhai", "ji", "kaise", "kitna",
    "chahiye", "abhi", "baad", "mein", "bolo", "batao", "bhejo", "judna", "judrna", "dena",
    "liye", "yeh", "hoon", "bahut", "shukriya", "dhanyavad", "kijiye", "karna", "karte", "raha", "rahi",
    "lagega", "hum", "humein", "aapko", "kyun", "kab", "kaun",
}


def message_is_hindi(text: str) -> bool:
    if not text:
        return False
    if re.search(r"[ऀ-ॿ]", text):
        return True
    words = set(re.findall(r"[a-z]+", text.lower()))
    return len(words & HINGLISH_MARKERS) >= 2


def merchant_speaks_hindi(merchant: dict) -> bool:
    langs = [str(x).lower() for x in (g(merchant, "identity", "languages") or [])]
    return "hi" in langs


def customer_lang(customer: Optional[dict]) -> str:
    """Return 'hi' (pure Hindi), 'hinglish', or 'en'."""
    pref = str(g(customer, "identity", "language_pref", default="") or "").lower()
    if pref in ("hi", "hindi"):
        return "hi"
    if "hi" in pref and "mix" in pref:
        return "hinglish"
    return "en"


# ---------------------------------------------------------------- merchant facts
def owner_first(merchant: dict) -> str:
    raw = str(g(merchant, "identity", "owner_first_name", default="") or "").strip()
    raw = re.sub(r"^(dr\.?\s+)", "", raw, flags=re.I)
    return raw


def salutation(merchant: dict, category_slug: str) -> str:
    first = owner_first(merchant)
    name = g(merchant, "identity", "name", default="there")
    if not first:
        return f"{name} team"
    if category_slug == "dentists":
        return f"Dr. {first}"
    if category_slug == "pharmacies":
        return f"{first} ji"
    return first


def active_offers(merchant: dict) -> list[str]:
    return [o.get("title") for o in (merchant.get("offers") or [])
            if isinstance(o, dict) and o.get("status") == "active" and o.get("title")]


def signal_value(merchant: dict, prefix: str) -> Optional[str]:
    """signals like 'stale_posts:22d' -> '22d' for prefix 'stale_posts'."""
    for s in merchant.get("signals") or []:
        s = str(s)
        if s == prefix:
            return ""
        if s.startswith(prefix + ":"):
            return s.split(":", 1)[1]
    return None


def has_signal(merchant: dict, prefix: str) -> bool:
    return signal_value(merchant, prefix) is not None


def digest_item(category: dict, item_id: Optional[str]) -> Optional[dict]:
    for d in category.get("digest") or []:
        if d.get("id") == item_id:
            return d
    return None


def digest_of_kind(category: dict, *kinds: str) -> Optional[dict]:
    for k in kinds:
        for d in category.get("digest") or []:
            if d.get("kind") == k:
                return d
    return None


def find_offer(titles: list[str], *keywords: str) -> Optional[str]:
    for t in titles:
        low = t.lower()
        if any(k in low for k in keywords):
            return t
    return None


def review_theme(merchant: dict, sentiment: Optional[str] = None) -> Optional[dict]:
    themes = [t for t in merchant.get("review_themes") or [] if isinstance(t, dict)]
    if sentiment:
        themes = [t for t in themes if t.get("sentiment") == sentiment]
    if not themes:
        return None
    return max(themes, key=lambda t: t.get("occurrences_30d") or 0)
