"""
ICT Entry Engine v1.5 — Telegram Alert Bot
Multi-Symbol: XAU/USD, EUR/USD, BTC/USD — M5 via Twelve Data

Commands:
  /start    — welcome + help
  /help     — list commands
  /price    — latest price for all active symbols (or /price btc)
  /signal   — last detected signal across all symbols
  /entry    — ICT setup stage for all active symbols (or /entry xau)
  /symbol   — list and toggle active symbols
  /stats    — win rate + performance summary
  /history  — last 10 closed trades
  /settings — current trading plan & parameters
"""

import os
import sys
import json
import time
import threading
import requests
import pandas as pd
import numpy as np
from datetime import datetime
import pytz
import uuid

sys.path.insert(0, os.path.dirname(__file__))
from keep_alive import keep_alive

# ─────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────
TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_TOKEN",   "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
MAKE_WEBHOOK_URL = os.environ.get("MAKE_WEBHOOK_URL", "")
TWELVEDATA_KEY   = os.environ.get("TWELVEDATA_KEY",   "")

TIMEFRAME      = "5min"
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", "300"))
CANDLE_LIMIT   = 300
STATS_FILE     = os.path.join(os.path.dirname(__file__), "stats.json")

# ─────────────────────────────────────────
# SUPPORTED SYMBOLS
# key    → short name used in commands (/price xau, /entry btc)
# "api"  → Twelve Data symbol string
# "label"→ display name in messages
# ─────────────────────────────────────────
SYMBOLS = {
    "xauusd": {"api": "XAU/USD", "label": "XAU/USD (GOLD)"},
    "eurusd": {"api": "EUR/USD", "label": "EUR/USD (FOREX)"},
    "btcusd": {"api": "BTC/USD", "label": "BTC/USD (CRYPTO)"},
}
# Aliases so users can type /price xau, /price btc, /price eur etc.
ALIASES = {
    "xau": "xauusd", "gold": "xauusd", "xauusd": "xauusd",
    "eur": "eurusd", "eurusd": "eurusd",
    "btc": "btcusd", "bitcoin": "btcusd", "btcusd": "btcusd",
}

# ─────────────────────────────────────────
# ENTRY ENGINE PARAMETERS
# ─────────────────────────────────────────
SWING_LEN     = 10
DISP_ATR_MULT = 1.5
FVG_MIN_ATR   = 0.3
RR1           = 1.5
RR2           = 2.5
RR3           = 4.0
ATR_PERIOD    = 14
MSS_LOOKBACK  = 20

WIB = pytz.timezone("Asia/Jakarta")

# ─────────────────────────────────────────
# PER-SYMBOL SHARED STATE
# ─────────────────────────────────────────
_state = {
    sym: {
        "df"          : None,
        "last_signal" : None,
        "entry_status": None,
        "last_sent_time": None,
    }
    for sym in SYMBOLS
}

# ─────────────────────────────────────────
# STATS PERSISTENCE
# ─────────────────────────────────────────
def load_stats():
    default = {"signals": [], "active_symbols": list(SYMBOLS.keys())}
    if os.path.exists(STATS_FILE):
        try:
            with open(STATS_FILE, "r") as f:
                data = json.load(f)
            if "active_symbols" not in data:
                data["active_symbols"] = list(SYMBOLS.keys())
            return data
        except Exception:
            pass
    return default

def save_stats(data):
    try:
        with open(STATS_FILE, "w") as f:
            json.dump(data, f, indent=2, default=str)
    except Exception as e:
        print(f"[ERROR] save_stats: {e}")

def get_active_symbols():
    return load_stats().get("active_symbols", list(SYMBOLS.keys()))

def toggle_symbol(sym_key):
    """Toggle a symbol on/off. Returns (new_state: bool, active_list)."""
    data   = load_stats()
    active = data.get("active_symbols", list(SYMBOLS.keys()))
    if sym_key in active:
        active.remove(sym_key)
        on = False
    else:
        active.append(sym_key)
        on = True
    data["active_symbols"] = active
    save_stats(data)
    return on, active

def add_signal_to_stats(sig, sym_key):
    data   = load_stats()
    record = {
        "id"        : str(uuid.uuid4())[:8],
        "symbol"    : sym_key,
        "type"      : sig["type"],
        "time"      : str(sig["time"]),
        "entry"     : sig["entry"],
        "sl"        : sig["sl"],
        "tp1"       : sig["tp1"],
        "tp2"       : sig["tp2"],
        "tp3"       : sig["tp3"],
        "atr"       : sig["atr"],
        "outcome"   : "OPEN",
        "tp1_hit"   : False,
        "tp2_hit"   : False,
        "tp3_hit"   : False,
        "sl_hit"    : False,
        "close_time": None,
    }
    data["signals"].append(record)
    save_stats(data)
    print(f"[STATS] {sym_key.upper()} {record['id']} — {sig['type']} @ {sig['entry']}")
    return record["id"]

def update_signal_outcome(sig_id, outcome, close_time=None):
    data = load_stats()
    for rec in data["signals"]:
        if rec["id"] == sig_id:
            rec["outcome"]    = outcome
            rec["close_time"] = str(close_time or datetime.now(WIB))
            if outcome == "SL":
                rec["sl_hit"] = True
            elif outcome == "TP1":
                rec["tp1_hit"] = True
            elif outcome == "TP2":
                rec["tp1_hit"] = rec["tp2_hit"] = True
            elif outcome == "TP3":
                rec["tp1_hit"] = rec["tp2_hit"] = rec["tp3_hit"] = True
            break
    save_stats(data)

