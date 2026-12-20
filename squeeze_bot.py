import os, time, math, requests
from datetime import datetime, timezone, timedelta

BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
TEST_MODE = os.getenv("TEST_MODE", "false").lower() == "true"

DEPOSIT_USD, RISK_PCT, MAX_LEV, RR_RATIO = 200.0, 6.0, 15.0, 3.5
LEN_BB, MULT_BB, MULT_KC, MIN_SQZ_BARS = 20, 2.0, 1.5, 4
VOL_MULT, ADX_MIN, EMA_LEN, FRESHNESS_SEC = 1.15, 18.0, 100, 900

PAIRS = [
    {"symbol": "BTCUSDT", "okx": "BTC-USDT-SWAP", "tf": "5", "qty_dec": 3, "price_dec": 1},
    {"symbol": "ETHUSDT", "okx": "ETH-USDT-SWAP", "tf": "15", "qty_dec": 2, "price_dec": 2},
    {"symbol": "BNBUSDT", "okx": "BNB-USDT-SWAP", "tf": "5", "qty_dec": 2, "price_dec": 2},
]

TG_HOST = "".join(["https://", "api.", "tele", "gram.", "org"])
BYBIT_HOST = "".join(["https://", "api.", "by", "bit.", "com"])
OKX_HOST = "".join(["https://", "www.", "ok", "x.", "com"])

def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Не заданы BOT_TOKEN или CHAT_ID!")
    url = f"{TG_HOST}/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"Telegram API error ({r.status_code}): {r.text}")
    print("✅ Сообщение отправлено в Telegram!")

