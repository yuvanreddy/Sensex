"""
morning_report.py -- 8:45 AM pre-market report: what happened overnight and
how it is likely to hit the Indian market at 9:15.

Each section gets a verdict FOR THE INDIAN MARKET (BULLISH / BEARISH /
NEUTRAL) and the reason, then a final outlook combines them:

  1. US markets      last session (S&P, Nasdaq, Dow) + US futures right now
  2. Crude oil       Brent / WTI. Crude UP is bad for India (import bill)
  3. Bond yields     US 10y / 30y. Yields UP pull foreign money out of India
  4. Rupee vs dollar USD-INR + dollar index. Stronger rupee is good
  5. GIFT Nifty      yesterday's close, now, and the gap it points to
  6. Indian ADRs     Infosys, Wipro, HDFC Bank, ICICI Bank, Dr Reddy's, MakeMyTrip
  7. War & news      geopolitics, India and global headlines since yesterday 15:30
  8. Economic data   US / India releases since yesterday (CPI, jobs, GDP, PMI, Fed /
                     RBI) -- hotter than expected = bearish, cooler = bullish -- and
                     what is scheduled for today
  Final outlook      combined score -> expected opening + what to watch

Data: Yahoo Finance (no login needed). GIFT Nifty comes from Kite if today's
Kite login is already done (token.json from today), otherwise from the
pre-market news headlines. If ANTHROPIC_API_KEY is in .env, Claude also writes
the reasons and final view in plain words from the same data.

    python morning_report.py            # build + email + save to reports\\
    python morning_report.py --no-mail  # build + save only
    python morning_report.py --force    # run even on a weekend / NSE holiday
"""

import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

import daily_report as dr          # reuses quotes, news fetching, ranking, Claude call

FOLDER = Path(__file__).parent
REPORT_DIR = FOLDER / "reports"
IST = dr.IST

US_INDEX = [("S&P 500", "^GSPC"), ("Nasdaq", "^IXIC"), ("Dow Jones", "^DJI")]
US_FUT = [("S&P futures (now)", "ES=F"), ("Nasdaq futures (now)", "NQ=F"),
          ("Dow futures (now)", "YM=F")]
ASIA = [("Nikkei", "^N225"), ("Kospi", "^KS11"), ("Hang Seng", "^HSI")]
CRUDE = [("Brent", "BZ=F"), ("WTI", "CL=F")]
YIELDS = [("US 10y yield", "^TNX"), ("US 30y yield", "^TYX"), ("US 5y yield", "^FVX")]
FX = [("USD-INR", "INR=X"), ("Dollar index", "DX-Y.NYB")]
ADRS = [("Infosys ADR", "INFY"), ("Wipro ADR", "WIT"), ("HDFC Bank ADR", "HDB"),
        ("ICICI Bank ADR", "IBN"), ("Dr Reddy's ADR", "RDY"), ("MakeMyTrip", "MMYT")]


def _g(q):
    return dr._gnews(q)


