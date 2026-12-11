"""
volume_watcher.py
------------------
Volume + movement alert bot. Works for BOTH the Sensex and the NIFTY folder:
everything index-specific (exchange, spot symbol, instrument name, strike
step, expiry) is read from volume_config.py, so the same file can be copied
into either folder unchanged.

What it does, every RESCAN_SECONDS:
  1. Pulls live quotes (LTP, volume, today's open) for every CE/PE within
     SCAN_RANGE_PTS of spot, for the configured expiry.
  2. Ranks contracts by today's traded volume, keeps the top TOP_N_VOLUME.
  3. Only alerts BUY on genuine UPWARD premium momentum (>= MIN_MOVE_PCT
     since open, with real volume). If a top-volume contract has crashed,
     it checks the opposite side of the same strike instead.
  4. Tags the alert with an RSI(14) momentum verdict on the underlying index.
  5. Sends the alert by email and logs it to TRADE_LOG_FILE.

Separately, at SCHEDULED_CALL_TIMES (default 09:16 / 10:00 / 11:30) it emails
a decision briefing combining OI, volume, RSI, crude oil, news tone and time
decay -- a BUY CE, a BUY PE, or STAND ASIDE (see scheduled_calls.py).

Rulebook gating: active windows, per-symbol cooldown, ALERT TIME SLOTS
(at most one ENTER NOW alert per slot, default 09:16 / 09:29 / 09:59), and a
daily cap (MAX_TRADES_PER_DAY). Slots and cap both survive restarts via the log.

Liquidity filter: a candidate is skipped if its bid-ask spread is too wide or
the top-5 market depth on either side is too thin (MAX_SPREAD_PCT,
MIN_DEPTH_LOTS). Illiquid strikes never use up an alert slot.

Breakout check: spot vs today's opening range (first OR_MINUTES from 09:15)
and the previous day's high/low. A CE needs spot above them, a PE below.
Shown on every alert; set BREAKOUT_REQUIRED = True to block non-breakouts.

This bot only ALERTS. It never places orders.
"""

import csv
import time
from datetime import datetime, timedelta, date, time as dtime
from pathlib import Path

import volume_config as cfg
from kite_session import get_kite_client
from alerts import send_trade_alert, send_notice, send_call
from rsi_filter import RSIFilter
import scheduled_calls

# ---------------------------------------------------------------
# Config (with defaults so an older Sensex volume_config.py still works)
# ---------------------------------------------------------------
EXCHANGE = getattr(cfg, "EXCHANGE", "BFO")
INDEX_NAME = getattr(cfg, "INDEX_NAME", "SENSEX")
SPOT_SYMBOL = getattr(cfg, "SPOT_SYMBOL", "BSE:SENSEX")
STRIKE_STEP = cfg.STRIKE_STEP
SCAN_RANGE_PTS = cfg.SCAN_RANGE_PTS
TOP_N_VOLUME = cfg.TOP_N_VOLUME
MIN_MOVE_PCT = cfg.MIN_MOVE_PCT
MIN_VOLUME = cfg.MIN_VOLUME
RESCAN_SECONDS = cfg.RESCAN_SECONDS
STOPLOSS_PCT = cfg.STOPLOSS_PCT
MAX_TRADES_PER_DAY = cfg.MAX_TRADES_PER_DAY
EXPIRY = getattr(cfg, "EXPIRY", None)            # None = auto nearest expiry
ALERT_COOLDOWN_MINUTES = getattr(
    cfg, "ALERT_COOLDOWN_MINUTES", getattr(cfg, "ALERT_COOLDOWN_MIN", 10))
ALERT_ONLY_IN_ACTIVE_WINDOW = getattr(cfg, "ALERT_ONLY_IN_ACTIVE_WINDOW", True)
ALERT_PREFIX = getattr(cfg, "ALERT_PREFIX", f"[{INDEX_NAME}]")
STATUS_EMAILS = getattr(cfg, "STATUS_EMAILS", True)          # started / stopped / errors
ERROR_ALERT_AFTER = getattr(cfg, "ERROR_ALERT_AFTER", 5)     # consecutive failed scans
TRADE_LOG_FILE = Path(__file__).parent / getattr(
    cfg, "TRADE_LOG_FILE", f"{INDEX_NAME.lower()}_trade_log.csv")