def get_open_positions(sym_key=None):
    data = load_stats()
    pos  = [r for r in data["signals"] if r["outcome"] == "OPEN"]
    if sym_key:
        pos = [r for r in pos if r.get("symbol") == sym_key]
    return pos

def calc_performance(sym_key=None):
    data  = load_stats()
    sigs  = data["signals"]
    if sym_key:
        sigs = [s for s in sigs if s.get("symbol") == sym_key]
    total   = len(sigs)
    closed  = [s for s in sigs if s["outcome"] != "OPEN"]
    open_ct = total - len(closed)
    wins    = [s for s in closed if s["outcome"] in ("TP1", "TP2", "TP3")]
    losses  = [s for s in closed if s["outcome"] == "SL"]
    win_rate = round(len(wins) / len(closed) * 100, 1) if closed else 0
    return {
        "total"    : total,
        "closed"   : len(closed),
        "open"     : open_ct,
        "wins"     : len(wins),
        "losses"   : len(losses),
        "win_rate" : win_rate,
        "tp1_wins" : sum(1 for s in wins if s["outcome"] == "TP1"),
        "tp2_wins" : sum(1 for s in wins if s["outcome"] == "TP2"),
        "tp3_wins" : sum(1 for s in wins if s["outcome"] == "TP3"),
        "buys"     : sum(1 for s in sigs if s["type"] == "BUY"),
        "sells"    : sum(1 for s in sigs if s["type"] == "SELL"),
    }

# ─────────────────────────────────────────
# FETCH OHLCV
# ─────────────────────────────────────────
def fetch_ohlcv(sym_key):
    api_sym = SYMBOLS[sym_key]["api"]
    url     = "https://api.twelvedata.com/time_series"
    params  = {
        "symbol"    : api_sym,
        "interval"  : TIMEFRAME,
        "outputsize": CANDLE_LIMIT,
        "apikey"    : TWELVEDATA_KEY,
        "format"    : "JSON",
        "order"     : "ASC",
    }
    try:
        resp = requests.get(url, params=params, timeout=15)
        data = resp.json()
        if data.get("status") == "error":
            print(f"[ERROR] {sym_key}: {data.get('message')}")
            return None
        values = data.get("values", [])
        if not values:
            return None
        rows = [{
            "timestamp": pd.to_datetime(v["datetime"]),
            "open"     : float(v["open"]),
            "high"     : float(v["high"]),
            "low"      : float(v["low"]),
            "close"    : float(v["close"]),
        } for v in values]
        df = pd.DataFrame(rows).set_index("timestamp")
        print(f"[OK] {sym_key.upper()}: {len(df)} candles")
        return df
    except Exception as e:
        print(f"[ERROR] fetch_ohlcv {sym_key}: {e}")
        return None

