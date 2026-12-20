import os
import time
import math
import requests
from datetime import datetime, timezone, timedelta

# === НАСТРОЙКИ СТРАТЕГИИ (SQUEEZE BREAKOUT v3.2) ===
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

DEPOSIT_USD = 200.0      # Текущий депозит ($)
RISK_PCT = 6.0           # Риск на сделку (%)
MAX_LEV = 15.0           # Макс. плечо (Isolated)
RR_RATIO = 3.5           # Соотношение TP / SL

LEN_BB = 20
MULT_BB = 2.0
MULT_KC = 1.5
MIN_SQZ_BARS = 4
VOL_MULT = 1.15
ADX_MIN = 18.0
EMA_LEN = 100

# Рабочие связки (Символ, ТФ в минутах, Округление Qty, Округление цены)
PAIRS = [
    {"symbol": "BTCUSDT", "tf": "5",  "qty_dec": 3, "price_dec": 1},
    {"symbol": "ETHUSDT", "tf": "15", "qty_dec": 2, "price_dec": 2},
    {"symbol": "BNBUSDT", "tf": "5",  "qty_dec": 2, "price_dec": 2},
]

# Окно свежести закрытой свечи (в секундах) с учетом задержек cron на GitHub
FRESHNESS_SEC = 450


def send_telegram(text: str) -> None:
    if not BOT_TOKEN or not CHAT_ID:
        print("Ошибка: не заданы BOT_TOKEN или CHAT_ID")
        return
    url = f"https://telegram.org{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()


def fetch_klines(symbol: str, interval: str, limit: int = 250) -> list:
    url = "https://bybit.com"
    params = {
        "category": "linear",
        "symbol": symbol,
        "interval": interval,
        "limit": limit,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if data.get("retCode") != 0:
        raise RuntimeError(f"Bybit API error for {symbol}: {data.get('retMsg')}")

    raw = list(reversed(data["result"]["list"]))
    candles = []
    for row in raw:
        candles.append({
            "ts": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
        })
    return candles


def calc_sma(values: list, period: int) -> list:
    res = [None] * len(values)
    for i in range(period - 1, len(values)):
        res[i] = sum(values[i - period + 1 : i + 1]) / period
    return res


def calc_stdev(values: list, period: int) -> list:
    res = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1 : i + 1]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        res[i] = math.sqrt(var)
    return res


def calc_ema(values: list, period: int) -> list:
    alpha = 2.0 / (period + 1)
    ema = [values[0]]
    for val in values[1:]:
        ema.append(alpha * val + (1.0 - alpha) * ema[-1])
    return ema


def calc_rma(values: list, period: int) -> list:
    alpha = 1.0 / period
    rma = [values[0]]
    for val in values[1:]:
        rma.append(alpha * val + (1.0 - alpha) * rma[-1])
    return rma


def calc_adx(highs: list, lows: list, closes: list, period: int = 14) -> list:
    tr_list = [highs[0] - lows[0]]
    plus_dm = [0.0]
    minus_dm = [0.0]

    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]

        p_dm = up_move if (up_move > down_move and up_move > 0) else 0.0
        m_dm = down_move if (down_move > up_move and down_move > 0) else 0.0

        tr_list.append(tr)
        plus_dm.append(p_dm)
        minus_dm.append(m_dm)

    rma_tr = calc_rma(tr_list, period)
    rma_plus = calc_rma(plus_dm, period)
    rma_minus = calc_rma(minus_dm, period)

    dx_list = []
    for i in range(len(closes)):
        if rma_tr[i] == 0:
            dx_list.append(0.0)
            continue
        p_di = 100.0 * (rma_plus[i] / rma_tr[i])
        m_di = 100.0 * (rma_minus[i] / rma_tr[i])
        denom = p_di + m_di
        dx = 100.0 * abs(p_di - m_di) / denom if denom != 0 else 0.0
        dx_list.append(dx)

    return calc_rma(dx_list, period)