MIN_PREMIUM = getattr(cfg, "MIN_PREMIUM", 10.0)   # ignore near-zero lottery options
ONE_ALERT_PER_SYMBOL = getattr(cfg, "ONE_ALERT_PER_SYMBOL", True)
SCHEDULED_CALLS = getattr(cfg, "SCHEDULED_CALLS", True)
SCHEDULED_CALL_TIMES = getattr(cfg, "SCHEDULED_CALL_TIMES", ["09:16", "10:00", "11:30"])
CALL_MIN_SCORE = getattr(cfg, "CALL_MIN_SCORE", 2)
CALL_TARGET_PCT = getattr(cfg, "CALL_TARGET_PCT", 30.0)
CALL_STRIKE_OFFSET = getattr(cfg, "CALL_STRIKE_OFFSET", 0)
CRUDE_UP_PCT = getattr(cfg, "CRUDE_UP_PCT", 1.5)
CRUDE_DOWN_PCT = getattr(cfg, "CRUDE_DOWN_PCT", -1.5)
RSI_ENABLED = getattr(cfg, "RSI_ENABLED", True)
RSI_INTERVAL = getattr(cfg, "RSI_INTERVAL", "5minute")
RSI_SUPPRESS_AGAINST = getattr(cfg, "RSI_SUPPRESS_AGAINST", False)

# One ENTER NOW alert per slot. A slot opens at its time and stays open until
# the next slot opens (the last one until ALERT_SLOT_END). An unused slot does
# NOT carry over. Set ALERT_SLOTS = [] in volume_config.py to switch this off.
ALERT_SLOTS = getattr(cfg, "ALERT_SLOTS", ["09:16", "09:29", "09:59"])
ALERT_SLOT_END = getattr(cfg, "ALERT_SLOT_END", "15:00")

# Liquidity: skip strikes you couldn't enter/exit cleanly.
LIQUIDITY_FILTER = getattr(cfg, "LIQUIDITY_FILTER", True)
MAX_SPREAD_PCT = getattr(cfg, "MAX_SPREAD_PCT", 1.0)     # (ask-bid)/LTP, in %
MIN_DEPTH_LOTS = getattr(cfg, "MIN_DEPTH_LOTS", 10)      # top-5 bid AND ask qty, in lots

# Breakout: spot vs opening range and previous day high/low.
BREAKOUT_FILTER = getattr(cfg, "BREAKOUT_FILTER", True)
BREAKOUT_REQUIRED = getattr(cfg, "BREAKOUT_REQUIRED", False)  # True = suppress non-breakouts
OR_MINUTES = getattr(cfg, "OR_MINUTES", 15)                   # opening range 09:15 + N min
BREAKOUT_BUFFER_PTS = getattr(cfg, "BREAKOUT_BUFFER_PTS", 0)  # spot must clear level by this


def _to_time(v) -> dtime:
    """Accept either datetime.time or 'HH:MM' strings in ACTIVE_WINDOWS."""
    if isinstance(v, dtime):
        return v
    return datetime.strptime(v, "%H:%M").time()


ACTIVE_WINDOWS = [(_to_time(s), _to_time(e)) for s, e in cfg.ACTIVE_WINDOWS]
_SLOT_STARTS = sorted(_to_time(t) for t in ALERT_SLOTS)
_SLOT_END = _to_time(ALERT_SLOT_END)

# ---------------------------------------------------------------
# State
# ---------------------------------------------------------------
last_alert_time = {}   # tradingsymbol -> datetime
rsi_filter = None      # set in main()
_chain = {"date": None, "expiry": None, "rows": [], "lot_size": None}
_cap_notice_sent_on = None   # date the "daily cap reached" mail went out
_levels = {"date": None, "token": None, "pdh": None, "pdl": None,
           "orh": None, "orl": None, "or_done": False}


def notice(subject, message, level="info"):
    if STATUS_EMAILS:
        send_notice(f"{ALERT_PREFIX} {subject}", message, level)


