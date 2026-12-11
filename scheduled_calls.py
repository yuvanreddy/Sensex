"""
scheduled_calls.py -- the timed decision briefings (default 09:16, 10:00, 11:30).

At each scheduled time the bot combines:
  1. OI  -- PCR, walls, OI added since open      (chain_analytics)
  2. Volume/momentum -- which side is being bought (watcher scan)
  3. RSI  -- momentum on the index                (rsi_filter)
  4. Crude -- Brent/WTI move: crude up = headwind (market_context)
  5. News -- headline tone, global and local      (market_context)
  6. Theta/IV -- what decay costs a buyer today   (greeks)
and emails ONE of: a BUY CE call, a BUY PE call, or STAND ASIDE.

It deliberately refuses to force a trade. A briefing that says STAND ASIDE
is a valid outcome and, on chop days, the correct one.
"""

import json
from datetime import datetime, date, time as dtime
from pathlib import Path

import chain_analytics as ca
import greeks
import market_context as mc

STATE_FILE = Path(__file__).parent / ".scheduled_calls.json"


def _parse(t: str) -> dtime:
    return datetime.strptime(t, "%H:%M").time()


def _state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text())
        if s.get("date") == date.today().isoformat():
            return s
    except Exception:
        pass
    return {"date": date.today().isoformat(), "done": []}


def _mark_done(slot: str):
    s = _state()
    s["done"] = sorted(set(s["done"] + [slot]))
    STATE_FILE.write_text(json.dumps(s, indent=2))


def due_slot(times: list[str], now: datetime | None = None, grace_minutes=20) -> str | None:
    """The scheduled time that is due and not yet sent today.
    The grace window means a late start still sends the briefing."""
    now = now or datetime.now()
    done = _state()["done"]
    for t in times:
        if t in done:
            continue
        slot = datetime.combine(now.date(), _parse(t))
        if slot <= now and (now - slot).total_seconds() <= grace_minutes * 60:
            return t
    return None


def momentum_bias(top_volume: list[dict]) -> tuple[int, str]:
    """Which side the volume is actually buying, right now."""
    ce = [c["pct_change"] for c in top_volume
          if c["option_type"] == "CE" and c["pct_change"] is not None]
    pe = [c["pct_change"] for c in top_volume
          if c["option_type"] == "PE" and c["pct_change"] is not None]
    if not ce and not pe:
        return 0, "Volume: nothing liquid enough to read."
    avg_ce = sum(ce) / len(ce) if ce else 0
    avg_pe = sum(pe) / len(pe) if pe else 0
    note = (f"Volume leaders: average CE move {avg_ce:+.1f}%, "
            f"PE move {avg_pe:+.1f}% (since open).")
    if avg_ce - avg_pe >= 10:
        return 1, note + " Calls are being bid."
    if avg_pe - avg_ce >= 10:
        return -1, note + " Puts are being bid."
    return 0, note + " Neither side dominates."


def rsi_bias(ctx: dict | None) -> tuple[int, str]:
    if not ctx:
        return 0, "RSI: unavailable."
    rsi, above = ctx["rsi"], ctx["above_ema"]
    note = (f"RSI(14) {rsi} ({ctx['regime']}/{ctx['zone']}), spot "
            f"{'above' if above else 'below'} EMA20 {ctx['ema']}.")
    if ctx.get("divergence") == "bearish":
        return -1, note + " Bearish divergence."
    if ctx.get("divergence") == "bullish":
        return 1, note + " Bullish divergence."
    if rsi > 55 and above:
        return 1, note
    if rsi < 45 and not above:
        return -1, note
    return 0, note + " Momentum is undecided."


def pick_strike(contracts, spot, step, option_type, min_premium, offset_steps=0):
    """ATM by default; offset_steps moves it OTM. Falls back to the nearest
    strike that is actually liquid and above the minimum premium."""
    atm = int(round(spot / step) * step)
    target = atm + offset_steps * step * (1 if option_type == "CE" else -1)
    side = [c for c in contracts
            if c["option_type"] == option_type and (c["ltp"] or 0) >= min_premium
            and (c["volume"] or 0) > 0]
    if not side:
        return None
    return min(side, key=lambda c: (abs(c["strike"] - target), -(c["volume"] or 0)))


