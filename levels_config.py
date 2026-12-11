"""
levels_config.py
-----------------
Edit this file each morning (or intraday) with your pre-mapped levels
from the rulebook. Nothing else in the bot needs to change.

proximity_pts: how close price must get to the level to fire an alert.
oi_lookback_minutes: OI is compared against this many minutes ago to
    decide "unwinding" vs "building".
oi_change_threshold_pct: minimum % OI change over the lookback window
    to call it a meaningful unwind/build (avoids noise-level flags).

Each level has TWO option_type fields, and they can differ:
    option_type        -> which strike's OI confirms this level
                           (CE OI for a resistance wall, PE OI for a support floor)
    entry_option_type  -> which option you'd actually BUY if this level
                           confirms (defaults to CE for bullish continuation
                           plays -- flip to PE per-level if your setup is bearish)
"""

EXPIRY = "2026-09-03"

# Strikes whose CE/PE OI you want tracked (must cover every level + entry strike below)
WATCHED_STRIKES = [77700, 77800, 77900, 78000]

LEVELS = [
    {
        "name": "78000 wall (CE resistance)",
        "strike": 78000,
        "option_type": "CE",          # OI checked for confirmation
        "price_level": 78000,         # underlying/spot level this maps to
        "play": "Wall-Break Momentum",
        "direction": "resistance",    # 'resistance' = watch for breakout above
        "entry_strike": 78000,        # what to actually buy when confirmed
        "entry_option_type": "CE",    # flip to 'PE' if this play is bearish for you
    },
    {
        "name": "77900 support (PE writing)",
        "strike": 77900,
        "option_type": "PE",
        "price_level": 77900,
        "play": "Wall-Break Momentum",
        "direction": "support",       # 'support' = watch for bounce/hold above
        "entry_strike": 77900,
        "entry_option_type": "CE",
    },
    {
        "name": "77800 support (heavy PE base)",
        "strike": 77800,
        "option_type": "PE",
        "price_level": 77800,
        "play": "Climax Gamma Reversal",
        "direction": "support",
        "entry_strike": 77800,
        "entry_option_type": "CE",
    },
    {
        "name": "77700 support (fresh PE build)",
        "strike": 77700,
        "option_type": "PE",
        "price_level": 77700,
        "play": "Climax Gamma Reversal",
        "direction": "support",
        "entry_strike": 77700,
        "entry_option_type": "CE",
    },
]

PROXIMITY_PTS = 15                # alert when spot is within this many points of price_level
OI_LOOKBACK_MINUTES = 5
OI_CHANGE_THRESHOLD_PCT = 5.0     # minimum % move to call it unwind/build, not noise

OI_POLL_SECONDS = 20              # how often to refresh OI via REST
ALERT_COOLDOWN_MINUTES = 10       # don't re-alert the same level more than once per this window

STOPLOSS_PCT = 20.0                # % below entry premium for the stoploss alert
ALERT_ONLY_ON_CONFIRMED = True     # True = only send email when the signal is fully
                                    # confirmed and actionable ("ENTER NOW"). False = also sends
                                    # unconfirmed "watch only" heads-up alerts on mere proximity.

# --- Auto level rescanning ---
AUTO_LEVELS = True                  # True = watcher re-scans the chain periodically and
                                     # updates levels live, no manual restart needed.
                                     # False = use the static LEVELS list above all day.
AUTO_RESCAN_MINUTES = 1             # how often to re-scan and refresh levels
AUTO_SCAN_RANGE_PTS = 500           # scan spot +/- this many points
AUTO_STRIKE_STEP = 100
AUTO_TOP_N_RESISTANCE = 2
AUTO_TOP_N_SUPPORT = 2
AUTO_MIN_DISTANCE_PTS = 100         # skip strikes closer than this to spot


# Your rulebook hard caps -- the bot reads/writes this to enforce alert-side discipline
MAX_TRADES_PER_DAY = 3
ACTIVE_WINDOWS = [
    ("09:15", "10:30"),
    ("13:30", "14:45"),
    ("14:45", "15:15"),
]
