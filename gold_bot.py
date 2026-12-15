import os
import json
import requests
import pandas as pd
import yfinance as yf
from datetime import datetime
import pytz

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
STATE_FILE = "gold_state.json"

def send_tg(msg):
    if TOKEN and CHAT_ID:
        p1 = "https://" + "api." + "telegram.org"
        p2 = "/b" + "ot" + TOKEN + "/sendMessage"
        requests.post(p1 + p2, data={"chat_id": CHAT_ID, "text": msg}, timeout=10)

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"date": "", "active_trade": None, "trades": [], "signals_log": [], "audit_done": False}

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def compute_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def run_gold():
    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.now(ist)
    today_str = now.strftime("%Y-%m-%d")
    hr_min = now.hour * 100 + now.minute

    if now.weekday() >= 5 or not (915 <= hr_min <= 2315):
        return

    state = load_state()
    if state.get("date") != today_str:
        state = {"date": today_str, "active_trade": None, "trades": [], "signals_log": [], "audit_done": False}

    df = yf.download("GC=F", period="2d", interval="5m", progress=False)
    if df.empty or len(df) < 30:
        return
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    dxy = yf.download("DX-Y.NYB", period="1d", interval="5m", progress=False)
    dxy_change = 0.0
    if not dxy.empty and len(dxy) >= 4:
        if isinstance(dxy.columns, pd.MultiIndex):
            dxy.columns = dxy.columns.get_level_values(0)
        dxy_change = float(((dxy["Close"].iloc[-1] - dxy["Close"].iloc[-4]) / dxy["Close"].iloc[-4]) * 100)

    df["EMA20"] = df["Close"].ewm(span=20).mean()
    df["VWAP"] = (df["Close"] * df["Volume"]).cumsum() / df["Volume"].cumsum()
    df["RSI"] = compute_rsi(df["Close"])
    df["AvgVol"] = df["Volume"].rolling(10).mean()

    curr = df.iloc[-1]
    price = float(curr["Close"])
    high_c = float(curr["High"])
    low_c = float(curr["Low"])
    open_c = float(curr["Open"])
    vol = float(curr["Volume"])
    avg_vol = float(curr["AvgVol"]) if pd.notna(curr["AvgVol"]) and curr["AvgVol"] > 0 else 1.0
    ema20 = float(curr["EMA20"])
    vwap = float(curr["VWAP"])
    rsi = float(curr["RSI"]) if pd.notna(curr["RSI"]) else 50.0

    hr_high = float(df["High"].iloc[-13:-1].max())
    hr_low = float(df["Low"].iloc[-13:-1].min())
    squeeze_range = float(df["High"].iloc[-18:-1].max() - df["Low"].iloc[-18:-1].min())
    normal_range = float(df["High"].iloc[-40:-18].max() - df["Low"].iloc[-40:-18].min())

    candle_len = max(high_c - low_c, 0.01)
    body_pct = round((abs(price - open_c) / candle_len) * 100, 1)
    vol_ratio = round(vol / avg_vol, 2)

    # 1. सक्रिय पेपर-ट्रेड की जांच
    if state["active_trade"]:
        t = state["active_trade"]
        hit_status = None
        if t["dir"] == "BUY":
            if high_c >= t["target"]:
                hit_status = "TARGET_HIT"
            elif low_c <= t["sl"]:
                hit_status = "SL_HIT"
        else:
            if low_c <= t["target"]:
                hit_status = "TARGET_HIT"
            elif high_c >= t["sl"]:
                hit_status = "SL_HIT"

        if hit_status:
            t["exit_time"] = now.strftime("%I:%M %p")
            t["status"] = hit_status
            pts = abs(t["target"] - t["entry"]) if hit_status == "TARGET_HIT" else -abs(t["entry"] - t["sl"])
            t["pts"] = round(pts, 2)
            state["trades"].append(t)
            state["active_trade"] = None
            wins = len([x for x in state["trades"] if x["status"] == "TARGET_HIT"])
            tot = len(state["trades"])
            emoji = "🎯" if hit_status == "TARGET_HIT" else "🛑"
            send_tg(
                f"{emoji} GOLD AUTO-PAPER TRADE बंद ({hit_status})\n"
                f"दिशा: {t['dir']} | Entry: {t['entry']} -> Exit: {t['target'] if hit_status=='TARGET_HIT' else t['sl']}\n"
                f"नतीजा: {t['pts']:+} USD पॉइंट | आज का स्कोर: {wins}/{tot} जीत\n"
                f"📌 जिन फॉर्मूलों ने इसे पकड़ा था:\n{t['matched_formulas']}"
            )
            save_state(state)

    # 2. नए ब्रेकआउट की जांच (सुबह 9:20 से रात 10:30 तक)
    if state["active_trade"] is None and 920 <= hr_min <= 2230:
        bull_checks = {
            "1. VWAP + 20-EMA के ऊपर": price > vwap and price > ema20,
            "2. 1-Hour High ब्रेकआउट": price > hr_high,
            "3. Volume विस्फोट (1.5x+)": vol_ratio >= 1.5,
            "4. 15m संकरा डिब्बा (Squeeze)": squeeze_range < (normal_range * 0.85),
            "5. मज़बूत बॉडी कैंडल (60%+)": price > open_c and body_pct >= 60,
            "6. RSI तेज़ (55+)": rsi >= 55,
            "7. US Dollar (DXY) कमज़ोर": dxy_change < 0
        }
        bear_checks = {
            "1. VWAP + 20-EMA के नीचे": price < vwap and price < ema20,
            "2. 1-Hour Low ब्रेकआउट": price < hr_low,
            "3. Volume विस्फोट (1.5x+)": vol_ratio >= 1.5,
            "4. 15m संकरा डिब्बा (Squeeze)": squeeze_range < (normal_range * 0.85),
            "5. मज़बूत बॉडी कैंडल (60%+)": price < open_c and body_pct >= 60,
            "6. RSI कमज़ोर (45-)": rsi <= 45,
            "7. US Dollar (DXY) मज़बूत": dxy_change > 0
        }

        bull_score = sum(bull_checks.values())
        bear_score = sum(bear_checks.values())

        if bull_score >= 5 and bull_checks["1. VWAP + 20-EMA के ऊपर"] and bull_checks["2. 1-Hour High ब्रेकआउट"]:
            passed = "\n".join([f"✅ {k}" for k, v in bull_checks.items() if v])
            sl_p = round(price - max(candle_len * 1.5, 4.0), 2)
            tgt_p = round(price + max(candle_len * 2.5, 7.0), 2)
            state["active_trade"] = {
                "time": now.strftime("%I:%M %p"), "dir": "BUY", "entry": round(price, 2),
                "sl": sl_p, "target": tgt_p, "matched_formulas": passed
            }
            state["signals_log"].append({"time": now.strftime("%I:%M %p"), "dir": "BUY", "matched": passed})
            send_tg(
                f"🪙 GOLD AUTO-ALERT & PAPER BUY ({now.strftime('%I:%M %p')})\n"
                f"Entry: {round(price, 2)} | Target: {tgt_p} | SL: {sl_p}\n"
                f"इन {bull_score}/7 फॉर्मूलों ने रैली पकड़ी:\n{passed}"
            )
            save_state(state)

        elif bear_score >= 5 and bear_checks["1. VWAP + 20-EMA के नीचे"] and bear_checks["2. 1-Hour Low ब्रेकआउट"]:
            passed = "\n".join([f"✅ {k}" for k, v in bear_checks.items() if v])
            sl_p = round(price + max(candle_len * 1.5, 4.0), 2)
            tgt_p = round(price - max(candle_len * 2.5, 7.0), 2)
            state["active_trade"] = {
                "time": now.strftime("%I:%M %p"), "dir": "SELL", "entry": round(price, 2),
                "sl": sl_p, "target": tgt_p, "matched_formulas": passed
            }
            state["signals_log"].append({"time": now.strftime("%I:%M %p"), "dir": "SELL", "matched": passed})
            send_tg(
                f"🪙 GOLD AUTO-ALERT & PAPER SELL ({now.strftime('%I:%M %p')})\n"
                f"Entry: {round(price, 2)} | Target: {tgt_p} | SL: {sl_p}\n"
                f"इन {bear_score}/7 फॉर्मूलों ने रैली पकड़ी:\n{passed}"
            )
            save_state(state)

    # 3. रात 11:00 PM पर पोस्ट-मार्केट ऑडिट रिपोर्ट
    if hr_min >= 2300 and not state["audit_done"]:
        today_df = df[df.index.tz_convert(ist).strftime("%Y-%m-%d") == today_str]
        if len(today_df) > 10:
            today_df = today_df.copy()
            today_df["Move15m"] = today_df["Close"] - today_df["Close"].shift(3)
            max_idx = today_df["Move15m"].abs().idxmax()
            big_row = today_df.loc[max_idx]
            big_move = round(float(big_row["Move15m"]), 2)
            big_time = max_idx.tz_convert(ist).strftime("%I:%M %p")

            b_vol = round(float(big_row["Volume"]) / max(float(big_row["AvgVol"]), 1.0), 2)
            b_vwap = "पास ✅" if (big_move > 0 and big_row["Close"] > big_row["VWAP"]) or (big_move < 0 and big_row["Close"] < big_row["VWAP"]) else "फेल ❌"
            b_rsi = round(float(big_row["RSI"]), 1)

            wins = len([x for x in state["trades"] if x["status"] == "TARGET_HIT"])
            tot = len(state["trades"])
            caught_txt = f"आज बॉट ने कुल {tot} ट्रेड लिए ({wins} जीत)।" if tot > 0 else "आज बॉट ने कोई ट्रेड नहीं लिया (रैली छूट गई)।"

            send_tg(
                f"📊 GOLD पोस्ट-मार्केट ऑडिट ({today_str})\n"
                f"1. सबसे बड़ी 15m रैली: {big_time} पर {big_move:+} USD पॉइंट\n"
                f"2. बॉट प्रदर्शन: {caught_txt}\n"
                f"3. उस बड़ी रैली के समय फॉर्मूला स्थिति:\n"
                f"• VWAP दिशा: {b_vwap}\n"
                f"• Volume शक्ति: {b_vol}x (नियम 1.5x)\n"
                f"• RSI स्तर: {b_rsi}"
            )
        state["audit_done"] = True
        save_state(state)

if __name__ == "__main__":
    send_tg("🔔 टेस्ट सफल! आपका Auto Market Radar Bot (@goldniftybot) 100% काम कर रहा है।")
    run_gold()

