import os
import json
import requests
import pandas as pd

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

PAIRS = [
    {"symbol": "BTCUSDT", "interval": "5", "name": "BTCUSDT.P (5m)"},
    {"symbol": "ETHUSDT", "interval": "15", "name": "ETHUSDT.P (15m)"},
    {"symbol": "BNBUSDT", "interval": "5", "name": "BNBUSDT.P (5m)"}
]

BALANCE = 200.0
RISK_PCT = 6.0
MAX_LEV = 15.0
RR_RATIO = 3.5

STATE_FILE = "squeeze_state.json"

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)

def send_telegram(text):
    url = "https://api." + "telegram.org/bot" + BOT_TOKEN + "/sendMessage"
    requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"})

def get_bybit_klines(symbol, interval, limit=200):
    url = "https://api." + "bybit.com" + "/v5/market/kline"
    params = {"category": "linear", "symbol": symbol, "interval": interval, "limit": limit}
    res = requests.get(url, params=params, timeout=10).json()
    data = res["result"]["list"][::-1]
    df = pd.DataFrame(data, columns=["time", "open", "high", "low", "close", "volume", "turnover"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    df["time"] = df["time"].astype(int)
    return df

def calc_adx(df, period=14):
    high, low, close = df["high"], df["low"], df["close"]
    plus_dm = high.diff()
    minus_dm = -low.diff()
    plus_dm[plus_dm < 0] = 0
    minus_dm[minus_dm < 0] = 0
    plus_dm[plus_dm <= minus_dm] = 0
    minus_dm[minus_dm <= plus_dm] = 0

    tr1 = high - low
    tr2 = (high - close.shift()).abs()
    tr3 = (low - close.shift()).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = tr.ewm(alpha=1/period, adjust=False).mean()
    plus_di = 100 * (plus_dm.ewm(alpha=1/period, adjust=False).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(alpha=1/period, adjust=False).mean() / atr)
    dx = (abs(plus_di - minus_di) / (plus_di + minus_di)) * 100
    return dx.ewm(alpha=1/period, adjust=False).mean()

def analyze_pair(pair, state):
    df = get_bybit_klines(pair["symbol"], pair["interval"])
    df["basis"] = df["close"].rolling(20).mean()
    std = df["close"].rolling(20).std(ddof=0)
    df["upperBB"] = df["basis"] + 2.0 * std
    df["lowerBB"] = df["basis"] - 2.0 * std

    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift()).abs(),
        (df["low"] - df["close"].shift()).abs()
    ], axis=1).max(axis=1)
    df["atr20"] = tr.ewm(alpha=1/20, adjust=False).mean()
    df["upperKC"] = df["basis"] + 1.5 * df["atr20"]
    df["lowerKC"] = df["basis"] - 1.5 * df["atr20"]

    df["is_sqz"] = (df["upperBB"] < df["upperKC"]) & (df["lowerBB"] > df["lowerKC"])
    sqz_counts = []
    cnt = 0
    for val in df["is_sqz"]:
        cnt = cnt + 1 if val else 0
        sqz_counts.append(cnt)
    df["sqz_cnt"] = sqz_counts

    df["vol_avg"] = df["volume"].rolling(20).mean()
    df["ema100"] = df["close"].ewm(span=100, adjust=False).mean()
    df["adx"] = calc_adx(df, 14)

    bar = df.iloc[-2]
    prev_bar = df.iloc[-3]
    bar_id = str(int(bar["time"]))

    if state.get(pair["name"]) == bar_id:
        return

    had_sqz = (bar["sqz_cnt"] >= 4) or (prev_bar["sqz_cnt"] >= 4)
    vol_spike = bar["volume"] >= bar["vol_avg"] * 1.15
    adx_ok = bar["adx"] >= 18.0

    long_sig = had_sqz and (bar["close"] > bar["upperBB"]) and (bar["close"] > bar["ema100"]) and vol_spike and adx_ok
    short_sig = had_sqz and (bar["close"] < bar["lowerBB"]) and (bar["close"] < bar["ema100"]) and vol_spike and adx_ok

    if long_sig or short_sig:
        price = bar["close"]
        r_usd = BALANCE * (RISK_PCT / 100.0)
        if long_sig:
            sl = min(bar["basis"], bar["low"]) * 0.999
            dist = max(price - sl, price * 0.0005)
            sl = price - dist
            tp = price + dist * RR_RATIO
            side = "🟢 <b>SQUEEZE LONG</b>"
        else:
            sl = max(bar["basis"], bar["high"]) * 1.001
            dist = max(sl - price, price * 0.0005)
            sl = price + dist
            tp = price - dist * RR_RATIO
            side = "🔴 <b>SQUEEZE SHORT</b>"

        qty = min(r_usd / dist, (BALANCE * MAX_LEV) / price)
        usd_vol = qty * price
        be_price = price + (tp - price) * 0.5 if long_sig else price - (price - tp) * 0.5

        msg = (
            f"{side} | <b>{pair['name']}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💰 <b>Вход:</b> <code>{price:.4f}</code>\n"
            f"🎯 <b>Тейк (TP 1:3.5):</b> <code>{tp:.4f}</code>\n"
            f"🛑 <b>Стоп (SL):</b> <code>{sl:.4f}</code>\n"
            f"🛡 <b>Безубыток (50%):</b> <code>{be_price:.4f}</code>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>Объём (Qty):</b> <code>{qty:.3f}</code> (${usd_vol:.2f})\n"
            f"⚡ <b>Плечо:</b> {MAX_LEV:.0f}x (Isolated) | <b>Риск:</b> ${r_usd:.2f}"
        )
        send_telegram(msg)
        state[pair["name"]] = bar_id

if __name__ == "__main__":
    st = load_state()
    for p in PAIRS:
        try:
            analyze_pair(p, st)
        except Exception as e:
            print(f"Ошибка {p['name']}: {e}")
            send_telegram("✅ Тест связи: бот Squeeze активен!")

    save_state(st)
