"""
مراقب سبوت (شراء فقط) متعدد الفريمات مع تنبيهات تيليجرام.

الاستراتيجية:
  الإشارة : تقاطع MACD صعودي + RSI < 70 + السعر فوق EMA200 + تحليل جودة (4 من 6 نقاط)
  الدخول  : سعر الإغلاق + دخول ثانٍ معلّق أسفله بمقدار ENTRY2_ATR × ATR
  الوقف   : STOP_ATR × ATR تحت الدخول الأول، وينتقل إلى نقطة الدخول بعد الهدف 1
  الأهداف : 4 أهداف بمضاعفات المخاطرة TARGET_R (1, 2, 3.5, 5)، يُباع ربع الصفقة عند كل هدف
  خروج مبكر : تقاطع MACD هبوطي عند إغلاق الشمعة
  حجم الدخول : POSITION_PCT % من رأس المال (2)
المتابعة : كل رسالة هدف أو وقف أو خروج تأتي كرد (Reply) على رسالة التوصية الأصلية.

نسبة النجاح = نتيجة نفس الاستراتيجية على آخر ~1000 شمعة (اختبار تاريخي)،
وليست ضمانًا للمستقبل. الرسوم محتسبة 0.1% لكل جهة.

المتغيرات البيئية:
  TELEGRAM_TOKEN, TELEGRAM_CHAT_ID  (إلزامية)
  halal.txt     قائمة العملات (سطر لكل عملة). إن لم يوجد يُستخدم SYMBOLS
  كلمة ALL داخل halal.txt = كل أزواج USDT السائلة (حجم 24 ساعة >= MIN_VOLUME)
  exclude.txt   عملات تستثنيها من ALL (سطر لكل عملة)
  MIN_VOLUME    أقل حجم تداول يومي بالدولار (2000000) | MAX_COINS (150)
  SYMBOLS       احتياطي، مثل: DYDXUSDT,BTCUSDT
  MIN_SCORE     أقل عدد نقاط تحليل مطلوب من 6 لقبول الدخول (4). VOL_MULT (1.3)
  MIN_WINRATE   حد أدنى لنسبة النجاح التاريخية لإرسال التنبيه (0 = بدون فلترة)
  MIN_TRADES    أقل عدد صفقات تاريخية لقبول النسبة (5)
  TIMEFRAMES    مثل: 15m,1h,4h,1d
  TREND_FILTER  1 أو 0
  LOOP_MINUTES  مدة بقاء التشغيل الواحد يفحص كل دقيقة (14). الصفقات المفتوحة تُتابع بشموع الدقيقة
  POSITION_PCT (2) | ENTRY2_ATR (1.0) | STOP_ATR (2.2) | TARGET_R (1,2,3.5,5) | ENTRY_WAIT (6)
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request



def load_symbols():
    """يقرأ العملات من halal.txt (سطر لكل عملة). وإن لم يوجد يستخدم SYMBOLS."""
    syms = []
    try:
        with open("halal.txt", encoding="utf-8") as f:
            for line in f:
                line = line.split("#")[0].replace(",", " ")
                syms += [t.upper() for t in line.split()]
    except FileNotFoundError:
        pass
    if not syms:
        syms = [t.strip().upper() for t in os.environ.get("SYMBOLS", "DYDXUSDT").split(",") if t.strip()]
    out = []
    for t in syms:
        t = t if t == "ALL" or t.endswith("USDT") else t + "USDT"
        if t not in out:
            out.append(t)
    return out


def read_list(path):
    """يقرأ ملف قائمة (سطر لكل عملة) ويعيد رموز USDT."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.split("#")[0].replace(",", " ")
                out += [t.upper() for t in line.split()]
    except FileNotFoundError:
        pass
    return [t if t.endswith("USDT") else t + "USDT" for t in out]


