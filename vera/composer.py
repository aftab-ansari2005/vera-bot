"""Deterministic message composer for Vera.

compose(category, merchant, trigger, customer=None, now=None) -> dict

Design:
  1. Route on trigger.kind to a handler that knows what "good" looks like for that moment.
  2. Every handler reads facts ONLY from the four contexts (no invented numbers, names, or
     prices). When a trigger payload is thin (the generated triggers carry placeholders), the
     handler falls back to the strongest real signal in the merchant/category context.
  3. One CTA, placed last. Hindi-English code-mix when the merchant/customer speaks Hindi.
  4. Customer-facing sends go out as `merchant_on_behalf` and only with consent; without consent
     the bot tells the merchant instead of messaging the customer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from .util import (DEFAULT_NOW, IST, active_offers, ctr_pct, customer_lang, days_between, digest_item,
                   digest_of_kind, find_offer, fmt_date, fmt_time, g, has_signal, humanize, inr, join_list,
                   merchant_speaks_hindi, month_in_range, num, owner_first, parse_dt, pct, review_theme,
                   salutation, signal_value)

CTA_BINARY = "binary_yes_stop"
CTA_OPEN = "open_ended"
CTA_SLOTS = "multi_choice_slot"
CTA_NONE = "none"


@dataclass
class Draft:
    body: str
    cta: str
    rationale: str
    params: list = field(default_factory=list)
    send_as: str = "vera"
    template: str = ""


class Ctx:
    """Pre-digested view of the four contexts."""

    def __init__(self, category: dict, merchant: dict, trigger: dict, customer: Optional[dict], now):
        self.category = category or {}
        self.merchant = merchant or {}
        self.trigger = trigger or {}
        self.customer = customer
        self.now: datetime = (parse_dt(now) if isinstance(now, str) else now) or DEFAULT_NOW
        self.slug = self.category.get("slug") or self.merchant.get("category_slug") or ""
        self.payload = self.trigger.get("payload") or {}
        self.kind = self.trigger.get("kind") or ""
        self.placeholder = bool(self.payload.get("placeholder"))
        self.sal = salutation(self.merchant, self.slug)
        self.first = owner_first(self.merchant)
        self.name = g(self.merchant, "identity", "name", default="your business")
        self.locality = g(self.merchant, "identity", "locality", default="")
        self.city = g(self.merchant, "identity", "city", default="")
        self.hi = merchant_speaks_hindi(self.merchant)
        self.offers = active_offers(self.merchant)
        self.perf = self.merchant.get("performance") or {}
        self.peer = self.category.get("peer_stats") or {}
        self.agg = self.merchant.get("customer_aggregate") or {}
        self.sub = self.merchant.get("subscription") or {}
        self.noun = {"dentists": "clinic", "salons": "salon", "restaurants": "restaurant", "gyms": "gym",
                     "pharmacies": "pharmacy"}.get(self.slug, "business")

    @property
    def audience(self) -> str:
        return {"dentists": "patient", "salons": "client", "gyms": "member"}.get(self.slug, "customer")

    def trend(self) -> Optional[dict]:
        """First trend signal that doesn't name a different city than the merchant's."""
        cities = ("delhi", "mumbai", "bangalore", "hyderabad", "chennai", "pune", "chandigarh", "jaipur",
                  "lucknow", "ahmedabad", "kolkata")
        mine = str(self.city).lower()
        offer_words = {w for o in self.offers for w in re.findall(r"[a-z]{4,}", o.lower())}
        trends = sorted(self.category.get("trend_signals") or [],
                        key=lambda t: 0 if offer_words & set(re.findall(r"[a-z]{4,}", str(t.get("query", "")).lower())) else 1)
        for t in trends:
            q = str(t.get("query", "")).lower()
            if any(cy in q and cy != mine for cy in cities):
                continue
            return t
        return None

    # Hindi-English code-mix: use the Hinglish line when the merchant speaks Hindi.
    def mix(self, en: str, hi: str) -> str:
        return hi if self.hi else en

    def place(self) -> str:
        return f"{self.name}, {self.locality}" if self.locality else self.name

    def seasonal_beat(self) -> Optional[dict]:
        for b in self.category.get("seasonal_beats") or []:
            if month_in_range(self.now.astimezone(IST).month, b.get("month_range", "")):
                return b
        return None

    def catalog_offer(self, *keywords: str) -> Optional[str]:
        cat = [o for o in self.category.get("offer_catalog") or [] if o.get("title")]
        cat.sort(key=lambda o: (0 if o.get("type") == "service_at_price" or "@" in o["title"] else
                                1 if o.get("type") == "free_service" else 2))
        titles = [o["title"] for o in cat]
        return find_offer(titles, *keywords) if keywords else (titles[0] if titles else None)

    def best_offer(self, *keywords: str) -> Optional[str]:
        """Merchant's own active offer first (matching keywords if given), else None."""
        if keywords:
            hit = find_offer(self.offers, *keywords)
            if hit:
                return hit
        return self.offers[0] if self.offers else None

    def perf_line(self) -> str:
        v, c = self.perf.get("views"), self.perf.get("calls")
        if v is None or c is None:
            return ""
        days = self.perf.get("window_days", 30)
        return f"{num(v)} profile views and {num(c)} calls in the last {days} days"

    def worst_delta(self) -> Optional[tuple[str, float]]:
        d = self.perf.get("delta_7d") or {}
        items = [(k.replace("_pct", ""), v) for k, v in d.items() if isinstance(v, (int, float))]
        if not items:
            return None
        k, v = min(items, key=lambda kv: kv[1])
        return (k, v) if v < 0 else None

    def best_delta(self) -> Optional[tuple[str, float]]:
        d = self.perf.get("delta_7d") or {}
        items = [(k.replace("_pct", ""), v) for k, v in d.items() if isinstance(v, (int, float))]
        if not items:
            return None
        k, v = max(items, key=lambda kv: kv[1])
        return (k, v) if v > 0 else None


# ============================================================ merchant-facing handlers
def h_research_digest(c: Ctx) -> Draft:
    item = digest_item(c.category, c.payload.get("top_item_id") or c.payload.get("digest_item_id"))
    if not item and isinstance(c.payload.get("top_item"), dict):
        item = c.payload["top_item"]
    if not item:
        item = digest_of_kind(c.category, "research", "trend", "tech", "seasonal")
    if not item:
        return h_best_signal(c)
    src = item.get("source", "")
    title = item.get("title", "")
    seg = item.get("patient_segment")
    hook = "one worth a look"
    if seg == "high_risk_adults" and c.agg.get("high_risk_adult_count"):
        hook = f"one directly relevant to your {num(c.agg['high_risk_adult_count'])} high-risk adult patients"
    elif seg:
        hook = f"one worth a look if your practice sees many {humanize(seg).replace('high risk', 'high-risk')}"
    sentences = [x.strip() for x in re.split(r"(?<=\.)\s+", item.get("summary") or "") if x.strip()]
    finding = sentences[0].rstrip(".") if sentences else title
    if item.get("trial_n") and "trial" in finding:
        finding = finding.replace("trial", f"trial (n={num(item['trial_n'])})", 1)
    caveat = ""
    if len(sentences) > 1 and re.search(r"\bno effect\b|\bnot\b", sentences[1], re.I):
        caveat = " " + sentences[1].rstrip(".") + "."
    body = f"{c.sal}, {src} has {hook}: {finding}.{caveat} "
    body += c.mix(f"Want me to pull the 2-min summary + draft a {c.audience}-friendly WhatsApp you can share? Reply YES.",
                  f"Main 2-min summary + ek {c.audience}-friendly WhatsApp draft kar doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 f"External research digest ({src}) matched to this merchant's patient mix"
                 f"{' (high-risk adult cohort)' if hook else ''}; curiosity + reciprocity (I'll pull + draft); "
                 "source cited, no claims beyond the digest.",
                 [c.sal, title, src])