# ─────────────────────────────────────────
# INDICATORS
# ─────────────────────────────────────────
def calc_atr(df, period=14):
    h  = df["high"]
    l  = df["low"]
    c  = df["close"]
    tr = pd.concat([
        h - l,
        (h - c.shift(1)).abs(),
        (l - c.shift(1)).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()

def calc_pivot_high(df, length):
    highs  = df["high"]
    result = pd.Series(np.nan, index=df.index)
    for i in range(length, len(highs) - length):
        win = highs.iloc[i - length : i + length + 1]
        if highs.iloc[i] == win.max():
            result.iloc[i] = highs.iloc[i]
    return result

def calc_pivot_low(df, length):
    lows   = df["low"]
    result = pd.Series(np.nan, index=df.index)
    for i in range(length, len(lows) - length):
        win = lows.iloc[i - length : i + length + 1]
        if lows.iloc[i] == win.min():
            result.iloc[i] = lows.iloc[i]
    return result

# ─────────────────────────────────────────
# TP/SL MONITOR
# ─────────────────────────────────────────
def check_positions(df, sym_key):
    open_pos = get_open_positions(sym_key)
    if not open_pos:
        return
    latest      = df.iloc[-1]
    c_high      = latest["high"]
    c_low       = latest["low"]
    c_close     = latest["close"]
    c_time      = df.index[-1]
    for pos in open_pos:
        ptype   = pos["type"]
        outcome = None
        if ptype == "BUY":
            if c_low <= pos["sl"]:           outcome = "SL"
            elif c_high >= pos["tp3"]:       outcome = "TP3"
            elif c_high >= pos["tp2"]:       outcome = "TP2"
            elif c_high >= pos["tp1"]:       outcome = "TP1"
        else:
            if c_high >= pos["sl"]:          outcome = "SL"
            elif c_low <= pos["tp3"]:        outcome = "TP3"
            elif c_low <= pos["tp2"]:        outcome = "TP2"
            elif c_low <= pos["tp1"]:        outcome = "TP1"
        if outcome:
            update_signal_outcome(pos["id"], outcome, c_time)
            print(f"[MONITOR] {sym_key.upper()} {pos['id']} {ptype} → {outcome}")
            send_telegram(format_outcome(pos, outcome, c_close, c_time, sym_key))

# ─────────────────────────────────────────
# ENTRY ENGINE
# ─────────────────────────────────────────
def run_entry_engine(df):
    atr          = calc_atr(df, ATR_PERIOD)
    last_sw_high = calc_pivot_high(df, SWING_LEN).ffill()
    last_sw_low  = calc_pivot_low(df,  SWING_LEN).ffill()
    mss_high     = last_sw_high.copy()
    mss_low      = last_sw_low.copy()

    signals = []
    swept_bull = swept_bear = False
    disp_bull  = disp_bear  = False
    mss_bull   = mss_bear   = False
    sweep_bar_bull = sweep_bar_bear = -1
    disp_bar_bull  = disp_bar_bear  = -1
    mss_bar_bull   = mss_bar_bear   = -1
    sweep_price_bull = sweep_price_bear = None
    start = SWING_LEN * 2 + 3

    for i in range(start, len(df)):
        o      = df["open"].iloc[i]
        h      = df["high"].iloc[i]
        l      = df["low"].iloc[i]
        c      = df["close"].iloc[i]
        c_prev = df["close"].iloc[i - 1]
        atr_v  = atr.iloc[i]
        lsh    = last_sw_high.iloc[i]
        lsl    = last_sw_low.iloc[i]

        bull_sweep = (not np.isnan(lsl)) and l < lsl and c > lsl
        bear_sweep = (not np.isnan(lsh)) and h > lsh and c < lsh
        if bull_sweep:
            swept_bull = True;  sweep_bar_bull = i; sweep_price_bull = round(lsl, 2)
            swept_bear = False; disp_bear = False; mss_bear = False
        if bear_sweep:
            swept_bear = True;  sweep_bar_bear = i; sweep_price_bear = round(lsh, 2)
            swept_bull = False; disp_bull = False; mss_bull = False

        body      = abs(c - o)
        bull_disp = c > o and body > DISP_ATR_MULT * atr_v
        bear_disp = c < o and body > DISP_ATR_MULT * atr_v
        if swept_bull and bull_disp and i > sweep_bar_bull:
            disp_bull = True; disp_bar_bull = i
        if swept_bear and bear_disp and i > sweep_bar_bear:
            disp_bear = True; disp_bar_bear = i

        mh = mss_high.iloc[i]
        ml = mss_low.iloc[i]
        bull_mss = (not np.isnan(mh)) and c > mh and c_prev <= mh
        bear_mss = (not np.isnan(ml)) and c < ml and c_prev >= ml
        if disp_bull and bull_mss and i > disp_bar_bull:
            mss_bull = True; mss_bar_bull = i
        if disp_bear and bear_mss and i > disp_bar_bear:
            mss_bear = True; mss_bar_bear = i

        if i >= 2:
            h2 = df["high"].iloc[i - 2]
            l0 = df["low"].iloc[i]
            l2 = df["low"].iloc[i - 2]
            h0 = df["high"].iloc[i]
            bull_fvg_ok = l0 > h2 and (l0 - h2) > FVG_MIN_ATR * atr_v
            bear_fvg_ok = l2 > h0 and (l2 - h0) > FVG_MIN_ATR * atr_v
            if mss_bull and bull_fvg_ok and (i - mss_bar_bull) <= MSS_LOOKBACK:
                ep = (l0 + h2) / 2
                sl = min(h2, lsl) - atr_v * 0.3
                r  = ep - sl
                signals.append({"type":"BUY","time":df.index[i],"entry":round(ep,2),
                    "sl":round(sl,2),"tp1":round(ep+r*RR1,2),"tp2":round(ep+r*RR2,2),
                    "tp3":round(ep+r*RR3,2),"atr":round(atr_v,2),"bar":i})
                swept_bull = disp_bull = mss_bull = False
            if mss_bear and bear_fvg_ok and (i - mss_bar_bear) <= MSS_LOOKBACK:
                ep = (l2 + h0) / 2
                sl = max(l2, lsh) + atr_v * 0.3
                r  = sl - ep
                signals.append({"type":"SELL","time":df.index[i],"entry":round(ep,2),
                    "sl":round(sl,2),"tp1":round(ep-r*RR1,2),"tp2":round(ep-r*RR2,2),
                    "tp3":round(ep-r*RR3,2),"atr":round(atr_v,2),"bar":i})
                swept_bear = disp_bear = mss_bear = False

    last_atr = round(float(atr.iloc[-1]), 2)

    def stage_lines(swept, disp, mss, label_sweep, price_sweep, label_dir):
        lines, n = [], 0
        if swept:
            lines.append(f"✅ Sweep {label_sweep} @ {price_sweep}"); n = 1
        else:
            lines.append(f"⬜ Sweep {label_sweep} (waiting)")
        if disp:
            lines.append(f"✅ Displacement ({label_dir})"); n = 2
        elif swept:
            lines.append("⏳ Displacement (pending)")
        else:
            lines.append("⬜ Displacement")
        if mss:
            lines.append("✅ MSS / CHoCH"); n = 3
        elif disp:
            lines.append("⏳ MSS (pending)")
        else:
            lines.append("⬜ MSS / CHoCH")
        lines.append("⏳ FVG + Entry (watching)" if mss else "⬜ FVG + Entry")
        return lines, n

    bull_stages, bull_n = stage_lines(swept_bull, disp_bull, mss_bull, "LOW",  sweep_price_bull, "bullish")
    bear_stages, bear_n = stage_lines(swept_bear, disp_bear, mss_bear, "HIGH", sweep_price_bear, "bearish")

    entry_status = {
        "atr": last_atr,
        "bull_stages": bull_stages, "bear_stages": bear_stages,
        "bull_stage_n": bull_n, "bear_stage_n": bear_n,
        "sw_high": round(float(last_sw_high.iloc[-1]), 2) if not np.isnan(last_sw_high.iloc[-1]) else None,
        "sw_low":  round(float(last_sw_low.iloc[-1]),  2) if not np.isnan(last_sw_low.iloc[-1])  else None,
    }
    return (signals[-1] if signals else None), entry_status

# ─────────────────────────────────────────
# FORMAT MESSAGES
# ─────────────────────────────────────────
def now_wib():
    return datetime.now(WIB).strftime("%d %b %Y  %H:%M WIB")

def sym_label(sym_key):
    return SYMBOLS.get(sym_key, {}).get("label", sym_key.upper())

def format_signal(sig, sym_key):
    emoji    = "🟢" if sig["type"] == "BUY" else "🔴"
    action   = "BUY  ▲" if sig["type"] == "BUY" else "SELL ▼"
    risk_pts = round(abs(sig["entry"] - sig["sl"]), 2)
    sig_time = sig["time"]
    if hasattr(sig_time, "strftime"):
        sig_time = sig_time.strftime("%d %b %H:%M")
    return (
        f"{emoji} <b>SIGNAL {action}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Pair</b>    : {sym_label(sym_key)}\n"
        f"⏱  <b>TF</b>     : M5\n"
        f"🕐 <b>Signal</b>  : {sig_time}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 <b>Entry</b>   : <code>{sig['entry']}</code>\n"
        f"🛑 <b>SL</b>      : <code>{sig['sl']}</code>  ({risk_pts} pts)\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"✅ <b>TP 1</b>    : <code>{sig['tp1']}</code>  (R:{RR1})\n"
        f"✅ <b>TP 2</b>    : <code>{sig['tp2']}</code>  (R:{RR2})\n"
        f"✅ <b>TP 3</b>    : <code>{sig['tp3']}</code>  (R:{RR3})\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>ATR</b>     : <code>{sig['atr']}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<i>ICT Entry Engine v1.5 | bayproject.fx</i>"
    )

def format_outcome(pos, outcome, current_price, candle_time, sym_key="xauusd"):
    is_win    = outcome in ("TP1", "TP2", "TP3")
    emoji     = "🏆" if is_win else "💔"
    result    = "WIN" if is_win else "LOSS"
    rr_map    = {"TP1": RR1, "TP2": RR2, "TP3": RR3, "SL": 0}
    rr        = rr_map.get(outcome, 0)
    ptype     = pos["type"]
    direction = "▲" if ptype == "BUY" else "▼"
    hit_price = pos[outcome.lower()] if outcome in ("TP1","TP2","TP3") else pos["sl"]
    ct = candle_time
    if hasattr(ct, "strftime"):
        ct = ct.strftime("%d %b %H:%M")
    # sym_key may be stored in pos dict for new signals
    sk = pos.get("symbol", sym_key)
    return (
        f"{emoji} <b>{result} — {ptype} {direction} CLOSED</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Pair</b>     : {sym_label(sk)}\n"
        f"🎯 <b>Entry</b>    : <code>{pos['entry']}</code>\n"
        f"{'✅' if is_win else '🛑'} <b>{outcome}</b> Hit  : <code>{hit_price}</code>"
        + (f"  (R:{rr})" if is_win else "") + "\n"
        f"💵 <b>Price</b>    : <code>{round(current_price, 2)}</code>\n"
        f"🕐 <b>Time</b>     : {ct}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<i>ICT Entry Engine v1.5 | bayproject.fx</i>"
    )

def format_price(df, sym_key):
    c  = df.iloc[-1]
    p1 = df.iloc[-2]
    p2 = df.iloc[-3]
    def ce(row): return "🟢" if row["close"] >= row["open"] else "🔴"
    def fc(row, label):
        body = round(abs(row["close"] - row["open"]), 2)
        return f"{ce(row)} <b>{label}</b>  O:{row['open']:.4g}  H:{row['high']:.4g}  L:{row['low']:.4g}  C:{row['close']:.4g}  (body {body})"
    change    = round(c["close"] - p1["close"], 4)
    chg_sign  = "▲" if change >= 0 else "▼"
    chg_emoji = "🟢" if change >= 0 else "🔴"
    return (
        f"💰 <b>{sym_label(sym_key)} — Price</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Price</b>  : <code>{c['close']:.4g}</code>  {chg_emoji} {chg_sign}{abs(change)}\n"
        f"<b>High</b>   : <code>{c['high']:.4g}</code>\n"
        f"<b>Low</b>    : <code>{c['low']:.4g}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Last 3 M5 candles:</b>\n"
        f"{fc(p2, 'C-2')}\n"
        f"{fc(p1, 'C-1')}\n"
        f"{fc(c,  'C  ')}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {now_wib()}\n"
        f"<i>ICT Entry Engine v1.5</i>"
    )

def format_entry_status(es, sym_key):
    pb  = "▓" * es["bull_stage_n"] + "░" * (4 - es["bull_stage_n"])
    pr  = "▓" * es["bear_stage_n"] + "░" * (4 - es["bear_stage_n"])
    sw_h = es["sw_high"] if es["sw_high"] else "N/A"
    sw_l = es["sw_low"]  if es["sw_low"]  else "N/A"
    bull_txt = "\n".join(f"  {s}" for s in es["bull_stages"])
    bear_txt = "\n".join(f"  {s}" for s in es["bear_stages"])
    return (
        f"🔍 <b>ICT Entry Status — {sym_label(sym_key)} M5</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 ATR(14)    : <code>{es['atr']}</code>\n"
        f"📍 Swing High : <code>{sw_h}</code>\n"
        f"📍 Swing Low  : <code>{sw_l}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🟢 <b>BULL SETUP</b>  [{pb}] {es['bull_stage_n']}/4\n"
        f"{bull_txt}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🔴 <b>BEAR SETUP</b>  [{pr}] {es['bear_stage_n']}/4\n"
        f"{bear_txt}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {now_wib()}\n"
        f"<i>Stages: Sweep → Displacement → MSS → FVG+Entry</i>"
    )

def format_stats(sym_key=None):
    p       = calc_performance(sym_key)
    label   = sym_label(sym_key) if sym_key else "All Symbols"
    wr_e    = "🏆" if p["win_rate"] >= 60 else ("⚠️" if p["win_rate"] >= 40 else "📉")
    return (
        f"📊 <b>Win Rate — {label}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🔢 Total Signals : {p['total']}\n"
        f"📂 Closed        : {p['closed']}\n"
        f"🔓 Open          : {p['open']}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"{wr_e} Win Rate     : {p['win_rate']}%\n"
        f"✅ Wins          : {p['wins']}\n"
        f"❌ Losses        : {p['losses']}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🥇 TP3 (R:{RR3}) : {p['tp3_wins']}x\n"
        f"🥈 TP2 (R:{RR2}) : {p['tp2_wins']}x\n"
        f"🥉 TP1 (R:{RR1}) : {p['tp1_wins']}x\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🟢 BUY  : {p['buys']}  🔴 SELL : {p['sells']}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {now_wib()}\n"
        f"<i>ICT Entry Engine v1.5 | bayproject.fx</i>"
    )

def format_history():
    data   = load_stats()
    closed = [s for s in data["signals"] if s["outcome"] != "OPEN"]
    if not closed:
        return (
            "📜 <b>Trade History</b>\n"
            "━━━━━━━━━━━━━━━━━━━\n"
            "Belum ada trade yang closed.\n"
            "<i>History muncul setelah TP/SL pertama kali hit.</i>"
        )
    recent = closed[-10:][::-1]
    lines  = ["📜 <b>Trade History — Last 10 Closed</b>", "━━━━━━━━━━━━━━━━━━━"]
    wins   = 0
    for i, s in enumerate(recent, 1):
        outcome   = s["outcome"]
        is_win    = outcome in ("TP1", "TP2", "TP3")
        if is_win: wins += 1
        res_e = "✅" if is_win else "❌"
        dir_e = "🟢" if s["type"] == "BUY" else "🔴"
        rr    = {"TP1": RR1, "TP2": RR2, "TP3": RR3, "SL": "-1"}.get(outcome, "?")
        sk    = s.get("symbol", "xauusd")
        try:
            t = pd.to_datetime(s["time"]).strftime("%d %b %H:%M")
        except Exception:
            t = str(s["time"])[:16]
        lines.append(
            f"{i}. {res_e} {dir_e} <b>{s['type']}</b>  {outcome}(R:{rr})"
            f"  [{sk.upper()}]  @ <code>{s['entry']}</code>  <i>{t}</i>"
        )
    wr = round(wins / len(recent) * 100, 1)
    lines += ["━━━━━━━━━━━━━━━━━━━",
              f"Win Rate (shown): {wins}/{len(recent)} = {wr}%",
              f"🕐 {now_wib()}",
              "<i>ICT Entry Engine v1.5 | bayproject.fx</i>"]
    return "\n".join(lines)

def format_daily_summary():
    """Build the 8 PM daily summary across all symbols."""
    data  = load_stats()
    sigs  = data["signals"]
    today = datetime.now(WIB).strftime("%Y-%m-%d")
    date_label = datetime.now(WIB).strftime("%d %b %Y")

    def is_today(s):
        try:
            t = pd.to_datetime(s["time"])
            if t.tzinfo is None:
                t = t.tz_localize("UTC")
            return t.astimezone(WIB).strftime("%Y-%m-%d") == today
        except Exception:
            return False

    today_sigs = [s for s in sigs if is_today(s)]
    all_open   = [s for s in sigs if s["outcome"] == "OPEN"]

    lines = [
        f"🌙 <b>Daily Summary — {date_label}</b>",
        f"━━━━━━━━━━━━━━━━━━━",
    ]

    active = get_active_symbols()
    for sk in SYMBOLS:
        if sk not in active:
            continue
        sk_today  = [s for s in today_sigs if s.get("symbol") == sk]
        sk_open   = [s for s in all_open   if s.get("symbol") == sk]
        sk_closed = [s for s in sk_today   if s["outcome"] != "OPEN"]
        sk_wins   = [s for s in sk_closed  if s["outcome"] in ("TP1","TP2","TP3")]
        wr = round(len(sk_wins) / len(sk_closed) * 100, 1) if sk_closed else 0
        wr_e = "🏆" if wr >= 60 else ("⚠️" if wr >= 40 else ("📉" if sk_closed else "—"))
        lines.append(
            f"\n📌 <b>{sym_label(sk)}</b>\n"
            f"  Signals today : {len(sk_today)}\n"
            f"  Closed today  : {len(sk_closed)}  "
            f"({len(sk_wins)}W / {len(sk_closed)-len(sk_wins)}L)\n"
            f"  Win Rate today: {wr_e} {wr}%\n"
            f"  Open positions: {len(sk_open)}"
        )

    total_today = len(today_sigs)
    total_open  = len(all_open)
    all_closed  = [s for s in today_sigs if s["outcome"] != "OPEN"]
    all_wins    = [s for s in all_closed if s["outcome"] in ("TP1","TP2","TP3")]
    overall_wr  = round(len(all_wins) / len(all_closed) * 100, 1) if all_closed else 0

    lines += [
        f"━━━━━━━━━━━━━━━━━━━",
        f"📊 <b>Total today</b>   : {total_today} signal(s)",
        f"🔓 <b>Total open</b>    : {total_open} position(s)",
        f"🎯 <b>Overall WR today</b>: {overall_wr}%",
        f"━━━━━━━━━━━━━━━━━━━",
        f"🕐 {now_wib()}",
        f"<i>ICT Entry Engine v1.5 | bayproject.fx</i>",
    ]
    return "\n".join(lines)

def format_symbol_list():
    active = get_active_symbols()
    lines  = ["🔀 <b>Symbol Manager</b>", "━━━━━━━━━━━━━━━━━━━"]
    for key, info in SYMBOLS.items():
        status = "✅ ON " if key in active else "⭕ OFF"
        lines.append(f"{status}  <b>{info['label']}</b>  — <code>/symbol {key}</code>")
    lines += ["━━━━━━━━━━━━━━━━━━━",
              "Tap a command above to toggle that symbol on/off.",
              "<i>ICT Entry Engine v1.5</i>"]
    return "\n".join(lines)

def format_settings():
    active = get_active_symbols()
    sym_txt = ", ".join(SYMBOLS[s]["label"] for s in active) if active else "none"
    return (
        f"⚙️ <b>Trading Plan — Current Settings</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Active Symbols</b>\n"
        f"  {sym_txt}\n"
        f"  Timeframe : M5 (5 minutes)\n"
        f"  Candles   : {CANDLE_LIMIT} bars\n"
        f"  Scan      : every {CHECK_INTERVAL}s\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🔍 <b>Entry Engine (ICT)</b>\n"
        f"  Strategy  : Sweep → Disp → MSS → FVG\n"
        f"  Swing Len : {SWING_LEN} bars\n"
        f"  ATR Period: {ATR_PERIOD}\n"
        f"  MSS Lookback : {MSS_LOOKBACK} bars\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📏 <b>Entry Filters</b>\n"
        f"  Displacement : body &gt; {DISP_ATR_MULT}× ATR\n"
        f"  FVG Min Size : gap &gt; {FVG_MIN_ATR}× ATR\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 <b>Risk/Reward Targets</b>\n"
        f"  TP 1 : R:{RR1}  TP 2 : R:{RR2}  TP 3 : R:{RR3}\n"
        f"  SL   : ATR×0.3 beyond sweep low/high\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {now_wib()}\n"
        f"<i>ICT Entry Engine v1.5 | bayproject.fx</i>"
    )

HELP_TEXT = (
    "🤖 <b>ICT Entry Engine v1.5</b>\n"
    "━━━━━━━━━━━━━━━━━━━\n"
    "Multi-Symbol M5 — ICT Smart Money\n\n"
    "<b>Commands:</b>\n"
    "/price    — Price for all active symbols\n"
    "            (or /price xau, /price btc, /price eur)\n"
    "/signal   — Last detected signal (all symbols)\n"
    "/entry    — ICT setup progress (all or /entry btc)\n"
    "/symbol   — Toggle symbols on/off\n"
    "/stats    — Win rate &amp; performance\n"
    "/history  — Last 10 closed trades\n"
    "/settings — Trading plan &amp; parameters\n"
    "/help     — Show this menu\n"
    "━━━━━━━━━━━━━━━━━━━\n"
    "<i>Bot auto-scans every 5 min. Alerts on signals &amp; TP/SL hits.</i>"
)

# ─────────────────────────────────────────
# TELEGRAM
# ─────────────────────────────────────────
def send_telegram(message, chat_id=None):
    cid = chat_id or TELEGRAM_CHAT_ID
    if not TELEGRAM_TOKEN or not cid:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": cid, "text": message, "parse_mode": "HTML"},
            timeout=10,
        )
        ok = resp.status_code == 200
        print(f"[{'OK' if ok else 'ERROR'}] Telegram{'.' if ok else ': ' + resp.text[:100]}")
        return ok
    except Exception as e:
        print(f"[ERROR] send_telegram: {e}")
        return False

def set_my_commands():
    commands = [
        {"command": "price",    "description": "Price for all active symbols (or /price btc)"},
        {"command": "signal",   "description": "Last detected entry signal"},
        {"command": "entry",    "description": "ICT setup progress (or /entry xau)"},
        {"command": "symbol",   "description": "Toggle symbols on/off"},
        {"command": "stats",    "description": "Win rate & performance summary"},
        {"command": "history",  "description": "Last 10 closed trades with outcomes"},
        {"command": "settings", "description": "Current trading plan & parameters"},
        {"command": "help",     "description": "Show command list"},
    ]
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/setMyCommands",
            json={"commands": commands}, timeout=10,
        )
        print("[OK] Telegram commands registered")
    except Exception as e:
        print(f"[WARN] setMyCommands: {e}")

