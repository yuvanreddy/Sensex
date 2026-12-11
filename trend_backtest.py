"""
trend_backtest.py -- can a "trend day" be spotted by ~10:15, and is it worth trading?

Reads Nifty 50 and Bank Nifty 5-minute candles from Kite for the last N days
(default ~12 months) and tests a simple rule at a check time (default 10:15):

  TREND UP   if  Nifty broke ABOVE its 09:15-09:30 range and every 5-min close
                 in the last 15 min stayed above it,
             and Nifty is at least +X% above today's open,
             and Bank Nifty is also up from its open (same direction).
  TREND DOWN the mirror image.
  otherwise  NO TREND -- skip the day.

For every signal it plays out a trade ON THE INDEX from the check-time price:
  hold   : exit at 15:15
  stop   : exit at 15:15, or earlier if Nifty goes 0.3% against the entry
  trail  : as "stop", plus once +0.4% in profit, exit if it gives back 0.3% from the best
Index points are converted to a rough option figure (ATM delta ~0.5 x 65 qty), so
treat the Rs column as a guide only -- real premiums (theta, IV, expiry day) differ.

It never places orders and never asks for a login: it uses today's token.json
(start the bot once first, like update_trades.py).

    python trend_backtest.py            # last 365 calendar days
    python trend_backtest.py 180        # last 180 days

Output: a summary table for several check times / thresholds, a detailed view of
the default rule, and trend_backtest_days.csv (one row per day) to open in Excel.
"""

import csv
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

FOLDER = Path(__file__).parent
os.chdir(FOLDER)

try:
    from dotenv import load_dotenv
    load_dotenv(FOLDER / ".env")
except ImportError:
    pass

NIFTY_TOKEN = 265          # NSE:NIFTY 50
BANK_TOKEN = 260105           # NSE:NIFTY BANK
OR_END = time(9, 30)          # opening range = 09:15-09:30
EXIT_AT = time(15, 15)
STOP_PCT = 0.3                # stop 0.3% against entry
TRAIL_START_PCT = 0.4         # trail starts once +0.4% in profit
TRAIL_GIVEBACK_PCT = 0.3      # ...and exits on a 0.3% pullback from the best
REAL_TREND_PCT = 1.0          # "real" trend day = Nifty closes 1%+ from previous close
DELTA, QTY = 0.5, 20          # rough option conversion (ATM delta, Nifty lot)

DEFAULT = (time(10, 15), 0.4, True)                        # check time, min move %, need Bank Nifty
GRID = [(t, x, True) for t in (time(10, 0), time(10, 15), time(10, 30))
        for x in (0.3, 0.4, 0.5)] + \
       [(t, x, True) for t in (time(11, 0), time(11, 30), time(12, 0), time(13, 0))
        for x in (0.4, 0.5)]


# ---------------------------------------------------------------
def kite_from_todays_token():
    try:
        from kiteconnect import KiteConnect
        tok = json.loads((FOLDER / "token.json").read_text())
        flat = json.dumps(tok)
        if date.today().isoformat() not in flat and date.today().strftime("%d-%m-%Y") not in flat:
            return None
        access = next((v for k, v in tok.items() if "access" in k.lower()), None)
        api_key = os.getenv("KITE_API_KEY")
        if not (access and api_key):
            return None
        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access)
        kite.profile()
        return kite
    except Exception:
        return None


def fetch(kite, token, days):
    """{date: [(time, open, high, low, close), ...]} of 5-min bars, in 90-day chunks."""
    out = defaultdict(list)
    end = datetime.now()
    start = end - timedelta(days=days)
    while start < end:
        stop = min(start + timedelta(days=90), end)
        for c in kite.historical_data(token, start, stop, "5minute"):
            ts = c["date"]
            out[ts.date()].append((ts.time(), c["open"], c["high"], c["low"], c["close"]))
        start = stop + timedelta(minutes=1)
    for d in out:
        out[d].sort()
    return out


# ---------------------------------------------------------------
def signal(bars, bank, check, min_pct, need_bank):
    """'UP' / 'DOWN' / None for one day, and the entry price at the check time."""
    day_open = bars[0][1]
    orb = [b for b in bars if b[0] < OR_END]
    upto = [b for b in bars if b[0] < check]          # bars that have CLOSED by check time
    if len(orb) < 3 or len(upto) < len(orb) + 3:
        return None, None
    or_hi, or_lo = max(b[2] for b in orb), min(b[3] for b in orb)
    last3 = upto[-3:]                                 # the last 15 minutes
    px = upto[-1][4]
    move = (px - day_open) / day_open * 100
    bank_move = None
    if bank:
        bu = [b for b in bank if b[0] < check]
        if bu:
            bank_move = (bu[-1][4] - bank[0][1]) / bank[0][1] * 100
    if all(b[4] > or_hi for b in last3) and move >= min_pct and \
            (not need_bank or (bank_move is not None and bank_move > 0)):
        return "UP", px
    if all(b[4] < or_lo for b in last3) and move <= -min_pct and \
            (not need_bank or (bank_move is not None and bank_move < 0)):
        return "DOWN", px
    return None, px


