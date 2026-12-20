import os, time, math, requests
from datetime import datetime, timezone, timedelta

BOT_TOKEN, CHAT_ID = os.getenv("BOT_TOKEN"), os.getenv("CHAT_ID")
TEST_MODE = os.getenv("TEST_MODE", "false").lower() == "true"

DEPOSIT_USD, RISK_PCT, MAX_LEV, RR_RATIO = 200.0, 6.0, 15.0, 3.5
LEN_BB, MULT_BB, MULT_KC, MIN_SQZ_BARS = 20, 2.0, 1.5, 4
VOL_MULT, ADX_MIN, EMA_LEN = 1.15, 18.0, 100

PAIRS = [
    {"symbol": "BTCUSDT", "tf": "5", "qty_dec": 3, "price_dec": 1},
    {"symbol": "ETHUSDT", "tf": "15", "qty_dec": 2, "price_dec": 2},
    {"symbol": "BNBUSDT", "tf": "5", "qty_dec": 2, "price_dec": 2},
]

TG_HOST = "".join(["https://", "api.", "tele", "gram.", "org"])
BYBIT_ALT = "".join(["https://", "api.", "by", "tick.", "com"])
BINANCE_FAPI = "".join(["https://", "fapi.", "bin", "ance.", "com"])
BINANCE_DATA = "".join(["https://", "data-api.", "bin", "ance.", "vision"])

def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID: raise RuntimeError("Нет BOT_TOKEN или CHAT_ID!")
    r = requests.post(f"{TG_HOST}/bot{BOT_TOKEN}/sendMessage", json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
    if r.status_code != 200: raise RuntimeError(f"Telegram error ({r.status_code}): {r.text}")
    print("✅ Отправлено в Telegram!")

def fetch_klines(cfg, limit=250):
    sym, tf = cfg["symbol"], cfg["tf"]
    sources = [
        ("Bybit Linear", f"{BYBIT_ALT}/v5/market/kline", {"category": "linear", "symbol": sym, "interval": tf, "limit": limit}, True),
        ("Binance Futures", f"{BINANCE_FAPI}/fapi/v1/klines", {"symbol": sym, "interval": f"{tf}m", "limit": limit}, False),
        ("Binance Spot", f"{BINANCE_DATA}/api/v3/klines", {"symbol": sym, "interval": f"{tf}m", "limit": limit}, False),
    ]
    for name, url, p, is_bybit in sources:
        try:
            r = requests.get(url, params=p, timeout=8)
            if r.status_code == 200:
                data = r.json()
                raw = list(reversed(data["result"]["list"])) if (is_bybit and data.get("retCode") == 0) else (data if isinstance(data, list) else [])
                if len(raw) >= EMA_LEN + 20:
                    print(f"[{sym}] Источник: {name}")
                    return [{"ts": int(x[0]), "open": float(x[1]), "high": float(x[2]), "low": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in raw]
        except Exception:
            continue
    raise RuntimeError(f"Не удалось получить свечи для {sym}")

def sma(v, p): return [None]*(p-1) + [sum(v[i-p+1:i+1])/p for i in range(p-1, len(v))]

def stdev(v, p):
    out = [None]*(p-1)
    for i in range(p-1, len(v)):
        w = v[i-p+1:i+1]; m = sum(w)/p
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
    dx = [0.0 if rtr[i]==0 else (100*abs(100*rp[i]/rtr[i]-100*rm[i]/rtr[i])/(100*rp[i]/rtr[i]+100*rm[i]/rtr[i]) if (rp[i]+rm[i])!=0 else 0.0) for i in range(len(c))]
    return rma(dx, p)

def analyze_pair(cfg):
    sym, tf, qd, pd = cfg["symbol"], cfg["tf"], cfg["qty_dec"], cfg["price_dec"]
    candles = fetch_klines(cfg)
    closed = candles[:-1]
    tf_ms, now_ms = int(tf)*60000, int(time.time()*1000)
    max_age = 720 if tf == "5" else 1680

    c, h, l, v = [x["close"] for x in closed], [x["high"] for x in closed], [x["low"] for x in closed], [x["volume"] for x in closed]
    basis_a, std_a, vsma_a = sma(c, LEN_BB), stdev(c, LEN_BB), sma(v, 20)
    ema_a, adx_a = ema(c, EMA_LEN), calc_adx(h, l, c, 14)
    atr_a = rma([h[0]-l[0]] + [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))], LEN_BB)

    sqz = [0]*len(closed)
    for i in range(LEN_BB, len(closed)):
        ubb, lbb = basis_a[i] + std_a[i]*MULT_BB, basis_a[i] - std_a[i]*MULT_BB
        rkc = atr_a[i]*MULT_KC
        sqz[i] = (sqz[i-1] + 1) if (ubb < basis_a[i] + rkc and lbb > basis_a[i] - rkc) else 0

    sent_entry = False
    for offset in (1, 2, 3):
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

        if (l_sig or s_sig) and (0 <= age <= max_age):
            tick, r_usd = 10**(-pd), DEPOSIT_USD * (RISK_PCT / 100.0)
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
            send_telegram(f"{badge} | <b>{sym}</b> ({tf}m)\n⏱ Свеча: <code>{msk} МСК</code>\n━━━━━━━━━━━━━━━━━━━━\n📊 <b>Статус:</b> В СДЕЛКЕ\n💵 <b>Маржа входа ($):</b> <code>${pos_usd/MAX_LEV:.2f}</code> (Позиция: ${pos_usd:.2f})\n🪙 <b>Количество монет:</b> <code>{qty:.{qd}f}</code>\n━━━━━━━━━━━━━━━━━━━━\n🎯 <b>Вход:</b> <code>{c[idx]:.{pd}f}</code>\n✅ <b>TP:</b> <code>{tp:.{pd}f}</code> | 🛑 <b>SL:</b> <code>{sl:.{pd}f}</code>\n🛡 <b>БУ (+0.1%):</b> при <code>{be_tr:.{pd}f}</code> → SL <code>{be_sl:.{pd}f}</code>\n━━━━━━━━━━━━━━━━━━━━\n📈 ADX: {adx_a[idx]:.1f} | Vol: {v_rat:.2f}x | Риск: -${r_usd:.2f}")
            sent_entry = True
            break

    if not sent_entry:
        idx = len(closed) - 1
        c_close_ms = closed[idx]["ts"] + tf_ms
        age = (now_ms - c_close_ms) / 1000.0
        good_sqz = sqz[idx] >= MIN_SQZ_BARS or sqz[idx-1] >= MIN_SQZ_BARS
        if 0 <= age <= max_age and good_sqz and adx_a[idx] >= (ADX_MIN - 3.5):
            ubb, lbb = basis_a[idx] + std_a[idx]*MULT_BB, basis_a[idx] - std_a[idx]*MULT_BB
            v_rat = v[idx]/vsma_a[idx] if vsma_a[idx] else 0.0
            near_l = (c[idx] > ema_a[idx]) and ((ubb - c[idx]) / c[idx] <= 0.0020)
            near_s = (c[idx] < ema_a[idx]) and ((c[idx] - lbb) / c[idx] <= 0.0020)
            if near_l or near_s:
                dir_t = "ЛОНГ 🟢" if near_l else "ШОРТ 🔴"
                bnd = ubb if near_l else lbb
                r_usd = DEPOSIT_USD * (RISK_PCT / 100.0)
                est_q = round(min(r_usd / max(abs(c[idx] - basis_a[idx]), 10**(-pd)*10), (DEPOSIT_USD * MAX_LEV) / c[idx]), qd)
                msk = datetime.fromtimestamp(c_close_ms/1000, tz=timezone(timedelta(hours=3))).strftime("%H:%M")
                send_telegram(f"🟡 <b>ГОТОВИТСЯ СИГНАЛ ({dir_t})</b> | <b>{sym}</b> ({tf}m)\n⏱ Свеча: <code>{msk} МСК</code> | Сжатие: <b>{max(sqz[idx], sqz[idx-1])} св.</b>\n━━━━━━━━━━━━━━━━━━━━\n📍 Цена: <code>{c[idx]:.{pd}f}</code> | Граница: <code>{bnd:.{pd}f}</code>\n💵 Ориентир маржи: <code>~${(est_q*c[idx])/MAX_LEV:.2f}</code> (~{est_q:.{qd}f} монет)\n📈 ADX: {adx_a[idx]:.1f} | Vol: {v_rat:.2f}x\n<i>Приготовьте терминал — пробой близко!</i>")