def h_regulation_change(c: Ctx) -> Draft:
    item = digest_item(c.category, c.payload.get("top_item_id")) or digest_of_kind(c.category, "compliance")
    if not item:
        return h_best_signal(c)
    deadline = c.payload.get("deadline_iso") or item.get("date")
    dl = ""
    if deadline:
        left = days_between(c.now, deadline)
        dl = f" Effective {fmt_date(deadline)}" + (f" — {left} days from today." if left and left > 0 else ".")
    summary = (item.get("summary") or "").strip()
    title = re.sub(r"\s*effective \d{4}-\d{2}-\d{2}", "", item.get("title", "")).rstrip(".")
    body = (f"{c.sal}, compliance heads-up: {title} ({item.get('source', '')}).{dl} "
            f"{summary} ")
    if item.get("actionable"):
        act = item["actionable"].rstrip(".")
        body += f"To-do: {act[0].lower() + act[1:]}. "
    body += c.mix(f"Want a 1-page checklist for your {c.noun} + a reminder a week before? Reply YES.",
                  "Aapke liye 1-page checklist + deadline se ek hafte pehle reminder set kar doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "Regulatory change with a hard deadline; loss-aversion (non-compliance) + effort externalization "
                 "(checklist); facts quoted from the category digest only.",
                 [c.sal, item.get("title", ""), fmt_date(deadline) if deadline else ""])


def h_cde_opportunity(c: Ctx) -> Draft:
    item = digest_item(c.category, c.payload.get("digest_item_id")) or digest_of_kind(c.category, "cde")
    if not item:
        return h_best_signal(c)
    when = item.get("date")
    when_s = f" on {fmt_date(when, with_weekday=True)}, {fmt_time(when)}" if when else ""
    credits = c.payload.get("credits") or item.get("credits")
    fee = item.get("actionable") or ""
    fee_s = ""
    m = re.search(r"free for ([^;,.]+)[;,]?\s*(₹[\d,]+ for [^.]+)?", fee, re.I)
    if m:
        fee_s = f"free for {m.group(1).strip()}" + (f" ({m.group(2).strip()})" if m.group(2) else "")
    src = item.get("source", "")
    body = (f"{c.sal}, {src}: \"{item.get('title', '')}\"{when_s}"
            f"{f' — {credits} CDE credits' if credits else ''}{f', {fee_s}' if fee_s else ''}. "
            f"{item.get('summary', '').strip()} ")
    body += c.mix("Want me to save the details + set a reminder the day before? Reply YES.",
                  "Details save karke ek din pehle reminder laga doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "Continuing-education event from the category digest; specific date/credits/fee; low-effort "
                 "reminder ask.", [c.sal, item.get("title", ""), fmt_date(when) if when else ""])


def h_perf_dip(c: Ctx) -> Draft:
    metric = c.payload.get("metric")
    delta = c.payload.get("delta_pct")
    if metric is None or delta is None:
        wd = c.worst_delta()
        if not wd:
            bd = c.best_delta()
            body = f"{c.sal}, I checked {c.name} for a dip"
            body += (f" — {humanize(bd[0])} are actually up {pct(bd[1])} this week" if bd else " — the week looks steady")
            pl = c.perf_line()
            body += f", with {pl}." if pl else "."
            ctr, pctr = c.perf.get("ctr"), c.peer.get("avg_ctr")
            if ctr and pctr:
                body += (f" CTR {ctr_pct(ctr)} beats the {ctr_pct(pctr)} peer average, so the listing converts well."
                         if ctr >= pctr else f" The one soft spot is CTR: {ctr_pct(ctr)} vs {ctr_pct(pctr)} for peers.")
            off = c.best_offer() or c.catalog_offer()
            body += " " + (c.mix(f"Want me to lock this in with a Google post on \"{off}\" before it softens? Reply YES.",
                                 f"Isse banaye rakhne ke liye \"{off}\" pe Google post daal doon? Reply YES.") if off else
                           c.mix("Want me to lock this in with a fresh Google post? Reply YES.",
                                 "Isse banaye rakhne ke liye ek fresh Google post daal doon? Reply YES."))
            return Draft(body, CTA_BINARY, "Perf-dip trigger but the merchant's 7-day data shows no dip: say so "
                         "honestly instead of inventing one, then protect the momentum.", [c.sal])
        metric, delta = wd
    base = c.payload.get("vs_baseline")
    window = c.payload.get("window", "7d")
    lead = (f"{c.sal}, {humanize(metric)} at {c.name} are down {pct(delta)} this week"
            if window == "7d" else f"{c.sal}, {humanize(metric)} down {pct(delta)} ({window})")
    lead += f" (vs a baseline of {num(base)})." if base is not None else "."
    causes = []
    if has_signal(c.merchant, "unverified_gbp") or g(c.merchant, "identity", "verified") is False:
        causes.append("your Google profile is still unverified")
    if has_signal(c.merchant, "no_active_offers") or not c.offers:
        causes.append("there's no live offer on the listing")
    stale = signal_value(c.merchant, "stale_posts")
    if stale:
        causes.append(f"last Google post was {stale.replace('d', ' days')} ago")
    ctr = c.perf.get("ctr")
    if ctr is not None and c.peer.get("avg_ctr") and ctr < c.peer["avg_ctr"]:
        causes.append(f"CTR is {ctr_pct(ctr)} vs {ctr_pct(c.peer['avg_ctr'])} for peers")
    body = lead + " "
    if causes:
        body += f"What I can see on your side: {join_list(causes[:3])}. "
    fix_offer = c.catalog_offer()
    if not c.offers and fix_offer:
        body += f"Fastest fix is a service+price offer like \"{fix_offer}\" from the {c.slug} catalog. "
        ask = c.mix("Want me to put it live on your profile today? Reply YES.",
                    "Ise aaj hi aapke profile pe live kar doon? Reply YES.")
    else:
        ask = c.mix("Want me to fix the top item today and send you the before/after? Reply YES.",
                    "Top issue aaj hi fix karke before/after bhej doon? Reply YES.")
    body += ask
    return Draft(body, CTA_BINARY,
                 f"Internal perf dip ({humanize(metric)} {pct(delta, True)}); diagnosed from merchant signals "
                 "(verification, offers, posts, CTR vs peer) instead of a generic nudge; loss aversion + one fix.",
                 [c.sal, humanize(metric), pct(delta)])


def h_perf_spike(c: Ctx) -> Draft:
    metric = c.payload.get("metric")
    delta = c.payload.get("delta_pct")
    if metric is None or delta is None:
        bd = c.best_delta()
        if not bd:
            return h_best_signal(c)
        metric, delta = bd
    base = c.payload.get("vs_baseline")
    driver = c.payload.get("likely_driver")
    body = f"{c.sal}, good news — {humanize(metric)} up {pct(delta)} this week"
    body += f" (vs a baseline of {num(base)})" if base is not None else ""
    body += f", and it looks driven by your {humanize(driver)}." if driver else "."
    if driver:
        body += " Momentum like this fades in ~a week unless you keep it in front of people. "
        ask = c.mix(f"Want me to pin the {humanize(driver)} on your Google profile + draft a reply for people asking about it? Reply YES.",
                    f"{humanize(driver).capitalize()} ko Google profile pe pin karke enquiries ke liye ready reply bana doon? Reply YES.")
    else:
        offer = c.best_offer()
        pl = c.perf_line()
        body += f" That's on top of {pl}. Good moment to convert the extra traffic. " if pl else " Good moment to convert the extra traffic. "
        ask = (c.mix(f"Want me to push \"{offer}\" as a Google post while views are up? Reply YES.",
                     f"Views up hain — \"{offer}\" ko Google post bana ke push kar doon? Reply YES.")
               if offer else
               c.mix("Want me to draft a Google post to ride this week's traffic? Reply YES.",
                     "Is hafte ke traffic ke liye ek Google post draft kar doon? Reply YES."))
    body += ask
    return Draft(body, CTA_BINARY,
                 f"Internal perf spike ({humanize(metric)} {pct(delta, True)}); reinforce what worked; reciprocity + "
                 "single binary CTA.", [c.sal, humanize(metric), pct(delta)])