NEWS = {
    "us": [("Google News (Wall Street)", _g('"Wall Street" OR "US stocks" OR Nasdaq OR "S&P 500"'))],
    "crude": [("Google News (crude)", _g('"crude oil" OR Brent OR OPEC'))],
    "yields": [("Google News (yields)", _g('"Treasury yields" OR "bond yields" OR "10-year yield"'))],
    "rupee": [("Google News (rupee)", _g('rupee dollar OR "rupee opens" OR "rupee closes"'))],
    "gift": [("Google News (GIFT Nifty)", _g('"GIFT Nifty"'))],
    "adr": [("Google News (ADR)", _g('"Infosys ADR" OR "Indian ADRs" OR "HDFC Bank ADR" OR "ICICI Bank ADR"'))],
    "war": [("Google News (war)", _g('war OR missile OR ceasefire OR airstrike OR Hormuz OR Ukraine OR Israel OR Iran')),
            ("Google News (border)", _g('India Pakistan OR India China border OR LoC'))],
    "india": [("Google News (India markets)", _g('Sensex OR Nifty OR "stock market" india today')),
              ("Google News (India economy)", _g('RBI OR SEBI OR GST OR inflation india')),
              ("ET Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
              ("Moneycontrol Markets", "https://www.moneycontrol.com/rss/marketreports.xml")],
    "data": [("Google News (US data)", _g('"CPI" OR "consumer price" OR PPI OR payrolls OR "jobs report" '
                                          'OR "jobless claims" OR "retail sales" OR "GDP" US economy')),
             ("Google News (Fed)", _g('FOMC OR "Fed decision" OR "Fed minutes" OR Powell OR "rate decision"')),
             ("Google News (India data)", _g('India CPI OR "retail inflation" OR WPI OR IIP OR "India GDP" '
                                             'OR "RBI policy" OR "trade deficit" OR "India PMI"'))],
    "global": [("Google News (global)", _g('"global markets" OR "Federal Reserve" OR "Wall Street" '
                                           'OR ECB OR "Bank of Japan" OR "China stimulus"'))],
}

LABEL = {1: "BULLISH", 0: "NEUTRAL", -1: "BEARISH"}
GIFT_INFO = {}        # filled by sec_gift, written to morning_log.csv

CLAUDE_PROMPT = (
    "You are writing the 8:45 AM pre-market note for an Indian index options trader "
    "(Nifty / Sensex weekly options). Indian market opens at 9:15 IST. Use ONLY the data "
    "and headlines below; never invent numbers or events. The section verdicts are "
    "rule-based -- explain them, and say plainly if a headline suggests a verdict is wrong. "
    "For economic data (CPI, jobs, GDP, PMI, Fed/RBI), give the actual vs expected figures "
    "when a headline states them, and list any release scheduled for today with its time. "
    "The opening call comes from GIFT Nifty alone (its past record is given below); the "
    "other cues are only a bias for the rest of the day. Use the gap history given below "
    "-- do not claim that gaps usually fade or usually hold unless that history says so.\n\n"
    "Write plain text (no markdown symbols), 250-350 words, with exactly these headings "
    "on their own lines, each followed by short '- ' bullets:\n"
    "OVERNIGHT IN ONE LINE\n"
    "WHY EACH CUE MATTERS FOR INDIA\n"
    "LIKELY OPENING\n"
    "WHAT TO WATCH TODAY\n\n"
    "=== DATA AND RULE-BASED VERDICTS ===\n{facts}\n\n=== OVERNIGHT HEADLINES ===\n{heads}"
)


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------
def news_window_start() -> datetime:
    """Since 15:30 on the previous TRADING day (skips weekends and NSE holidays)."""
    d = dr.previous_trading_day()
    return datetime.combine(d, datetime.min.time()).replace(hour=15, minute=30, tzinfo=IST)


def quotes(pairs):
    return {name: q for name, _, q in dr.fetch_many(pairs)}


def row(name, q, unit="", width=24):
    if not q:
        return f"  {name:<{width}} unavailable"
    return f"  {name:<{width}} {q['price']:>12,.2f}{unit}  {q['pct']:+6.2f}%"


def avg_pct(qs):
    vals = [q["pct"] for q in qs if q]
    return sum(vals) / len(vals) if vals else None


SECTION_WORDS = {
    "us": r"wall street|nasdaq|s&p|dow|us stock|us market|nvidia|fed\b|federal reserve",
    "crude": r"crude|brent|wti|\boil\b|opec",
    "yields": r"yield|treasur|bond",
    "rupee": r"^(?!.*\b(sri lanka\w*|pakistan\w*|nepal\w*|mauritius|seychelles)\b).*"
             r"(rupee|usd[- /]?inr|dollar)",
    "gift": r"gift nifty",
    "adr": r"\badrs?\b",
}


FOREIGN = re.compile(r"\b(sri lanka\w*|pakistan\w*|nepal\w*|bangladesh\w*|mauritius|leu|zloty|"
                     r"forint|rand|lira|peso|ringgit|baht|rupiah|won)\b", re.I)


def on_topic(items, key):
    """Only headlines that are actually about this section (and not about some
    other country's currency or bonds)."""
    rx = SECTION_WORDS.get(key)
    items = [i for i in items if not FOREIGN.search(i["title"])]
    return [i for i in items if re.search(rx, i["title"], re.I)] if rx else items


def headlines(items, n=3, by_coverage=False):
    """Top headlines. by_coverage=True puts the stories most outlets carried first
    (the big events), instead of the most India-relevant."""
    def key(i):
        t = i["time"] or datetime.min.replace(tzinfo=IST)
        return (i.get("copies", 0), i.get("rel", 0), t) if by_coverage else (i.get("rel", 0), t)
    best = sorted(items, key=key, reverse=True)
    out = []
    for i in best[:n]:
        t = i["time"].strftime("%a %H:%M") if i["time"] else ""
        more = f" +{i['copies']} more" if i.get("copies") else ""
        out.append(f"    - {i['title']}  [{i['source']}{more}{', ' + t if t else ''}]")
    return out


def holiday_today() -> bool:
    """NSE holiday today? Uses NSE's list (cached, so it works if NSE blocks us)."""
    return date.today().weekday() < 5 and not dr.is_trading_day(date.today())


# ---------------------------------------------------------------
# GIFT Nifty
# ---------------------------------------------------------------
def kite_if_logged_in():
    """A Kite client ONLY if today's login is already cached -- never prompts,
    so this is safe from Task Scheduler."""
    try:
        from kiteconnect import KiteConnect
        tok = json.loads((FOLDER / "token.json").read_text())
        flat = json.dumps(tok)
        if date.today().isoformat() not in flat and date.today().strftime("%d-%m-%Y") not in flat:
            return None                       # token is from an earlier day
        access = next((v for k, v in tok.items() if "access" in k.lower()), None)
        api_key = os.getenv("KITE_API_KEY")
        if not (access and api_key):
            return None
        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access)
        kite.profile()                        # cheap check that the token works
        return kite
    except Exception:
        return None


def gift_from_kite(kite):
    try:
        q = kite.quote(["NSEIX:GIFT NIFTY"])["NSEIX:GIFT NIFTY"]
        last, prev = q.get("last_price"), q.get("ohlc", {}).get("close")
        if not (last and prev) or last < 5000:      # guard against a wrong instrument
            return None
        return {"now": last, "prev_close": prev, "source": "Kite (NSE IX)"}
    except Exception:
        return None