def main():
    if TEST_MODE:
        cfg = PAIRS[0]; last = fetch_klines(cfg, 150)[-2]
        cp, lp, pd, qd = last["close"], last["low"], cfg["price_dec"], cfg["qty_dec"]
        r_usd = DEPOSIT_USD * (RISK_PCT / 100.0)
        dist = max(cp - lp * 0.998, 10**(-pd) * 10)
        sl, tp = cp - dist, cp + dist * RR_RATIO
        qty = round(min(r_usd / dist, (DEPOSIT_USD * MAX_LEV) / cp), qd)
        msk = datetime.fromtimestamp(time.time(), tz=timezone(timedelta(hours=3))).strftime("%H:%M")
        send_telegram(f"🧪 <i>[ТЕСТ]</i> 🟢 <b>ВХОД ЛОНГ</b> | <b>{cfg['symbol']}</b> ({cfg['tf']}m) | {msk} МСК\n💵 <b>Маржа:</b> <code>${(qty*cp)/MAX_LEV:.2f}</code> | 🪙 <b>Qty:</b> <code>{qty:.{qd}f}</code>\n🎯 <b>Вход:</b> <code>{cp:.{pd}f}</code> | ✅ <b>TP:</b> <code>{tp:.{pd}f}</code> | 🛑 <b>SL:</b> <code>{sl:.{pd}f}</code>")
        return
    for cfg in PAIRS: analyze_pair(cfg)

if __name__ == "__main__": main()