SYMBOLS = load_symbols()
ALL_MODE = "ALL" in SYMBOLS
MIN_VOLUME = float(os.environ.get("MIN_VOLUME", "2000000"))   # حجم 24 ساعة بالدولار
MAX_COINS = int(os.environ.get("MAX_COINS", "150"))
STABLES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "AEUR", "EUR", "USDE",
    "XUSD", "USD1", "BFUSD", "PYUSD", "UST", "EURI", "USDS", "RLUSD",
}
TIMEFRAMES = [t.strip() for t in os.environ.get("TIMEFRAMES", "15m,1h,4h,1d").split(",") if t.strip()]
TREND_FILTER = os.environ.get("TREND_FILTER", "1") == "1"
MIN_WINRATE = float(os.environ.get("MIN_WINRATE", "0"))   # 0 = لا فلترة
MIN_TRADES = int(os.environ.get("MIN_TRADES", "5"))
MIN_SCORE = int(os.environ.get("MIN_SCORE", "4"))      # من 6 نقاط تحليل (0 = بدون)
VOL_MULT = float(os.environ.get("VOL_MULT", "1.3"))    # حجم الشمعة مقابل متوسط 20 شمعة
POSITION_PCT = float(os.environ.get("POSITION_PCT", "2"))       # نسبة الدخول من رأس المال
ENTRY2_ATR = float(os.environ.get("ENTRY2_ATR", "1.0"))         # بعد الدخول الأول (× ATR)
STOP_ATR = float(os.environ.get("STOP_ATR", "2.2"))             # وقف الخسارة (× ATR)
TARGET_R = [float(x) for x in os.environ.get("TARGET_R", "1,2,3.5,5").split(",")]
ENTRY_WAIT = int(os.environ.get("ENTRY_WAIT", "6"))             # شموع انتظار الدخول الثاني
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))       # 0 = فحص واحد ثم خروج
if ALL_MODE:   # مع مئات العملات نشدد الفلتر تلقائيًا لتقليل الإشارات الضعيفة
    MIN_WINRATE = MIN_WINRATE if MIN_WINRATE > 0 else 50.0
    MIN_TRADES = max(MIN_TRADES, 8)
FEE = 0.1          # % لكل جهة (سبوت Binance)
WARM = 210         # شموع الإحماء (EMA200)
STATE_FILE = "state.json"
HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]
TF_MS = {
    "1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "1d": 86_400_000,
}


# ------------------------------------------------------------ الشبكة
class InvalidSymbol(Exception):
    pass