_GIFT_LEVEL = re.compile(r"GIFT Nifty[^.;|]{0,60}?\b(\d{2},?\d{3}(?:\.\d+)?)", re.I)
_GIFT_MOVE = re.compile(r"GIFT Nifty[^.;|]{0,80}?\b(up|down|higher|lower|gains?|falls?|rises?|"
                        r"drops?|premium|discount|jumps?|slips?)\b[^.;|]{0,25}?\b(\d{1,3}(?:\.\d+)?)"
                        r"\s*(?:pts|points)", re.I)
_GIFT_MOVE2 = re.compile(r"GIFT Nifty[^.;|]{0,60}?\b(\d{1,3}(?:\.\d+)?)\s*(?:pts|points)\s*"
                         r"(higher|lower|up|down|premium|discount|ahead|below|above)", re.I)
_GIFT_WORD = re.compile(r"GIFT Nifty[^.;|]{0,60}?\b(gap[- ]up|gap[- ]down|positive|negative|"
                        r"flat|higher|lower|green|red|strong|weak|muted|cautious)\b", re.I)


def gift_from_news(items):
    """Best effort: the LATEST headline that says where GIFT Nifty is -- either a
    points move ("up 55 pts") or just a direction ("flat start", "weak start")."""
    today = [i for i in items if i["time"] and i["time"].date() == date.today()] or items
    for i in sorted(today, key=lambda i: i["time"] or datetime.min.replace(tzinfo=IST),
                    reverse=True):
        t = i["title"]
        when = i["time"].strftime("%H:%M") if i["time"] else ""
        m = _GIFT_MOVE.search(t)
        m2 = None if m else _GIFT_MOVE2.search(t)
        if m or m2:
            word, pts = (m.group(1).lower(), float(m.group(2))) if m else \
                (m2.group(2).lower(), float(m2.group(1)))
            sign = -1 if word.startswith(("down", "lower", "fall", "drop", "discount", "slip",
                                          "below")) else 1
            lvl = _GIFT_LEVEL.search(t)
            return {"points": sign * pts, "level": float(lvl.group(1).replace(",", "")) if lvl else None,
                    "headline": t, "when": when, "source": "news headline"}
        w = _GIFT_WORD.search(t)
        if w:
            w = w.group(1).lower()
            sign = 1 if w in ("gap-up", "gap up", "positive", "higher", "green", "strong") else \
                -1 if w in ("gap-down", "gap down", "negative", "lower", "red", "weak") else 0
            return {"points": None, "sign": sign, "headline": t, "when": when,
                    "source": "news headline"}
    return None


def market_shut_days():
    """Weekdays the Indian market was shut since the last session (holidays)."""
    last = dr.previous_trading_day()
    d, out = last + timedelta(days=1), []
    while d < date.today():
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------
# Sections
# ---------------------------------------------------------------
def sec_us(q, news):
    last = avg_pct([q.get(n) for n, _ in US_INDEX])
    fut = avg_pct([q.get(n) for n, _ in US_FUT])
    # A big US close decides on its own; futures only tip the call when the
    # close was small (a +0.3% futures bounce doesn't undo a -4% session).
    score = 0
    # strongest futures move AGAINST the close (S&P / Nasdaq / Dow futures)
    futs = [q.get(n)["pct"] for n, _ in US_FUT if q.get(n)]
    against = [f for f in futs if last is not None and f * last < 0]
    fut_against = max(against, key=abs) if against else 0.0
    if last is not None and abs(last) >= 1.0:
        score = 1 if last > 0 else -1
        # News after the US close (e.g. Nvidia -8% after hours) can turn futures
        # against the session. If any futures index has reversed by a third of
        # the close or more, the close is stale -> call it neutral.
        if abs(fut_against) >= abs(last) / 3:
            score = 0
    else:
        if last is not None:
            score += 1 if last >= 0.3 else -1 if last <= -0.3 else 0
        if fut is not None:
            score += 1 if fut >= 0.25 else -1 if fut <= -0.25 else 0
        score = max(-1, min(1, score))
    why = []
    if last is not None:
        why.append(f"US closed {'higher' if last > 0 else 'lower'} (avg {last:+.2f}%)")
    if fut is not None:
        why.append(f"futures are {'up' if fut > 0 else 'down'} {fut:+.2f}% now")
    if last is not None and abs(last) >= 1.0 and score == 0:
        why.append(f"but futures have turned against the close (one index {fut_against:+.2f}%) "
                   f"-- the US session looks stale for India's open")
    lines = [row(n, q.get(n)) for n, _ in US_INDEX + US_FUT]
    lines += ["  Asia this morning:"] + [row("  " + n, q.get(n)) for n, _ in ASIA]
    return score, "; ".join(why) or "US data unavailable", lines, news


ALL_NEWS = []         # every overnight headline, filled in build() (used for data sanity checks)
CRUDE_HIGH = 95.0     # Brent at/above this ($) is a burden for India even on a flat day
CRUDE_LOW = 70.0      # at/below this it is a tailwind


