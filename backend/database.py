"""
Small Cap Flow PRO - Database
SQLite schema for small-cap stock picking (price <= $30)
"""
import sqlite3
import os
import logging

logger = logging.getLogger(__name__)

from config import DB_PATH


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()

    # Market CAP data (raw uploads)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_cap (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            last_price REAL,
            pct_change_open REAL,
            call_premium REAL, put_premium REAL,
            call_delta REAL, put_delta REAL,
            call_put_ratio REAL,
            call_gamma REAL, put_gamma REAL,
            sigma2_pct_change REAL,
            volume INTEGER, avg_volume INTEGER,
            iv30 REAL, iv30_vs_hv30 REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(upload_date, symbol)
        )
    """)

    # Unusual Whales individual trades
    conn.execute("""
        CREATE TABLE IF NOT EXISTS unusual_whales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_date TEXT NOT NULL,
            trade_date TEXT, trade_time TEXT,
            symbol TEXT NOT NULL,
            side TEXT, strike REAL, option_type TEXT,
            expiry TEXT, dte INTEGER,
            premium REAL, volume INTEGER, open_interest INTEGER,
            iv REAL, delta REAL, gamma REAL, theta REAL,
            bearish_or_bullish TEXT, tags TEXT,
            option_chain_id TEXT, diff REAL,
            is_agg TEXT, price REAL, marketcap REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # E*Trade options activity
    conn.execute("""
        CREATE TABLE IF NOT EXISTS etrade (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            strike REAL, option_type TEXT, expiry TEXT,
            bid REAL, ask REAL, last REAL,
            call_volume_ratio REAL,
            option_volume INTEGER, avg_option_volume REAL,
            option_dollar_volume REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Combined daily (main scoring table)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS combined_daily (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            price REAL, pct_change REAL,

            -- MC raw
            mc_call_premium REAL, mc_put_premium REAL,
            mc_call_delta REAL, mc_put_delta REAL,
            mc_call_gamma REAL, mc_put_gamma REAL,
            mc_call_put_ratio REAL,
            mc_volume INTEGER, mc_avg_volume INTEGER,
            mc_iv30 REAL, mc_iv30_vs_hv30 REAL,

            -- Computed metrics
            premium_imbalance REAL, delta_conviction REAL,
            smart_money_flow REAL, gamma_squeeze_score REAL,
            volume_spike REAL, sigma2_pct_change REAL,
            net_premium REAL, net_delta REAL, net_gamma REAL,
            flow_freshness REAL, position_age REAL,
            flow_aligned INTEGER, whale_aligned INTEGER,

            -- UW aggregated
            uw_total_premium REAL, uw_whale_count INTEGER,
            uw_bullish_count INTEGER, uw_bearish_count INTEGER,
            uw_bullish_pct REAL, uw_avg_dte REAL,
            uw_largest_trade REAL,

            -- ET aggregated
            et_max_call_vol_ratio REAL,
            et_total_dollar_volume REAL,
            et_total_option_volume INTEGER,

            -- Scores
            combined_score REAL,
            long_score REAL, short_score REAL,

            -- V2 ratio metrics
            premium_significance REAL,
            ppd_ratio REAL, dpg_ratio REAL,

            -- Classification
            signal TEXT, signal_strength TEXT,
            time_bucket TEXT, play_type TEXT,

            -- Small cap specific
            price_tier TEXT,
            sim_tags TEXT,

            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(upload_date, symbol)
        )
    """)

    # Portfolio
    conn.execute("""
        CREATE TABLE IF NOT EXISTS positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            shares INTEGER NOT NULL,
            avg_price REAL NOT NULL,
            current_price REAL, peak_price REAL,
            cost_basis REAL, market_value REAL,
            unrealized_pl REAL, unrealized_pl_pct REAL,
            opened_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            account_id TEXT DEFAULT 'main',
            entry_signal TEXT, entry_date TEXT,
            is_short INTEGER DEFAULT 0,
            UNIQUE(symbol, account_id)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS trade_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, action TEXT NOT NULL,
            shares INTEGER NOT NULL, price REAL NOT NULL,
            total_value REAL NOT NULL, reason TEXT,
            signal_score REAL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            account_id TEXT DEFAULT 'main'
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_balance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id TEXT NOT NULL UNIQUE DEFAULT 'main',
            cash_balance REAL DEFAULT 100000.0,
            equity_value REAL DEFAULT 0.0,
            total_value REAL DEFAULT 100000.0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Indexes
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mc_date ON market_cap(upload_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mc_symbol ON market_cap(symbol)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_uw_date ON unusual_whales(upload_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_uw_symbol ON unusual_whales(symbol)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_et_date ON etrade(upload_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cd_date ON combined_daily(upload_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cd_symbol ON combined_daily(symbol)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cd_score ON combined_daily(combined_score)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cd_long ON combined_daily(long_score)")

    conn.commit()
    conn.close()
