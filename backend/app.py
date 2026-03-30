"""
Small Cap Flow PRO - Backend
Focused stock picker for small caps (price <= $30)
Same V2 scoring as main system, filtered + small-cap tuned.

Ports: API 9081, Frontend 9001
"""
import sqlite3
import math
import json
import io
from datetime import datetime, date
from typing import Optional, Dict, List

import pandas as pd
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware

from config import *
from database import get_db, init_db

app = FastAPI(title="Small Cap Flow PRO", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ============== HELPERS ==============

def safe_div(a, b, default=0):
    if b is None or b == 0:
        return default
    return a / b if a is not None else default


def validate_upload_date(upload_date: Optional[str] = None) -> str:
    if upload_date:
        try:
            datetime.strptime(upload_date, "%Y-%m-%d")
            return upload_date
        except ValueError:
            raise HTTPException(400, f"Invalid date format: {upload_date}. Use YYYY-MM-DD")
    return date.today().isoformat()


def get_price_tier(price):
    if price is None or price <= 0:
        return "UNKNOWN"
    if price < 5:
        return "PENNY"
    if price < 10:
        return "MICRO"
    if price < 15:
        return "LOW"
    if price < 20:
        return "SWEET"   # Best tier: +10.3% edge, 57% win
    return "MID"


def get_sim_tags(row):
    """Tag stock with proven simulation insights for display."""
    tags = []
    price = row.get("price") or 0
    vol = row.get("volume_spike") or 0
    pi = row.get("premium_imbalance") or 0
    dc = row.get("delta_conviction") or 0.5
    score = row.get("combined_score") or 0
    sigma2 = row.get("sigma2_pct_change")

    # Price tier tags
    tier = get_price_tier(price)
    if tier == "SWEET":
        tags.append("SWEET_SPOT_$15-20")
    elif tier == "PENNY":
        tags.append("PENNY_HIGH_RISK")

    # Volume tags
    if vol < 0.5:
        tags.append("VOL_DRIED")        # +11.3% edge
    elif 1.2 <= vol <= 2.0:
        tags.append("VOL_ELEVATED")      # +8.2% edge
    elif vol > 3.0:
        tags.append("VOL_EXTREME")       # -10% edge, avoid

    # Flow tags
    if 0.3 <= dc <= 0.5:
        tags.append("DC_MODERATE")        # 72% 1D win rate
    elif 0.5 < dc <= 0.7:
        tags.append("DC_GOOD")           # +7.2% 5D return

    # Sigma2
    if sigma2 is not None and sigma2 < 0:
        tags.append("SIGMA2_NEG")         # +7.2% 1D edge

    # Score zones
    if score < 10:
        tags.append("QUIET_BEST_HOLD")   # +10.6% 5D
    elif 40 <= score <= 50:
        tags.append("SCORE_SWEET_1D")     # +9.5% 1D

    # PI
    if -0.3 < pi < 0.3:
        tags.append("PI_NEUTRAL")         # +9.6% 5D
    elif pi >= 0.8:
        tags.append("PI_EUPHORIC_FADE")   # Fade signal

    return tags


# ============== V2 SCORING ENGINE ==============

def compute_scores(upload_date: str):
    """
    Compute V2 scores for all small-cap stocks on a given date.
    Filters: price <= MAX_PRICE ($30).
    Same 6-component scoring as main system.
    """
    conn = get_db()

    # Bulk pre-fetch
    mc_all = {}
    for row in conn.execute("SELECT * FROM market_cap WHERE upload_date = ?", (upload_date,)).fetchall():
        # PRICE FILTER: only stocks <= $30
        price = row["last_price"]
        if price is not None and price > MAX_PRICE:
            continue
        if price is not None and price <= 0:
            continue
        mc_all[row["symbol"]] = row

    # UW aggregated
    uw_agg_all = {}
    for row in conn.execute("""
        SELECT symbol,
            COUNT(*) as trade_count,
            SUM(premium) as total_premium,
            MAX(premium) as largest_trade,
            AVG(dte) as avg_dte,
            SUM(CASE WHEN (UPPER(side)='ASK' AND UPPER(option_type) IN ('C','CALL'))
                      OR (UPPER(side)='BID' AND UPPER(option_type) IN ('P','PUT'))
                THEN 1 ELSE 0 END) as bullish_count,
            SUM(CASE WHEN (UPPER(side)='ASK' AND UPPER(option_type) IN ('P','PUT'))
                      OR (UPPER(side)='BID' AND UPPER(option_type) IN ('C','CALL'))
                THEN 1 ELSE 0 END) as bearish_count
        FROM unusual_whales
        WHERE upload_date = ? AND premium >= ?
        GROUP BY symbol
    """, (upload_date, WHALE_MIN_PREMIUM)).fetchall():
        uw_agg_all[row["symbol"]] = row

    # ET aggregated
    et_agg_all = {}
    for row in conn.execute("""
        SELECT symbol,
            MAX(call_volume_ratio) as max_vol_ratio,
            SUM(option_dollar_volume) as total_dollar_vol,
            SUM(option_volume) as total_option_vol,
            AVG(avg_option_volume) as avg_option_volume
        FROM etrade WHERE upload_date = ? GROUP BY symbol
    """, (upload_date,)).fetchall():
        et_agg_all[row["symbol"]] = row

    # Only score symbols that appear in MC (our price-filtered set)
    symbols = set(mc_all.keys())

    conn.execute("DELETE FROM combined_daily WHERE upload_date = ?", (upload_date,))

    _empty_uw = {"trade_count": 0, "total_premium": 0, "largest_trade": 0, "avg_dte": 0, "bullish_count": 0, "bearish_count": 0}
    _empty_et = {"max_vol_ratio": 0, "total_dollar_vol": 0, "total_option_vol": 0, "avg_option_volume": 0}

    insert_rows = []
    for symbol in symbols:
        mc = mc_all[symbol]
        uw = uw_agg_all.get(symbol, _empty_uw)
        et = et_agg_all.get(symbol, _empty_et)

        price = mc["last_price"] or 0
        pct_change = mc["pct_change_open"]
        call_prem = mc["call_premium"] or 0
        put_prem = mc["put_premium"] or 0
        call_delta = mc["call_delta"] or 0
        put_delta = mc["put_delta"] or 0
        call_gamma = mc["call_gamma"] or 0
        put_gamma = mc["put_gamma"] or 0
        volume = mc["volume"] or 0
        avg_volume = mc["avg_volume"] or 1
        sigma2 = mc["sigma2_pct_change"]
        iv30 = mc.get("iv30")
        iv30_vs_hv30 = mc.get("iv30_vs_hv30")

        # Computed metrics
        total_prem = call_prem + put_prem
        premium_imbalance = safe_div(call_prem - put_prem, total_prem, 0)
        total_delta_abs = abs(call_delta) + abs(put_delta)
        delta_conviction = safe_div(call_delta, total_delta_abs, 0.5)
        if delta_conviction < 0:
            delta_conviction = 0
        smart_money_flow = (call_prem * call_delta) - (put_prem * abs(put_delta))
        gamma_squeeze_score = abs(call_gamma) / 1000000 if call_gamma else 0
        volume_spike = safe_div(volume, avg_volume, 1)

        # Net values
        net_premium = call_prem - abs(put_prem)
        net_delta = call_delta + put_delta
        net_gamma = call_gamma + put_gamma

        # Flow metrics
        premium_diff = call_prem - put_prem
        delta_diff = call_delta - put_delta
        flow_freshness = safe_div(premium_diff, delta_diff, 0) if abs(delta_diff) > 1000 else 0
        gamma_diff = call_gamma - put_gamma
        position_age = safe_div(gamma_diff, delta_diff, 0) if abs(delta_diff) > 1000 else 0
        flow_aligned = 1 if (premium_diff > 0 and delta_diff > 0) or (premium_diff < 0 and delta_diff < 0) else 0

        # Whale data
        uw_count = uw["trade_count"] or 0
        uw_total = uw["total_premium"] or 0
        uw_bullish = uw["bullish_count"] or 0
        uw_bearish = uw["bearish_count"] or 0
        uw_bullish_pct = safe_div(uw_bullish, uw_bullish + uw_bearish, 0.5) * 100
        uw_avg_dte = uw["avg_dte"] or 0
        uw_largest = uw["largest_trade"] or 0

        whale_aligned = 1
        if uw_count >= 2:
            if premium_diff > 0 and uw_bullish_pct < 50:
                whale_aligned = 0
            elif premium_diff < 0 and uw_bullish_pct > 50:
                whale_aligned = 0

        # ET data
        et_max_ratio = et["max_vol_ratio"] or 0
        et_total_dollar = et["total_dollar_vol"] or 0
        et_total_vol = et["total_option_vol"] or 0

        # ============== V2 SCORING (6 components, 0-100) ==============

        # 1. Premium Significance (30 pts)
        if price > 0 and avg_volume > 0:
            prem_sig = abs(net_premium) / (price * avg_volume) * 100
        else:
            prem_sig = 0
        prem_sig_score = min(PREM_SIG_MAX, (prem_sig / PREM_SIG_P90) * PREM_SIG_MAX)

        # 2. PPD Ratio (25 pts)
        raw_ppd = safe_div(net_premium, net_delta, 0) if abs(net_delta) > 1 else 0
        if net_premium < 0 and raw_ppd > 0:
            ppd = -abs(raw_ppd)
        elif net_premium > 0 and raw_ppd < 0:
            ppd = abs(raw_ppd)
        else:
            ppd = raw_ppd
        abs_ppd = abs(ppd)
        if PPD_SWEET_LOW <= abs_ppd <= PPD_SWEET_HIGH:
            ppd_score = PPD_MAX
        elif abs_ppd < PPD_SWEET_LOW:
            ppd_score = (abs_ppd / PPD_SWEET_LOW) * PPD_MAX * 0.7
        else:
            ppd_score = max(0, PPD_MAX * (1 - (abs_ppd - PPD_SWEET_HIGH) / 50))

        # 3. DPG Ratio (15 pts)
        dpg = safe_div(net_delta, net_gamma, 0) if abs(net_gamma) > 1 else 0
        abs_dpg = abs(dpg)
        if DPG_SWEET_LOW <= abs_dpg <= DPG_SWEET_HIGH:
            dpg_score = DPG_MAX
        elif abs_dpg < DPG_SWEET_LOW:
            dpg_score = (abs_dpg / DPG_SWEET_LOW) * DPG_MAX * 0.6
        else:
            dpg_score = max(0, DPG_MAX * (1 - (abs_dpg - DPG_SWEET_HIGH) / 30))

        # 4. IV Context (15 pts)
        iv_score = 0
        if iv30_vs_hv30 is not None:
            iv_diff = float(iv30_vs_hv30)
            if iv_diff <= IV_CHEAP_THRESHOLD:
                iv_score = IV_MAX
            elif iv_diff <= 0:
                iv_score = IV_MAX * 0.7
            elif iv_diff <= IV_EXPENSIVE_THRESHOLD:
                iv_score = IV_MAX * 0.3

        # 5. Volume Context (10 pts)
        vol_score = 0
        if volume_spike > 0:
            if volume_spike < VOL_ACCUM_THRESHOLD:
                vol_score = VOL_MAX
            elif volume_spike < VOL_NORMAL_HIGH:
                vol_score = VOL_MAX * 0.6
            elif volume_spike < VOL_HIGH_THRESHOLD:
                vol_score = VOL_MAX * 0.3

        # 6. Sigma2 (5 pts)
        sigma2_score = 0
        if sigma2 is not None and SIGMA2_BULLISH_LOW <= sigma2 <= SIGMA2_BULLISH_HIGH:
            sigma2_score = min(SIGMA2_V2_MAX, (sigma2 / SIGMA2_BULLISH_HIGH) * SIGMA2_V2_MAX)

        # Total V2 score
        v2_raw = prem_sig_score + ppd_score + dpg_score + iv_score + vol_score + sigma2_score
        v2_raw = min(100, max(0, v2_raw))

        # Long vs Short
        if premium_imbalance > 0.05:
            long_score = v2_raw
            short_score = 0
        elif premium_imbalance < -0.05:
            long_score = 0
            short_score = v2_raw
        else:
            long_score = v2_raw * 0.5
            short_score = v2_raw * 0.5

        # Exhaustion fade
        if long_score >= EXHAUST_LONG_SCORE_MIN:
            exhaust = long_score * 0.6
            if volume_spike and volume_spike >= EXHAUST_VOLUME_BONUS:
                exhaust *= 1.2
            if delta_conviction >= EXHAUST_DELTA_MIN:
                exhaust *= 1.1
            short_score = max(short_score, min(100, exhaust))

        combined_score = max(long_score, short_score) if short_score > long_score + 10 else long_score
        combined_score = min(100, max(0, combined_score))

        # Time bucket
        gd_ratio = safe_div(abs(net_gamma), abs(net_delta), 0) if abs(net_delta) > 1 else 0
        if gd_ratio > TIME_0DTE_THRESHOLD:
            time_bucket = "0DTE"
        elif gd_ratio > TIME_SHORT_THRESHOLD:
            time_bucket = "SHORT"
        elif gd_ratio > TIME_MEDIUM_THRESHOLD:
            time_bucket = "MEDIUM"
        else:
            time_bucket = "LONG"

        # Play type
        if abs_ppd > PLAY_JACKPOT_THRESHOLD:
            play_type = "JACKPOT"
        elif abs_ppd > PLAY_MOMENTUM_THRESHOLD:
            play_type = "MOMENTUM"
        elif abs_ppd > PLAY_VALUE_THRESHOLD:
            play_type = "VALUE"
        else:
            play_type = "ACCUMULATION"

        # Signal
        if short_score > long_score + 10 and combined_score >= SIGNAL_THRESHOLDS["FOMO"]:
            signal = "BEARISH"
            signal_strength = "warning"
        elif combined_score >= SIGNAL_THRESHOLDS["EXHAUSTION"]:
            signal = "EXHAUSTION"
            signal_strength = "warning"
        elif combined_score >= SIGNAL_THRESHOLDS["FOMO"]:
            signal = "FOMO"
            signal_strength = "warning"
        elif combined_score >= SIGNAL_THRESHOLDS["AVOID"]:
            signal = "AVOID"
            signal_strength = "weak"
        elif combined_score >= SIGNAL_THRESHOLDS["NEUTRAL"]:
            signal = "NEUTRAL"
            signal_strength = "weak"
        elif combined_score >= SIGNAL_THRESHOLDS["ACCUMULATION"]:
            signal = "ACCUMULATION"
            signal_strength = "strong"
        else:
            signal = "VALUE" if premium_imbalance > MC_BULLISH_THRESHOLD else "QUIET"
            signal_strength = "strong"

        # Price tier + sim tags
        price_tier = get_price_tier(price)
        row_data = {
            "price": price, "volume_spike": volume_spike,
            "premium_imbalance": premium_imbalance, "delta_conviction": delta_conviction,
            "combined_score": combined_score, "sigma2_pct_change": sigma2,
        }
        sim_tags = get_sim_tags(row_data)

        insert_rows.append((
            upload_date, symbol, price, pct_change,
            call_prem, put_prem, call_delta, put_delta,
            call_gamma, put_gamma, mc["call_put_ratio"], volume, avg_volume,
            iv30, iv30_vs_hv30,
            premium_imbalance, delta_conviction, smart_money_flow,
            gamma_squeeze_score, volume_spike, sigma2,
            net_premium, net_delta, net_gamma,
            flow_freshness, position_age, flow_aligned, whale_aligned,
            uw_total, uw_count, uw_bullish, uw_bearish,
            uw_bullish_pct, uw_avg_dte, uw_largest,
            et_max_ratio, et_total_dollar, et_total_vol,
            round(combined_score, 1),
            round(long_score, 1), round(short_score, 1),
            round(prem_sig, 4), round(ppd, 2), round(dpg, 2),
            signal, signal_strength, time_bucket, play_type,
            price_tier, json.dumps(sim_tags),
        ))

    conn.executemany("""
        INSERT INTO combined_daily (
            upload_date, symbol, price, pct_change,
            mc_call_premium, mc_put_premium, mc_call_delta, mc_put_delta,
            mc_call_gamma, mc_put_gamma, mc_call_put_ratio, mc_volume, mc_avg_volume,
            mc_iv30, mc_iv30_vs_hv30,
            premium_imbalance, delta_conviction, smart_money_flow,
            gamma_squeeze_score, volume_spike, sigma2_pct_change,
            net_premium, net_delta, net_gamma,
            flow_freshness, position_age, flow_aligned, whale_aligned,
            uw_total_premium, uw_whale_count, uw_bullish_count, uw_bearish_count,
            uw_bullish_pct, uw_avg_dte, uw_largest_trade,
            et_max_call_vol_ratio, et_total_dollar_volume, et_total_option_volume,
            combined_score, long_score, short_score,
            premium_significance, ppd_ratio, dpg_ratio,
            signal, signal_strength, time_bucket, play_type,
            price_tier, sim_tags
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, insert_rows)

    conn.commit()
    conn.close()
    return len(insert_rows)


# ============== UPLOAD ENDPOINTS ==============

@app.post("/upload/marketcap")
async def upload_marketcap(file: UploadFile = File(...), upload_date: Optional[str] = None):
    """Upload Market CAP CSV. Only stocks <= $30 are scored."""
    try:
        contents = await file.read()
        df = pd.read_csv(io.BytesIO(contents), engine="python", on_bad_lines="skip") if file.filename.endswith(".csv") else pd.read_excel(io.BytesIO(contents))

        col_map = {
            "Symbol": "symbol", "Last": "last_price", "% Change from Open": "pct_change_open",
            "Call Premium": "call_premium", "Put Premium": "put_premium",
            "Cumulative Call Delta": "call_delta", "Cumulative Put Delta": "put_delta",
            "Call Put Ratio": "call_put_ratio", "Cumulative Call Gamma": "call_gamma",
            "Cumulative Put Gamma": "put_gamma", "Sigma 2 Percentage Change": "sigma2_pct_change",
            "Volume": "volume", "Average Volume": "avg_volume",
            "IV30": "iv30", "IV30 vs. HV30": "iv30_vs_hv30",
        }
        df = df.rename(columns=col_map)
        df["symbol"] = df["symbol"].astype(str).str.strip().str.upper()

        date_val = validate_upload_date(upload_date)
        conn = get_db()
        conn.execute("DELETE FROM market_cap WHERE upload_date = ?", (date_val,))

        total_rows = 0
        small_cap_rows = 0
        for _, row in df.iterrows():
            total_rows += 1
            conn.execute("""
                INSERT OR REPLACE INTO market_cap
                (upload_date, symbol, last_price, pct_change_open, call_premium, put_premium,
                 call_delta, put_delta, call_put_ratio, call_gamma, put_gamma,
                 sigma2_pct_change, volume, avg_volume, iv30, iv30_vs_hv30)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (date_val, row.get("symbol"), row.get("last_price"), row.get("pct_change_open"),
                  row.get("call_premium"), row.get("put_premium"), row.get("call_delta"), row.get("put_delta"),
                  row.get("call_put_ratio"), row.get("call_gamma"), row.get("put_gamma"),
                  row.get("sigma2_pct_change"), row.get("volume"), row.get("avg_volume"),
                  row.get("iv30"), row.get("iv30_vs_hv30")))
            if row.get("last_price") and row.get("last_price") <= MAX_PRICE:
                small_cap_rows += 1

        conn.commit()
        conn.close()

        scored = compute_scores(date_val)
        return {
            "status": "success", "source": "Market CAP",
            "total_rows": total_rows, "small_cap_rows": small_cap_rows,
            "scored": scored, "date": date_val,
        }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/upload/unusualwhales")
async def upload_unusualwhales(file: UploadFile = File(...), upload_date: Optional[str] = None):
    """Upload Unusual Whales flow data."""
    try:
        contents = await file.read()
        df = pd.read_csv(io.BytesIO(contents), engine="python", on_bad_lines="skip") if file.filename.endswith(".csv") else pd.read_excel(io.BytesIO(contents))
        df["underlying_symbol"] = df["underlying_symbol"].astype(str).str.strip().str.upper()

        date_val = validate_upload_date(upload_date)
        conn = get_db()
        conn.execute("DELETE FROM unusual_whales WHERE upload_date = ?", (date_val,))

        for _, row in df.iterrows():
            conn.execute("""
                INSERT INTO unusual_whales
                (upload_date, trade_date, trade_time, symbol, side, strike, option_type,
                 expiry, dte, premium, volume, open_interest, iv, delta, gamma, theta,
                 bearish_or_bullish, tags, option_chain_id, diff, is_agg, price, marketcap)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (date_val, row.get("date"), row.get("time"), row.get("underlying_symbol"),
                  row.get("side"), row.get("strike"), row.get("type"), row.get("expiry"),
                  row.get("DTE"), row.get("premium"), row.get("size") or row.get("volume"),
                  row.get("open_interest"), row.get("implied_volatility"),
                  row.get("delta"), row.get("gamma"), row.get("theta"),
                  row.get("bearish_or_bullish"), row.get("tags"),
                  row.get("option_chain_id"), row.get("diff"),
                  row.get("is_agg"), row.get("price"), row.get("marketcap")))

        conn.commit()
        conn.close()
        compute_scores(date_val)
        return {"status": "success", "source": "Unusual Whales", "rows": len(df), "date": date_val}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/upload/etrade")
async def upload_etrade(file: UploadFile = File(...), upload_date: Optional[str] = None):
    """Upload E*Trade options activity."""
    try:
        contents = await file.read()
        df = pd.read_csv(io.BytesIO(contents), engine="python", on_bad_lines="skip") if file.filename.endswith(".csv") else pd.read_excel(io.BytesIO(contents))

        col_map = {
            "Symbol": "symbol", "Strike Price": "strike", "Option Type": "option_type",
            "Expiration Date": "expiry", "Bid": "bid", "Ask": "ask", "Last Price": "last",
            "Call Volume Ratio": "call_volume_ratio", "Volume": "option_volume",
            "Avg Option Volume": "avg_option_volume", "$ Volume": "option_dollar_volume",
        }
        df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
        if "symbol" in df.columns:
            df["symbol"] = df["symbol"].astype(str).str.strip().str.upper()

        date_val = validate_upload_date(upload_date)
        conn = get_db()
        conn.execute("DELETE FROM etrade WHERE upload_date = ?", (date_val,))

        for _, row in df.iterrows():
            conn.execute("""
                INSERT INTO etrade
                (upload_date, symbol, strike, option_type, expiry, bid, ask, last,
                 call_volume_ratio, option_volume, avg_option_volume, option_dollar_volume)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """, (date_val, row.get("symbol"), row.get("strike"), row.get("option_type"),
                  row.get("expiry"), row.get("bid"), row.get("ask"), row.get("last"),
                  row.get("call_volume_ratio"), row.get("option_volume"),
                  row.get("avg_option_volume"), row.get("option_dollar_volume")))

        conn.commit()
        conn.close()
        compute_scores(date_val)
        return {"status": "success", "source": "E*Trade", "rows": len(df), "date": date_val}
    except Exception as e:
        raise HTTPException(500, str(e))


# ============== QUERY ENDPOINTS ==============

@app.get("/stats")
def get_stats():
    conn = get_db()
    latest = conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM combined_daily WHERE upload_date = ?", (latest,)).fetchone()[0] if latest else 0

    # Price tier breakdown
    tiers = {}
    if latest:
        for row in conn.execute("SELECT price_tier, COUNT(*) as cnt FROM combined_daily WHERE upload_date = ? GROUP BY price_tier", (latest,)):
            tiers[row["price_tier"]] = row["cnt"]

    # Signal breakdown
    signals = {}
    if latest:
        for row in conn.execute("SELECT signal, COUNT(*) as cnt FROM combined_daily WHERE upload_date = ? GROUP BY signal", (latest,)):
            signals[row["signal"]] = row["cnt"]

    conn.close()
    return {
        "latest_date": latest,
        "total_small_caps": total,
        "price_tiers": tiers,
        "signals": signals,
        "max_price_filter": MAX_PRICE,
    }


@app.get("/picks/long")
def get_long_picks(date: Optional[str] = None, limit: int = 20):
    """
    MAIN ENDPOINT: Get best long picks for small caps.
    Sorted by long_score ASC (low scores = ACCUMULATION = best entries).
    """
    conn = get_db()
    target = date or conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not target:
        conn.close()
        return {"picks": [], "date": None}

    rows = conn.execute("""
        SELECT * FROM combined_daily
        WHERE upload_date = ?
          AND long_score > 0
          AND long_score > short_score
          AND premium_imbalance > -0.3
          AND signal NOT IN ('QUIET', 'BEARISH', 'EXHAUSTION')
        ORDER BY long_score ASC
        LIMIT ?
    """, (target, limit)).fetchall()

    picks = []
    for r in rows:
        sim_tags = json.loads(r["sim_tags"]) if r["sim_tags"] else []
        hold_rec = _get_hold_recommendation(r, sim_tags)
        picks.append({
            "symbol": r["symbol"],
            "price": r["price"],
            "price_tier": r["price_tier"],
            "long_score": round(r["long_score"], 1),
            "short_score": round(r["short_score"], 1),
            "signal": r["signal"],
            "premium_imbalance": round(r["premium_imbalance"] or 0, 2),
            "delta_conviction": round(r["delta_conviction"] or 0, 2),
            "volume_spike": round(r["volume_spike"] or 0, 2),
            "whales": r["uw_whale_count"] or 0,
            "ppd_ratio": round(r["ppd_ratio"] or 0, 2),
            "dpg_ratio": round(r["dpg_ratio"] or 0, 2),
            "time_bucket": r["time_bucket"],
            "play_type": r["play_type"],
            "sim_tags": sim_tags,
            "hold_recommendation": hold_rec,
            "net_premium": round(r["net_premium"] or 0, 0),
        })

    conn.close()
    return {"picks": picks, "date": target, "total": len(picks)}


def _get_hold_recommendation(row, sim_tags):
    """Based on proven simulation results, recommend hold period."""
    best = {"hold": "5D", "edge": 3.3, "reason": "Default small-cap"}

    # Check price tier first (strongest signal)
    tier = row["price_tier"]
    if tier == "SWEET":
        best = {"hold": "10D", "edge": 10.3, "reason": "$15-20 sweet spot (57% win)"}
    elif tier == "PENNY":
        best = {"hold": "3D", "edge": 36.9, "reason": "Penny stock (29% win, big when it hits)"}
    elif tier == "LOW":
        best = {"hold": "5D", "edge": 7.1, "reason": "$10-15 range"}

    # Override with volume signal if stronger
    if "VOL_DRIED" in sim_tags:
        best = {"hold": "5D", "edge": 11.3, "reason": "Volume dried up = reversal coming (47% win)"}
    if "VOL_EXTREME" in sim_tags:
        best = {"hold": "1D", "edge": -10.0, "reason": "Volume extreme = exhaustion, EXIT"}

    # Override with delta conviction
    if "DC_MODERATE" in sim_tags:
        best = {"hold": "1D", "edge": 1.1, "reason": "Moderate delta = 72% 1D win rate"}
    if "SIGMA2_NEG" in sim_tags and best["edge"] < 7.2:
        best = {"hold": "1D", "edge": 7.2, "reason": "Negative sigma2 = institutional entry"}

    return best


@app.get("/picks/short")
def get_short_picks(date: Optional[str] = None, limit: int = 20):
    """Get best short/fade picks."""
    conn = get_db()
    target = date or conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not target:
        conn.close()
        return {"picks": [], "date": None}

    rows = conn.execute("""
        SELECT * FROM combined_daily
        WHERE upload_date = ?
          AND short_score > 0
          AND short_score > long_score
          AND signal IN ('BEARISH', 'EXHAUSTION', 'FOMO')
        ORDER BY short_score DESC
        LIMIT ?
    """, (target, limit)).fetchall()

    picks = []
    for r in rows:
        picks.append({
            "symbol": r["symbol"],
            "price": r["price"],
            "price_tier": r["price_tier"],
            "short_score": round(r["short_score"], 1),
            "long_score": round(r["long_score"], 1),
            "signal": r["signal"],
            "premium_imbalance": round(r["premium_imbalance"] or 0, 2),
            "delta_conviction": round(r["delta_conviction"] or 0, 2),
            "volume_spike": round(r["volume_spike"] or 0, 2),
            "whales": r["uw_whale_count"] or 0,
            "time_bucket": r["time_bucket"],
        })

    conn.close()
    return {"picks": picks, "date": target, "total": len(picks)}


@app.get("/bombs/scan")
def scan_bombs(date: Optional[str] = None):
    """
    Bomb scanner: stocks about to explode.
    Profile: low whales + positive delta + brewing score.
    """
    conn = get_db()
    target = date or conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not target:
        conn.close()
        return {"bombs": [], "date": None}

    rows = conn.execute("""
        SELECT * FROM combined_daily
        WHERE upload_date = ?
          AND COALESCE(uw_whale_count, 0) < 5
          AND (
              (COALESCE(volume_spike, 0) >= 1.5 AND COALESCE(premium_imbalance, 0) > 0.3)
              OR (COALESCE(combined_score, 0) >= 50 AND COALESCE(premium_imbalance, 0) > 0.5)
              OR COALESCE(premium_imbalance, 0) > 1.0
              OR COALESCE(combined_score, 0) >= 70
          )
        ORDER BY COALESCE(volume_spike, 0) DESC
    """, (target,)).fetchall()

    bombs = []
    for r in rows:
        pi = r["premium_imbalance"] or 0
        vol = r["volume_spike"] or 0
        whales = r["uw_whale_count"] or 0
        delta = r["delta_conviction"] or 0.5
        score = r["combined_score"] or 0

        # Category
        if pi > 1.0 and whales == 0 and delta > 0.8:
            cat = "STEALTH_MOON"
        elif vol >= 2.0 and pi > 0.3:
            cat = "BREAKOUT"
        elif whales == 0 and delta > 0.7 and pi > 0.3:
            cat = "STEALTH_ACCUMULATION"
        elif pi > 1.0:
            cat = "EXTREME_FLOW"
        elif score >= 70:
            cat = "HIGH_ACTIVITY"
        else:
            cat = "VOLUME_FLOW"

        # Bomb score
        bomb_score = 0
        bomb_score += 25 if whales == 0 else (15 if whales <= 2 else 5)
        bomb_score += 20 if delta >= 0.8 else (15 if delta >= 0.6 else 10)
        bomb_score += 20 if vol >= 3 else (15 if vol >= 2 else (10 if vol >= 1.5 else 0))
        bomb_score += 20 if pi >= 2 else (15 if pi >= 1 else (10 if pi >= 0.5 else 5))

        bombs.append({
            "symbol": r["symbol"], "price": r["price"],
            "price_tier": r["price_tier"],
            "bomb_score": bomb_score, "category": cat,
            "volume_spike": round(vol, 2),
            "premium_imbalance": round(pi, 2),
            "delta": round(delta, 2),
            "score": round(score, 1),
            "whales": whales, "signal": r["signal"],
        })

    bombs.sort(key=lambda x: x["bomb_score"], reverse=True)
    conn.close()
    return {"bombs": bombs[:20], "date": target, "total": len(bombs)}


@app.get("/jackpot")
def get_jackpots(date: Optional[str] = None):
    """Scan for rare jackpot patterns (90-100% win rate)."""
    conn = get_db()
    target = date or conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not target:
        conn.close()
        return {"jackpots": [], "date": None}

    jackpots = []

    # MOONSHOT: PI > 1.8 & Delta > 0.92 & Whales = 0
    for r in conn.execute("""
        SELECT * FROM combined_daily
        WHERE upload_date = ? AND premium_imbalance > 1.8
          AND delta_conviction > 0.92 AND COALESCE(uw_whale_count, 0) = 0
    """, (target,)).fetchall():
        jackpots.append({
            "pattern": "MOONSHOT", "symbol": r["symbol"],
            "win_rate": 100, "avg_return": 8.0, "direction": "LONG",
            "action": "BUY CALLS - ALL IN",
            "metrics": {"pi": round(r["premium_imbalance"], 2), "delta": round(r["delta_conviction"], 2),
                        "score": round(r["combined_score"], 1), "whales": 0, "price": r["price"]},
        })

    # NEAR-MOONSHOT: PI > 1.8 & Delta > 0.92 & Whales < 3
    for r in conn.execute("""
        SELECT * FROM combined_daily
        WHERE upload_date = ? AND premium_imbalance > 1.8
          AND delta_conviction > 0.92 AND uw_whale_count > 0 AND uw_whale_count < 3
    """, (target,)).fetchall():
        jackpots.append({
            "pattern": "NEAR-MOONSHOT", "symbol": r["symbol"],
            "win_rate": 89, "avg_return": 5.3, "direction": "LONG",
            "action": "BUY CALLS - HIGH CONVICTION",
            "metrics": {"pi": round(r["premium_imbalance"], 2), "delta": round(r["delta_conviction"], 2),
                        "score": round(r["combined_score"], 1), "whales": r["uw_whale_count"], "price": r["price"]},
        })

    # BREWING MOONSHOT: PI > 1.5 & Delta > 0.90 & Score 10-40 (accumulation zone)
    for r in conn.execute("""
        SELECT * FROM combined_daily
        WHERE upload_date = ? AND premium_imbalance > 1.5
          AND delta_conviction > 0.90 AND combined_score >= 10 AND combined_score < 40
    """, (target,)).fetchall():
        if r["symbol"] not in [j["symbol"] for j in jackpots]:
            jackpots.append({
                "pattern": "BREWING_MOON", "symbol": r["symbol"],
                "win_rate": 100, "avg_return": 4.2, "direction": "LONG",
                "action": "BUY CALLS - EARLY ENTRY",
                "metrics": {"pi": round(r["premium_imbalance"], 2), "delta": round(r["delta_conviction"], 2),
                            "score": round(r["combined_score"], 1), "whales": r["uw_whale_count"] or 0, "price": r["price"]},
            })

    conn.close()
    return {"jackpots": jackpots, "date": target, "total": len(jackpots)}


@app.get("/symbol/{symbol}")
def get_symbol_detail(symbol: str):
    """Detailed view of a single symbol."""
    conn = get_db()
    latest = conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not latest:
        conn.close()
        raise HTTPException(404, "No data")

    row = conn.execute("SELECT * FROM combined_daily WHERE upload_date = ? AND symbol = ?", (latest, symbol.upper())).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, f"Symbol {symbol} not found")

    # Historical scores
    history = conn.execute("""
        SELECT upload_date, combined_score, long_score, short_score, signal, price,
               premium_imbalance, delta_conviction, volume_spike, uw_whale_count
        FROM combined_daily WHERE symbol = ? ORDER BY upload_date DESC LIMIT 30
    """, (symbol.upper(),)).fetchall()

    sim_tags = json.loads(row["sim_tags"]) if row["sim_tags"] else []
    hold_rec = _get_hold_recommendation(row, sim_tags)

    conn.close()
    return {
        "symbol": row["symbol"],
        "date": latest,
        "price": row["price"],
        "price_tier": row["price_tier"],
        "combined_score": round(row["combined_score"], 1),
        "long_score": round(row["long_score"] or 0, 1),
        "short_score": round(row["short_score"] or 0, 1),
        "signal": row["signal"],
        "time_bucket": row["time_bucket"],
        "play_type": row["play_type"],
        "metrics": {
            "premium_imbalance": round(row["premium_imbalance"] or 0, 2),
            "delta_conviction": round(row["delta_conviction"] or 0, 2),
            "volume_spike": round(row["volume_spike"] or 0, 2),
            "net_premium": round(row["net_premium"] or 0, 0),
            "net_delta": round(row["net_delta"] or 0, 0),
            "ppd_ratio": round(row["ppd_ratio"] or 0, 2),
            "dpg_ratio": round(row["dpg_ratio"] or 0, 2),
            "premium_significance": round(row["premium_significance"] or 0, 4),
        },
        "whales": {
            "count": row["uw_whale_count"] or 0,
            "total_premium": round(row["uw_total_premium"] or 0, 0),
            "bullish_pct": round(row["uw_bullish_pct"] or 0, 1),
            "avg_dte": round(row["uw_avg_dte"] or 0, 0),
        },
        "sim_tags": sim_tags,
        "hold_recommendation": hold_rec,
        "history": [dict(h) for h in history],
    }


@app.get("/regime")
def get_market_regime():
    """Market breadth regime for small caps."""
    conn = get_db()
    latest = conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not latest:
        conn.close()
        return {"regime": "UNKNOWN", "breadth": 0}

    total = conn.execute("SELECT COUNT(*) FROM combined_daily WHERE upload_date = ?", (latest,)).fetchone()[0]
    bullish = conn.execute("SELECT COUNT(*) FROM combined_daily WHERE upload_date = ? AND net_premium > 0", (latest,)).fetchone()[0]

    breadth = round(bullish / total * 100, 1) if total > 0 else 50

    if breadth < 20:
        regime = "EXTREME_OVERSOLD"
        action = "LONG ONLY - buy everything"
    elif breadth < 30:
        regime = "OVERSOLD"
        action = "Lean long"
    elif breadth <= 55:
        regime = "NEUTRAL"
        action = "Follow individual signals"
    else:
        regime = "OVERBOUGHT"
        action = "Lean short / reduce longs"

    # Price tier breakdown
    tiers = {}
    for row in conn.execute("SELECT price_tier, COUNT(*) as cnt FROM combined_daily WHERE upload_date = ? GROUP BY price_tier", (latest,)):
        tiers[row["price_tier"]] = row["cnt"]

    conn.close()
    return {
        "date": latest,
        "regime": regime,
        "breadth": breadth,
        "total_stocks": total,
        "bullish_count": bullish,
        "action": action,
        "price_tiers": tiers,
    }


@app.get("/all")
def get_all_stocks(date: Optional[str] = None, sort: str = "long_score", sort_dir: str = "asc"):
    """Get all small-cap stocks with full data."""
    conn = get_db()
    target = date or conn.execute("SELECT MAX(upload_date) FROM combined_daily").fetchone()[0]
    if not target:
        conn.close()
        return {"stocks": [], "date": None}

    # Validate sort column
    valid_sorts = ["long_score", "short_score", "combined_score", "price", "volume_spike",
                   "premium_imbalance", "delta_conviction", "ppd_ratio", "dpg_ratio",
                   "uw_whale_count", "premium_significance"]
    if sort not in valid_sorts:
        sort = "long_score"
    direction = "DESC" if sort_dir.lower() == "desc" else "ASC"

    rows = conn.execute(f"""
        SELECT * FROM combined_daily
        WHERE upload_date = ?
        ORDER BY {sort} {direction}
    """, (target,)).fetchall()

    stocks = []
    for r in rows:
        stocks.append({
            "symbol": r["symbol"], "price": r["price"],
            "price_tier": r["price_tier"],
            "long_score": round(r["long_score"] or 0, 1),
            "short_score": round(r["short_score"] or 0, 1),
            "combined_score": round(r["combined_score"] or 0, 1),
            "signal": r["signal"],
            "premium_imbalance": round(r["premium_imbalance"] or 0, 2),
            "delta_conviction": round(r["delta_conviction"] or 0, 2),
            "volume_spike": round(r["volume_spike"] or 0, 2),
            "whales": r["uw_whale_count"] or 0,
            "ppd_ratio": round(r["ppd_ratio"] or 0, 2),
            "dpg_ratio": round(r["dpg_ratio"] or 0, 2),
            "time_bucket": r["time_bucket"],
            "play_type": r["play_type"],
            "net_premium": round(r["net_premium"] or 0, 0),
            "sim_tags": json.loads(r["sim_tags"]) if r["sim_tags"] else [],
        })

    conn.close()
    return {"stocks": stocks, "date": target, "total": len(stocks)}


# ============== STARTUP ==============

@app.on_event("startup")
def startup():
    init_db()
    print(f"Small Cap Flow PRO started on port {PORT}")
    print(f"Price filter: <= ${MAX_PRICE}")
    print(f"API docs: http://localhost:{PORT}/docs")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT)