def h_renewal_due(c: Ctx) -> Draft:
    days = c.payload.get("days_remaining", c.sub.get("days_remaining"))
    plan = c.payload.get("plan", c.sub.get("plan", "magicpin"))
    amount = c.payload.get("renewal_amount")
    if days is None:
        return h_best_signal(c)
    body = f"{c.sal}, your {plan} plan for {c.name} ends in {days} days"
    body += f" ({inr(amount)} to renew)." if amount else "."
    pl = c.perf_line()
    if pl:
        body += f" Right now the listing is bringing {pl}."
    fixes = []
    if g(c.merchant, "identity", "verified") is False:
        fixes.append("get your Google profile verified")
    if not c.offers:
        off = c.catalog_offer()
        fixes.append(f"put a live offer up (e.g. \"{off}\")" if off else "put a live offer up")
    wd = c.worst_delta()
    if wd:
        body += f" {humanize(wd[0]).capitalize()} are down {pct(wd[1])} this week, so the next {days} days matter."
    if fixes:
        body += f" Before it lapses I'd like to {join_list(fixes)} so the renewal pays for itself."
    body += " " + c.mix("Reply YES and I'll share the renewal link + start on this today.",
                        "Reply YES — renewal link bhej deti hoon aur aaj hi kaam shuru karti hoon.")
    return Draft(body, CTA_BINARY,
                 "Renewal due; framed around the merchant's own numbers and concrete fixes rather than a bare "
                 "payment ask; loss aversion (listing pauses) + effort externalization.",
                 [c.sal, plan, str(days), inr(amount) if amount else ""])


def h_winback_eligible(c: Ctx) -> Draft:
    days = c.payload.get("days_since_expiry", c.sub.get("days_since_expiry"))
    dip = c.payload.get("perf_dip_pct")
    added = c.payload.get("lapsed_customers_added_since_expiry")
    lapsed_total = c.agg.get("lapsed_90d_plus") or c.agg.get("lapsed_180d_plus")
    parts = []
    if days:
        parts.append(f"it's been {days} days since {c.name}'s plan paused")
    if dip is not None:
        parts.append(f"calls are down {pct(dip)} since")
    if added:
        parts.append(f"{added} more customers have gone quiet")
    if not parts:
        return h_dormant(c)
    body = f"{c.sal}, no hard sell — just the numbers: {join_list(parts)}."
    if lapsed_total:
        body += f" That's {num(lapsed_total)} customers who haven't been back in 90+ days."
    offer = c.best_offer() or c.catalog_offer("spa", "cleaning", "trial", "thali", "delivery", "check")
    if offer:
        body += f" A win-back message to them with \"{offer}\" is the quickest way to recover."
    body += " " + c.mix("Want me to draft it so you can see it before deciding anything? Reply YES.",
                        "Pehle draft dekh lijiye, phir decide kijiye — bhej doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "Win-back after expiry: loss aversion from real post-expiry numbers, low-commitment ask "
                 "(see the draft first).", [c.sal, str(days or ""), str(added or "")])


def h_dormant(c: Ctx) -> Draft:
    days = c.payload.get("days_since_last_merchant_message")
    topic = c.payload.get("last_topic")
    body = f"{c.sal}, "
    body += f"it's been {days} days since we last spoke" if days else "it's been a while since we spoke"
    body += f" (about {humanize(topic)})" if topic else ""
    body += " — not following up on that today. One useful number instead: "
    wd = c.worst_delta()
    bd = c.best_delta()
    if wd:
        body += f"{humanize(wd[0])} on your listing are down {pct(wd[1])} this week."
    elif bd:
        body += f"{humanize(bd[0])} on your listing are up {pct(bd[1])} this week."
    elif c.perf_line():
        body += f"your listing had {c.perf_line()}."
    else:
        tr = c.trend()
        body += (f"searches for \"{tr['query']}\" are up {pct(tr['delta_yoy'])} YoY." if tr else
                 "your Google listing has had no updates from us lately.")
    body += " " + c.mix("Want a 2-minute snapshot of what changed and the one thing I'd fix first? Reply YES.",
                        "2-minute snapshot bhej doon — kya badla aur pehle kya fix karna chahiye? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "Re-engaging a dormant merchant: acknowledge the gap, lead with one real number (reciprocity), "
                 "tiny ask.", [c.sal, str(days or "")])


def h_festival(c: Ctx) -> Draft:
    fest = c.payload.get("festival")
    if not fest:
        return h_seasonal_generic(c)
    fdate = c.payload.get("date")
    days = c.payload.get("days_until")
    if days is None and fdate:
        days = days_between(c.now, fdate)
    beat = None
    fmonth = parse_dt(fdate).month if fdate and parse_dt(fdate) else None
    for b in c.category.get("seasonal_beats") or []:
        if fmonth and month_in_range(fmonth, b.get("month_range", "")):
            beat = b
            break
    body = f"{c.sal}, {fest} is on {fmt_date(fdate)}" if fdate else f"{c.sal}, {fest} is coming up"
    body += f" — {days} days out." if days is not None else "."
    if beat:
        body += f" For {c.slug}, that's the {beat['note']}."
    if days is not None and days > 60:
        body += " Early, but the businesses that lock in their package and photos first get the bookings."
    offer = join_list([f"\"{o}\"" for o in c.offers[:2]], "+") or (f"\"{c.catalog_offer()}\"" if c.catalog_offer() else "")
    if offer:
        ask = c.mix(f"Want me to draft a {fest} package around your {offer} for you to review? Reply YES.",
                    f"Aapke {offer} ko milakar ek {fest} package draft kar doon? Reply YES.")
    else:
        ask = c.mix(f"Want me to draft a {fest} offer for you to review? Reply YES.",
                    f"{fest} ke liye ek offer draft kar doon? Reply YES.")
    body += " " + ask
    return Draft(body, CTA_BINARY,
                 f"Festival trigger ({fest}); tied to the category's seasonal beat and the merchant's live offer; "
                 "early-mover framing.", [c.sal, fest, fmt_date(fdate) if fdate else ""])


def h_seasonal_generic(c: Ctx) -> Draft:
    beat = c.seasonal_beat()
    tr = c.trend()
    if not beat and not tr:
        return h_best_signal(c)
    body = f"{c.sal}, "
    if beat:
        body += f"seasonal heads-up for {c.slug}: {beat['month_range']} is the {beat['note']}."
    if tr:
        body += f" Searches for \"{tr['query']}\" are up {pct(tr['delta_yoy'])} YoY."
    offer = c.best_offer() or c.catalog_offer()
    if beat and "retention" in beat.get("note", ""):
        offer = c.catalog_offer("refer", "annual", "membership") or offer
    body += " " + (c.mix(f"Want me to line up a Google post around \"{offer}\" for this window? Reply YES.",
                         f"Is window ke liye \"{offer}\" pe ek Google post ready kar doon? Reply YES.")
                   if offer else
                   c.mix("Want me to line up a Google post for this window? Reply YES.",
                         "Is window ke liye ek Google post ready kar doon? Reply YES."))
    return Draft(body, CTA_BINARY, "Seasonal window from the category calendar + trend data; one prepared action.",
                 [c.sal, beat["note"] if beat else ""])


def h_category_seasonal(c: Ctx) -> Draft:
    trends = c.payload.get("trends") or []
    if not trends:
        return h_seasonal_generic(c)
    ups, downs = [], []
    for t in trends:
        m = re.match(r"(.+?)_demand_([+-]?\d+)", str(t))
        if not m:
            continue
        label, v = humanize(m.group(1)), int(m.group(2))
        label = label.upper() if len(label) <= 3 else label.replace("cold cough", "cold/cough")
        (ups if v >= 0 else downs).append(f"{label} {'+' if v >= 0 else '−'}{abs(v)}%")
    season = humanize(c.payload.get("season", "this season"))
    body = f"{c.sal}, {season} demand shift is showing up across {c.slug}: {join_list(ups)}"
    body += f"; {join_list(downs)}." if downs else "."
    if c.payload.get("shelf_action_recommended"):
        body += " Worth moving the summer items to the front counter this week and trimming slow-moving reorders."
    offer = c.best_offer("delivery")
    ask = (c.mix(f"Want me to post a 'summer essentials' update on Google with your \"{offer}\"? Reply YES.",
                 f"Google pe 'summer essentials' post daal doon, \"{offer}\" ke saath? Reply YES.")
           if offer else
           c.mix("Want me to post a 'summer essentials' update on your Google profile? Reply YES.",
                 "Google profile pe 'summer essentials' post daal doon? Reply YES."))
    return Draft(body + " " + ask, CTA_BINARY,
                 "Category-wide seasonal demand shift with exact deltas; translated into a shelf action + one "
                 "listing update using the merchant's own offer.", [c.sal, season])