def in_active_window(now=None) -> bool:
    t = (now or datetime.now()).time()
    return any(start <= t <= end for start, end in ACTIVE_WINDOWS)


def current_slot(t=None):
    """Index of the alert slot open at time t (default now), or None."""
    t = t or datetime.now().time()
    for i, start in enumerate(_SLOT_STARTS):
        end = _SLOT_STARTS[i + 1] if i + 1 < len(_SLOT_STARTS) else _SLOT_END
        if start <= t < end:
            return i
    return None


def slot_label(i) -> str:
    end = _SLOT_STARTS[i + 1] if i + 1 < len(_SLOT_STARTS) else _SLOT_END
    return f"Slot {i + 1} ({_SLOT_STARTS[i]:%H:%M}-{end:%H:%M})"


def slots_used_today() -> set:
    """Slots that already have an alert in today's trade log."""
    if not TRADE_LOG_FILE.exists():
        return set()
    today = date.today().isoformat()
    used = set()
    with TRADE_LOG_FILE.open(newline="") as f:
        for row in csv.DictReader(f):
            if row.get("date") != today or not row.get("time"):
                continue
            s = current_slot(datetime.strptime(row["time"], "%H:%M:%S").time())
            if s is not None:
                used.add(s)
    return used


def cooldown_ok(tradingsymbol: str) -> bool:
    last = last_alert_time.get(tradingsymbol)
    return last is None or datetime.now() - last >= timedelta(minutes=ALERT_COOLDOWN_MINUTES)


def round_to_step(value: float, step: int) -> int:
    return int(round(value / step) * step)


def get_spot_price(kite) -> float:
    return kite.quote([SPOT_SYMBOL])[SPOT_SYMBOL]["last_price"]


# ---------------------------------------------------------------
# Option chain (downloaded once per day, expiry auto-resolved)
# ---------------------------------------------------------------
def get_chain(kite):
    today = date.today()
    if _chain["date"] == today:
        return _chain["rows"]

    options = [
        i for i in kite.instruments(EXCHANGE)
        if i.get("name") == INDEX_NAME and i.get("instrument_type") in ("CE", "PE")
    ]
    live_expiries = sorted({i["expiry"] for i in options if i["expiry"] >= today})
    if not live_expiries:
        raise RuntimeError(f"No live {INDEX_NAME} option expiries on {EXCHANGE}")

    if EXPIRY:
        expiry = datetime.strptime(EXPIRY, "%Y-%m-%d").date()
        if expiry < today:
            print(f"[warn] Pinned EXPIRY {EXPIRY} has passed -- using nearest "
                  f"live expiry {live_expiries[0]} instead. Set EXPIRY = None.")
            expiry = live_expiries[0]
    else:
        expiry = live_expiries[0]

    rows = [i for i in options if i["expiry"] == expiry]
    _chain.update(date=today, expiry=expiry, rows=rows,
                  lot_size=rows[0].get("lot_size") if rows else None)
    print(f"Loaded {len(rows)} {INDEX_NAME} contracts, expiry {expiry}, "
          f"lot size {_chain['lot_size']}.")
    return rows


def scan_volume_and_movement(kite, spot: float):
    center = round_to_step(spot, STRIKE_STEP)
    strikes = set(range(center - SCAN_RANGE_PTS,
                        center + SCAN_RANGE_PTS + STRIKE_STEP, STRIKE_STEP))

    key_to_meta = {}
    for inst in get_chain(kite):
        strike = int(inst["strike"])
        if strike in strikes:
            key_to_meta[f"{EXCHANGE}:{inst['tradingsymbol']}"] = (
                inst["tradingsymbol"], strike, inst["instrument_type"])

    keys = list(key_to_meta)
    results = []
    for i in range(0, len(keys), 200):
        for qkey, data in kite.quote(keys[i:i + 200]).items():
            ts, strike, opt_type = key_to_meta[qkey]
            ltp = data.get("last_price", 0)
            open_price = data.get("ohlc", {}).get("open", 0)
            depth = data.get("depth") or {}
            buys = [d for d in depth.get("buy") or [] if d.get("price")]
            sells = [d for d in depth.get("sell") or [] if d.get("price")]
            results.append({
                "tradingsymbol": ts,
                "strike": strike,
                "option_type": opt_type,
                "ltp": ltp,
                "volume": data.get("volume", 0),
                "oi": data.get("oi", 0),
                "open": open_price,
                "pct_change": ((ltp - open_price) / open_price * 100) if open_price else None,
                "bid": buys[0]["price"] if buys else 0,
                "ask": sells[0]["price"] if sells else 0,
                "bid_qty": sum(d.get("quantity", 0) for d in buys),
                "ask_qty": sum(d.get("quantity", 0) for d in sells),
            })
    return results


