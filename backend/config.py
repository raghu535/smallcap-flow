"""
Small Cap Flow PRO - Configuration
Stocks under $30 only. Tuned for small-cap characteristics.
Same V2 scoring logic as main system.
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "smallcap_flow.db")

# Server
HOST = "0.0.0.0"
PORT = 9081  # Different from main (9080)

# Price filter
MAX_PRICE = 30.0

# ============== V2 MC-ONLY SCORING (0-100) ==============
PREM_SIG_MAX = 30
PREM_SIG_P90 = 0.66

PPD_MAX = 25
PPD_SWEET_LOW = 2.0
PPD_SWEET_HIGH = 10.0

DPG_MAX = 15
DPG_SWEET_LOW = 3.0
DPG_SWEET_HIGH = 22.0

IV_MAX = 15
IV_CHEAP_THRESHOLD = -4.0
IV_EXPENSIVE_THRESHOLD = 14.0

VOL_MAX = 10
VOL_ACCUM_THRESHOLD = 0.8
VOL_NORMAL_HIGH = 2.0
VOL_HIGH_THRESHOLD = 3.0

SIGMA2_V2_MAX = 5
SIGMA2_BULLISH_LOW = 0.0
SIGMA2_BULLISH_HIGH = 25.0

# Short score thresholds
EXHAUST_LONG_SCORE_MIN = 80
EXHAUST_VOLUME_BONUS = 3.0
EXHAUST_DELTA_MIN = 0.85

# Time bucket
TIME_0DTE_THRESHOLD = 0.75
TIME_SHORT_THRESHOLD = 0.25
TIME_MEDIUM_THRESHOLD = 0.05

# Play type
PLAY_JACKPOT_THRESHOLD = 50.0
PLAY_MOMENTUM_THRESHOLD = 15.0
PLAY_VALUE_THRESHOLD = 2.0

# Signal thresholds
SIGNAL_THRESHOLDS = {
    "EXHAUSTION": 60,
    "FOMO": 50,
    "AVOID": 40,
    "NEUTRAL": 25,
    "ACCUMULATION": 10,
    "VALUE": 0,
}

# Whale minimum premium
WHALE_MIN_PREMIUM = 100_000

# Bullish classification
MC_BULLISH_THRESHOLD = 0.3

# ============== SMALL CAP SIMULATION INSIGHTS ==============
OPTIMAL_HOLD = {
    "ALL_SMALL_CAPS":     {"hold": "5D",  "edge": 3.3,  "win": 43, "n": 729},
    "PRICE_PENNY":        {"hold": "3D",  "edge": 36.93, "win": 29, "n": 121},
    "PRICE_MICRO":        {"hold": "5D",  "edge": -5.09, "win": 22, "n": 85},
    "PRICE_LOW":          {"hold": "5D",  "edge": 7.14,  "win": 36, "n": 94},
    "PRICE_SWEET":        {"hold": "10D", "edge": 10.3,  "win": 57, "n": 138},
    "PRICE_MID":          {"hold": "5D",  "edge": -3.78, "win": 34, "n": 120},
    "VOL_DRIED":          {"hold": "5D",  "edge": 11.3,  "win": 47, "n": 353},
    "VOL_ELEVATED":       {"hold": "5D",  "edge": 8.2,   "win": 51, "n": 102},
    "VOL_HIGH":           {"hold": "1D",  "edge": -5.5,  "win": 44, "n": 60},
    "MOONSHOT":           {"hold": "5D",  "edge": 17.6,  "win": 43, "n": 60},
    "REVERSAL":           {"hold": "5D",  "edge": 12.3,  "win": 44, "n": 344},
    "SINGLE_WHALE_BULL":  {"hold": "1D",  "edge": 16.0,  "win": 57, "n": 21},
    "SIGMA2_NEG_DC":      {"hold": "1D",  "edge": 12.3,  "win": 52, "n": 83},
    "VOL_COLLAPSE":       {"hold": "1D",  "edge": 16.96, "win": 57, "n": 40},
    "PI_3DAY_BULL":       {"hold": "3D",  "edge": 19.87, "win": 50, "n": 30},
    "BREWING":            {"hold": "3D",  "edge": 8.97,  "win": 47, "n": 60},
}
