import os
import json
import requests
import pandas as pd
import numpy as np

# ── 1. Настройки Telegram и вашего баланса ─────────────────
BOT_TOKEN = "9285814593:AAH-rHyIkjWHb_AaUUZJwdElXCyGNBY8QXI"
CHAT_ID   = "386091829"
BALANCE   = 200.0
STATE_FILE = "state.json"

PORTFOLIO = {
    "ETH-USDT-SWAP": {"name": "ETHUSDT.P", "use_ladder": True},
    "SUI-USDT-SWAP": {"name": "SUIUSDT.P", "use_ladder": True},
    "BTC-USDT-SWAP": {"name": "BTCUSDT.P", "use_ladder": False},
    "BNB-USDT-SWAP": {"name": "BNBUSDT.P", "use_ladder": False},
}

DON_LEN   = 48
EMA_LEN   = 200
ADX_MIN   = 20
BE_ATR    = 2.0
TRAIL_ATR = 3.0

def send_telegram(text: str):
    url = "https://api." + "telegram.org" + f"/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
    print("Telegram status:", r.status_code, r.text)

def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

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
    r = requests.get(url, params={"instId": inst_id, "bar": "4H", "limit": 260}, timeout=15).json()
    rows = r.get("data", [])
    df = pd.DataFrame([x[:6] for x in rows], columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = df["ts"].astype(np.int64)
    df = df.sort_values("ts").reset_index(drop=True)
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)
    return df.iloc[:-1].reset_index(drop=True)

def process_symbol(inst_id: str, cfg: dict, state: dict):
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

    df["upper_ch"] = df["high"].rolling(DON_LEN).max().shift(1)
    df["lower_ch"] = df["low"].rolling(DON_LEN).min().shift(1)

    last = df.iloc[-1]
    o, h, l, c = last["open"], last["high"], last["low"], last["close"]
    atr, adx, ema = last["atr"], last["adx"], last["ema200"]
    up_ch, lo_ch = last["upper_ch"], last["lower_ch"]

    pos = state.get(inst_id)

    # ── А. Сопровождение уже открытой сделки ─────────────────
    if pos:
        p_dir   = pos["dir"]
        entry_p = pos["entry"]
        cur_sl  = pos["sl"]
        be_lvl  = pos["be_trigger"]
        be_done = pos["be_done"]

        # 1. Проверка, не выбило ли стоп на прошедшей 4H свече
        if (p_dir == "LONG" and l <= cur_sl) or (p_dir == "SHORT" and h >= cur_sl):
            del state[inst_id]
            res_txt = "в безубыток / плюс ✅" if be_done else "по начальному стопу ❌"
            return (
                f"🛑 <b>ЗАКРЫТИЕ ПО СТОПУ: {cfg['name']} ({p_dir})</b>\n"
                f"• Сделка закрыта {res_txt} на уровне <code>{cur_sl:.4f}</code>\n"
                f"• Поиск новых сигналов по монете снова активен."
            )

        updates = []
        new_sl = cur_sl

        # 2. Проверка достижения безубытка (+2.0 ATR)
        if not be_done:
            if (p_dir == "LONG" and h >= be_lvl) or (p_dir == "SHORT" and l <= be_lvl):
                be_price = entry_p * (1.0015 if p_dir == "LONG" else 0.9985)
                if (p_dir == "LONG" and be_price > new_sl) or (p_dir == "SHORT" and be_price < new_sl):
                    new_sl = be_price
                pos["be_done"] = True
                updates.append("🛡 <b>Сработал БЕЗУБЫТОК!</b>")

        # 3. Расчёт нового трейлинг-стопа (3.0 ATR)
        trail_candidate = (h - atr * TRAIL_ATR) if p_dir == "LONG" else (l + atr * TRAIL_ATR)
        if (p_dir == "LONG" and trail_candidate > new_sl) or (p_dir == "SHORT" and trail_candidate < new_sl):
            new_sl = trail_candidate
            updates.append("📈 <b>Подтяните Трейлинг-стоп!</b>")

        if updates:
            pos["sl"] = new_sl
            state[inst_id] = pos
            return (
                f"⚙️ <b>СОПРОВОЖДЕНИЕ: {cfg['name']} ({p_dir})</b>\n"
                + "\n".join(updates) + "\n"
                f"• <b>Цена входа:</b> <code>{entry_p:.4f}</code>\n"
                f"• <b>Новый Стоп-лосс на Bybit:</b> <code>{new_sl:.4f}</code>"
            )
        return None

    # ── Б. Поиск нового сигнала на вход (если позиции нет) ───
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

    # Сохраняем новую открытую сделку в память бота
    state[inst_id] = {
        "dir": signal_dir,
        "entry": c,
        "sl": sl_price,
        "be_trigger": be_price,
        "be_done": False
    }

    return (
        f"{emoji} <b>НОВЫЙ СИГНАЛ {signal_dir}: {cfg['name']} (4H)</b>\n"
        f"• <b>Режим:</b> {tier_name} (Риск {risk_pct}%)\n"
        f"• <b>ADX:</b> {adx:.1f} (Сильный тренд)\n"
        f"• <b>Цена входа:</b> <code>{c:.4f}</code>\n"
        f"• <b>Объём для Bybit:</b> <code>{qty:.3f}</code> монет (~{usdt_vol:.0f}$)\n"
        f"• <b>Стоп-лосс (SL):</b> <code>{sl_price:.4f}</code>\n"
        f"• <b>Перевод в БУ при:</b> <code>{be_price:.4f}</code>"
    )

def main():
    state = load_state()
    messages = []

    for inst_id, cfg in PORTFOLIO.items():
        try:
            msg = process_symbol(inst_id, cfg, state)
            if msg:
                messages.append(msg)
        except Exception as e:
            print(f"Ошибка {inst_id}: {e}")

    save_state(state)

    if messages:
        header = f"📊 <b>Отчёт по закрытию 4H свечи (Баланс: {BALANCE}$):</b>\n\n"
        send_telegram(header + "\n\n".join(messages))
    elif os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        active_list = ", ".join([PORTFOLIO[k]["name"] for k in state.keys()]) or "нет"
        send_telegram(f"✅ Бот v2 обновлён и работает! Активных сделок в памяти: {active_list}.")
    else:
        print("Новых сигналов и изменений по стопам нет.")

if __name__ == "__main__":
    main()