# ---------------------------------------------------------------
# Daily alert cap (persisted, so restarting the bot doesn't reset it)
# ---------------------------------------------------------------
def alerts_sent_today() -> int:
    if not TRADE_LOG_FILE.exists():
        return 0
    today = date.today().isoformat()
    with TRADE_LOG_FILE.open(newline="") as f:
        return sum(1 for row in csv.DictReader(f) if row.get("date") == today)


def symbols_alerted_today() -> set:
    if not TRADE_LOG_FILE.exists():
        return set()
    today = date.today().isoformat()
    with TRADE_LOG_FILE.open(newline="") as f:
        return {row["tradingsymbol"] for row in csv.DictReader(f) if row.get("date") == today}


def log_alert(c, entry, sl, verdict, spot):
    new = not TRADE_LOG_FILE.exists()
    with TRADE_LOG_FILE.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "time", "index", "tradingsymbol", "strike", "type",
                        "entry", "stoploss", "lot_size", "volume", "move_pct",
                        "spot", "rsi_verdict"])
        now = datetime.now()
        w.writerow([now.date().isoformat(), now.strftime("%H:%M:%S"), INDEX_NAME,
                    c["tradingsymbol"], c["strike"], c["option_type"], entry, sl,
                    _chain["lot_size"], c["volume"], round(c["pct_change"], 2),
                    round(spot, 2), verdict])


# ---------------------------------------------------------------
# Liquidity (bid-ask spread + top-5 market depth)
# ---------------------------------------------------------------
def liquidity_check(c):
    """Return (ok, one-line summary) for a contract."""
    lot = _chain["lot_size"] or 1
    bid, ask, ltp = c.get("bid", 0), c.get("ask", 0), c["ltp"] or 0
    if bid <= 0 or ask <= 0 or ltp <= 0:
        return False, "no two-sided quote (bid or ask missing)"
    spread = ask - bid
    spread_pct = spread / ltp * 100
    min_qty = MIN_DEPTH_LOTS * lot
    summary = (f"Bid {bid} / Ask {ask} | spread {spread:.2f} ({spread_pct:.2f}%) | "
               f"depth bid {c['bid_qty']:,} / ask {c['ask_qty']:,} qty "
               f"({c['bid_qty'] // lot} / {c['ask_qty'] // lot} lots)")
    problems = []
    if spread_pct > MAX_SPREAD_PCT:
        problems.append(f"spread {spread_pct:.2f}% > {MAX_SPREAD_PCT}%")
    if c["bid_qty"] < min_qty or c["ask_qty"] < min_qty:
        problems.append(f"depth under {MIN_DEPTH_LOTS} lots")
    if problems:
        return False, summary + " -- " + ", ".join(problems)
    return True, summary


# ---------------------------------------------------------------
# Breakout (spot vs opening range and previous day high/low)
# ---------------------------------------------------------------
def get_levels(kite):
    today = date.today()
    if _levels["date"] != today:
        _levels.update(date=today, pdh=None, pdl=None, orh=None, orl=None, or_done=False)
    if _levels["token"] is None:
        _levels["token"] = kite.quote([SPOT_SYMBOL])[SPOT_SYMBOL]["instrument_token"]
    token = _levels["token"]

    if _levels["pdh"] is None:
        day_start = datetime.combine(today, dtime(0, 0))
        days = kite.historical_data(token, day_start - timedelta(days=10),
                                    day_start - timedelta(seconds=1), "day")
        if days:
            _levels.update(pdh=days[-1]["high"], pdl=days[-1]["low"])

    if not _levels["or_done"]:
        start = datetime.combine(today, dtime(9, 15))
        or_end = start + timedelta(minutes=OR_MINUTES)
        now = datetime.now()
        if now > start:
            done = now >= or_end
            bars = kite.historical_data(token, start,
                                        (or_end - timedelta(seconds=1)) if done else now,
                                        "minute")
            if bars:
                _levels.update(orh=max(b["high"] for b in bars),
                               orl=min(b["low"] for b in bars),
                               or_done=done)
    return _levels