def send_make(sig, sym_key):
    if not MAKE_WEBHOOK_URL:
        return
    try:
        resp = requests.post(MAKE_WEBHOOK_URL, json={
            "symbol": sym_key, "api_symbol": SYMBOLS[sym_key]["api"],
            "tf": "M5", "type": sig["type"], "entry": sig["entry"],
            "sl": sig["sl"], "tp1": sig["tp1"], "tp2": sig["tp2"],
            "tp3": sig["tp3"], "atr": sig["atr"], "time": str(sig["time"]),
        }, timeout=10)
        print(f"[OK] Make.com: {resp.status_code}")
    except Exception as e:
        print(f"[ERROR] Make.com: {e}")

# ─────────────────────────────────────────
# COMMAND POLLING THREAD
# ─────────────────────────────────────────
def parse_sym_arg(parts):
    """Extract optional symbol key from command parts, e.g. ['/price', 'btc']"""
    if len(parts) >= 2:
        return ALIASES.get(parts[1].lower().strip())
    return None

def daily_summary_thread():
    """Sends the daily summary every day at DAILY_SUMMARY_HOUR:00 WIB."""
    DAILY_SUMMARY_HOUR = 20
    last_sent_date = None
    print(f"[INFO] Daily summary scheduler started — fires at {DAILY_SUMMARY_HOUR}:00 WIB")
    while True:
        try:
            now   = datetime.now(WIB)
            today = now.strftime("%Y-%m-%d")
            if now.hour == DAILY_SUMMARY_HOUR and last_sent_date != today:
                print(f"[SUMMARY] Sending daily summary for {today}")
                send_telegram(format_daily_summary())
                last_sent_date = today
        except Exception as e:
            print(f"[ERROR] daily_summary_thread: {e}")
        time.sleep(60)