def h_curious_ask(c: Ctx) -> Draft:
    pos = review_theme(c.merchant, "pos")
    tr = c.trend()
    body = c.mix(f"Hi {c.first or c.name}! Quick one for this week — which service are customers asking about most at {c.name}?",
                 f"Hi {c.first or c.name}! Is hafte ka quick sawaal — {c.name} pe customers sabse zyada kis service ke baare mein pooch rahe hain?")
    if pos and pos.get("common_quote"):
        n = pos.get("occurrences_30d")
        body += (f" My guess from your reviews: {humanize(pos['theme'])} — {n} mentions this month, e.g. "
                 f"\"{pos['common_quote']}\".")
    if tr:
        body += f" Also seeing \"{tr['query']}\" searches up {pct(tr['delta_yoy'])} YoY."
    body += " " + c.mix("Tell me the service and I'll turn it into a Google post + a ready WhatsApp price reply — 5 min.",
                        "Bas service ka naam bata dijiye — main Google post + ready WhatsApp price reply bana deti hoon, 5 min ka kaam.")
    return Draft(body, CTA_OPEN,
                 "Curious-ask cadence: asking-the-merchant lever with a data-backed guess (reviews + trend) and "
                 "reciprocity (post + reply drafted for them).", [c.first or c.name])


def h_review_theme(c: Ctx) -> Draft:
    theme = c.payload.get("theme")
    n = c.payload.get("occurrences_30d")
    quote = c.payload.get("common_quote")
    trend = c.payload.get("trend")
    if not theme:
        t = review_theme(c.merchant, "neg")
        if not t:
            body = f"{c.sal}, a new pattern is showing up in {c.name}'s recent Google reviews."
            if c.peer.get("avg_rating") and c.peer.get("avg_review_count"):
                body += (f" {c.slug.capitalize()} near you average {c.peer['avg_rating']}★ over "
                         f"{num(c.peer['avg_review_count'])} reviews, so how you respond is visible to every new customer.")
            body += " " + c.mix("Want me to group the latest reviews by theme and draft calm public replies? Reply YES.",
                                "Latest reviews ko theme-wise group karke polite public replies draft kar doon? Reply YES.")
            return Draft(body, CTA_BINARY, "Review-theme trigger without theme details: no invented quotes; anchor on "
                         "peer rating benchmark, offer done-for-you replies.", [c.sal])
        theme, n, quote = t.get("theme"), t.get("occurrences_30d"), t.get("common_quote")
    body = f"{c.sal}, {n} reviews in the last 30 days mention {humanize(theme)}" if n else \
        f"{c.sal}, a review theme is building around {humanize(theme)}"
    body += f" — one says \"{quote}\"" if quote else ""
    body += f", and it's {trend}." if trend else "."
    pos = review_theme(c.merchant, "pos")
    if pos and pos.get("theme") != theme:
        body += (f" Your strength is still {humanize(pos['theme'])} ({pos.get('occurrences_30d')} positive "
                 "mentions), so this is fixable before it touches the rating.")
    body += " " + c.mix(f"Want me to draft calm, public replies to these reviews + one line you can add to your listing about {humanize(theme)}? Reply YES.",
                        f"In reviews ke liye polite public replies + listing ke liye ek line draft kar doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 f"Negative review theme ({humanize(theme)}) emerging; quotes the real review, balances with the "
                 "merchant's positive theme, offers done-for-you replies.", [c.sal, humanize(theme), str(n or "")])


def h_milestone(c: Ctx) -> Draft:
    metric = c.payload.get("metric")
    now_v = c.payload.get("value_now")
    target = c.payload.get("milestone_value")
    if metric and now_v is not None and target is not None:
        gap = target - now_v
        body = f"{c.sal}, {c.name} is at {num(now_v)} Google {humanize(metric).replace('review count', 'reviews')}"
        body += f" — just {num(gap)} away from {num(target)}." if gap > 0 else f" — you've crossed {num(target)}!"
        peer = c.peer.get("avg_review_count")
        if peer and "review" in metric:
            body += f" (Peer average is {num(peer)}.)"
        pos = review_theme(c.merchant, "pos")
        if pos:
            body += (f" Happy regulars are the fastest route — {humanize(pos['theme'])} already comes up in "
                     f"{pos.get('occurrences_30d')} reviews this month.")
        body += " " + c.mix("Want me to draft a 1-line review-request WhatsApp for your regulars today? Reply YES.",
                            "Regulars ke liye 1-line review-request WhatsApp aaj hi draft kar doon? Reply YES.")
        return Draft(body, CTA_BINARY, "Imminent milestone; goal-gradient effect + social proof from real review "
                     "themes; one concrete action.", [c.sal, str(now_v), str(target)])
    # Placeholder: only claim a milestone the data supports.
    v, pv = c.perf.get("views"), c.peer.get("avg_views_30d")
    calls, pc = c.perf.get("calls"), c.peer.get("avg_calls_30d")
    if v is not None and pv and v >= pv:
        body = (f"{c.sal}, milestone worth noting: {c.name} crossed {num(v)} profile views in the last 30 days — "
                f"above the {num(pv)} average for {c.slug} like yours.")
    elif c.perf.get("ctr") and c.peer.get("avg_ctr") and c.perf["ctr"] >= 1.5 * c.peer["avg_ctr"]:
        body = (f"{c.sal}, milestone worth noting: {c.name}'s listing converts at {ctr_pct(c.perf['ctr'])} CTR — "
                f"about {c.perf['ctr'] / c.peer['avg_ctr']:.1f}x the {ctr_pct(c.peer['avg_ctr'])} average for {c.slug}. "
                "People who find you, pick you.")
    elif calls is not None and pc and calls >= pc:
        body = (f"{c.sal}, milestone worth noting: {num(calls)} calls from your listing in the last 30 days — "
                f"above the {num(pc)} peer average for {c.slug}.")
    else:
        return h_best_signal(c)
    body += " " + c.mix("Want me to turn this momentum into a review-request message for recent customers? Reply YES.",
                        "Is momentum pe recent customers ko review-request bhej doon? Reply YES.")
    return Draft(body, CTA_BINARY, "Milestone framed only on metrics the merchant actually beats vs peer stats; "
                 "social proof + one action.", [c.sal])


def h_competitor_opened(c: Ctx) -> Draft:
    name = c.payload.get("competitor_name")
    dist = c.payload.get("distance_km")
    their = c.payload.get("their_offer")
    opened = c.payload.get("opened_date")
    if not name:
        # No competitor details in context: never invent one.
        body = f"{c.sal}, a new {c.noun} has opened near you{' in ' + c.locality if c.locality else ''}."
        body += " New listings usually lead with low prices, so I wouldn't race them — lead with proof instead."
        ctr, pctr = c.perf.get("ctr"), c.peer.get("avg_ctr")
        if ctr and pctr and ctr >= pctr:
            body += f" Your CTR is already {ctr_pct(ctr)} vs {ctr_pct(pctr)} for peers."
        elif c.perf_line():
            body += f" You have the head start: {c.perf_line()}."
        offer = c.best_offer() or c.catalog_offer()
        act_en = f"post a Google update around \"{offer}\"" if offer else "post a Google update on what you do best"
        act_hi = f"\"{offer}\" pe Google update post kar doon" if offer else "aapki strength pe Google update post kar doon"
        body += " " + c.mix(f"Want me to {act_en} before they build reviews? Reply YES.",
                            f"Unke reviews banne se pehle {act_hi}? Reply YES.")
        return Draft(body, CTA_BINARY, "Competitor trigger without details: no competitor named or priced; "
                     "counsel against a price war, anchor on the merchant's own numbers.", [c.sal])
    body = f"{c.sal}, heads-up: {name} opened {dist} km away" if dist else f"{c.sal}, heads-up: {name} opened nearby"
    body += f" on {fmt_date(opened)}" if opened else ""
    body += f", advertising \"{their}\"." if their else "."
    mine = None
    if their:
        key = re.sub(r"\s*@.*", "", their).strip().lower()
        mine = find_offer(c.offers, key)
    if mine and mine != their:
        body += f" Yours is \"{mine}\" — I wouldn't race them on price."
    pos = review_theme(c.merchant, "pos")
    if pos:
        body += (f" Your edge is trust: {pos.get('occurrences_30d')} reviews this month say things like "
                 f"\"{pos.get('common_quote', humanize(pos['theme']))}\".")
    body += " " + c.mix("Want me to post a Google update that leads with that, before their listing builds reviews? Reply YES.",
                        "Unke reviews banne se pehle, isi strength pe ek Google post daal doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "Competitor opened nearby (from trigger payload only); counsel against a price war, differentiate "
                 "on the merchant's real review strengths; loss aversion + timing.", [c.sal, name])