def play(bars, check, side, entry):
    """Index points for the three exits (positive = profit)."""
    sgn = 1 if side == "UP" else -1
    after = [b for b in bars if check <= b[0] <= EXIT_AT]
    if not after:
        return None
    close_px = after[-1][4]
    hold = (close_px - entry) * sgn
    stop_lvl = entry * STOP_PCT / 100
    res = {"hold": hold}
    # stop: worst price in each bar checked first (conservative)
    stop = None
    for b in after:
        worst = (b[3] - entry) if sgn > 0 else (entry - b[2])
        if worst <= -stop_lvl:
            stop = -stop_lvl
            break
    res["stop"] = stop if stop is not None else hold
    # trail
    best, trail = 0.0, None
    for b in after:
        worst = (b[3] - entry) if sgn > 0 else (entry - b[2])
        if worst <= -stop_lvl and best < entry * TRAIL_START_PCT / 100:
            trail = -stop_lvl
            break
        if best >= entry * TRAIL_START_PCT / 100 and worst <= best - entry * TRAIL_GIVEBACK_PCT / 100:
            trail = best - entry * TRAIL_GIVEBACK_PCT / 100
            break
        bestbar = (b[2] - entry) if sgn > 0 else (entry - b[3])
        best = max(best, bestbar)
    res["trail"] = trail if trail is not None else hold
    return res


def run(nifty, bank, days, rule):
    check, min_pct, need_bank = rule
    rows = []
    prev_close = None
    for d in days:
        bars = nifty[d]
        if len(bars) < 60:                    # special / half sessions
            prev_close = bars[-1][4] if bars else prev_close
            continue
        side, entry = signal(bars, bank.get(d), check, min_pct, need_bank)
        close = bars[-1][4]
        chg = (close - prev_close) / prev_close * 100 if prev_close else None
        real = ("UP" if chg is not None and chg >= REAL_TREND_PCT else
                "DOWN" if chg is not None and chg <= -REAL_TREND_PCT else "")
        r = {"date": d.isoformat(), "signal": side or "", "entry": round(entry, 2) if entry else "",
             "close": round(close, 2), "day_chg_pct": round(chg, 2) if chg is not None else "",
             "real_trend": real}
        if side:
            p = play(bars, check, side, entry)
            if p:
                r.update({f"{k}_pts": round(v, 1) for k, v in p.items()})
        rows.append(r)
        prev_close = close
    return rows


def run_combo(nifty, bank, days, first, second):
    """10:00-type check first; only if it says NO TREND, a later second check."""
    a = {r["date"]: r for r in run(nifty, bank, days, first)}
    b = {r["date"]: r for r in run(nifty, bank, days, second)}
    return [a[d] if a[d]["signal"] else b.get(d, a[d]) for d in a]


COMBOS = [((time(10, 0), 0.3, True), (time(11, 30), 0.5, True)),
          ((time(10, 0), 0.3, True), (time(10, 30), 0.5, True)),
          ((time(10, 30), 0.5, True), (time(11, 30), 0.5, True))]


def stats(rows):
    sig = [r for r in rows if r["signal"] and "hold_pts" in r]
    real = [r for r in rows if r["real_trend"]]
    caught = [r for r in real if r["signal"] == r["real_trend"]]
    wrong_way = [r for r in sig if r["real_trend"] and r["real_trend"] != r["signal"]]
    months = max(1, len({r["date"][:7] for r in rows}))
    s = {"days": len(rows), "signals": len(sig), "per_month": len(sig) / months,
         "real": len(real), "caught": len(caught), "wrong_way": len(wrong_way),
         "precision": (sum(1 for r in sig if r["real_trend"] == r["signal"]) / len(sig) * 100) if sig else 0}
    for k in ("hold", "stop", "trail"):
        v = [r[f"{k}_pts"] for r in sig]
        s[k] = (sum(v) / len(v)) if v else 0
        s[k + "_win"] = (sum(x > 0 for x in v) / len(v) * 100) if v else 0
        s[k + "_total"] = sum(v)
    return s


