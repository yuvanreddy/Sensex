"""
test_alert.py -- check your mail alert setup without waiting for a signal.

    python test_alert.py            send a sample trade alert + a notice
    python test_alert.py --preview  write alert_preview.html only (no sending)
    python test_alert.py --call     send a sample scheduled-call briefing

Uses the SMTP settings in .env. Sample data only -- not a signal.
"""
import sys
from datetime import datetime

import alerts

SAMPLE = {
    "index": "NIFTY", "time": datetime.now().strftime("%d %b %Y, %H:%M:%S"),
    "tradingsymbol": "NIFTY26092223350PE", "strike": 23350, "option_type": "PE",
    "expiry": "2026-09-22", "entry": 130.0, "stoploss": 104.0, "sl_pct": "20",
    "lot_size": 65, "note": "TEST ALERT -- sample data, not a trade signal.",
    "move_pct": 30.0, "volume": 900000, "spot": 23346.40, "window_ok": True,
    "alert_no": 1, "max_alerts": 3,
    "rsi_verdict": "CONFIRMED - momentum and trend agree", "rsi_interval": "5minute",
    "rsi": 44.2, "rsi_prev": 47.0, "rsi_regime": "bearish", "rsi_zone": "normal",
    "ema": 23402.67, "above_ema": False, "divergence": None,
}

SAMPLE_CALL = {
    "slot": "10:00", "time": datetime.now().strftime("%d %b %Y, %H:%M:%S"),
    "spot": 23346.40, "expiry": "2026-09-22", "score": -4,
    "action": "BUY 23350PE", "option_type": "PE", "strike": 23350,
    "tradingsymbol": "NIFTY26092223350PE", "entry": 150.0, "stoploss": 120.0,
    "target": 195.0, "lot_size": 65, "iv": 17.0, "theta": -20.1,
    "theta_note": "About Rs 20.1 per day of decay against you (13.4% of premium).",
    "room": "296 pts of room to the 23050 put wall.",
    "reason": "TEST -- sample data, not a trade signal.",
    "vix_note": "India VIX 15.40 (+16.7%) -- normal.",
    "decay_label": "MODERATE", "decay_note": "3 days to expiry -- decay is material.",
    "inputs": [("Open Interest", -1, "PCR 0.7 -- call writers dominate."),
               ("Volume / momentum", -1, "Puts are being bid."),
               ("RSI", 0, "Momentum undecided."),
               ("Crude oil", -1, "Brent +2.1% -- headwind for Indian equities."),
               ("News tone", -1, "Headline tone leans negative.")],
    "headlines": [{"title": "TEST headline -- sample data", "feed": "TEST", "score": -3}],
}

if "--call" in sys.argv:
    alerts.send_call("[TEST]", SAMPLE_CALL)
    with open("call_preview.html", "w", encoding="utf-8") as f:
        f.write(alerts.render_call_html(SAMPLE_CALL))
    print("Sent the sample briefing and wrote call_preview.html.")
    sys.exit(0)

if "--preview" in sys.argv:
    with open("alert_preview.html", "w", encoding="utf-8") as f:
        f.write(alerts.render_trade_html(SAMPLE))
    print("Wrote alert_preview.html -- open it in your browser.")
    sys.exit(0)

print(f"Sending test mail from {alerts.SMTP_USER} to {', '.join(alerts.ALERT_EMAIL_TO) or '(none)'}...")
ok = alerts.send_email("[TEST] ENTER NOW: BUY 23350PE @ 130 [RSI: CONFIRMED]",
                       "Test alert -- sample data, not a trade signal.",
                       alerts.render_trade_html(SAMPLE), priority_high=True)
alerts.send_notice("[TEST] Bot started", "This is a test status mail.\nYour mail alerts are working.")
print("Email sent -- check your inbox (and spam folder)." if ok else
      "Email FAILED -- see the error above. For Gmail use an App Password, not your login password.")
