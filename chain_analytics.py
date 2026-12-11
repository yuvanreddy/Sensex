"""
chain_analytics.py -- what the option chain itself is saying: OI walls, PCR,
and how OI has shifted since the first scan of the day.

Reads the quote data the watcher already fetched (no extra API calls).
Kite returns "oi" on F&O quotes, so no separate OI call is needed.
"""

from datetime import date

_open_snapshot = {"date": None, "oi": {}}   # (strike, type) -> OI at first scan


def summarise(contracts: list[dict], spot: float) -> dict:
    """contracts: the watcher's scan output, each with strike/option_type/oi/volume/ltp."""
    ce = {c["strike"]: c for c in contracts if c["option_type"] == "CE"}
    pe = {c["strike"]: c for c in contracts if c["option_type"] == "PE"}
    ce_oi = sum(c.get("oi") or 0 for c in ce.values())
    pe_oi = sum(c.get("oi") or 0 for c in pe.values())

    today = date.today()
    if _open_snapshot["date"] != today:
        _open_snapshot["date"] = today
        _open_snapshot["oi"] = {(c["strike"], c["option_type"]): (c.get("oi") or 0)
                                for c in contracts}
    base = _open_snapshot["oi"]
    ce_add = sum((c.get("oi") or 0) - base.get((c["strike"], "CE"), c.get("oi") or 0)
                 for c in ce.values())
    pe_add = sum((c.get("oi") or 0) - base.get((c["strike"], "PE"), c.get("oi") or 0)
                 for c in pe.values())

    resistance = max(ce.values(), key=lambda c: c.get("oi") or 0, default=None)
    support = max(pe.values(), key=lambda c: c.get("oi") or 0, default=None)

    return {
        "ce_oi": ce_oi, "pe_oi": pe_oi,
        "pcr": round(pe_oi / ce_oi, 2) if ce_oi else None,
        "ce_oi_added": ce_add, "pe_oi_added": pe_add,
        "resistance_strike": resistance["strike"] if resistance else None,
        "resistance_oi": (resistance.get("oi") if resistance else None),
        "support_strike": support["strike"] if support else None,
        "support_oi": (support.get("oi") if support else None),
        "spot": spot,
    }


def oi_bias(s: dict) -> tuple[int, list[str]]:
    """(-2..+2 for Nifty direction, reasons). Writers defend their strikes:
    heavy call OI above = resistance, heavy put OI below = support."""
    score, why = 0, []
    pcr = s.get("pcr")
    if pcr is not None:
        if pcr >= 1.2:
            score += 1; why.append(f"PCR {pcr} -- put writers dominate (supportive).")
        elif pcr <= 0.7:
            score -= 1; why.append(f"PCR {pcr} -- call writers dominate (capping).")
        else:
            why.append(f"PCR {pcr} -- balanced.")

    add_ce, add_pe = s.get("ce_oi_added", 0), s.get("pe_oi_added", 0)
    if abs(add_ce - add_pe) > 0.05 * max(s.get("ce_oi", 1), 1):
        if add_pe > add_ce:
            score += 1
            why.append(f"Since open, put OI added {add_pe:,.0f} vs call {add_ce:,.0f} "
                       f"-- fresh put writing, floor building.")
        else:
            score -= 1
            why.append(f"Since open, call OI added {add_ce:,.0f} vs put {add_pe:,.0f} "
                       f"-- fresh call writing, ceiling building.")
    else:
        why.append("OI shift since open is not decisive.")

    if s.get("resistance_strike") and s.get("support_strike"):
        why.append(f"Wall map: support {s['support_strike']}PE "
                   f"({s['support_oi']:,.0f} OI), resistance "
                   f"{s['resistance_strike']}CE ({s['resistance_oi']:,.0f} OI), "
                   f"spot {s['spot']:.0f}.")
    return max(-2, min(2, score)), why


def room_to_move(s: dict, direction: str) -> str:
    """How far spot can travel before it runs into the opposing OI wall."""
    spot = s["spot"]
    if direction == "up" and s.get("resistance_strike"):
        return (f"{s['resistance_strike'] - spot:.0f} pts of room to the "
                f"{s['resistance_strike']} call wall.")
    if direction == "down" and s.get("support_strike"):
        return (f"{spot - s['support_strike']:.0f} pts of room to the "
                f"{s['support_strike']} put wall.")
    return "No clear wall in the scanned range."