def breakout_check(kite, spot, opt_type):
    """Return (status, text block). status: CONFIRMED / OR BREAKOUT /
    NO BREAKOUT / FORMING / UNKNOWN."""
    try:
        lv = get_levels(kite)
    except Exception as e:
        return "UNKNOWN", f"Breakout check failed: {type(e).__name__}: {e}"

    buf = BREAKOUT_BUFFER_PTS
    up = opt_type == "CE"
    or_end = (datetime.combine(date.today(), dtime(9, 15))
              + timedelta(minutes=OR_MINUTES)).strftime("%H:%M")
    lines = []
    if lv["orh"] is not None:
        lines.append(f"Opening range 09:15-{or_end}: H {lv['orh']:.2f} / L {lv['orl']:.2f}"
                     + ("" if lv["or_done"] else " (still forming)"))
    if lv["pdh"] is not None:
        lines.append(f"Previous day: H {lv['pdh']:.2f} / L {lv['pdl']:.2f}")

    def beyond(level):
        return level is not None and (spot > level + buf if up else spot < level - buf)

    or_level = lv["orh"] if up else lv["orl"]
    pd_level = lv["pdh"] if up else lv["pdl"]
    if not lv["or_done"]:
        status = "FORMING"
    elif beyond(or_level) and (pd_level is None or beyond(pd_level)):
        status = "CONFIRMED"
    elif beyond(or_level):
        status = "OR BREAKOUT"
    else:
        status = "NO BREAKOUT"

    side = "above range high" if up else "below range low"
    meaning = {
        "CONFIRMED": f"spot {side} AND beyond previous day {'high' if up else 'low'}",
        "OR BREAKOUT": f"spot {side}, but not yet past previous day {'high' if up else 'low'}",
        "NO BREAKOUT": f"spot still inside the opening range for a {opt_type}",
        "FORMING": "opening range not complete yet",
    }[status]
    lines.append(f"Spot {spot:.2f} -> {status} ({meaning})")
    return status, "\n".join(lines)


# ---------------------------------------------------------------
# Main scan
# ---------------------------------------------------------------
def find_candidates(contracts, top_volume):
    """All qualifying CE/PE buys, strongest volume first (no duplicates)."""
    by_strike = {}
    for c in contracts:
        by_strike.setdefault(c["strike"], {})[c["option_type"]] = c

    found, seen = [], set()

    def add(c, note):
        if c["tradingsymbol"] not in seen and c["ltp"] >= MIN_PREMIUM:
            seen.add(c["tradingsymbol"])
            found.append((c, note))

    for c in top_volume:
        if c["pct_change"] is None:
            continue
        if c["pct_change"] >= MIN_MOVE_PCT:
            add(c, f"{c['strike']}{c['option_type']} itself is up {c['pct_change']:+.1f}% on volume.")
        elif c["pct_change"] <= -MIN_MOVE_PCT:
            opp_type = "PE" if c["option_type"] == "CE" else "CE"
            opp = by_strike.get(c["strike"], {}).get(opp_type)
            if (opp and opp["volume"] >= MIN_VOLUME and opp["pct_change"] is not None
                    and opp["pct_change"] >= MIN_MOVE_PCT):
                add(opp, (f"{c['strike']}{c['option_type']} crashed {c['pct_change']:+.1f}% "
                          f"(volume-ranked pick), but the real momentum is on the other "
                          f"side: {opp['strike']}{opp['option_type']} is up "
                          f"{opp['pct_change']:+.1f}%."))
    return found


