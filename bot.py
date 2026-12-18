import os
import requests
import pandas as pd
import numpy as np

# ── 1. Настройки Telegram и вашего баланса ─────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "9285814593:AAH-rHyIkjWHb_AaUUZJwdElXCyGNBY8QXI")
CHAT_ID   = os.getenv("CHAT_ID",   "386091829")
BALANCE   = float(os.getenv("MY_BALANCE", "200.0"))  # Ваш текущий баланс (USDT)

# Гибридный портфель: True = 6-ступенчатая лестница (ETH, SUI), False = ровный риск 3% (BTC, BNB)
PORTFOLIO = {
    "ETH-USDT-SWAP": {"name": "ETHUSDT.P", "use_ladder": True},
    "SUI-USDT-SWAP": {"name": "SUIUSDT.P", "use_ladder": True},
    "BTC-USDT-SWAP": {"name": "BTCUSDT.P", "use_ladder": False},
    "BNB-USDT-SWAP": {"name": "BNBUSDT.P", "use_ladder": False},
}

# Параметры стратегии TrendTrail 4H PRO v3
DON_LEN    = 48
EMA_LEN    = 200
ADX_MIN    = 20
BE_ATR     = 2.0
TRAIL_ATR  = 3.0

def send_telegram(text: str):
    url = "https://telegram.org" + f"/bot{BOT_TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=10)

def get_risk_params(balance: float, use_ladder: bool):
    if not use_ladder:
        return 3.0, 2.0, "Ровный режим (3.0%)"
    if balance >= 450.0:
        return 5.0, 3.0, "Ступень 6 (450$+)"
    elif balance >= 400.0:
        return 4.5, 3.0, "Ступень 5 (400$+)"
    elif balance >= 350.0:
        return 4.5, 2.5, "Ступень 4 (350$+)"
    elif balance >= 300.0:
        return 4.0, 2.5, "Ступень 3 (300$+)"
    elif balance >= 250.0:
        return 4.0, 2.5, "Ступень 2 (250$+)"
    return 3.0, 2.0, "Ступень 1 (Старт)"

def fetch_4h_candles(inst_id: str) -> pd.DataFrame:
    url = "https://okx.com" + "/api/v5/market/candles"
    r = requests.get(url, params={"instId": inst_id, "bar": "4H", "limit": 260}, timeout=10).json()
    rows = r.get("data", [])
    df = pd.DataFrame([x[:6] for x in rows], columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = df["ts"].astype(np.int64)
    df = df.sort_values("ts").reset_index(drop=True)
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)
    # Отбрасываем последнюю (ещё не закрытую) свечу, берём только закрытые!
    return df.iloc[:-1].reset_index(drop=True)

def check_symbol(inst_id: str, cfg: dict):
    df = fetch_4h_candles(inst_id)
    df["ema200"] = df["close"].ewm(span=EMA_LEN, adjust=False).mean()

    prev_c = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_c).abs(),
        (df["low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    up_m = df["high"].diff()
    dn_m = -df["low"].diff()
    p_dm = np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0)
    m_dm = np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0)
    p_di = 100 * pd.Series(p_dm).ewm(alpha=1/14, adjust=False).mean() / df["atr"]
    m_di = 100 * pd.Series(m_dm).ewm(alpha=1/14, adjust=False).mean() / df["atr"]
    dx = (abs(p_di - m_di) / (p_di + m_di).replace(0, np.nan)) * 100
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean()

    # Канал Дончиана за 48 закрытых баров ДО последней закрытой свечи
    df["upper_ch"] = df["high"].rolling(DON_LEN).max().shift(1)
    df["lower_ch"] = df["low"].rolling(DON_LEN).min().shift(1)

    last = df.iloc[-1]
    c, atr, adx, ema = last["close"], last["atr"], last["adx"], last["ema200"]
    up_ch, lo_ch = last["upper_ch"], last["lower_ch"]

    if adx <= ADX_MIN:
        return None

    signal_dir = None
    if c > up_ch and c > ema:
        signal_dir = "LONG"
    elif c < lo_ch and c < ema:
        signal_dir = "SHORT"

    if not signal_dir:
        return None

    risk_pct, max_lev, tier_name = get_risk_params(BALANCE, cfg["use_ladder"])
    sl_dist = atr * TRAIL_ATR
    be_dist = atr * BE_ATR

    risk_qty = (BALANCE * (risk_pct / 100.0)) / sl_dist
    max_qty  = (BALANCE * max_lev) / c
    qty      = min(risk_qty, max_qty)
    usdt_vol = qty * c

    if signal_dir == "LONG":
        sl_price = c - sl_dist
        be_price = c + be_dist
        emoji = "🟢"
    else:
        sl_price = c + sl_dist
        be_price = c - be_dist
        emoji = "🔴"

    return (
        f"{emoji} <b>СИГНАЛ {signal_dir}: {cfg['name']} (4H)</b>\n"
        f"• <b>Режим:</b> {tier_name} (Риск {risk_pct}%)\n"
        f"• <b>ADX:</b> {adx:.1f} (Сильный тренд)\n"
        f"• <b>Цена входа:</b> <code>{c:.4f}</code>\n"
        f"• <b>Объём для Bybit:</b> <code>{qty:.3f}</code> монет (~{usdt_vol:.0f}$)\n"
        f"• <b>Стоп-лосс (SL):</b> <code>{sl_price:.4f}</code>\n"
        f"• <b>Перевод в БУ при:</b> <code>{be_price:.4f}</code>"
    )

def main():
    signals = []
    for inst_id, cfg in PORTFOLIO.items():
        try:
            msg = check_symbol(inst_id, cfg)
            if msg:
                signals.append(msg)
        except Exception as e:
            print(f"Ошибка {inst_id}: {e}")

    if signals:
        header = f"📊 <b>Отчёт по закрытию 4H свечи (Баланс: {BALANCE}$):</b>\n\n"
        send_telegram(header + "\n\n".join(signals))
    else:
        print("Новых пробоев на этой 4H свече нет.")

if __name__ == "__main__":
    main()