# ---------------------------------------------------------------
def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    global EXIT_AT
    args = sys.argv[1:]
    if "--exit" in args:                     # e.g. --exit 11:00 = square off by 11:00
        i = args.index("--exit")
        EXIT_AT = datetime.strptime(args[i + 1], "%H:%M").time()
        del args[i:i + 2]
        print(f"Exit time: {EXIT_AT.strftime('%H:%M')} (instead of 15:15)")
    days_back = int(args[0]) if args else 365
    kite = kite_from_todays_token()
    if not kite:
        print("No Kite login from today -- start the bot once (it saves token.json), then re-run.")
        return 1
    print(f"Fetching {days_back} days of 5-min Nifty and Bank Nifty candles from Kite ...")
    nifty, bank = fetch(kite, NIFTY_TOKEN, days_back), fetch(kite, BANK_TOKEN, days_back)
    today = date.today()
    days = sorted(d for d in nifty if d < today or datetime.now().time() > time(15, 35))
    if not days:
        print("No candles returned.")
        return 1
    print(f"{len(days)} sessions, {days[0]} to {days[-1]}\n")

    print("=" * 108)
    print("RULE COMPARISON  (index points per trade; Rs ~ = points x 0.5 delta x 65, before costs)")
    print("=" * 108)
    print(f"{'check':>6} {'move%':>6} {'bank':>5} {'sig':>5} {'/month':>7} {'precision':>9} "
          f"{'caught':>9} {'wrong-way':>9} {'hold avg':>9} {'stop avg':>9} {'trail avg':>10} "
          f"{'trail win%':>10} {'trail Rs~/trade':>15}")
    for rule in GRID:
        s = stats(run(nifty, bank, days, rule))
        print(f"{rule[0]:%H:%M}  {rule[1]:>5.1f}% {'yes' if rule[2] else 'no':>5} {s['signals']:>5} "
              f"{s['per_month']:>7.1f} {s['precision']:>8.0f}% {s['caught']:>4}/{s['real']:<4} "
              f"{s['wrong_way']:>9} {s['hold']:>+9.1f} {s['stop']:>+9.1f} {s['trail']:>+10.1f} "
              f"{s['trail_win']:>9.0f}% {s['trail'] * DELTA * QTY:>+15,.0f}")
    for first, second in COMBOS:
        s = stats(run_combo(nifty, bank, days, first, second))
        print(f"{first[0]:%H:%M}+{second[0]:%H:%M} {first[1]:.1f}/{second[1]:.1f} {s['signals']:>5} "
              f"{s['per_month']:>7.1f} {s['precision']:>8.0f}% {s['caught']:>4}/{s['real']:<4} "
              f"{s['wrong_way']:>9} {s['hold']:>+9.1f} {s['stop']:>+9.1f} {s['trail']:>+10.1f} "
              f"{s['trail_win']:>9.0f}% {s['trail'] * DELTA * QTY:>+15,.0f}   (2nd check only if 1st said no)")
    print("\n  sig = days the rule said TREND; precision = of those, % that closed 1%+ the same way;")
    print("  caught = real 1%+ trend days the rule found in the right direction; wrong-way = signal")
    print("  was UP but the day closed 1%+ DOWN (or the reverse).")

    rows = run(nifty, bank, days, DEFAULT)
    s = stats(rows)
    chk, mp, nb = DEFAULT
    print("\n" + "=" * 108)
    print(f"DEFAULT RULE: check {chk:%H:%M}, Nifty {mp}%+ from open beyond the 09:15-09:30 range, "
          f"Bank Nifty same way")
    print("=" * 108)
    print(f"  Sessions tested: {s['days']}   signals: {s['signals']} (~{s['per_month']:.1f} a month)   "
          f"real 1%+ trend days: {s['real']}")
    print(f"  Signals that became a 1%+ trend day the same way: {s['precision']:.0f}%   "
          f"wrong-way days: {s['wrong_way']}")
    for k, name in (("hold", "Hold to 15:15"), ("stop", f"Stop -{STOP_PCT}%"),
                    ("trail", f"Stop -{STOP_PCT}% + trail")):
        print(f"  {name:<22} avg {s[k]:+7.1f} pts  win {s[k + '_win']:>3.0f}%  "
              f"total {s[k + '_total']:+8.0f} pts  (~Rs {s[k] * DELTA * QTY:+,.0f} per trade, 1 lot)")

    by_m = defaultdict(list)
    for r in rows:
        by_m[r["date"][:7]].append(r)
    print("\n  Month      sessions  signals  trail pts   real trend days")
    for m in sorted(by_m):
        rs = by_m[m]
        sg = [r for r in rs if r["signal"] and "trail_pts" in r]
        print(f"  {m}   {len(rs):>8}  {len(sg):>7}  {sum(r['trail_pts'] for r in sg):>+9.0f}   "
              f"{sum(1 for r in rs if r['real_trend']):>5}")

    out = FOLDER / "trend_backtest_days.csv"
    fields = ["date", "signal", "entry", "close", "day_chg_pct", "real_trend",
              "hold_pts", "stop_pts", "trail_pts"]
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"\nDay-by-day results saved to {out.name}")
    print("Index-point results only: option premiums add theta, IV and expiry-day effects.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