def pick_candidate(contracts, top_volume):
    """First qualifying contract not in cooldown and not already alerted today."""
    done_today = symbols_alerted_today() if ONE_ALERT_PER_SYMBOL else set()
    skipped = []
    for c, note in find_candidates(contracts, top_volume):
        if c["tradingsymbol"] in done_today or not cooldown_ok(c["tradingsymbol"]):
            continue
        if LIQUIDITY_FILTER:
            ok, why = liquidity_check(c)
            if not ok:
                skipped.append(f"{c['strike']}{c['option_type']} ({why})")
                continue
        if skipped:
            _print_liquidity_skips(skipped)
        return c, note
    if skipped:
        _print_liquidity_skips(skipped)
    return None, ""


def _print_liquidity_skips(skipped):
    ts = datetime.now().strftime("%H:%M:%S")
    for s in skipped:
        print(f"[{ts}] illiquid, skipped: {s}")


def check_movers(kite):
    spot = get_spot_price(kite)
    contracts = scan_volume_and_movement(kite, spot)

    liquid = sorted((c for c in contracts if c["volume"] >= MIN_VOLUME),
                    key=lambda c: c["volume"], reverse=True)
    top_volume = liquid[:TOP_N_VOLUME]

    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {INDEX_NAME} spot: {spot:.2f} -- Top {len(top_volume)} by volume:")
    if not top_volume:
        best = max(contracts, key=lambda c: c["volume"], default=None)
        if best:
            print(f"  (none above MIN_VOLUME {MIN_VOLUME:,}; highest is "
                  f"{best['strike']}{best['option_type']} at {best['volume']:,} "
                  f"of {len(contracts)} contracts scanned)")
        if datetime.now().weekday() >= 5:
            print("  (market closed -- weekend)")
    for c in top_volume:
        pct = f"{c['pct_change']:+.1f}%" if c["pct_change"] is not None else "N/A"
        print(f"  {c['strike']}{c['option_type']}: LTP {c['ltp']:.2f}, "
              f"Vol {c['volume']:,}, Move {pct}")

    if SCHEDULED_CALLS:
        try:
            scheduled_calls.run_if_due(
                kite, spot, contracts, top_volume, _chain["expiry"], rsi_filter,
                {"enabled": True, "times": SCHEDULED_CALL_TIMES,
                 "min_score": CALL_MIN_SCORE, "strike_step": STRIKE_STEP,
                 "strike_offset": CALL_STRIKE_OFFSET, "min_premium": MIN_PREMIUM,
                 "stoploss_pct": STOPLOSS_PCT, "target_pct": CALL_TARGET_PCT,
                 "lot_size": _chain["lot_size"],
                 "crude_up_pct": CRUDE_UP_PCT, "crude_down_pct": CRUDE_DOWN_PCT},
                send=lambda c: send_call(ALERT_PREFIX, c))
        except Exception as e:
            print(f"[{ts}] scheduled call failed: {type(e).__name__}: {e}")

    candidate, note = pick_candidate(contracts, top_volume)
    if candidate is None:
        return
    label = f"{candidate['strike']}{candidate['option_type']}"

    window_ok = in_active_window()
    if ALERT_ONLY_IN_ACTIVE_WINDOW and not window_ok:
        print(f"[{ts}] {label} qualifies but outside active window -- suppressed.")
        last_alert_time[candidate["tradingsymbol"]] = datetime.now()
        return

    slot = None
    if _SLOT_STARTS:
        slot = current_slot()
        if slot is None:
            print(f"[{ts}] {label} qualifies but no alert slot is open -- suppressed.")
            return
        if slot in slots_used_today():
            print(f"[{ts}] {label} qualifies but {slot_label(slot)} already "
                  f"used -- suppressed.")
            return

    global _cap_notice_sent_on
    sent = alerts_sent_today()
    if sent >= MAX_TRADES_PER_DAY:
        print(f"[{ts}] {label} qualifies but daily cap reached "
              f"({sent}/{MAX_TRADES_PER_DAY}) -- suppressed.")
        last_alert_time[candidate["tradingsymbol"]] = datetime.now()
        if _cap_notice_sent_on != date.today():
            _cap_notice_sent_on = date.today()
            notice("Daily alert cap reached",
                   f"{sent} ENTER NOW alerts sent today (max {MAX_TRADES_PER_DAY}).\n"
                   f"{label} qualified at {ts} but was not sent.\n"
                   f"No more trade alerts today -- the bot keeps scanning and logging.",
                   "warn")
        return

    # RSI momentum on the underlying: a CE needs spot up, a PE needs spot down.
    rsi_block, rsi_tag, verdict, ctx = "", "", "", None
    if RSI_ENABLED and rsi_filter is not None:
        move = "up" if candidate["option_type"] == "CE" else "down"
        ctx = rsi_filter.context()
        verdict = rsi_filter.verdict(ctx, move)
        rsi_block = rsi_filter.format(ctx, move) + "\n---\n"
        rsi_tag = f" [RSI: {verdict.split(' - ')[0]}]"
        print(f"[{ts}] RSI check for {label}: {verdict}")
        if RSI_SUPPRESS_AGAINST and verdict.startswith("AGAINST"):
            print(f"[{ts}] {label} suppressed -- against RSI momentum.")
            last_alert_time[candidate["tradingsymbol"]] = datetime.now()
            return

    bo_status, bo_block, bo_tag = "", "", ""
    if BREAKOUT_FILTER:
        bo_status, bo_text = breakout_check(kite, spot, candidate["option_type"])
        bo_block = bo_text + "\n---\n"
        bo_tag = f" [BO: {bo_status}]"
        print(f"[{ts}] Breakout check for {label}: {bo_status}")
        if BREAKOUT_REQUIRED and bo_status not in ("CONFIRMED", "OR BREAKOUT"):
            print(f"[{ts}] {label} suppressed -- no breakout ({bo_status}).")
            last_alert_time[candidate["tradingsymbol"]] = datetime.now()
            return

    liq_block = ""
    if LIQUIDITY_FILTER:
        liq_block = "Liquidity: " + liquidity_check(candidate)[1] + "\n---\n"

    entry = candidate["ltp"]
    sl = round(entry * (1 - STOPLOSS_PCT / 100), 2)
    lot = _chain["lot_size"]
    lot_line = f"Lot size: {lot} | 1 lot = Rs {entry * lot:,.0f}\n" if lot else ""

    subject = f"{ALERT_PREFIX} ENTER NOW: BUY {label} @ {entry}{rsi_tag}{bo_tag}"
    message = (
        f"BUY {candidate['tradingsymbol']}\n"
        f"Entry: {entry}\n"
        f"Stoploss: {sl} (-{STOPLOSS_PCT:.0f}%)\n"
        f"{lot_line}"
        f"---\n"
        f"{note}\n"
        f"Volume today: {candidate['volume']:,}\n"
        f"Move since open: {candidate['pct_change']:+.1f}% (UP)\n"
        f"Spot: {spot:.2f} | Expiry: {_chain['expiry']}\n"
        f"---\n"
        f"{rsi_block}"
        f"{bo_block}"
        f"{liq_block}"
        f"Active window: {'YES' if window_ok else 'NO'}\n"
        f"{slot_label(slot) + chr(10) if slot is not None else ''}"
        f"Alert {sent + 1} of max {MAX_TRADES_PER_DAY} today -- confirm chart before entry."
    )

    data = {
        "index": INDEX_NAME, "time": datetime.now().strftime("%d %b %Y, %H:%M:%S"),
        "tradingsymbol": candidate["tradingsymbol"], "strike": candidate["strike"],
        "option_type": candidate["option_type"], "expiry": _chain["expiry"],
        "entry": entry, "stoploss": sl, "sl_pct": f"{STOPLOSS_PCT:.0f}",
        "lot_size": lot, "note": note, "move_pct": candidate["pct_change"],
        "volume": candidate["volume"], "spot": spot, "window_ok": window_ok,
        "alert_no": sent + 1, "max_alerts": MAX_TRADES_PER_DAY,
        "rsi_verdict": verdict, "rsi_interval": RSI_INTERVAL,
        "breakout": bo_status, "bid": candidate.get("bid"), "ask": candidate.get("ask"),
        "bid_qty": candidate.get("bid_qty"), "ask_qty": candidate.get("ask_qty"),
    }
    if ctx:
        data.update(rsi=ctx["rsi"], rsi_prev=ctx["rsi_prev"], rsi_regime=ctx["regime"],
                    rsi_zone=ctx["zone"], ema=ctx["ema"], above_ema=ctx["above_ema"],
                    divergence=ctx["divergence"])

    send_trade_alert(subject, message, data)
    log_alert(candidate, entry, sl, verdict, spot)
    last_alert_time[candidate["tradingsymbol"]] = datetime.now()