def poll_commands():
    offset = None
    print("[INFO] Command polling thread started")
    while True:
        try:
            params = {"timeout": 30, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            resp = requests.get(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates",
                params=params, timeout=40,
            )
            if resp.status_code != 200:
                time.sleep(5)
                continue
            updates = resp.json().get("result", [])
            for upd in updates:
                offset  = upd["update_id"] + 1
                msg     = upd.get("message", {})
                text    = msg.get("text", "").strip()
                chat_id = str(msg.get("chat", {}).get("id", ""))
                if not text.startswith("/"):
                    continue
                parts = text.lower().split()
                cmd   = parts[0].split("@")[0]
                print(f"[CMD] {cmd} from {chat_id}")

                if cmd in ("/start", "/help"):
                    send_telegram(HELP_TEXT, chat_id)

                elif cmd == "/price":
                    sym_arg = parse_sym_arg(parts)
                    targets = [sym_arg] if sym_arg else get_active_symbols()
                    if not targets:
                        send_telegram("⭕ No active symbols. Use /symbol to enable one.", chat_id)
                    else:
                        for sk in targets:
                            df = _state[sk]["df"]
                            if df is None or len(df) < 3:
                                send_telegram(f"⏳ {sym_label(sk)}: data not ready yet.", chat_id)
                            else:
                                send_telegram(format_price(df, sk), chat_id)

                elif cmd == "/signal":
                    sym_arg = parse_sym_arg(parts)
                    targets = [sym_arg] if sym_arg else get_active_symbols()
                    found   = False
                    for sk in targets:
                        sig = _state[sk]["last_signal"]
                        if sig:
                            send_telegram(f"📋 <b>Last Signal [{sk.upper()}]:</b>\n\n" + format_signal(sig, sk), chat_id)
                            found = True
                    if not found:
                        send_telegram("ℹ️ No signal detected yet. Bot scans every 5 min.", chat_id)

                elif cmd == "/entry":
                    sym_arg = parse_sym_arg(parts)
                    targets = [sym_arg] if sym_arg else get_active_symbols()
                    for sk in targets:
                        es = _state[sk]["entry_status"]
                        if es is None:
                            send_telegram(f"⏳ {sym_label(sk)}: data not ready yet.", chat_id)
                        else:
                            send_telegram(format_entry_status(es, sk), chat_id)

                elif cmd == "/symbol":
                    sym_arg = parse_sym_arg(parts)
                    if sym_arg:
                        on, active = toggle_symbol(sym_arg)
                        status = "✅ ON" if on else "⭕ OFF"
                        send_telegram(
                            f"{status}  <b>{sym_label(sym_arg)}</b> is now {'enabled' if on else 'disabled'}.\n\n"
                            + format_symbol_list(), chat_id
                        )
                    else:
                        send_telegram(format_symbol_list(), chat_id)

                elif cmd == "/stats":
                    sym_arg = parse_sym_arg(parts)
                    send_telegram(format_stats(sym_arg), chat_id)

                elif cmd == "/history":
                    send_telegram(format_history(), chat_id)

                elif cmd == "/settings":
                    send_telegram(format_settings(), chat_id)

                else:
                    send_telegram("❓ Command tidak dikenal.\nKetik /help untuk daftar command.", chat_id)

        except Exception as e:
            print(f"[ERROR] poll_commands: {e}")
            time.sleep(10)

# ─────────────────────────────────────────
# MAIN LOOP
# ─────────────────────────────────────────
def main():
    print("=" * 50)
    print("  ICT Entry Engine v1.5 — Multi-Symbol Bot")
    print(f"  Symbols : {', '.join(SYMBOLS.keys())}")
    print(f"  TF      : {TIMEFRAME}  |  Scan: {CHECK_INTERVAL}s")
    print("=" * 50)

    keep_alive()

    if not TWELVEDATA_KEY:
        print("[FATAL] TWELVEDATA_KEY not set")
        return

    try:
        resp = requests.get(
            "https://api.twelvedata.com/api_usage",
            params={"apikey": TWELVEDATA_KEY}, timeout=10,
        )
        data = resp.json()
        if resp.status_code != 200:
            print(f"[FATAL] Twelve Data error: {data}")
            return
        print(f"[OK] Twelve Data | Usage: {data.get('current_usage','?')}/{data.get('plan_limit','?')}")
    except Exception as e:
        print(f"[FATAL] Connection test: {e}")
        return

    if TELEGRAM_TOKEN:
        set_my_commands()
        threading.Thread(target=poll_commands,       daemon=True).start()
        threading.Thread(target=daily_summary_thread, daemon=True).start()

    # Load per-symbol last sent times from stats
    stats_data   = load_stats()
    sent_signals = stats_data.get("signals", [])
    for sk in SYMBOLS:
        sym_sigs = [s for s in sent_signals if s.get("symbol") == sk]
        # Also check old signals without symbol field (assume xauusd)
        if sk == "xauusd" and not sym_sigs:
            sym_sigs = [s for s in sent_signals if "symbol" not in s]
        _state[sk]["last_sent_time"] = sym_sigs[-1]["time"] if sym_sigs else None

    active = get_active_symbols()
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        sym_on = ", ".join(SYMBOLS[s]["label"] for s in active)
        send_telegram(
            f"🤖 <b>ICT Bot AKTIF</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📊 Active: {sym_on}\n"
            f"⏱  TF   : M5\n"
            f"🔍 Menunggu signal...\n\n"
            f"Ketik /help untuk command.\n"
            f"<i>ICT Entry Engine v1.5 — Multi-Symbol</i>"
        )

    while True:
        try:
            ts     = datetime.now().strftime("%H:%M:%S")
            active = get_active_symbols()
            print(f"\n[{ts}] Scanning {len(active)} symbol(s): {', '.join(active)}")

            for sym_key in active:
                try:
                    df = fetch_ohlcv(sym_key)
                    if df is None or len(df) < 50:
                        print(f"[WARN] {sym_key}: not enough data, skip")
                        continue

                    _state[sym_key]["df"] = df

                    # Check open positions for TP/SL hits
                    check_positions(df, sym_key)

                    # Run entry engine
                    signal, entry_status = run_entry_engine(df)
                    _state[sym_key]["entry_status"] = entry_status

                    if signal:
                        sig_time_str = str(signal["time"])
                        last_sent    = _state[sym_key].get("last_sent_time")
                        if sig_time_str != last_sent:
                            _state[sym_key]["last_sent_time"] = sig_time_str
                            _state[sym_key]["last_signal"]    = signal
                            print(f"\n{'='*50}")
                            print(f"  *** {sym_key.upper()} {signal['type']} SIGNAL ***")
                            print(f"  Entry:{signal['entry']}  SL:{signal['sl']}")
                            print(f"  TP1:{signal['tp1']}  TP2:{signal['tp2']}  TP3:{signal['tp3']}")
                            print(f"{'='*50}\n")
                            add_signal_to_stats(signal, sym_key)
                            send_telegram(format_signal(signal, sym_key))
                            send_make(signal, sym_key)
                        else:
                            print(f"[INFO] {sym_key}: duplicate {signal['type']} — skip")
                    else:
                        print(f"[INFO] {sym_key}: no signal")

                    open_ct = len(get_open_positions(sym_key))
                    print(f"[INFO] {sym_key.upper()} — Bull:{entry_status['bull_stage_n']}/4  "
                          f"Bear:{entry_status['bear_stage_n']}/4  "
                          f"ATR:{entry_status['atr']}  Open:{open_ct}")

                except Exception as e:
                    print(f"[ERROR] {sym_key} scan: {e}")

        except KeyboardInterrupt:
            print("\n[INFO] Bot stopped")
            if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
                send_telegram("⛔ ICT Bot dihentikan.")
            break
        except Exception as e:
            print(f"[ERROR] Main loop: {e}")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
