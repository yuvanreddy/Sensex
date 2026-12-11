"""
trend_check.py -- the 10:00 "is today a trend day?" check, emailed to you.

Rule (the backtested one, ~4 signals a month):
  TREND UP   Nifty broke ABOVE its 09:15-09:30 range and the last three 5-min
             closes (09:45, 09:50, 09:55) all stayed above it, Nifty is at least
             +0.3% above today's open, and Bank Nifty is also up from its open.
  TREND DOWN the mirror image.
  NO TREND   anything else -> no trade today.

It also logs every check to trend_log.csv and, when run after 15:30
(python trend_check.py --close), fills in how the day actually ended so the
rule's live record builds up over December.

    python trend_check.py                    # the 10:00 check (run at 10:01)
    python trend_check.py --time 10:30 --move 0.5   # the stricter backup rule
    python trend_check.py --close            # after 15:30: fill today's result
    python trend_check.py --no-mail          # print only

Read-only: uses today's Kite login (token.json, like update_trades.py) and
never places orders.
"""

import csv
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

FOLDER = Path(__file__).parent
sys.path.insert(0, str(FOLDER))

import trend_backtest as tb          # same rule + Kite login as the backtest

LOG = FOLDER / "trend_log.csv"
FIELDS = ["date", "check_time", "min_move_pct", "signal", "nifty_open", "or_high", "or_low",
          "nifty_at_check", "move_from_open_pct", "bank_move_pct",
          "nifty_close", "pts_check_to_close", "day_chg_pct", "followed_through"]


def arg(name, default):
    a = sys.argv
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else default


def today_bars(kite, token):
    start = datetime.combine(date.today(), time(9, 15))
    end = datetime.now()
    out = [(c["date"].time(), c["open"], c["high"], c["low"], c["close"])
           for c in kite.historical_data(token, start, end, "5minute")]
    return sorted(out)


def read_log():
    if not LOG.exists():
        return []
    with LOG.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_log(rows):
    with LOG.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def prev_close(kite):
    """Nifty's previous session close (for the day's % change)."""
    try:
        d = kite.historical_data(tb.NIFTY_TOKEN, datetime.now() - timedelta(days=10),
                                 datetime.now(), "day")
        past = [c for c in d if c["date"].date() < date.today()]
        return past[-1]["close"] if past else None
    except Exception:
        return None


def do_check(kite, check, min_pct):
    nifty = today_bars(kite, tb.NIFTY_TOKEN)
    bank = today_bars(kite, tb.BANK_TOKEN)
    if not nifty:
        return None, "No Nifty candles yet (market holiday, or run after 09:30)."
    side, px = tb.signal(nifty, bank, check, min_pct, True)
    orb = [b for b in nifty if b[0] < tb.OR_END]
    or_hi, or_lo = max(b[2] for b in orb), min(b[3] for b in orb)
    day_open = nifty[0][1]
    bu = [b for b in bank if b[0] < check]
    bank_move = (bu[-1][4] - bank[0][1]) / bank[0][1] * 100 if bu and bank else None
    move = (px - day_open) / day_open * 100 if px else None
    row = {"date": date.today().isoformat(), "check_time": f"{check:%H:%M}",
           "min_move_pct": min_pct, "signal": side or "NO TREND",
           "nifty_open": round(day_open, 2), "or_high": round(or_hi, 2), "or_low": round(or_lo, 2),
           "nifty_at_check": round(px, 2) if px else "",
           "move_from_open_pct": round(move, 2) if move is not None else "",
           "bank_move_pct": round(bank_move, 2) if bank_move is not None else ""}
    return row, None