def main():
    global rsi_filter
    kite = get_kite_client()
    print(f"{INDEX_NAME} volume/movement bot starting ({EXCHANGE}, {SPOT_SYMBOL}). Ctrl+C to stop.")
    get_chain(kite)   # fail fast if the instrument/expiry setup is wrong
    if RSI_ENABLED:
        try:
            rsi_filter = RSIFilter.for_symbol(kite, SPOT_SYMBOL, interval=RSI_INTERVAL)
            print(f"RSI filter ON: RSI(14) {RSI_INTERVAL} on {SPOT_SYMBOL}, "
                  f"suppress against-momentum = {RSI_SUPPRESS_AGAINST}.")
        except Exception as e:
            print(f"[warn] RSI filter unavailable, continuing without it: {e}")
    print(f"Scanning every {RESCAN_SECONDS}s, top {TOP_N_VOLUME} by volume, "
          f"min move {MIN_MOVE_PCT}%, min volume {MIN_VOLUME:,}. "
          f"Alerts sent today: {alerts_sent_today()}/{MAX_TRADES_PER_DAY}.")
    print(f"Liquidity filter: {'ON' if LIQUIDITY_FILTER else 'OFF'} "
          f"(max spread {MAX_SPREAD_PCT}%, min depth {MIN_DEPTH_LOTS} lots) | "
          f"Breakout: {'OFF' if not BREAKOUT_FILTER else ('REQUIRED' if BREAKOUT_REQUIRED else 'info only')} "
          f"(OR {OR_MINUTES} min, buffer {BREAKOUT_BUFFER_PTS} pts)")
    if _SLOT_STARTS:
        print("Alert slots (1 alert each): "
              + ", ".join(slot_label(i) for i in range(len(_SLOT_STARTS))))

    rsi_state = ("ON" if rsi_filter else "OFF") if RSI_ENABLED else "disabled"
    notice("Bot started",
           f"{INDEX_NAME} volume bot is running.\n"
           f"Expiry: {_chain['expiry']} | Lot size: {_chain['lot_size']}\n"
           f"Scan every {RESCAN_SECONDS}s | min move {MIN_MOVE_PCT}% | "
           f"min volume {MIN_VOLUME:,}\n"
           f"RSI filter: {rsi_state} ({RSI_INTERVAL})\n"
           f"Alerts sent today: {alerts_sent_today()}/{MAX_TRADES_PER_DAY}")

    failures, error_mailed = 0, False
    try:
        while True:
            try:
                check_movers(kite)
                if error_mailed:
                    notice("Bot recovered",
                           f"Scans are succeeding again after {failures} failures.")
                failures, error_mailed = 0, False
            except Exception as e:
                failures += 1
                print(f"[error] scan failed ({failures} in a row), will retry: {e}")
                if failures >= ERROR_ALERT_AFTER and not error_mailed:
                    error_mailed = True
                    hint = ""
                    if "token" in str(e).lower() or type(e).__name__ == "TokenException":
                        hint = ("\nThis looks like an expired Kite session -- restart "
                                "start_volume_bot.bat and log in again.")
                    notice("Bot is failing -- no alerts are being checked",
                           f"{failures} scans in a row have failed.\n"
                           f"Last error: {type(e).__name__}: {e}{hint}", "error")
            time.sleep(RESCAN_SECONDS)
    except KeyboardInterrupt:
        print("Stopping...")
        notice("Bot stopped",
               f"{INDEX_NAME} volume bot was stopped at "
               f"{datetime.now():%H:%M:%S}. Alerts sent today: "
               f"{alerts_sent_today()}/{MAX_TRADES_PER_DAY}.")


if __name__ == "__main__":
    main()