def fetch_klines(cfg, limit=250):
    sym, okx_id, tf = cfg["symbol"], cfg["okx"], cfg["tf"]
    try:
        r = requests.get(f"{BYBIT_HOST}/v5/market/kline", params={"category": "linear", "symbol": sym, "interval": tf, "limit": limit}, timeout=10)
        if r.status_code == 200 and r.json().get("retCode") == 0:
            return [{"ts": int(x[0]), "open": float(x[1]), "high": float(x[2]), "low": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in reversed(r.json()["result"]["list"])]
    except Exception:
        pass

    bar = f"{tf}m"
    r = requests.get(f"{OKX_HOST}/api/v5/market/candles", params={"instId": okx_id, "bar": bar, "limit": limit}, timeout=15)
    r.raise_for_status()
    data = r.json()
    if data.get("code") != "0":
        raise RuntimeError(f"OKX error: {data.get('msg')}")
    return [{"ts": int(x[0]), "open": float(x[1]), "high": float(x[2]), "low": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in reversed(data["data"])]

def sma(v, p):
    return [None]*(p-1) + [sum(v[i-p+1:i+1])/p for i in range(p-1, len(v))]

def stdev(v, p):
    out = [None]*(p-1)
    for i in range(p-1, len(v)):
        w = v[i-p+1:i+1]
        m = sum(w)/p
        out.append(math.sqrt(sum((x-m)**2 for x in w)/p))
    return out

def ema(v, p):
    a, res = 2.0/(p+1), [v[0]]
    for x in v[1:]: res.append(a*x + (1-a)*res[-1])
    return res

def rma(v, p):
    a, res = 1.0/p, [v[0]]
    for x in v[1:]: res.append(a*x + (1-a)*res[-1])
    return res

def calc_adx(h, l, c, p=14):
    tr, pdm, mdm = [h[0]-l[0]], [0.0], [0.0]
    for i in range(1, len(c)):
        tr.append(max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])))
        up, dn = h[i]-h[i-1], l[i-1]-l[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    rtr, rp, rm = rma(tr, p), rma(pdm, p), rma(mdm, p)
    dx = []
    for i in range(len(c)):
        if rtr[i] == 0: dx.append(0.0); continue
        pdi, mdi = 100*rp[i]/rtr[i], 100*rm[i]/rtr[i]
        dx.append(100*abs(pdi-mdi)/(pdi+mdi) if (pdi+mdi) != 0 else 0.0)
    return rma(dx, p)

def analyze_pair(cfg):
    sym, tf, qd, pd = cfg["symbol"], cfg["tf"], cfg["qty_dec"], cfg["price_dec"]
    candles = fetch_klines(cfg)
    if len(candles) < EMA_LEN + 20: return
    closed = candles[:-1]
    tf_ms, now_ms = int(tf)*60000, int(time.time()*1000)

    c = [x["close"] for x in closed]
    h = [x["high"] for x in closed]
    l = [x["low"] for x in closed]
    v = [x["volume"] for x in closed]

    basis_a, std_a, vsma_a = sma(c, LEN_BB), stdev(c, LEN_BB), sma(v, 20)
    ema_a, adx_a = ema(c, EMA_LEN), calc_adx(h, l, c, 14)
    tr = [h[0]-l[0]] + [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
    atr_a = rma(tr, LEN_BB)

    sqz = [0]*len(closed)
    for i in range(LEN_BB, len(closed)):
        ubb, lbb = basis_a[i] + std_a[i]*MULT_BB, basis_a[i] - std_a[i]*MULT_BB
        rkc = atr_a[i]*MULT_KC
        sqz[i] = (sqz[i-1] + 1) if (ubb < basis_a[i] + rkc and lbb > basis_a[i] - rkc) else 0

    for offset in (1, 2):
        idx = len(closed) - offset
        c_close_ms = closed[idx]["ts"] + tf_ms
        age = (now_ms - c_close_ms) / 1000.0
        good_sqz = sqz[idx] >= MIN_SQZ_BARS or sqz[idx-1] >= MIN_SQZ_BARS
        ubb, lbb = basis_a[idx] + std_a[idx]*MULT_BB, basis_a[idx] - std_a[idx]*MULT_BB
        v_rat = v[idx]/vsma_a[idx] if vsma_a[idx] else 0.0

        l_sig = good_sqz and c[idx] > ubb and c[idx] > ema_a[idx] and v_rat >= VOL_MULT and adx_a[idx] >= ADX_MIN
        s_sig = good_sqz and c[idx] < lbb and c[idx] < ema_a[idx] and v_rat >= VOL_MULT and adx_a[idx] >= ADX_MIN

        msk = datetime.fromtimestamp(c_close_ms/1000, tz=timezone(timedelta(hours=3))).strftime("%H:%M")
        print(f"[{sym} {tf}m | {msk} МСК | {age:.0f}с] Close={c[idx]} | SQZ={sqz[idx-1]}->{sqz[idx]} | ADX={adx_a[idx]:.1f} | Vol={v_rat:.2f}x | L={l_sig} S={s_sig}")

        if (l_sig or s_sig) and (0 <= age <= FRESHNESS_SEC):
            tick = 10**(-pd)
            r_usd = DEPOSIT_USD * (RISK_PCT / 100.0)
            if l_sig:
                badge = "🟢 <b>ВХОД ЛОНГ</b>"
                dist = max(c[idx] - min(basis_a[idx], l[idx])*0.999, tick*10)
                sl, tp = c[idx] - dist, c[idx] + dist*RR_RATIO
                be_tr, be_sl = c[idx] + (tp - c[idx])*0.5, c[idx]*1.001
            else:
                badge = "🔴 <b>ВХОД ШОРТ</b>"
                dist = max(max(basis_a[idx], h[idx])*1.001 - c[idx], tick*10)
                sl, tp = c[idx] + dist, c[idx] - dist*RR_RATIO
                be_tr, be_sl = c[idx] - (c[idx] - tp)*0.5, c[idx]*0.999

            qty = round(min(r_usd / dist, (DEPOSIT_USD * MAX_LEV) / c[idx]), qd)
            pos_usd = qty * c[idx]
            margin_usd = pos_usd / MAX_LEV
            msg = (
                f"{badge} | <b>{sym}</b> ({tf}m)\n"
                f"⏱ Свеча закрыта: <code>{msk} МСК</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📊 <b>Статус:</b> В СДЕЛКЕ\n"
                f"💵 <b>Маржа входа ($):</b> <code>${margin_usd:.2f}</code> (Позиция: ${pos_usd:.2f})\n"
                f"🪙 <b>Количество монет:</b> <code>{qty:.{qd}f}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🎯 <b>Цена входа:</b> <code>{c[idx]:.{pd}f}</code>\n"
                f"✅ <b>Take Profit (TP):</b> <code>{tp:.{pd}f}</code>\n"
                f"🛑 <b>Stop Loss (SL):</b> <code>{sl:.{pd}f}</code>\n"
                f"🛡 <b>БУ (+0.1%):</b> при цене <code>{be_tr:.{pd}f}</code> → SL на <code>{be_sl:.{pd}f}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📈 ADX: {adx_a[idx]:.1f} | Vol: {v_rat:.2f}x | Риск: -${r_usd:.2f} (15x)"
            )
            send_telegram(msg)
            break

def main():
    print(f"Режим теста: {TEST_MODE}")
    if TEST_MODE:
        cfg = PAIRS[0]
        candles = fetch_klines(cfg, limit=5)
        last = candles[-2]
        close_p, low_p = last["close"], last["low"]
        pd, qd = cfg["price_dec"], cfg["qty_dec"]
        msk = datetime.fromtimestamp(time.time(), tz=timezone(timedelta(hours=3))).strftime("%H:%M")

        r_usd = DEPOSIT_USD * (RISK_PCT / 100.0)
        dist = max(close_p - low_p * 0.998, 10**(-pd) * 10)
        sl, tp = close_p - dist, close_p + dist * RR_RATIO
        be_tr, be_sl = close_p + (tp - close_p) * 0.5, close_p * 1.001
        qty = round(min(r_usd / dist, (DEPOSIT_USD * MAX_LEV) / close_p), qd)
        pos_usd = qty * close_p
        margin_usd = pos_usd / MAX_LEV

        msg = (
            f"🧪 <i>[ТЕСТОВЫЙ ПРИМЕР СИГНАЛА]</i>\n"
            f"🟢 <b>ВХОД ЛОНГ</b> | <b>{cfg['symbol']}</b> ({cfg['tf']}m)\n"
            f"⏱ Свеча закрыта: <code>{msk} МСК</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Статус:</b> В СДЕЛКЕ\n"
            f"💵 <b>Маржа входа ($):</b> <code>${margin_usd:.2f}</code> (Позиция: ${pos_usd:.2f})\n"
            f"🪙 <b>Количество монет:</b> <code>{qty:.{qd}f}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 <b>Цена входа:</b> <code>{close_p:.{pd}f}</code>\n"
            f"✅ <b>Take Profit (TP):</b> <code>{tp:.{pd}f}</code>\n"
            f"🛑 <b>Stop Loss (SL):</b> <code>{sl:.{pd}f}</code>\n"
            f"🛡 <b>БУ (+0.1%):</b> при цене <code>{be_tr:.{pd}f}</code> → SL на <code>{be_sl:.{pd}f}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📈 ADX: 24.5 | Vol: 1.42x | Риск: -${r_usd:.2f} (15x)"
        )
        send_telegram(msg)
        return

    for cfg in PAIRS:
        analyze_pair(cfg)

if __name__ == "__main__":
    main()