def sec_crude(q, news):
    """Day's move first; if the move is small, the price LEVEL decides --
    $95 crude hurts India even when it is flat on the day."""
    b = q.get("Brent") or q.get("WTI")
    if not b:
        return 0, "crude data unavailable", [row(n, q.get(n), " $") for n, _ in CRUDE], news
    pct, px = b["pct"], b["price"]
    # Brent futures roll at month-end; Yahoo can then compare the new contract with
    # the old one's close and show a big fake move. If the Brent price quoted in the
    # headlines is far from the data, don't trust the day's % -- say so, stay neutral.
    quoted = [float(m) for i in {id(x): x for x in news + ALL_NEWS}.values() for m in
              re.findall(r"Brent[^$\d]{0,40}\$\s?(\d{2,3}(?:\.\d+)?)", i.get("title", ""), re.I)
              if 30 <= float(m) <= 200]
    if b is q.get("Brent") and quoted:
        quoted.sort()
        mid = quoted[len(quoted) // 2]
        if abs(mid - px) >= 2.5:
            return 0, (f"DATA DOUBTFUL -- Brent shows ${px:.2f} ({pct:+.2f}%), but headlines quote "
                       f"about ${mid:.0f}; likely a futures-contract roll. Crude verdict set NEUTRAL; "
                       f"read the headlines for the real move"), \
                [row(n, q.get(n), " $") for n, _ in CRUDE], news
    if pct >= 1.0:
        score, why = -1, f"Brent {pct:+.2f}% to ${px:.0f} -- higher import bill, inflation risk; hurts OMCs, paints, aviation"
    elif pct <= -1.0:
        score, why = 1, f"Brent {pct:+.2f}% to ${px:.0f} -- lower import bill; helps OMCs, paints, aviation, rupee"
    elif px >= CRUDE_HIGH:
        score, why = -1, (f"Brent ${px:.0f} ({pct:+.2f}%) -- small move, but at ${CRUDE_HIGH:.0f}+ the "
                          f"price level itself strains India's import bill, inflation and the rupee")
    elif px <= CRUDE_LOW:
        score, why = 1, f"Brent ${px:.0f} ({pct:+.2f}%) -- low price level supports India"
    else:
        score, why = 0, f"Brent ${px:.0f} ({pct:+.2f}%) -- small move at a moderate level"
    return score, why, [row(n, q.get(n), " $") for n, _ in CRUDE], news


def sec_yields(q, news):
    y = q.get("US 10y yield")
    score, why = 0, "yield data unavailable"
    if y:
        bp = (y["price"] - y["prev"]) * 100
        score = -1 if bp >= 4 else 1 if bp <= -4 else 0
        why = (f"US 10y at {y['price']:.2f}% ({bp:+.0f} bp) -- " +
               ("rising yields pull foreign money from emerging markets like India"
                if score < 0 else "falling yields support foreign inflows into India"
                if score > 0 else "change too small to matter"))
    lines = []
    for n, _ in YIELDS:
        v = q.get(n)
        lines.append(f"  {n:<24} unavailable" if not v else
                     f"  {n:<24} {v['price']:>11.2f}%  {(v['price'] - v['prev']) * 100:+5.0f} bp")
    return score, why, lines, news


def sec_rupee(q, news):
    u, dxy = q.get("USD-INR"), q.get("Dollar index")
    score, why = 0, "rupee data unavailable"
    if u:
        score = 1 if u["pct"] <= -0.15 else -1 if u["pct"] >= 0.15 else 0
        why = (f"USD-INR {u['price']:.2f} ({u['pct']:+.2f}%) -- rupee " +
               ("strengthening, supportive for FII flows" if score > 0 else
                "weakening, a sign of outflows / dollar demand" if score < 0 else "stable"))
        if dxy:
            why += f"; dollar index {dxy['pct']:+.2f}%"
    return score, why, [row(n, q.get(n)) for n, _ in FX], news


def sec_gift(kite, nifty_prev, news):
    g = gift_from_kite(kite) if kite else None
    lines, score = [], 0
    if g:
        pts = g["now"] - nifty_prev if nifty_prev else None
        GIFT_INFO.update(points=round(pts, 1) if pts is not None else "", source="Kite")
        lines.append(f"  GIFT Nifty yesterday close   {g['prev_close']:>12,.2f}")
        lines.append(f"  GIFT Nifty now               {g['now']:>12,.2f}  "
                     f"{(g['now'] - g['prev_close']) / g['prev_close'] * 100:+.2f}%")
        if nifty_prev:
            lines.append(f"  Nifty 50 yesterday close     {nifty_prev:>12,.2f}")
            lines.append(f"  Points to Nifty close        {pts:>+12,.0f}  (GIFT usually trades at "
                         f"a small premium, so read a gap of +/-40 pts as roughly flat)")
            score = 1 if pts >= 60 else -1 if pts <= -20 else 0
        why = (f"GIFT Nifty {pts:+.0f} pts vs Nifty's close -> "
               + ("gap-up opening indicated" if score > 0 else "weak / gap-down opening indicated"
                  if score < 0 else "roughly flat opening indicated")) if pts is not None else \
            f"GIFT Nifty {g['now']:,.0f}"
        lines.append(f"  (source: {g['source']})")
        return score, why, lines, news
    g = gift_from_news(news)
    if g and g.get("points") is not None:
        GIFT_INFO.update(points=g["points"], source="headline")
    if g:
        lines.append(f"  Headline used ({g['when']}): {g['headline'][:100]}")
    shut = market_shut_days()
    if shut:
        lines.append(f"  NOTE: Indian market was shut on {', '.join(f'{d:%a %d %b}' for d in shut)} "
                     f"but GIFT Nifty kept trading. Headline 'points' are usually vs GIFT's own "
                     f"last close, so the real gap vs Nifty's last close can be much bigger.")
    if g and g.get("points") is not None:
        score = 1 if g["points"] >= 40 else -1 if g["points"] <= -40 else 0
        why = (f"pre-market news has GIFT Nifty {g['points']:+.0f} pts" +
               (f" near {g['level']:,.0f}" if g.get("level") else "") +
               " -> " + ("positive" if score > 0 else "negative" if score < 0 else "flat") + " start")
    elif g:
        score = g["sign"]
        why = "pre-market news says GIFT Nifty points to a " + \
            ("positive" if score > 0 else "negative" if score < 0 else "flat") + " start"
    else:
        why = "GIFT Nifty not available (no Kite login yet and no clear headline)"
    lines.append("  Not logged in to Kite yet, so read from headlines. Log in before 8:45 "
                 "(start the bot) to get live GIFT Nifty numbers.")
    if nifty_prev:
        lines.append(f"  Nifty 50 yesterday close     {nifty_prev:>12,.2f}")
    return score, why, lines, news


def sec_adr(q, news):
    a = avg_pct([q.get(n) for n, _ in ADRS])
    score = 0 if a is None else 1 if a >= 0.75 else -1 if a <= -0.75 else 0
    best = sorted([(n, q.get(n)) for n, _ in ADRS if q.get(n)], key=lambda x: -x[1]["pct"])
    why = "ADR data unavailable" if a is None else (
        f"ADRs averaged {a:+.2f}% in the US session"
        + (f"; best {best[0][0]} {best[0][1]['pct']:+.1f}%, worst {best[-1][0]} "
           f"{best[-1][1]['pct']:+.1f}%" if best else "")
        + " -- hints at how IT and private banks may open")
    adr_news = [i for i in news if re.search(r"\bADRs?\b", i["title"])]
    return score, why, [row(n, q.get(n), " $") for n, _ in ADRS], adr_news


ESCALATION = re.compile(r"\b(missile|airstrike|air strike|strikes? on|attack\w*|escalat\w*|"
                        r"projectile|hit by|seiz\w*|hijack\w*|explosion|struck|targets?|targeted|"
                        r"enemy fire|shot down|bomb\w*|"
                        r"invasion|invade\w*|blockade|drone strike|shelling|killed|war fears|"
                        r"retaliat\w*|mobiliz\w*|nuclear)\b", re.I)
CALMING = re.compile(r"\b(ceasefire|cease-fire|truce|peace|talks?|deal|de-escalat\w*|"
                     r"unlikely|no plans?|halt\w*|pause\w*|restraint|diplomac\w*|"
                     r"agreement|understanding\w*|eases?|easing|hostages? released|"
                     r"rules? out|backs? off|withdraw\w*)\b", re.I)


# "No talks underway", "talks stall", "attacks offset truce hopes" -> not calming.
CALM_NEGATED = re.compile(r"\bno (talks|deal|ceasefire|truce|breakthrough|progress)\b|"
                          r"\b(no longer needs?|questions? (the )?need for|doesn'?t need|walks? away from|"
                          r"scraps?|pulls? out of)\b[^.;]{0,25}\b(deal|talks|truce|ceasefire)\b|"
                          r"\b(talks?|deal|truce|ceasefire|peace)\b[^.;]{0,20}\b(fail\w*|stall\w*|"
                          r"collaps\w*|break\w* down|off)\b|\b(offset\w*|cloud\w*|dash\w*|"
                          r"derail\w*|threat\w* to)\b[^.;]{0,30}\b(truce|peace|ceasefire|talks|hopes)\b|"
                          r"\brejects?\b", re.I)


def _calm(title):
    return bool(CALMING.search(title)) and not CALM_NEGATED.search(title)


DATA_WORDS = re.compile(r"\b(cpi|consumer price\w*|inflation|ppi|producer price\w*|payrolls?|jobs report|"
                        r"jobless|unemployment|nonfarm|gdp|retail sales|pmi|iip|industrial output|wpi|"
                        r"trade deficit|fomc|fed (decision|minutes|meeting)|rate decision|rbi policy|"
                        r"monetary policy|repo rate)\b", re.I)
UPCOMING = re.compile(r"\b(preview|ahead of|what to expect|expected to|due (today|on|at)|will be "
                      r"released|to be released|set to|awaits?|awaiting|eyes|week ahead|this week|"
                      r"later today|scheduled|calendar|in focus)\b", re.I)
HOT = re.compile(r"\b(hott?er|hot|above (forecast\w*|expect\w*|estimate\w*)|faster than expected|"
                 r"higher than expected|more than expected|stronger than expected|beat\w* (forecast\w*|"
                 r"estimate|expect\w*)|accelerat\w*|sticky|rate hike|hikes? rates?|hawkish)\b", re.I)
COOL = re.compile(r"\b(cool\w*|soft\w*|below (forecast\w*|expect\w*|estimate\w*)|slower than expected|"
                  r"lower than expected|less than expected|weaker than expected|eas(e|es|ed|ing)|"
                  r"slow(s|ed)|decelerat\w*|rate cut|cuts? rates?|dovish)\b", re.I)


_VS = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%?\s*(?:vs\.?|versus|against)\s*(?:an?\s+)?"
                 r"(?:expected\s+|estimate[sd]?\s+|forecast\s+)?([+-]?\d+(?:\.\d+)?)\s*%?\s*"
                 r"(?:expected|estimate[sd]?|forecast|consensus|est\.?)", re.I)


