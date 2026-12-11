"""
volume_config.py -- NIFTY 50 version

Drop-in replacement for the Sensex bot's volume_config.py.
Copy the whole sensex_volume_bot folder to nifty_volume_bot, then
overwrite volume_config.py with this file.

Everything the watcher needs that is index-specific lives here.
volume_watcher.py reads all of it, so the same watcher file works in
both the Sensex and the NIFTY folder.
"""

from datetime import time as dtime

# ---------------------------------------------------------------
# INDEX / EXCHANGE
# ---------------------------------------------------------------
# Sensex was:  BFO / "BSE:SENSEX" / "SENSEX"
INDEX_NAME      = "SENSEX"          # instrument 'name' field in the NFO dump
EXCHANGE        = "BFO"            # NSE F&O segment (Sensex used BFO)
SPOT_SYMBOL     = "BSE:SENSEX"   # note the space -- Kite quote key
STRIKE_STEP     = 100
# Lot size is read live from the instrument dump (lot_size field), so
# exchange lot-size revisions are picked up automatically.

# ---------------------------------------------------------------
# EXPIRY
# ---------------------------------------------------------------
# Leave EXPIRY = None to auto-resolve the nearest weekly expiry from the
# live instrument dump. This is the fix for the "expired contract" problem
# you hit after the Aug 27 rollover -- no more manual date edits.
# If you want to pin it manually, set e.g. EXPIRY = "2026-09-22".
# The watcher resolves it once per day; a pinned date that has passed
# falls back to the nearest live expiry with a warning.
EXPIRY = None


# ---------------------------------------------------------------
# SCAN RANGE
# ---------------------------------------------------------------
# Sensex ~78,000 with 800 pts range = ~1% either side.
# Nifty trades far lower in absolute points, so the equivalent 1% band
# is much narrower. 300 pts = 6 strikes each side of ATM.
SCAN_RANGE_PTS  = 800

# ---------------------------------------------------------------
# LIQUIDITY / MOMENTUM FILTERS
# ---------------------------------------------------------------
# Nifty weekly option volumes run several times higher than Sensex, so a
# Sensex-tuned MIN_VOLUME will let far too much through. Start here and
# tighten after a couple of paper sessions.
MIN_VOLUME      = 100_000
TOP_N_VOLUME    = 10         # rank by volume, keep this many
MIN_MOVE_PCT    = 25.0       # min premium move to call it momentum
RESCAN_SECONDS  = 30
MIN_PREMIUM     = 10.0       # skip options below Rs 10 (expiry-day lottery tickets
                             # can jump +50% on a 2 -> 3 move)
ONE_ALERT_PER_SYMBOL = True  # each contract is emailed at most once per day, so one
                             # strong mover can't use up all your daily alerts

# ---------------------------------------------------------------
# RISK / RULEBOOK (same as Sensex bot -- your playbook, not the index)
# ---------------------------------------------------------------
STOPLOSS_PCT        = 20.0
MAX_TRADES_PER_DAY  = 3
ALERT_COOLDOWN_MINUTES = 10  # don't re-alert same symbol within N minutes

# One ENTER NOW alert per slot; each slot lasts until the next one starts,
# the last one until ALERT_SLOT_END. From Dec 2026 the third slot opens at
# 10:01 -- AFTER the 10:00 trend check -- so on a TREND day the third alert
# can be your entry. (Was 09:59, which used the last slot before the check.)
ALERT_SLOTS    = ["09:16", "09:29", "10:01"]
ALERT_SLOT_END = "15:00"
ALERT_ONLY_IN_ACTIVE_WINDOW = True   # False = alert outside windows too

ACTIVE_WINDOWS = [
    (dtime(9, 15), dtime(10, 30)),
    (dtime(13, 30), dtime(14, 45)),
    (dtime(14, 45), dtime(15, 15)),
]

# ---------------------------------------------------------------
# ALERT IDENTITY
# ---------------------------------------------------------------
# Keeps Nifty alerts visually distinct from Sensex ones in the same inbox.
BOT_NAME        = "sensex_volume_bot"
ALERT_PREFIX    = "[SENSEX]"
TRADE_LOG_FILE  = "sensex_trade_log.csv"
                                            # MAX_TRADES_PER_DAY is counted from it

# ---------------------------------------------------------------
# RSI MOMENTUM FILTER (rsi_filter.py)
# ---------------------------------------------------------------
RSI_ENABLED          = True
RSI_INTERVAL         = "5minute"   # "3minute", "5minute", "15minute" ...
RSI_SUPPRESS_AGAINST = False       # True = don't send AGAINST MOMENTUM alerts

# ---------------------------------------------------------------
# SCHEDULED DECISION CALLS (scheduled_calls.py)
# ---------------------------------------------------------------
# At each time below the bot emails ONE briefing combining OI, volume, RSI,
# crude oil, news tone and time decay: BUY CE, BUY PE, or STAND ASIDE.
# These are separate from the momentum alerts and are NOT capped by
# MAX_TRADES_PER_DAY -- you get one briefing per time, every trading day.
SCHEDULED_CALLS      = True
SCHEDULED_CALL_TIMES = ["09:16", "10:00", "11:30"]
CALL_MIN_SCORE       = 2      # |combined score| needed to name a trade; else STAND ASIDE
CALL_TARGET_PCT      = 30.0   # target = entry + this %
CALL_STRIKE_OFFSET   = 0      # 0 = ATM, 1 = one strike OTM, 2 = two strikes OTM

# Crude thresholds: crude UP is read as a headwind for Nifty, crude DOWN as a
# tailwind. The intraday link is loose, so this is one input among five.
CRUDE_UP_PCT         = 1.5
CRUDE_DOWN_PCT       = -1.5

# ---------------------------------------------------------------
# MAIL ALERTS (alerts.py) -- SMTP details live in .env
# ---------------------------------------------------------------
STATUS_EMAILS     = True   # mail on bot start / stop / repeated errors / cap reached
ERROR_ALERT_AFTER = 5      # mail after this many failed scans in a row