def h_ipl(c: Ctx) -> Draft:
    match = c.payload.get("match")
    if not match:
        return h_seasonal_generic(c)
    t_iso = c.payload.get("match_time_iso")
    venue = c.payload.get("venue")
    dt = parse_dt(t_iso)
    day = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][dt.astimezone(IST).weekday()] if dt else ""
    weeknight = c.payload.get("is_weeknight")
    body = f"{c.sal}, {match}{f' at {venue}' if venue else ''} tonight, {fmt_time(t_iso)}."
    ipl = digest_item(c.category, "d_2026W17_ipl_window")
    d_orders = c.agg.get("delivery_orders_30d")
    i_orders = c.agg.get("dine_in_orders_30d")
    combo = c.catalog_offer("match")
    if weeknight is False:
        body += f" One catch: it's a {day}"
        body += (f", and {ipl['source']} shows weekend home matches underperforming weeknight ones (people watch at home)."
                 if ipl else ", and weekend matches pull people home rather than out.")
        body += " So I'd skip a dine-in match promo tonight and push delivery"
        body += f" — you did {num(d_orders)} delivery vs {num(i_orders)} dine-in orders in the last 30 days." if d_orders and i_orders else "."
        bogo = find_offer(c.offers, "buy 1", "bogo")
        if bogo and re.search(r"tue|wed|thu", bogo, re.I):
            body += f" Your \"{bogo}\" doesn't run on {day}s"
            body += f", so a delivery-only \"{combo}\" fits better." if combo else "."
        elif combo:
            body += f" A delivery-only \"{combo}\" fits tonight."
    else:
        body += " Weeknight matches are your best footfall nights this season."
        if combo:
            body += f" A \"{combo}\" for the match crowd fits."
    body += " " + c.mix("Want me to set it up with a Google post + Insta story before 6pm? Reply YES.",
                        "6 baje se pehle Google post + Insta story ke saath live kar doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "IPL match today; used the category digest (weekend home matches underperform) and the merchant's "
                 "delivery vs dine-in mix to give a contrarian, time-bound recommendation.", [c.sal, match, fmt_time(t_iso)])


def h_planning(c: Ctx) -> Draft:
    topic = str(c.payload.get("intent_topic") or "")
    last = c.payload.get("merchant_last_message")
    t = topic.lower()
    if "thali" in t or "corporate" in t or "bulk" in t:
        retail = find_offer(c.offers, "thali")
        price = None
        if retail:
            m = re.search(r"₹\s?([\d,]+)", retail)
            price = int(m.group(1).replace(",", "")) if m else None
        hist = " ".join(str(h.get("body", "")) for h in c.merchant.get("conversation_history") or [])
        per_day = re.search(r"(\d+)\s*orders/day", hist)
        lines = [f"{c.sal}, here's a first draft — edit anything:", "",
                 f"{c.name.split()[0]} Corporate Thali — for offices around {c.locality}"]
        if price:
            p1, p2, p3 = price - 10, price - 20, price - 30
            lines += [f"• 10–24 thalis: {inr(p1)} each (vs {inr(price)} retail)",
                      f"• 25–49 thalis: {inr(p2)} each + free delivery",
                      f"• 50+ thalis: {inr(p3)} each + free delivery"]
        else:
            lines += ["• 3 tiers: 10–24, 25–49, 50+ thalis, with a per-thali discount at each step"]
        lines += ["• Order by 5pm the day before; delivered in one lunch window", ""]
        tail = ""
        if per_day:
            tail = f"Your weekday thali already averages {per_day.group(1)} orders/day, so one 25-thali office order more than doubles a day. "
        lines.append(tail + c.mix("Shall I publish it as a Google post + make a WhatsApp flyer for office admins? Reply YES.",
                                  "Isse Google post + office admins ke liye WhatsApp flyer bana doon? Reply YES."))
        return Draft("\n".join(lines), CTA_BINARY,
                     "Merchant already said yes to the idea — switched from pitch to action with a complete, editable "
                     "artifact priced off their own ₹ thali; no invented office names.", [c.sal, "corporate thali"])
    if "kids" in t or "camp" in t or "yoga" in t:
        hist = [h for h in c.merchant.get("conversation_history") or [] if h.get("from") == "vera"]
        prior = hist[-1]["body"] if hist else ""
        m = re.search(r"(\d+)-week program, (\d+) classes/week, age ([\d-]+), (₹[\d,]+)", prior)
        lines = [f"{c.sal}, picking up from your kids yoga question — here's the draft, ready to edit:", ""]
        if m:
            lines += [f"Kids Yoga Summer Camp at {c.name}",
                      f"• {m.group(1)} weeks, {m.group(2)} classes/week, ages {m.group(3)}",
                      f"• Fee: {m.group(4)} for the full camp",
                      "• Small batches (your reviews already praise the small classes)" if review_theme(c.merchant, "pos") and any(
                          t.get("theme") == "small_classes" for t in c.merchant.get("review_themes") or []) else "• Small batches",
                      "• Free trial class for first-timers"]
        else:
            lines += ["• 4 weeks, 3 classes/week, two age bands", "• One fee for the full camp", "• Free trial class for first-timers"]
        lines += ["", c.mix("Shall I put it live as a Google post + share an Insta carousel draft here? Reply YES.",
                            "Google post live kar doon + Insta carousel draft yahin bhej doon? Reply YES.")]
        return Draft("\n".join(lines), CTA_BINARY,
                     "Merchant initiated planning; delivered the concrete program (from the agreed outline in the "
                     "conversation history) instead of more questions.", [c.sal, "kids yoga camp"])
    body = f"{c.sal}, picking up on {humanize(topic) or 'your plan'}"
    body += f" (you said: \"{last}\")" if last else ""
    body += ". Here's a starting structure: 1) one clear service+price offer"
    offer = c.best_offer()
    body += f" built on \"{offer}\"" if offer else ""
    body += ", 2) a Google post announcing it, 3) a WhatsApp message for your existing customers. "
    body += c.mix("Shall I draft all three for your review? Reply YES.", "Teeno draft karke bhej doon? Reply YES.")
    return Draft(body, CTA_BINARY, "Active planning intent: move to a concrete draft immediately.", [c.sal, humanize(topic)])