_INVERTED = re.compile(r"\b(jobless|unemployment|initial claims|continuing claims|layoffs?)\b", re.I)


def _surprise(title):
    """+1 hot / -1 cool / 0 from the wording or an 'X% vs Y% expected' figure.
    Jobless claims / unemployment are inverted: MORE claims than expected means a
    WEAKER economy (cooler, rate-cut friendly), so it counts as cool."""
    raw = _surprise_raw(title)
    return -raw if _INVERTED.search(title) else raw


def _surprise_raw(title):
    m = _VS.search(title)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        if a != b:
            return 1 if a > b else -1
    hot, cool = bool(HOT.search(title)), bool(COOL.search(title))
    return 1 if hot and not cool else -1 if cool and not hot else 0


def sec_data(items):
    """Economic releases: what came out (and whether it ran hot or cool) and
    what is scheduled today."""
    data = [i for i in items if DATA_WORDS.search(i["title"]) and not FOREIGN.search(i["title"])]
    upcoming = [i for i in data if UPCOMING.search(i["title"])
                and not (HOT.search(i["title"]) or COOL.search(i["title"]))]
    released = [i for i in data if i not in upcoming]
    hot = [i for i in released if _surprise(i["title"]) > 0]
    cool = [i for i in released if _surprise(i["title"]) < 0]
    if len(hot) >= 2 and len(hot) > len(cool):
        score = -1
        why = (f"{len(hot)} headlines say data came in HOTTER than expected -- rate-hike fears, "
               f"higher yields, foreign money cautious on India")
    elif len(cool) >= 2 and len(cool) > len(hot):
        score = 1
        why = (f"{len(cool)} headlines say data came in COOLER than expected -- eases rate "
               f"fears, supportive for India")
    elif released:
        score = 0
        why = f"no clear surprise ({len(hot)} hot / {len(cool)} cool headlines)"
    else:
        score, why = 0, "no major data released since yesterday"
    lines = ["  Released since yesterday (biggest first):"]
    lines += headlines(hot + cool, 4, True) or []
    lines += headlines([i for i in released if i not in hot + cool], max(0, 5 - len(hot + cool)), True)
    if len(lines) == 1:
        lines.append("    - nothing notable")
    relevant = re.compile(r"\b(india\w*|rbi|rupee|nifty|sensex|us|u\.s\.|fed|fomc|wall street|"
                          r"treasur\w*|powell)\b", re.I)
    today_up = [i for i in upcoming if i["time"] and i["time"].date() == date.today()
                and relevant.search(i["title"]) and not FOREIGN.search(i["title"])]
    lines.append("  Due today / coming up:")
    lines += headlines(today_up, 4, True) or ["    - nothing flagged in the news"]
    return score, why, lines, []