def analyze_pair(cfg: dict) -> None:
    symbol = cfg["symbol"]
    tf = cfg["tf"]
    qty_dec = cfg["qty_dec"]
    price_dec = cfg["price_dec"]

    candles = fetch_klines(symbol, tf, limit=250)
    if len(candles) < EMA_LEN + 20:
        return

    closed_candles = candles[:-1]
    last = closed_candles[-1]

    tf_ms = int(tf) * 60 * 1000
    candle_close_ms = last["ts"] + tf_ms
    now_ms = int(time.time() * 1000)
    age_sec = (now_ms - candle_close_ms) / 1000.0

    if age_sec < 0 or age_sec > FRESHNESS_SEC:
        print(f"[{symbol} {tf}m] Нет новой закрытой свечи (возраст: {age_sec:.0f}с)")
        return

    closes = [c["close"] for c in closed_candles]
    highs = [c["high"] for c in closed_candles]
    lows = [c["low"] for c in closed_candles]
    vols = [c["volume"] for c in closed_candles]

    basis_arr = calc_sma(closes, LEN_BB)
    stdev_arr = calc_stdev(closes, LEN_BB)
    vol_sma_arr = calc_sma(vols, 20)
    ema_arr = calc_ema(closes, EMA_LEN)
    adx_arr = calc_adx(highs, lows, closes, 14)

    tr_list = [highs[0] - lows[0]] + [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(closes))
    ]
    atr_arr = calc_rma(tr_list, LEN_BB)

    sqz_counts = [0] * len(closed_candles)
    for i in range(LEN_BB, len(closed_candles)):
        basis = basis_arr[i]
        std = stdev_arr[i]
        rng_kc = atr_arr[i] * MULT_KC
        upper_bb = basis + std * MULT_BB
        lower_bb = basis - std * MULT_BB
        is_sqz = (upper_bb < basis + rng_kc) and (lower_bb > basis - rng_kc)
        sqz_counts[i] = (sqz_counts[i - 1] + 1) if is_sqz else 0

    idx = len(closed_candles) - 1
    had_good_squeeze = (sqz_counts[idx] >= MIN_SQZ_BARS) or (sqz_counts[idx - 1] >= MIN_SQZ_BARS)

    close_p = closes[idx]
    high_p = highs[idx]
    low_p = lows[idx]
    basis_p = basis_arr[idx]
    upper_bb_p = basis_p + stdev_arr[idx] * MULT_BB
    lower_bb_p = basis_p - stdev_arr[idx] * MULT_BB
    ema_p = ema_arr[idx]
    adx_p = adx_arr[idx]
    vol_ratio = vols[idx] / vol_sma_arr[idx] if vol_sma_arr[idx] else 0.0
    vol_spike = vol_ratio >= VOL_MULT

    long_sig = (
        had_good_squeeze
        and close_p > upper_bb_p
        and close_p > ema_p
        and vol_spike
        and adx_p >= ADX_MIN
    )
    short_sig = (
        had_good_squeeze
        and close_p < lower_bb_p
        and close_p < ema_p
        and vol_spike
        and adx_p >= ADX_MIN
    )

    print(
        f"[{symbol} {tf}m] Close={close_p} | SQZ={sqz_counts[idx - 1]}->{sqz_counts[idx]} | "
        f"ADX={adx_p:.1f} | Vol={vol_ratio:.2f}x | Long={long_sig} | Short={short_sig}"
    )

    if not long_sig and not short_sig:
        return

    min_tick = 10 ** (-price_dec)
    risk_usd = DEPOSIT_USD * (RISK_PCT / 100.0)

    if long_sig:
        side_badge = "🟢 <b>ВХОД ЛОНГ</b>"
        stop_dist = max(close_p - min(basis_p, low_p) * 0.999, min_tick * 10)
        sl_price = close_p - stop_dist
        tp_price = close_p + stop_dist * RR_RATIO
        be_trigger = close_p + (tp_price - close_p) * 0.5
        be_sl = close_p * 1.001
    else:
        side_badge = "🔴 <b>ВХОД ШОРТ</b>"
        stop_dist = max(max(basis_p, high_p) * 1.001 - close_p, min_tick * 10)
        sl_price = close_p + stop_dist
        tp_price = close_p - stop_dist * RR_RATIO
        be_trigger = close_p - (close_p - tp_price) * 0.5
        be_sl = close_p * 0.999

    qty = min(risk_usd / stop_dist, (DEPOSIT_USD * MAX_LEV) / close_p)
    qty = round(qty, qty_dec)
    pos_usd = qty * close_p
    margin_usd = pos_usd / MAX_LEV

    msk_time = datetime.fromtimestamp(candle_close_ms / 1000, tz=timezone(timedelta(hours=3))).strftime("%H:%M МСК")

    msg = (
        f"{side_badge} | <b>{symbol}</b> ({tf}m)\n"
        f"⏱ Свеча закрыта: <code>{msk_time}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>Статус:</b> В СДЕЛКЕ\n"
        f"💵 <b>Размер входа ($):</b> <code>${pos_usd:.2f}</code> (Маржа: ${margin_usd:.2f})\n"
        f"🪙 <b>Количество монет:</b> <code>{qty:.{qty_dec}f}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 <b>Цена входа:</b> <code>{close_p:.{price_dec}f}</code>\n"
        f"✅ <b>Take Profit (TP):</b> <code>{tp_price:.{price_dec}f}</code>\n"
        f"🛑 <b>Stop Loss (SL):</b> <code>{sl_price:.{price_dec}f}</code>\n"
        f"🛡 <b>БУ (+0.1%):</b> при цене <code>{be_trigger:.{price_dec}f}</code> → SL на <code>{be_sl:.{price_dec}f}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📈 ADX: {adx_p:.1f} | Vol: {vol_ratio:.2f}x | Риск: -${risk_usd:.2f} (15x)"
    )

    send_telegram(msg)


def main() -> None:
    for cfg in PAIRS:
        try:
            analyze_pair(cfg)
        except Exception as exc:
            print(f"Ошибка при обработке {cfg['symbol']}: {exc}")


if __name__ == "__main__":
    main()
