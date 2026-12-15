import os
import json
import requests
import pandas as pd
import yfinance as yf
from datetime import datetime
import pytz

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
STATE_FILE = "nifty_state.json"

def send_tg(msg):
    if TOKEN and CHAT_ID:
        p1 = "https://" + "api." + "telegram.org"
        p2 = "/b" + "ot" + TOKEN + "/sendMessage"
        requests.post(p1 + p2, data={"chat_id": CHAT_ID, "text": msg}, timeout=10)

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"date": "", "active_trade": None, "trades": [], "audit_done": False}

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def compute_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def run_nifty():
    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.now(ist)
    today_str = now.strftime("%Y-%m-%d")
    hr_min = now.hour * 100 + now.minute

    if now.weekday() >= 5 or not (920 <= hr_min <= 1535):
        return

    state = load_state()
    if state.get("date") != today_str:
        state = {"date": today_str, "active_trade": None, "trades": [], "audit_done": False}

    df = yf.download("^NSEI", period="5d", interval="5m", progress=False)
    if df.empty or len(df) < 30:
        return
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    vix = yf.download("^INDIAVIX", period="2d", interval="5m", progress=False)
    vix_chg = 0.0
    if not vix.empty and len(vix) >= 4:
        if isinstance(vix.columns, pd.MultiIndex):
            vix.columns = vix.columns.get_level_values(0)
        vix_chg = float(((vix["Close"].iloc[-1] - vix["Close"].iloc[-4]) / vix["Close"].iloc[-4]) * 100)

    df["EMA20"] = df["Close"].ewm(span=20).mean()
    df["RSI"] = compute_rsi(df["Close"])

    df_ist = df.copy()
    df_ist.index = df_ist.index.tz_convert(ist)
    today_df = df_ist[df_ist.index.strftime("%Y-%m-%d") == today_str]
    prev_df = df_ist[df_ist.index.strftime("%Y-%m-%d") < today_str]

    if len(today_df) < 3 or prev_df.empty:
        return

    last_day = prev_df.index.strftime("%Y-%m-%d").unique()[-1]
    yest_df = prev_df[prev_df.index.strftime("%Y-%m-%d") == last_day]
    pdh = float(yest_df["High"].max())
    pdl = float(yest_df["Low"].min())

    orb_df = today_df.iloc[:6]
    orb_high = float(orb_df["High"].max())
    orb_low = float(orb_df["Low"].min())

    day_high_prev = float(today_df["High"].iloc[:-1].max())
    day_low_prev = float(today_df["Low"].iloc[:-1].min())

    curr = today_df.iloc[-1]
    price = float(curr["Close"])
    high_c = float(curr["High"])
    low_c = float(curr["Low"])
    open_c = float(curr["Open"])
    ema20 = float(curr["EMA20"])
    rsi = float(curr["RSI"]) if pd.notna(curr["RSI"]) else 50.0
    candle_len = max(high_c - low_c, 1.0)
    body_pct = round((abs(price - open_c) / candle_len) * 100, 1)

    # 1. सक्रिय पेपर-ट्रेड की जांच
    if state["active_trade"]:
        t = state["active_trade"]
        hit_status = None
        if t["dir"] == "BUY CALL":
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
            pts = 60 if hit_status == "TARGET_HIT" else -35
            t["pts"] = pts
            state["trades"].append(t)
            state["active_trade"] = None
            wins = len([x for x in state["trades"] if x["status"] == "TARGET_HIT"])
            tot = len(state["trades"])
            emoji = "🎯" if hit_status == "TARGET_HIT" else "🛑"
            send_tg(
                f"{emoji} NIFTY AUTO-PAPER TRADE बंद ({hit_status})\n"
                f"सिग्नल: {t['dir']} | Entry: {t['entry']} -> Exit: {t['target'] if hit_status=='TARGET_HIT' else t['sl']}\n"
                f"नतीजा: {pts:+} पॉइंट | आज का स्कोर: {wins}/{tot} जीत\n"
                f"📌 जिन फॉर्मूलों ने इसे पकड़ा था:\n{t['matched_formulas']}"
            )
            save_state(state)

    # 2. नए ब्रेकआउट की जांच (सुबह 9:45 से दोपहर 3:10 तक)
    if state["active_trade"] is None and 945 <= hr_min <= 1510:
        call_checks = {
            "1. 20-EMA के ऊपर मज़बूत क्लोज़": price > ema20,
            "2. Opening Range (9:45) High ब्रेक": price > orb_high,
            "3. आज का Day High टूटा": price > day_high_prev,
            "4. कल का High (PDH) टूटा": price > pdh,
            "5. मज़बूत हरी कैंडल (20+ pt, 60% बॉडी)": (price - open_c) >= 20 and body_pct >= 60,
            "6. RSI तेज़ (58+)": rsi >= 58,
            "7. India VIX शांत/गिरता हुआ": vix_chg <= 0.5
        }
        put_checks = {
            "1. 20-EMA के नीचे मज़बूत क्लोज़": price < ema20,
            "2. Opening Range (9:45) Low ब्रेक": price < orb_low,
            "3. आज का Day Low टूटा": price < day_low_prev,
            "4. कल का Low (PDL) टूटा": price < pdl,
            "5. मज़बूत लाल कैंडल (20+ pt, 60% बॉडी)": (open_c - price) >= 20 and body_pct >= 60,
            "6. RSI कमज़ोर (42-)": rsi <= 42,
            "7. India VIX उछलता हुआ (+1%+)": vix_chg >= 1.0
        }

        c_score = sum(call_checks.values())
        p_score = sum(put_checks.values())

        if c_score >= 4 and call_checks["1. 20-EMA के ऊपर मज़बूत क्लोज़"] and call_checks["3. आज का Day High टूटा"]:
            passed = "\n".join([f"✅ {k}" for k, v in call_checks.items() if v])
            sl_p = round(price - 35, 1)
            tgt_p = round(price + 60, 1)
            state["active_trade"] = {
                "time": now.strftime("%I:%M %p"), "dir": "BUY CALL", "entry": round(price, 1),
                "sl": sl_p, "target": tgt_p, "matched_formulas": passed
            }
            send_tg(
                f"📈 NIFTY AUTO-ALERT & PAPER CALL ({now.strftime('%I:%M %p')})\n"
                f"Spot Entry: {round(price, 1)} | Target: {tgt_p} | SL: {sl_p}\n"
                f"इन {c_score}/7 फॉर्मूलों ने रैली पकड़ी:\n{passed}"
            )
            save_state(state)

        elif p_score >= 4 and put_checks["1. 20-EMA के नीचे मज़बूत क्लोज़"] and put_checks["3. आज का Day Low टूटा"]:
            passed = "\n".join([f"✅ {k}" for k, v in put_checks.items() if v])
            sl_p = round(price + 35, 1)
            tgt_p = round(price - 60, 1)
            state["active_trade"] = {
                "time": now.strftime("%I:%M %p"), "dir": "BUY PUT", "entry": round(price, 1),
                "sl": sl_p, "target": tgt_p, "matched_formulas": passed
            }
            send_tg(
                f"📉 NIFTY AUTO-ALERT & PAPER PUT ({now.strftime('%I:%M %p')})\n"
                f"Spot Entry: {round(price, 1)} | Target: {tgt_p} | SL: {sl_p}\n"
                f"इन {p_score}/7 फॉर्मूलों ने रैली पकड़ी:\n{passed}"
            )
            save_state(state)

    # 3. दोपहर 3:25 PM पर पोस्ट-मार्केट ऑडिट रिपोर्ट
    if hr_min >= 1525 and not state["audit_done"]:
        t_df = today_df.copy()
        t_df["Move15m"] = t_df["Close"] - t_df["Close"].shift(3)
        max_idx = t_df["Move15m"].abs().idxmax()
        big_row = t_df.loc[max_idx]
        big_move = round(float(big_row["Move15m"]), 1)
        big_time = max_idx.strftime("%I:%M %p")

        wins = len([x for x in state["trades"] if x["status"] == "TARGET_HIT"])
        tot = len(state["trades"])
        caught_txt = f"आज बॉट ने कुल {tot} ट्रेड लिए ({wins} जीत)।" if tot > 0 else "आज बॉट ने कोई ट्रेड नहीं लिया (रैली छूट गई)।"

        send_tg(
            f"📊 NIFTY पोस्ट-मार्केट ऑडिट ({today_str})\n"
            f"1. आज की सबसे बड़ी 15m रैली: {big_time} पर {big_move:+} पॉइंट\n"
            f"2. बॉट प्रदर्शन: {caught_txt}\n"
            f"3. उस बड़ी रैली के समय RSI स्तर: {round(float(big_row['RSI']), 1)}"
        )
        state["audit_done"] = True
        save_state(state)

if __name__ == "__main__":
    run_nifty()