ROUTINE_DIPLOMACY = re.compile(
    r"\b(LAC|boundary|border)\b.{0,50}\btalks?\b|\btalks?\b.{0,50}\b(LAC|boundary|border)\b|"
    r"corps commander|\b2\+2\b|firing ranges?|joint (military |naval )?exercise|"
    r"border infrastructure", re.I)


def sec_war(war, india, glob):
    # India-China border talks, 2+2 dialogues, joint exercises: routine, not a market risk
    war = [i for i in war if not ROUTINE_DIPLOMACY.search(i["title"])]
    items = war + india + glob
    # A headline like "fresh strikes on Iran unlikely if talks progress" mentions
    # strikes but is calming -- so any calming wording wins over attack words.
    calm = sum(1 for i in war if _calm(i["title"]))
    esc = sum(1 for i in war if (ESCALATION.search(i["title"]) and not _calm(i["title"]))
              or CALM_NEGATED.search(i["title"]))
    # Middle East / Hormuz escalation hits India through crude, so it is judged on
    # its own -- Russia-Ukraine peace talks shouldn't cancel out tankers being hit.
    ME = re.compile(r"\b(iran\w*|israel\w*|hormuz|gulf|tanker\w*|red sea|houthi\w*|"
                    r"bahrain|saudi|yemen|lebanon|hezbollah|gaza|sirik)\b", re.I)
    me = [i for i in war if ME.search(i["title"])]
    me_esc = sum(1 for i in me if (ESCALATION.search(i["title"]) and not _calm(i["title"]))
                 or CALM_NEGATED.search(i["title"]))
    me_calm = sum(1 for i in me if _calm(i["title"]))
    if me_esc >= 3 and me_esc > me_calm:
        score, why = -1, (f"{me_esc} Middle East / Hormuz escalation headlines (vs {me_calm} calming) "
                          f"-- crude-supply risk for India; watch Brent and OMC stocks")
    elif esc >= 3 and esc > 2 * calm:
        score, why = -1, (f"{esc} escalation headlines (strikes / attacks) -- risk-off mood "
                          f"possible; watch crude and defence stocks")
    elif calm >= 3 and calm > 2 * esc:
        score, why = 1, f"{calm} de-escalation headlines (ceasefire / talks) -- eases risk"
    else:
        score, why = 0, (f"no clear escalation or de-escalation ({esc} tense / {calm} calming "
                         f"headlines)")
    tense = [i for i in war if ESCALATION.search(i["title"]) or CALMING.search(i["title"])
             or CALM_NEGATED.search(i["title"])]
    rest = [i for i in war if i not in tense]
    lines = ["  War / geopolitics (most widely reported first):"] + (
        (headlines(tense, 7, True) + headlines(rest, max(0, 7 - len(tense)), True))
        or ["    - nothing notable"])
    lines += ["  India:"] + (headlines(india, 5) or ["    - nothing notable"])
    lines += ["  Global:"] + (headlines(glob, 4) or ["    - nothing notable"])
    return score, why, lines, items