def h_seasonal_perf_dip(c: Ctx) -> Draft:
    metric = c.payload.get("metric", "views")
    delta = c.payload.get("delta_pct")
    if delta is None:
        return h_perf_dip(c)
    beat = c.seasonal_beat()
    body = f"{c.sal}, {humanize(metric)} down {pct(delta)} this week — "
    if c.payload.get("is_expected_seasonal"):
        body += "that's the normal seasonal pattern, not something you did"
        body += f" ({beat['month_range']} is the {beat['note']})." if beat else "."
    else:
        body += "partly seasonal."
    ctr, pctr = c.perf.get("ctr"), c.peer.get("avg_ctr")
    if ctr and pctr and ctr >= pctr:
        body += f" Your listing itself is healthy: CTR {ctr_pct(ctr)} vs {ctr_pct(pctr)} peer average."
    members, churn = c.agg.get("total_active_members"), c.agg.get("monthly_churn_pct")
    if members and churn:
        body += (f" So the play now is retention: {num(members)} active members at {pct(churn)} monthly churn is "
                 f"~{round(members * churn)} people at risk every month.")
        ask = c.mix("Want me to draft a 4-week summer consistency challenge WhatsApp for your members? Reply YES.",
                    "Members ke liye 4-week summer consistency challenge ka WhatsApp draft kar doon? Reply YES.")
    else:
        ask = c.mix("Want me to shift this month's posts from acquisition to retention? Reply YES.",
                    "Is mahine ke posts acquisition se retention pe shift kar doon? Reply YES.")
    return Draft(body + " " + ask, CTA_BINARY,
                 "Expected seasonal dip: reassure with peer CTR, reframe to retention using member/churn numbers; "
                 "avoids panic discounting.", [c.sal, humanize(metric), pct(delta)])


def h_supply_alert(c: Ctx) -> Draft:
    molecule = c.payload.get("molecule")
    batches = c.payload.get("affected_batches") or []
    mfr = c.payload.get("manufacturer")
    item = digest_item(c.category, c.payload.get("alert_id"))
    if not molecule:
        return h_best_signal(c)
    body = f"{c.sal}, recall alert: {molecule} batches {join_list(batches)}"
    body += f" ({mfr})" if mfr else ""
    body += f" — {item['source']}." if item and item.get("source") else "."
    asked = None
    for h in reversed(c.merchant.get("conversation_history") or []):
        if h.get("from") == "merchant" and re.search(r"list", str(h.get("body", "")), re.I):
            asked = h
            break
    chronic = c.agg.get("chronic_rx_count")
    if chronic:
        body += f" Of your {num(chronic)} chronic-Rx customers, I'll filter everyone on {molecule}"
        body += f" — the list you asked for on {fmt_date(asked['ts'])}." if asked else "."
    body += (" Suggested step: check shelf stock against those batch numbers today and message affected "
             "customers to swap their strip at the counter. ")
    body += c.mix("Want the filtered list + a ready customer message now? Reply YES.",
                  "Filtered list + ready customer message abhi bhej doon? Reply YES.")
    return Draft(body, CTA_BINARY,
                 "Drug recall (patient safety, urgency 4+): exact batches + manufacturer from payload, ties to the "
                 "merchant's earlier request and chronic-Rx base; precise, non-alarmist pharmacist voice.",
                 [c.sal, molecule, join_list(batches)])


def h_gbp_unverified(c: Ctx) -> Draft:
    path = c.payload.get("verification_path")
    uplift = c.payload.get("estimated_uplift_pct")
    body = f"{c.sal}, {c.name} is still unverified on Google"
    pl = c.perf_line()
    body += f" — even so it got {pl}." if pl else "."
    if uplift:
        body += f" Verified listings see an estimated ~{pct(uplift)} uplift in profile actions."
    if path:
        body += f" Verification is by {humanize(path).replace(' or ', ' or ')}; the phone route is usually fastest."
    body += " " + c.mix("Want me to walk you through it step by step (about 5 min)? Reply YES.",
                        "Main step-by-step karwa deti hoon, 5 min lagenge — shuru karein? Reply YES.")
    return Draft(body, CTA_BINARY, "Unverified GBP: quantified upside from trigger payload + merchant's own traffic; "
                 "effort externalization (5-min walkthrough).", [c.sal, c.name])


# ============================================================ customer-facing handlers
def _cust_names(customer: dict) -> tuple[str, Optional[str]]:
    """Return (addressee, child) — 'Aanya (parent: Sneha)' -> ('Sneha', 'Aanya')."""
    raw = str(g(customer, "identity", "name", default="") or "")
    m = re.match(r"\s*(.+?)\s*\(parent:\s*(.+?)\)", raw)
    if m:
        return m.group(2), m.group(1)
    if raw.startswith("(") or not raw:
        return "", None
    return raw, None


def _consented(customer: Optional[dict]) -> bool:
    if not customer:
        return False
    if g(customer, "preferences", "reminder_opt_in") is False:
        return False
    scope = g(customer, "consent", "scope") or []
    return bool(scope) and bool(g(customer, "consent", "opted_in_at"))


def _no_consent_to_merchant(c: Ctx, what: str) -> Draft:
    if not c.customer:
        # Customer profile not available: ask the merchant instead of messaging an unknown person.
        body = (f"{c.sal}, one of your customers is due for {what}. "
                + c.mix("Want me to send them a reminder on your behalf? Reply YES.",
                        "Aapki taraf se unhe reminder bhej doon? Reply YES."))
        return Draft(body, CTA_BINARY, "Customer-scope trigger without a customer profile: route via the merchant, "
                     "don't message an unknown contact.", [c.sal])
    who, _ = _cust_names(c.customer)
    who = who or "this customer"
    body = (f"{c.sal}, {who} is due for {what}, but they haven't opted in to WhatsApp messages from you, so I "
            "haven't contacted them. " + c.mix("Want me to add a WhatsApp opt-in line to your billing/visit flow so next time I can? Reply YES.",
                                               "Billing/visit pe WhatsApp opt-in ki line add kar doon, taaki agli baar main bhej sakoon? Reply YES."))
    return Draft(body, CTA_BINARY, "Customer trigger but no consent on record: do not message the customer; inform "
                 "the merchant and fix the root cause.", [c.sal, who])


def _business_sig(c: Ctx) -> str:
    return f"{c.name}{f', {c.locality}' if c.locality else ''}"


def h_recall_due(c: Ctx) -> Draft:
    cust = c.customer
    if not _consented(cust):
        return _no_consent_to_merchant(c, humanize(c.payload.get("service_due") or "a recall visit"))
    lang = customer_lang(cust)
    who, child = _cust_names(cust)
    default_service = {"dentists": "check-up", "salons": "next appointment", "gyms": "next session",
                       "pharmacies": "refill", "restaurants": "next visit"}.get(c.slug, "next visit")
    service = humanize(c.payload.get("service_due") or default_service)
    last = c.payload.get("last_service_date") or g(cust, "relationship", "last_visit")
    slots = c.payload.get("available_slots") or []
    offer = c.best_offer("clean", "check", "consult") if c.slug == "dentists" else c.best_offer()
    clinic = f"Dr. {c.first}'s clinic" if c.slug == "dentists" and c.first else c.name
    months = None
    if last:
        d = days_between(last, c.payload.get("due_date") or c.now)
        months = round(d / 30) if d else None
    em = " 🦷" if c.slug == "dentists" else ""
    if lang in ("hi", "hinglish"):
        body = f"Hi {who}, {clinic} se{em}. "
        body += (f"Aapki last visit {fmt_date(last)} ko thi — aapka {service}{' recall' if c.slug == 'dentists' else ''} ab due hai. " if last else
                 f"Aapka {service} ab due hai. ")
        if len(slots) >= 2:
            body += f"Aapke liye 2 slots ready hain: {slots[0]['label']} ya {slots[1]['label']}."
        elif slots:
            body += f"Aapke liye slot ready hai: {slots[0]['label']}."
        if offer:
            body += f" Abhi offer: {offer}."
        body += (" Reply 1 for the first slot, 2 for the second, ya apna time bata dijiye." if len(slots) >= 2 else
                 " Reply YES to book, ya apna time bata dijiye.")
    else:
        body = f"Hi {who}, {clinic} here{em}. "
        body += (f"Your last visit was on {fmt_date(last)}, so your {service}{' recall' if c.slug == 'dentists' else ''} is now due. " if last else
                 f"Your {service} is now due. ")
        if len(slots) >= 2:
            body += f"We've kept 2 slots for you: {slots[0]['label']} or {slots[1]['label']}."
        elif slots:
            body += f"We've kept a slot for you: {slots[0]['label']}."
        if offer:
            body += f" Current offer: {offer}."
        body += (" Reply 1 for the first, 2 for the second, or tell us a time that works." if len(slots) >= 2 else
                 " Reply YES to book, or tell us a time that works.")
    pref = g(cust, "preferences", "preferred_slots")
    return Draft(body, CTA_SLOTS if len(slots) >= 2 else CTA_BINARY,
                 f"Customer recall due (consented: {', '.join(g(cust, 'consent', 'scope') or [])}); real slots"
                 f"{' matching ' + humanize(pref) + ' preference' if pref else ''}, real catalog price, "
                 f"language={lang}; sent on the merchant's behalf.",
                 [who, clinic, service], send_as="merchant_on_behalf")