def build_call(slot, kite, spot, contracts, top_volume, expiry,
               rsi_ctx, cfg) -> dict:
    """Assemble one briefing. Returns a dict the mailer renders."""
    chain = ca.summarise(contracts, spot)
    oi_score, oi_why = ca.oi_bias(chain)
    mom_score, mom_note = momentum_bias(top_volume)
    r_score, r_note = rsi_bias(rsi_ctx)

    crude = mc.get_crude(kite)
    c_score, c_note = mc.crude_bias(crude, cfg["crude_up_pct"], cfg["crude_down_pct"])
    news = mc.get_news()
    n_score, n_note = mc.news_bias(news)
    vix = mc.get_vix(kite)

    total = oi_score + mom_score + r_score + c_score + n_score
    decay_label, decay_note = greeks.decay_profile(expiry)

    inputs = [
        ("Open Interest", oi_score, " ".join(oi_why)),
        ("Volume / momentum", mom_score, mom_note),
        ("RSI", r_score, r_note),
        ("Crude oil", c_score, c_note),
        ("News tone", n_score, n_note),
    ]

    call = {
        "slot": slot, "time": datetime.now().strftime("%d %b %Y, %H:%M:%S"),
        "spot": spot, "expiry": expiry, "score": total, "inputs": inputs,
        "vix_note": mc.vix_note(vix), "decay_label": decay_label,
        "decay_note": decay_note, "chain": chain,
        "headlines": mc.top_headlines(news),
        "action": "STAND ASIDE", "option_type": None,
    }

    if abs(total) < cfg["min_score"]:
        call["reason"] = (f"Combined score {total:+d} is below the {cfg['min_score']} "
                          f"needed to act. The inputs disagree, so no trade this slot.")
        return call

    direction = "up" if total > 0 else "down"
    opt_type = "CE" if total > 0 else "PE"
    pick = pick_strike(contracts, spot, cfg["strike_step"], opt_type,
                       cfg["min_premium"], cfg["strike_offset"])
    if not pick:
        call["reason"] = (f"Bias is {direction} (score {total:+d}) but no {opt_type} "
                          f"above Rs {cfg['min_premium']} was liquid enough to name.")
        return call

    entry = pick["ltp"]
    T = greeks.years_to_expiry(expiry)
    iv = greeks.implied_vol(entry, spot, pick["strike"], T, call=(opt_type == "CE"))
    theta = greeks.theta_per_day(spot, pick["strike"], T, iv, call=(opt_type == "CE")) if iv else None

    call.update({
        "action": f"BUY {pick['strike']}{opt_type}",
        "option_type": opt_type, "strike": pick["strike"],
        "tradingsymbol": pick["tradingsymbol"], "entry": entry,
        "stoploss": round(entry * (1 - cfg["stoploss_pct"] / 100), 2),
        "target": round(entry * (1 + cfg["target_pct"] / 100), 2),
        "lot_size": cfg.get("lot_size"),
        "iv": round(iv * 100, 1) if iv else None,
        "theta": theta,
        "theta_note": (f"About Rs {abs(theta):.1f} per day of decay against you "
                       f"({abs(theta) / entry * 100:.1f}% of premium)." if theta and entry else ""),
        "room": ca.room_to_move(chain, direction),
        "reason": f"Combined score {total:+d} favours {direction}.",
    })
    return call


def run_if_due(kite, spot, contracts, top_volume, expiry, rsi_filter, cfg, send):
    """Called every scan cycle by the watcher. Cheap when nothing is due."""
    if not cfg.get("enabled", True):
        return None
    slot = due_slot(cfg["times"])
    if not slot:
        return None
    rsi_ctx = rsi_filter.context() if rsi_filter else None
    call = build_call(slot, kite, spot, contracts, top_volume, expiry, rsi_ctx, cfg)
    send(call)
    _mark_done(slot)
    return call