# ---------------------------------------------------------------
# Build
# ---------------------------------------------------------------
def build():
    since = news_window_start()
    q = quotes(US_INDEX + US_FUT + ASIA + CRUDE + YIELDS + FX + ADRS + [("NIFTY 50", "^NSEI")])
    nifty = q.get("NIFTY 50")
    nifty_prev = nifty["price"] if nifty and nifty["date"] < date.today() else \
        (nifty["prev"] if nifty else None)

    news = {k: dr.fetch_news(feeds, since)[0] for k, feeds in NEWS.items()}
    ALL_NEWS[:] = [i for k in news for i in news[k]]
    kite = kite_if_logged_in()
    # Kite's previous close is the exchange figure; Yahoo printed 26,150.55 for
    # 30 Nov 2026 against Kite's 25,971.55, which turned the GIFT gap upside down.
    if kite:
        try:
            kc = kite.quote(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["ohlc"]["close"]
            if kc:
                if nifty_prev and abs(kc - nifty_prev) > 1:
                    print(f"[info] Nifty prev close: Yahoo {nifty_prev:,.2f} vs Kite {kc:,.2f} -- using Kite")
                nifty_prev = round(kc, 2)
        except Exception as e:
            print(f"[info] Kite Nifty close not available ({e.__class__.__name__}); using Yahoo")

    sections = [
        ("1. US MARKETS", sec_us(q, on_topic(news["us"], "us"))),
        ("2. CRUDE OIL", sec_crude(q, on_topic(news["crude"], "crude"))),
        ("3. BOND YIELDS", sec_yields(q, on_topic(news["yields"], "yields"))),
        ("4. RUPEE vs DOLLAR", sec_rupee(q, on_topic(news["rupee"], "rupee"))),
        ("5. GIFT NIFTY", sec_gift(kite, nifty_prev, on_topic(news["gift"], "gift"))),
        ("6. INDIAN ADRs (US session)", sec_adr(q, news["adr"])),
        ("7. WAR UPDATES & NEWS", sec_war(news["war"], news["india"], news["global"])),
        ("8. ECONOMIC DATA", sec_data(news["data"] + news["india"] + news["global"])),
    ]

    body, facts = [], []
    total = 0
    for title, (score, why, lines, items) in sections:
        total += score
        body.append(f"\n{title}  ->  {LABEL[score]} for India")
        body.append(f"  Reason: {why}")
        body += lines
        if not title.startswith(("7.", "8.")) and items:
            body.append("  Headlines:")
            body += headlines(items, 3)
        facts.append(f"{title}: {LABEL[score]} -- {why}")

    if total >= 3:
        outlook = "POSITIVE -- most overnight cues favour a higher opening"
    elif total >= 1:
        outlook = "MILDLY POSITIVE -- cues lean up, but not all agree"
    elif total <= -3:
        outlook = "NEGATIVE -- most overnight cues point to a weak opening"
    elif total <= -1:
        outlook = "MILDLY NEGATIVE -- cues lean down, but not all agree"
    else:
        outlook = "MIXED / FLAT -- cues cancel out; let the first 15 minutes decide"

    # Opening call = GIFT Nifty only (it has been the one reliable cue). The other
    # cues become a bias for the day; the rupee counts half (weak record so far).
    hist = opening_history()
    gp = GIFT_INFO.get("points")
    if gp not in (None, ""):
        gp = float(gp)
        # same thresholds as the GIFT section: GIFT usually trades ~20-60 pts above
        # where Nifty opens, so a small plus is really a flat open
        predicted = "UP" if gp >= 60 else "DOWN" if gp <= -20 else "FLAT"
    else:
        predicted = "UP" if total >= 1 else "DOWN" if total <= -1 else "FLAT"
    weights = {"4.": 0.5, "5.": 0.0}
    bias = sum(sc * weights.get(t[:2], 1.0) for t, (sc, *_) in sections)
    bias_txt = ("leans UP" if bias >= 1.5 else "leans DOWN" if bias <= -1.5 else "mixed")
    open_line = f"Opening call (GIFT Nifty): {predicted}"
    if gp not in (None, "") and predicted != "FLAT" and hist["ratio"]:
        lo, hi = sorted(gp * r for r in hist["ratio"])
        open_line += f", gap of roughly {lo:+.0f} to {hi:+.0f} pts"
    if hist["gift_n"]:
        open_line += f"  [GIFT direction right {hist['gift_ok']} of {hist['gift_n']} days]"
    final = [open_line,
             f"Day bias from the other cues: {bias:+.1f} ({bias_txt}; GIFT left out, rupee counts half)",
             f"Combined score {total:+d} (8 sections, each -1 / 0 / +1)", f"Outlook: {outlook}"]
    bull = [t.split(". ", 1)[1] for t, (s, *_ ) in sections if s > 0]
    bear = [t.split(". ", 1)[1] for t, (s, *_ ) in sections if s < 0]
    if bull:
        final.append("Supporting: " + ", ".join(bull))
    if bear:
        final.append("Against: " + ", ".join(bear))
    if hist["gap_n"]:
        final.append(f"Gap history: of {hist['gap_n']} gap days, {hist['gap_rev']} reversed by the "
                     f"close and {hist['gap_n'] - hist['gap_rev']} carried on -- no edge either way "
                     f"yet, so follow the bot's direction after the open rather than the gap."
                     if abs(2 * hist["gap_rev"] - hist["gap_n"]) <= max(1, hist["gap_n"] // 4) else
                     f"Gap history: of {hist['gap_n']} gap days, {hist['gap_rev']} reversed by the "
                     f"close -- gaps have mostly {'faded' if 2 * hist['gap_rev'] > hist['gap_n'] else 'carried on'}.")

    all_items = [i for k in news for i in news[k]]
    claude = dr.claude_summary("\n".join(facts + final), all_items, CLAUDE_PROMPT)

    header = (f"PRE-MARKET REPORT -- {date.today():%A %d %b %Y}\n"
              f"Generated {datetime.now():%H:%M}  |  overnight window since "
              f"{since:%a %H:%M}\n" + "=" * 70)
    top = ["FINAL VIEW FOR TODAY"] + ["- " + f for f in final]
    text = "\n".join([header, "\n".join(top)])
    if claude:
        text += "\n\n" + claude
    text += "\n\n" + "=" * 70 + "\n" + "\n".join(body) + "\n"
    log = {"score": total, "outlook": outlook.split(" --")[0],
           "predicted_open": predicted,
           "nifty_prev_close": nifty_prev or ""}
    for key, (title, (score, *_)) in zip(dr.MORNING_SECTIONS, sections):
        log[f"{key}_verdict"] = LABEL[score]
    log["gift_points"] = GIFT_INFO.get("points", "")
    log["gift_source"] = GIFT_INFO.get("source", "")
    return text, total, log


def opening_history():
    """From morning_log.csv: GIFT's direction record, how big the real gap was
    compared with GIFT's points, and how often gaps reversed by the close."""
    h = {"gift_n": 0, "gift_ok": 0, "ratio": [], "gap_n": 0, "gap_rev": 0}
    try:
        rows = [r for r in dr.read_morning_log() if r.get("actual_open")]
    except Exception:
        return h
    ratios = []
    for r in rows:
        try:
            gp, gap = float(r["gift_points"]), float(r["open_gap_pts"])
        except (KeyError, TypeError, ValueError):
            continue
        call = "UP" if gp >= 60 else "DOWN" if gp <= -20 else "FLAT"
        h["gift_n"] += 1
        h["gift_ok"] += call == r["actual_open"]
        if (gp >= 60 or gp <= -20) and gap * gp > 0:
            ratios.append(gap / gp)
    if len(ratios) >= 3:
        ratios.sort()
        h["ratio"] = [ratios[0], ratios[-1]]
    gaps = [r for r in rows if r.get("actual_open") in ("UP", "DOWN")]
    h["gap_n"] = len(gaps)
    h["gap_rev"] = sum(r.get("after_open") in ("FADED", "RECOVERED") for r in gaps)
    return h


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    args = set(sys.argv[1:])
    if "--force" not in args:
        if date.today().weekday() >= 5:
            print("Weekend -- no report. Use --force to run anyway.")
            return
        if holiday_today():
            print("NSE trading holiday today -- no report. Use --force to run anyway.")
            return

    text, total, log = build()
    try:
        rows = [r for r in dr.read_morning_log() if r["date"] != date.today().isoformat()]
        log.update(date=date.today().isoformat(), generated=datetime.now().strftime("%H:%M"))
        if dr.write_morning_log(rows + [log]):
            print(f"Prediction logged to {dr.MORNING_LOG.name}")
    except Exception as e:
        print(f"[warn] could not write {dr.MORNING_LOG.name}: {e}")
    REPORT_DIR.mkdir(exist_ok=True)
    path = REPORT_DIR / f"morning_report_{date.today():%Y-%m-%d}.txt"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Saved to {path}")

    if "--no-mail" not in args:
        verdict = ("POSITIVE" if total >= 3 else "MILDLY POSITIVE" if total >= 1 else
                   "NEGATIVE" if total <= -3 else "MILDLY NEGATIVE" if total <= -1 else "MIXED")
        subject = f"[PRE-MARKET] {date.today():%d %b} -- {verdict} ({total:+d})"
        try:
            import alerts
            ok = alerts.send_report(subject, text) if hasattr(alerts, "send_report") \
                else (alerts.send_notice(subject, text, "info") or True)
            print("Emailed." if ok else "[warn] email not sent -- see message above.")
        except Exception as e:
            print(f"[warn] email failed: {e}")


if __name__ == "__main__":
    main()