def message(row):
    sig = row["signal"]
    head = {"UP": "TREND UP -- calls only today",
            "DOWN": "TREND DOWN -- puts only today",
            "NO TREND": "NO TREND -- no trade today"}[sig]
    lines = [f"{head}",
             f"Check {row['check_time']}  (rule: beyond 09:15-09:30 range for 15 min, "
             f"{row['min_move_pct']}%+ from open, Bank Nifty same way)",
             "",
             f"Nifty open        {row['nifty_open']}",
             f"Opening range     {row['or_low']} - {row['or_high']}",
             f"Nifty now         {row['nifty_at_check']}  ({row['move_from_open_pct']:+}% from open)"
             if row["move_from_open_pct"] != "" else f"Nifty now         {row['nifty_at_check']}",
             f"Bank Nifty        {row['bank_move_pct']:+}% from open"
             if row["bank_move_pct"] != "" else "Bank Nifty        n/a",
             ""]
    if sig in ("UP", "DOWN"):
        opt = "CE" if sig == "UP" else "PE"
        back = row["or_high"] if sig == "UP" else row["or_low"]
        lines += ["PLAN (December rules -- adjust after the Nov 30 review):",
                  f"- Take the next bot alert in this direction ({opt}), or the ATM {opt} now.",
                  "- 2 lots: sell 1 at T1 (+20%); trail the other (exit if it falls 40% from",
                  "  its peak once it is up 50%). Stop -20% on both.",
                  f"- Also exit if Nifty closes a 5-min candle back inside the opening range "
                  f"({'below' if sig == 'UP' else 'above'} {back}).",
                  "- Skip 09:29-type alerts and anything in the other direction.",
                  "- Expiry day: 1 lot only, or skip."]
    else:
        lines += ["No trade today. Bot alerts are for observation only.",
                  "(The rule misses some late trends, e.g. rallies that start after 10:15 --",
                  " accept that; it keeps you out of the choppy days.)"]
    return f"[TREND] {date.today():%d %b} {row['check_time']} -- {sig}", "\n".join(lines)


def do_close(kite):
    rows = read_log()
    today = date.today().isoformat()
    mine = [r for r in rows if r["date"] == today]
    if not mine:
        print("No trend check logged today.")
        return
    nifty = today_bars(kite, tb.NIFTY_TOKEN)
    if not nifty:
        print("No candles.")
        return
    close = nifty[-1][4]          # last 5-min candle = last traded value, NOT the
    try:                          # official close (30 Nov 2026: 25,971.55 vs 26,150.55)
        lp = kite.quote(["BSE:SENSEX"])["BSE:SENSEX"]["last_price"]
        if lp and datetime.now().time() >= time(15, 35):
            close = lp            # after the closing session, the quote = official close
    except Exception:
        pass
    pc = prev_close(kite)
    for r in mine:
        r["nifty_close"] = round(close, 2)
        try:
            entry = float(r["nifty_at_check"])
            sgn = 1 if r["signal"] == "UP" else -1 if r["signal"] == "DOWN" else 0
            r["pts_check_to_close"] = round((close - entry) * sgn, 1) if sgn else ""
            r["followed_through"] = ("YES" if (close - entry) * sgn > 0 else "NO") if sgn else ""
        except ValueError:
            pass
        r["day_chg_pct"] = round((close - pc) / pc * 100, 2) if pc else ""
        print(f"{r['check_time']} {r['signal']}: close {close:.2f}, "
              f"check-to-close {r['pts_check_to_close'] or '-'} pts, day {r['day_chg_pct']}%")
    write_log(rows)


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    kite = tb.kite_from_todays_token()
    if not kite:
        print("No Kite login from today -- start the bot once (it saves token.json), then re-run.")
        return 1
    if "--close" in sys.argv:
        do_close(kite)
        return 0
    hh, mm = (int(x) for x in arg("--time", "10:00").split(":"))
    check, min_pct = time(hh, mm), float(arg("--move", "0.3"))
    row, err = do_check(kite, check, min_pct)
    if err:
        print(err)
        return 1
    rows = [r for r in read_log() if not (r["date"] == row["date"] and r["check_time"] == row["check_time"])]
    write_log(rows + [row])
    subject, body = message(row)
    print(subject + "\n\n" + body)
    if "--no-mail" not in sys.argv:
        try:
            import alerts
            ok = alerts.send_report(subject, body) if hasattr(alerts, "send_report") \
                else (alerts.send_notice(subject, body, "info") or True)
            print("\nEmailed." if ok else "\n[warn] email not sent.")
        except Exception as e:
            print(f"\n[warn] email failed: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