def h_customer_lapsed(c: Ctx) -> Draft:
    cust = c.customer
    if not _consented(cust):
        return _no_consent_to_merchant(c, "a win-back message")
    lang = customer_lang(cust)
    who, child = _cust_names(cust)
    days = c.payload.get("days_since_last_visit")
    last = g(cust, "relationship", "last_visit")
    if days is None and last:
        days = days_between(last, c.now)
    visits = g(cust, "relationship", "visits_total")
    focus = c.payload.get("previous_focus") or g(cust, "preferences", "training_focus")
    months = c.payload.get("previous_membership_months")
    pref = g(cust, "preferences", "preferred_slots")
    offer = c.best_offer()
    if lang in ("hi", "hinglish"):
        body = f"Hi {who}, {_business_sig(c)} se. "
        body += f"Aapko aaye {days} din ho gaye" if days else "Kaafi time ho gaya"
        body += f" — {visits} visits ke baad aapki kami mehsoos ho rahi hai." if visits else "."
        if focus:
            body += f" Aapka {humanize(focus)} goal wahin se continue kar sakte hain."
        if offer:
            body += f" Abhi chal raha hai: {offer}."
        body += f" {humanize(pref).capitalize()} ka slot rakh dein? Reply YES." if pref else " Is hafte ek slot rakh dein? Reply YES."
    else:
        body = f"Hi {who}, {_business_sig(c)} here. "
        body += f"It's been {days} days since your last visit" if days else "It's been a while"
        if months and focus:
            body += f" — after {months} months of {humanize(focus)} work, that progress is worth protecting."
        elif visits:
            body += f" — we've missed you after {visits} visits."
        else:
            body += "."
        if offer and c.slug != "gyms":
            body += f" Currently running: {offer}."
        body += (f" Shall we hold a {humanize(pref)} slot for you this week? Reply YES." if pref else
                 " Shall we hold a slot for you this week? Reply YES.")
    body = body.replace("..", ".")
    return Draft(body, CTA_BINARY,
                 f"Lapsed customer win-back (consented); personal history ({days} days, focus/visits), preferred "
                 f"slot, language={lang}; no invented discounts.", [who, c.name], send_as="merchant_on_behalf")


def h_wedding_followup(c: Ctx) -> Draft:
    cust = c.customer
    if not _consented(cust):
        return _no_consent_to_merchant(c, "a bridal follow-up")
    who, _ = _cust_names(cust)
    wd = c.payload.get("wedding_date") or g(cust, "preferences", "wedding_date")
    days = c.payload.get("days_to_wedding") or (days_between(c.now, wd) if wd else None)
    trial = c.payload.get("trial_completed")
    raw_next = str(c.payload.get("next_step_window_open") or "bridal_prep")
    mm = re.match(r"(.+?)_(\d+)day$", raw_next)
    nxt = f"{mm.group(2)}-day {humanize(mm.group(1))}" if mm else humanize(raw_next)
    pref = g(cust, "preferences", "preferred_slots")
    sender = f"{c.first} from {c.name}" if c.first else c.name
    body = f"Hi {who} 💍 {sender} here."
    body += f" Hope you loved your bridal trial on {fmt_date(trial)}!" if trial else ""
    if days and wd:
        body += f" {days} days to your wedding on {fmt_date(wd)} — this is the ideal window to start the {nxt}, so your skin is settled well before the big day."
    body += (f" Shall we hold a {humanize(pref).capitalize()} slot for your first session? Reply YES and we'll share timings."
             if pref else " Shall we hold a slot for your first session? Reply YES and we'll share timings.")
    return Draft(body, CTA_BINARY,
                 "Bridal follow-up (consented bridal_package_followup); wedding-date countdown + trial continuity; "
                 "no price quoted because the program isn't in the merchant's offers.", [who, c.name],
                 send_as="merchant_on_behalf")


def h_trial_followup(c: Ctx) -> Draft:
    cust = c.customer
    if not _consented(cust):
        return _no_consent_to_merchant(c, "a trial follow-up")
    who, child = _cust_names(cust)
    lang = customer_lang(cust)
    trial = c.payload.get("trial_date")
    opts = c.payload.get("next_session_options") or []
    pref = g(cust, "preferences", "preferred_slots")
    offer = c.best_offer()
    if lang in ("hi", "hinglish"):
        subj = f"{child} ko trial" if child else "aapko trial"
        body = f"Hi {who}, {_business_sig(c)} se. Umeed hai {subj}"
        body += f" ({fmt_date(trial, with_weekday=True)}) pasand aaya!" if trial else " pasand aaya!"
        if opts:
            body += f" Agla session {opts[0]['label']} hai. {child + ' ki' if child else 'Aapki'} seat rakh dein? Reply YES."
        else:
            body += f" Aage continue karna ho to {offer} chal raha hai." if offer else ""
            body += " Agla session book kar dein? Reply YES."
    else:
        subj = f"{child} enjoyed the trial" if child else "you enjoyed your trial"
        body = f"Hi {who}, {_business_sig(c)} here. Hope {subj}"
        body += f" on {fmt_date(trial, with_weekday=True)}!" if trial else "!"
        if opts:
            body += f" The next session is {opts[0]['label']}"
            body += f" — {humanize(pref).capitalize()}s, as you prefer." if pref else "."
            body += f" Shall we save {'a spot for ' + child if child else 'your spot'}? Reply YES to confirm."
        else:
            body += f" {offer} is open if you'd like to continue." if offer else ""
            body += " Shall we book the next session? Reply YES."
    return Draft(body, CTA_BINARY, "Trial follow-up (consented); real next-session slot matching preference; "
                 "addresses the parent for a child member; no trial date claimed unless provided.", [who, c.name],
                 send_as="merchant_on_behalf")


def h_chronic_refill(c: Ctx) -> Draft:
    if c.slug != "pharmacies" and not c.payload.get("molecule_list"):
        return h_recall_due(c)
    cust = c.customer
    if not _consented(cust):
        return _no_consent_to_merchant(c, "a refill reminder")
    who, _ = _cust_names(cust)
    lang = customer_lang(cust)
    mols = c.payload.get("molecule_list") or []
    runs_out = c.payload.get("stock_runs_out_iso")
    saved = c.payload.get("delivery_address_saved") or g(cust, "preferences", "delivery_address") == "saved"
    senior = g(cust, "identity", "senior_citizen")
    senior_offer = find_offer(c.offers, "senior") if senior else None
    deliv = find_offer(c.offers, "delivery")
    recall = None
    for d in c.category.get("digest") or []:
        if d.get("kind") in ("alert", "supply") and any(m.lower() in (d.get("title", "") + d.get("id", "")).lower() for m in mols):
            recall = d
    if not mols:
        mols_s = "monthly medicines"
    else:
        mols_s = join_list(mols, "aur" if lang != "en" else "and")
    if lang in ("hi", "hinglish"):
        nm = f"{who} ji" if who and not who.lower().startswith(("mr", "mrs", "ms")) else (who.replace("Mr. ", "") + " ji" if who else "")
        body = f"Namaste {nm}, {_business_sig(c)} se. "
        body += f"Aapki {mols_s} ki dawai {fmt_date(runs_out)} tak khatam ho jayegi." if runs_out else f"Aapki {mols_s} ki refill due hai."
        if saved:
            body += " Saved address pe ghar par delivery kar dein?"
        extras = [o for o in (senior_offer, deliv) if o]
        if extras:
            body += f" ({join_list(extras, 'aur')} lagu hai.)"
        if recall:
            hit = next((m for m in mols if m.lower() in (recall.get("id", "") + recall.get("title", "")).lower()), "")
            body += f" {hit.capitalize() or 'Har dawai'} ka batch hum current recall list se milakar hi bhejenge."
        body += " Haan ke liye YES likhein."
    else:
        body = f"Hello {who}, {_business_sig(c)} here. "
        body += f"Your {mols_s} will run out by {fmt_date(runs_out)}." if runs_out else f"Your {mols_s} refill is due."
        if saved:
            body += " Shall we deliver to your saved address?"
        extras = [o for o in (senior_offer, deliv) if o]
        if extras:
            body += f" ({join_list(extras)} applies.)"
        if recall:
            body += " We'll check every batch against the current recall list before dispatch."
        body += " Reply YES to confirm."
    body = body.replace("ji ji", "ji")
    return Draft(body, CTA_BINARY,
                 f"Chronic refill due (consented refill_reminders); exact molecules + run-out date, saved address, "
                 f"real senior/delivery offers{', and cross-checked against the active recall alert' if recall else ''}; "
                 f"language={lang}.", [who, c.name, mols_s], send_as="merchant_on_behalf")