class FetchError(Exception):
    """فشل جلب بيانات Binance لرمز واحد (خطأ ناعم لا يُفشل التشغيل كله)."""


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "spot-alert"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (418, 429) and attempt < 2:   # ضغط على الخادم: ننتظر ونعيد
                time.sleep(10 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt < 2:                            # انقطاع اتصال عابر
                time.sleep(3)
                continue
            raise


def klines(symbol, tf, limit=1000):
    last_err = None
    q = urllib.parse.quote(symbol)          # بعض الرموز تحوي أحرفًا غير لاتينية
    for host in HOSTS:
        try:
            return get_json(f"{host}/api/v3/klines?symbol={q}&interval={tf}&limit={limit}")
        except urllib.error.HTTPError as e:
            if e.code == 400:
                raise InvalidSymbol(symbol)
            last_err = e
        except Exception as e:
            last_err = e
    raise FetchError(str(last_err))


def resolve_symbols():
    """يوسّع كلمة ALL إلى كل أزواج USDT السائلة، ويستثني ما في exclude.txt."""
    syms = [x for x in SYMBOLS if x != "ALL"]
    if ALL_MODE:
        tick = None
        for host in HOSTS:
            try:
                tick = get_json(f"{host}/api/v3/ticker/24hr")
                break
            except Exception as e:
                print(f"فشل جلب قائمة الأزواج من {host}: {e}")
        if tick is None:
            raise RuntimeError("تعذّر جلب قائمة العملات")
        exclude = set(read_list("exclude.txt"))
        rows = []
        for t in tick:
            sym = t["symbol"]
            if not sym.endswith("USDT") or sym in exclude:
                continue
            base = sym[:-4]
            if not base or base in STABLES:
                continue
            vol = float(t.get("quoteVolume") or 0)
            if vol >= MIN_VOLUME:
                rows.append((vol, sym))
        rows.sort(reverse=True)
        syms += [sym for _, sym in rows[:MAX_COINS]]
    out = []
    for x in syms:
        if x not in out:
            out.append(x)
    return out


def send(text, reply_to=None):
    """يرسل رسالة تيليجرام ويعيد رقمها. reply_to = رقم رسالة التوصية للرد عليها."""
    token = os.environ["TELEGRAM_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    params = {"chat_id": chat, "text": text}
    if reply_to:
        params["reply_parameters"] = json.dumps(
            {"message_id": reply_to, "allow_sending_without_reply": True}
        )
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20
    ) as r:
        try:
            return json.load(r)["result"]["message_id"]
        except Exception:
            return None


# ------------------------------------------------------------ المؤشرات
def ema(values, n):
    k = 2 / (n + 1)
    out = []
    for i, v in enumerate(values):
        out.append(v if i == 0 else v * k + out[-1] * (1 - k))
    return out


def rsi(c, n=14):
    out = [50.0] * len(c)
    if len(c) <= n:
        return out
    g = l = 0.0
    for i in range(1, n + 1):
        ch = c[i] - c[i - 1]
        g += max(ch, 0)
        l += max(-ch, 0)
    ag, al = g / n, l / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(c)):
        ch = c[i] - c[i - 1]
        ag = (ag * (n - 1) + max(ch, 0)) / n
        al = (al * (n - 1) + max(-ch, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(h, l, c, n=14):
    out = [0.0] * len(c)
    if len(c) <= n:
        return out
    tr = [0.0] + [
        max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        for i in range(1, len(c))
    ]
    a = sum(tr[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def prepare(closed):
    c = [float(k[4]) for k in closed]
    h = [float(k[2]) for k in closed]
    l = [float(k[3]) for k in closed]
    o = [float(k[1]) for k in closed]
    v = [float(k[5]) for k in closed]
    line = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    sig = ema(line, 9)
    return {
        "t": [k[0] for k in closed], "c": c, "h": h, "l": l, "o": o, "v": v,
        "ema20": ema(c, 20), "ema50": ema(c, 50),
        "diff": [a - b for a, b in zip(line, sig)],
        "rsi": rsi(c), "atr": atr(h, l, c), "ema": ema(c, 200),
    }


# ------------------------------------------------------------ الاستراتيجية
def analysis(d, i):
    """6 فحوصات لجودة الدخول. تعيد قائمة (نجح؟، نص)."""
    c, o, hi, lo = d["c"][i], d["o"][i], d["h"][i], d["l"][i]
    a = d["atr"][i]
    res = []

    ok = d["ema50"][i] > d["ema"][i]
    res.append((ok, "اتجاه صاعد (EMA50 فوق EMA200)" if ok else "اتجاه غير مؤكد (EMA50 تحت EMA200)"))

    ok = c > d["ema20"][i] and d["ema20"][i] > d["ema20"][i - 3]
    res.append((ok, "السعر فوق EMA20 وهو صاعد" if ok else "EMA20 لا يدعم الدخول"))

    avg = sum(d["v"][i - 20:i]) / 20
    ratio = d["v"][i] / avg if avg > 0 else 0
    res.append((ratio >= VOL_MULT, f"حجم التداول {ratio:.1f}× المتوسط"))

    r = d["rsi"][i]
    ok = 45 <= r <= 68
    res.append((ok, f"RSI {r:.0f} (زخم سليم)" if ok else f"RSI {r:.0f} (خارج النطاق 45-68)"))

    ext = (c - d["ema20"][i]) / a if a > 0 else 99
    ok = ext <= 1.5
    res.append((ok, "الدخول غير متأخر (قريب من EMA20)" if ok else "السعر مرتفع عن EMA20 (مطاردة)"))

    rng = hi - lo
    ok = c > o and rng > 0 and (c - lo) / rng >= 0.6
    res.append((ok, "شمعة الإشارة صاعدة وقوية" if ok else "شمعة الإشارة ضعيفة"))
    return res


def analysis_text(d, i):
    res = analysis(d, i)
    lines = [("✔ " if ok else "✖ ") + t for ok, t in res]
    return f"تحليل الدخول ({sum(1 for ok, _ in res if ok)}/6):\n" + "\n".join(lines)


def entry_at(d, i):
    if i < WARM or i < 1:
        return False
    if not (d["diff"][i - 1] <= 0 < d["diff"][i]):
        return False
    if d["rsi"][i] >= 70:
        return False
    if TREND_FILTER and d["c"][i] <= d["ema"][i]:
        return False
    if d["atr"][i] <= 0:
        return False
    return MIN_SCORE <= 0 or sum(1 for ok, _ in analysis(d, i) if ok) >= MIN_SCORE


def levels(d, i):
    c, a = d["c"][i], d["atr"][i]
    stop = max(c - STOP_ATR * a, c * 0.5)
    e2 = min(max(c - ENTRY2_ATR * a, stop + 0.3 * a), c)
    avg = (c + e2) / 2
    risk = avg - stop
    return {
        "e1": c, "e2": e2, "stop": stop,
        "tp": [avg + r * risk for r in TARGET_R],
        "fill2": False, "hit": 0, "age": 0, "real": 0.0,
        "atr_pct": a / c * 100,
    }


def avg_entry(pos):
    return (pos["e1"] + pos["e2"]) / 2 if pos["fill2"] else pos["e1"]


def price_events(pos, lo, hi, allow_fill2):
    """أحداث السعر (الدخول الثاني، الوقف، الأهداف) لنطاق سعري واحد. تعيد (أحداث، هل أُغلقت)."""
    ev = []
    if allow_fill2 and not pos["fill2"] and pos["hit"] == 0 and lo <= pos["e2"]:
        pos["fill2"] = True
        ev.append(("FILL2", pos["e2"]))
    avg = avg_entry(pos)
    frac = 1 / len(pos["tp"])
    if lo <= pos["stop"]:                 # عند تحقق الوقف والهدف في نفس النطاق نفترض الوقف أولًا
        kind = "SL" if pos["hit"] == 0 else "BE"
        return ev + [(kind, pos["stop"])], True
    while pos["hit"] < len(pos["tp"]) and hi >= pos["tp"][pos["hit"]]:
        k = pos["hit"]
        pos["real"] += frac * (pos["tp"][k] / avg - 1) * 100
        pos["hit"] += 1
        ev.append(("TP", k + 1, pos["tp"][k]))
        if pos["hit"] == 1:
            pos["stop"] = max(pos["stop"], avg)       # نقل الوقف إلى نقطة الدخول
    if pos["hit"] >= len(pos["tp"]):
        return ev + [("DONE", pos["tp"][-1])], True
    return ev, False


def step(d, i, pos, price=True):
    """يعالج شمعة مغلقة جديدة على صفقة مفتوحة. يعيد (أحداث، هل أُغلقت).
    price=False عندما تكون متابعة الدقيقة قد غطّت هذه الشمعة (يبقى خروج MACD فقط)."""
    pos["age"] += 1
    ev = []
    if price:
        ev, closed = price_events(pos, d["l"][i], d["h"][i], pos["age"] <= ENTRY_WAIT)
        if closed:
            return ev, True
    if d["diff"][i - 1] >= 0 > d["diff"][i]:
        return ev + [("MACD", d["c"][i])], True
    return ev, False


def trade_result(pos, exit_price):
    """النتيجة الصافية % بعد الرسوم: ما حُقق عند الأهداف + الجزء المتبقي عند الخروج."""
    avg = avg_entry(pos)
    left = 1 - pos["hit"] / len(pos["tp"])
    return pos["real"] + left * (exit_price / avg - 1) * 100 - 2 * FEE


def backtest(d, end):
    trades, pos = [], None
    for i in range(WARM, end + 1):
        if pos:
            ev, closed = step(d, i, pos)
            if closed:
                trades.append(trade_result(pos, ev[-1][-1]))
                pos = None
        if not pos and entry_at(d, i):
            pos = levels(d, i)
    return trades


def stats(trades):
    n = len(trades)
    if n == 0:
        return None
    wins = [t for t in trades if t > 0]
    gross_loss = -sum(t for t in trades if t <= 0)
    pf = sum(wins) / gross_loss if gross_loss > 0 else float("inf")
    return {"n": n, "wr": 100 * len(wins) / n, "pf": pf, "avg": sum(trades) / n}


def stats_text(s):
    if not s:
        return "نسبة النجاح التاريخية: لا توجد صفقات كافية"
    note = " (عينة صغيرة)" if s["n"] < 10 else ""
    pf = "∞" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return (
        f"نسبة النجاح التاريخية: {s['wr']:.0f}% من {s['n']} صفقة{note}\n"
        f"عامل الربح: {pf} | متوسط الصفقة: {s['avg']:+.2f}%"
    )


def fmt(x):
    return f"{x:.6g}"


def pair_name(sym):
    return sym[:-4] + "/USDT"


def risk_label(atr_pct):
    if atr_pct < 1:
        return "منخفضة"
    if atr_pct < 2:
        return "متوسطة"
    if atr_pct < 3.5:
        return "عالية"
    return "عالية جدًا"


def entry_text(sym, tf, d, i, p, sts):
    avg = (p["e1"] + p["e2"]) / 2
    tps = "\n".join(
        f"الهدف {k}: {fmt(t)} ({(t / avg - 1) * 100:+.1f}%)" for k, t in enumerate(p["tp"], 1)
    )
    stop_pct = (p["stop"] / avg - 1) * 100
    return (
        f"🟢 {pair_name(sym)} — فريم {tf}\n"
        f"🛑 خطورة {risk_label(p['atr_pct'])} — التزم بنسبة الدخول\n\n"
        f"الدخول: {fmt(p['e1'])} / {fmt(p['e2'])}\n"
        f"{tps}\n"
        f"وقف الخسارة: {fmt(p['stop'])} ({stop_pct:+.1f}%)\n\n"
        f"نسبة الدخول: {POSITION_PCT:g}% من رأس المال\n"
        f"أقصى خسارة عند الوقف: نحو {POSITION_PCT * abs(stop_pct) / 100:.2f}% من رأس المال\n"
        f"بعد الهدف 1: انقل الوقف إلى نقطة الدخول\n"
        f"خروج مبكر عند تقاطع MACD هبوطي\n\n"
        f"{analysis_text(d, i)}\n"
        f"{stats_text(sts)}\n"
        f"⚠️ نتائج الماضي لا تضمن المستقبل"
    )


def event_text(sym, tf, p, e, res=None):
    name, kind = f"{pair_name(sym)} | {tf}", e[0]
    tail = f"\nالنتيجة التقريبية للصفقة: {res:+.2f}%" if res is not None else ""
    if kind == "FILL2":
        return f"📥 {name}\nوصل السعر إلى الدخول الثاني: {fmt(e[1])}"
    if kind == "TP":
        pct = (e[2] / avg_entry(p) - 1) * 100
        note = "\nانقل وقف الخسارة إلى نقطة الدخول." if e[1] == 1 else ""
        return f"🎯 {name}\nتحقق الهدف {e[1]} عند {fmt(e[2])} ({pct:+.1f}%){note}" + tail
    if kind == "SL":
        return f"🛑 {name}\nضُرب وقف الخسارة عند {fmt(e[1])}" + tail
    if kind == "BE":
        return f"⚪ {name}\nأُغلق الجزء المتبقي عند نقطة الدخول (الوقف المعدّل) {fmt(e[1])}" + tail
    if kind == "DONE":
        return f"✅ {name}\nتحققت كل الأهداف، الصفقة مغلقة" + tail
    return f"🔴 {name}\nخروج مبكر: تقاطع MACD هبوطي عند {fmt(e[1])}" + tail


# ------------------------------------------------------------ التشغيل
def process(sym, tf, st, now_ms, manual, report):
    key = f"{sym}|{tf}"
    old = st.get(key)
    if old and not manual and now_ms < old["last"] + 2 * TF_MS[tf]:
        return                                   # لم تُغلق شمعة جديدة: لا حاجة للجلب
    data = klines(sym, tf)
    closed = [k for k in data if k[6] < now_ms]   # استبعاد الشمعة الجارية
    if len(closed) < WARM + 20:
        print(f"{sym} {tf}: بيانات غير كافية")
        return
    d = prepare(closed)
    last_t = d["t"][-1]

    if old is None or last_t - old["last"] > 10 * TF_MS[tf]:
        s = {"last": last_t, "pos": None}      # أول تشغيل أو توقف طويل: نبدأ من الآن بصمت
    else:
        s = {"last": old["last"], "pos": old["pos"]}
        for i in range(len(closed)):
            if d["t"][i] <= s["last"]:
                continue
            if s["pos"] and "e1" not in s["pos"]:
                s["pos"] = None                      # صيغة قديمة من نسخة سابقة
            if s["pos"]:
                p = s["pos"]
                price = p.get("lt", 0) < d["t"][i] + TF_MS[tf] - 60_000   # هل غطّت متابعة الدقيقة هذه الشمعة؟
                ev, done = step(d, i, p, price)
                res = trade_result(p, ev[-1][-1]) if done else None
                for n, e in enumerate(ev):
                    send(event_text(sym, tf, p, e, res if done and n == len(ev) - 1 else None),
                         reply_to=p.get("msg"))
                if done:
                    s["pos"] = None
            if not s["pos"] and entry_at(d, i):
                p = levels(d, i)
                sts = stats(backtest(d, i))
                weak = MIN_WINRATE and (not sts or sts["n"] < MIN_TRADES or sts["wr"] < MIN_WINRATE)
                if not weak:
                    p["t0"] = d["t"][i] + TF_MS[tf]        # لحظة إغلاق شمعة الإشارة
                    p["lt"] = p["t0"] - 60_000             # متابعة الدقيقة تبدأ بعدها
                    p["msg"] = send(entry_text(sym, tf, d, i, p, sts))   # رقم الرسالة للرد عليها لاحقًا
                    s["pos"] = p
            s["last"] = d["t"][i]

    st[key] = s
    if manual:
        side = "فوق" if d["diff"][-1] > 0 else "تحت"
        pos_txt = "صفقة مفتوحة" if s["pos"] else "لا صفقة"
        st_all = stats(backtest(d, len(closed) - 1))
        wr = f"{st_all['wr']:.0f}% / {st_all['n']} صفقة" if st_all else "لا صفقات"
        report.append(f"{tf}: MACD {side} Signal | {pos_txt} | تاريخيًا {wr}")
    return True


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, sort_keys=True)


def rank():
    """يختبر كل عملة وفريم تاريخيًا ويرسل أفضل 10 نتائج إلى تيليجرام."""
    rows, skipped, tested = [], [], 0
    symbols = resolve_symbols()
    now_ms = int(time.time() * 1000)
    for sym in symbols:
        for tf in TIMEFRAMES:
            try:
                data = klines(sym, tf)
            except InvalidSymbol:
                skipped.append(sym)
                break
            except Exception as e:
                print(f"{sym} {tf}: خطأ: {e}")
                continue
            closed = [k for k in data if k[6] < now_ms]
            if len(closed) < WARM + 20:
                continue
            tested += 1
            s = stats(backtest(prepare(closed), len(closed) - 1))
            if s and s["n"] >= 10:
                rows.append((sym, tf, s))

    good = [r for r in rows if r[2]["avg"] > 0 and r[2]["pf"] > 1]
    good.sort(key=lambda r: min(r[2]["pf"], 99), reverse=True)
    lines = []
    for n, (sym, tf, s) in enumerate(good[:10], 1):
        pf = "∞" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
        lines.append(
            f"{n}. {sym} | {tf} — نجاح {s['wr']:.0f}% | {s['n']} صفقة | "
            f"عامل الربح {pf} | متوسط {s['avg']:+.2f}%"
        )
    body = "\n".join(lines) if lines else "لا توجد عملة تجاوزت الشروط (10 صفقات على الأقل وربح موجب)."
    send(
        f"🏆 ترتيب تاريخي ({tested} اختبار)\n{body}\n"
        f"رموز تم تخطيها: {', '.join(skipped) or 'لا يوجد'}\n"
        f"⚠️ اختيار الأفضل من بين عدة اختبارات يضخّم النتائج، فتوقّع أداءً أضعف مستقبلًا."
    )


def live_track(st, now_ms):
    """يتابع الصفقات المفتوحة بشموع الدقيقة، فيرسل الأهداف والوقف فور حدوثها."""
    dirty = False
    for key, s in list(st.items()):
        p = s.get("pos")
        if not p or "e1" not in p or "lt" not in p:
            continue
        if now_ms - p["lt"] > 990 * 60_000:      # فجوة أطول من المتاح في طلب واحد
            p.pop("lt")
            continue
        sym, tf = key.split("|")
        try:
            data = klines(sym, "1m", min(1000, int((now_ms - p["lt"]) / 60_000) + 2))
        except (InvalidSymbol, FetchError) as e:
            print(f"{sym}: تعذّرت متابعة الدقيقة: {e}")
            continue
        for k in data:
            if k[6] >= now_ms or k[0] <= p["lt"]:
                continue
            allow = k[6] <= p["t0"] + ENTRY_WAIT * TF_MS[tf]
            ev, done = price_events(p, float(k[3]), float(k[2]), allow)
            p["lt"] = k[0]
            dirty = True
            res = trade_result(p, ev[-1][-1]) if done else None
            for n, e in enumerate(ev):
                send(event_text(sym, tf, p, e, res if done and n == len(ev) - 1 else None),
                     reply_to=p.get("msg"))
            if done:
                s["pos"] = None
                break
    return dirty


def main():
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    st = load_state()
    symbols = resolve_symbols()
    loop_end = time.time() + (0 if manual else LOOP_MINUTES * 60)
    failed, fetch_errors, rounds = False, 0, 0
    skipped, reports = [], {}

    while True:
        rounds += 1
        now_ms = int(time.time() * 1000)
        try:
            if live_track(st, now_ms):          # أولًا: الصفقات المفتوحة بشموع الدقيقة
                save_state(st)
        except Exception as e:
            print(f"خطأ في المتابعة اللحظية: {e}")
            failed = True
        for sym in symbols:
            if sym in skipped:
                continue
            report, dirty = [], False
            for tf in TIMEFRAMES:
                try:
                    dirty = bool(process(sym, tf, st, now_ms, manual, report)) or dirty
                except InvalidSymbol:
                    print(f"{sym}: رمز غير موجود في Binance سبوت، تم تخطيه")
                    skipped.append(sym)
                    break
                except FetchError as e:
                    print(f"{sym} {tf}: تعذّر جلب البيانات: {e}")
                    fetch_errors += 1
                except Exception as e:
                    print(f"{sym} {tf}: خطأ: {e}")
                    failed = True
            if dirty:
                save_state(st)
            if rounds == 1:
                reports[sym] = report
        if time.time() + 70 >= loop_end:
            break
        time.sleep(max(5, 60 - time.time() % 60 + 3))   # الجولة التالية بعد بداية الدقيقة التالية

    if manual:
        if len(symbols) <= 3:
            for sym, rep_lines in reports.items():
                if rep_lines:
                    send(f"✅ البوت يعمل — {sym}\n" + "\n".join(rep_lines))
        else:
            open_pos = [k.replace("|", " ") for k, v in st.items() if v.get("pos")]
            send(
                f"✅ البوت يعمل\n"
                f"العملات: {len(symbols) - len(skipped)} | الفريمات: {', '.join(TIMEFRAMES)}\n"
                f"صفقات مفتوحة: {', '.join(open_pos) or 'لا يوجد'}\n"
                f"رموز غير موجودة (تم تخطيها): {', '.join(skipped) or 'لا يوجد'}"
            )

    print(f"جولات الفحص: {rounds} | أخطاء جلب عابرة: {fetch_errors}")
    max_err = max(10, int(0.1 * len(symbols) * len(TIMEFRAMES))) * rounds
    if failed or fetch_errors > max_err:
        sys.exit(1)


if __name__ == "__main__":
    if "rank" in sys.argv[1:]:
        rank()
    else:
        main()