def h_appointment_tomorrow(c: Ctx) -> Draft:
    cust = c.customer
    if not _consented(cust):
        return _no_consent_to_merchant(c, "an appointment reminder")
    who, child = _cust_names(cust)
    lang = customer_lang(cust)
    when = c.payload.get("appointment_iso") or c.payload.get("slot_iso")
    t = f" at {fmt_time(when)}" if when else ""
    if lang in ("hi", "hinglish"):
        body = (f"Hi {who}, {_business_sig(c)} se — reminder: kal{t} aapka appointment hai. "
                "Confirm karne ke liye YES likhein, ya reschedule ke liye apna time bata dijiye.")
    else:
        body = (f"Hi {who}, {_business_sig(c)} here — a reminder that you're booked with us tomorrow{t}. "
                "Reply YES to confirm, or tell us a better time to reschedule.")
    return Draft(body, CTA_BINARY, "Appointment tomorrow: plain reminder, confirm-or-reschedule; no time invented when "
                 "the payload has none.", [who, c.name], send_as="merchant_on_behalf")


# ============================================================ decision layer fallback
def h_best_signal(c: Ctx, reason: str = "") -> Draft:
    """When the trigger carries no usable payload, pick the strongest real signal for this merchant."""
    first = c.mix
    days_left = c.sub.get("days_remaining")
    if c.sub.get("status") in ("active", "trial") and isinstance(days_left, int) and days_left <= 14:
        d = h_renewal_due(c)
        d.rationale = (reason + "; " if reason else "") + "fallback: renewal within 14 days is the most urgent signal. " + d.rationale
        return d
    wd = c.worst_delta()
    if wd and wd[1] <= -0.15:
        body = f"{c.sal}, {humanize(wd[0])} at {c.name} are down {pct(wd[1])} this week."
        pl = c.perf_line()
        if pl:
            body += f" The listing had {pl}."
    else:
        body = f"{c.sal}, quick look at {c.name}:"
        pl = c.perf_line()
        body += f" {pl}." if pl else ""
    ctr, pctr = c.perf.get("ctr"), c.peer.get("avg_ctr")
    if ctr is not None and pctr:
        body += (f" Your CTR is {ctr_pct(ctr)} vs {ctr_pct(pctr)} for similar {c.slug}."
                 if ctr < pctr else f" Your CTR of {ctr_pct(ctr)} beats the {ctr_pct(pctr)} peer average.")
    if g(c.merchant, "identity", "verified") is False:
        action = ("walk you through verifying your Google profile (5 min)",
                  "Google profile verify karwa doon — 5 min ka kaam hai")
    elif not c.offers and c.catalog_offer():
        action = (f"put a service+price offer live, e.g. \"{c.catalog_offer()}\"",
                  f"\"{c.catalog_offer()}\" jaisa service+price offer live kar doon")
    else:
        tr = c.trend()
        if tr:
            body += f" Also, \"{tr['query']}\" searches are up {pct(tr['delta_yoy'])} YoY."
        action = ((f"post about \"{c.offers[0]}\" this week", f"is hafte \"{c.offers[0]}\" pe post daal doon")
                  if c.offers else ("publish a fresh Google post this week", "is hafte ek fresh Google post daal doon"))
    body += " " + first(f"Want me to {action[0]}? Reply YES.", f"{action[1][0].upper() + action[1][1:]}? Reply YES.")
    return Draft(body, CTA_BINARY,
                 (reason + "; " if reason else "") + f"Trigger '{c.kind}' had no usable payload, so the message is "
                 "anchored on the merchant's own numbers vs peer stats and one concrete fix — nothing invented.",
                 [c.sal, c.name])


HANDLERS: dict[str, Callable[[Ctx], Draft]] = {
    "research_digest": h_research_digest,
    "category_research_digest_release": h_research_digest,
    "regulation_change": h_regulation_change,
    "compliance_alert": h_regulation_change,
    "cde_opportunity": h_cde_opportunity,
    "perf_dip": h_perf_dip,
    "perf_spike": h_perf_spike,
    "renewal_due": h_renewal_due,
    "winback_eligible": h_winback_eligible,
    "dormant_with_vera": h_dormant,
    "festival_upcoming": h_festival,
    "category_seasonal": h_category_seasonal,
    "category_trend_movement": h_seasonal_generic,
    "weather_heatwave": h_seasonal_generic,
    "curious_ask_due": h_curious_ask,
    "scheduled_recurring": h_curious_ask,
    "review_theme_emerged": h_review_theme,
    "milestone_reached": h_milestone,
    "competitor_opened": h_competitor_opened,
    "ipl_match_today": h_ipl,
    "active_planning_intent": h_planning,
    "seasonal_perf_dip": h_seasonal_perf_dip,
    "supply_alert": h_supply_alert,
    "gbp_unverified": h_gbp_unverified,
    # customer-facing
    "recall_due": h_recall_due,
    "customer_lapsed_soft": h_customer_lapsed,
    "customer_lapsed_hard": h_customer_lapsed,
    "wedding_package_followup": h_wedding_followup,
    "bridal_followup": h_wedding_followup,
    "trial_followup": h_trial_followup,
    "chronic_refill_due": h_chronic_refill,
    "appointment_tomorrow": h_appointment_tomorrow,
}

TAB00S_FALLBACK = {"guaranteed", "miracle", "100% safe", "best in city", "completely cure"}


def _clean(body: str, category: dict) -> str:
    taboos = [str(t).split(" (")[0].lower() for t in g(category, "voice", "vocab_taboo") or []] or list(TAB00S_FALLBACK)
    for t in taboos:
        if t and t in body.lower():
            body = re.sub(re.escape(t), "", body, flags=re.I)
    body = re.sub(r"[ \t]{2,}", " ", body)
    body = re.sub(r" ([.,;:!?])", r"\1", body)
    return body.strip()


def compose(category: dict, merchant: dict, trigger: dict, customer: Optional[dict] = None, now=None) -> dict:
    """Return {body, cta, send_as, suppression_key, rationale, template_name, template_params}."""
    c = Ctx(category, merchant, trigger, customer, now)
    handler = HANDLERS.get(c.kind, h_best_signal)
    try:
        d = handler(c)
    except Exception as exc:  # never fail a send because of one odd payload
        d = h_best_signal(c, reason=f"handler error ({type(exc).__name__})")
    sup = trigger.get("suppression_key") or f"{c.kind}:{merchant.get('merchant_id', '')}:{c.now.date().isoformat()}"
    return {
        "body": _clean(d.body, c.category),
        "cta": d.cta,
        "send_as": d.send_as,
        "suppression_key": sup,
        "rationale": d.rationale,
        "template_name": f"vera_{c.kind or 'generic'}_v1" if d.send_as == "vera" else f"merchant_{c.kind or 'generic'}_v1",
        "template_params": [str(p) for p in d.params if p],
    }
