"""
مراقب سبوت (شراء فقط) لكل عملات Binance مع تنبيهات تيليجرام. ملف واحد يحوي كل شيء.

الأوضاع:
  python3 monitor.py          فحص مستمر (تنبيهات الدخول والأهداف والوقف)
  python3 monitor.py rank     ترتيب تاريخي لأفضل العملات والفريمات
  python3 monitor.py report   ملخص ربح وخسارة آخر 24 ساعة (محاكاة بنفس القواعد)
  python3 monitor.py audit    تدقيق صادق: نتائج القواعد على كل العملات بلا انتقاء وبعدة صيغ

الاستراتيجية:
  الإشارة : تقاطع MACD صعودي + RSI < 70 + السعر فوق EMA200 + اتجاه الإطار الأعلى + اتجاه BTC
            + عدم وجود شمعة اندفاعية + تحليل جودة (5 من 8 نقاط: حجم، Stoch RSI/Squeeze، هيكل...)
  الدخول  : سعر الإغلاق + دخول ثانٍ معلّق أسفله بمقدار ENTRY2_ATR × ATR
  الوقف   : STOP_ATR × ATR تحت الدخول الأول، وينتقل إلى نقطة الدخول بعد الهدف BE_AFTER (1)
  الأهداف : 4 أهداف بمضاعفات المخاطرة TARGET_R، يُباع ربع الصفقة عند كل هدف
  خروج مبكر : تقاطع MACD هبوطي + إغلاق تحت EMA20 بعد MIN_HOLD شموع (المتغير MACD_EXIT=0 يلغيه)
المتابعة : كل رسالة هدف أو وقف أو خروج تأتي كرد (Reply) على رسالة التوصية الأصلية.

نسبة النجاح = نتيجة نفس الاستراتيجية على آخر ~1000 شمعة (اختبار تاريخي)،
وليست ضمانًا للمستقبل. الرسوم محتسبة 0.1% لكل جهة.

الإعدادات: القيم في قسم "الإعدادات" أدناه، ويمكن تجاوز أي منها بمتغير بيئي بنفس الاسم.
السرّان الإلزاميان: TELEGRAM_TOKEN و TELEGRAM_CHAT_ID.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor



# ============================================================ الإعدادات
def env(name, default):
    return os.environ.get(name, default)


def norm(t):
    t = t.strip().upper()
    return t if t == "ALL" or t.endswith("USDT") else t + "USDT"


COINS = env("COINS", "ALL")        # ALL = كل أزواج USDT السائلة، أو قائمة مثل: BTC,ETH,SOL
EXCLUDE = env("EXCLUDE", "")       # عملات تستثنيها من ALL، مثل: XYZ,ABC
SYMBOLS = [norm(t) for t in COINS.replace(" ", ",").split(",") if t.strip()] or ["ALL"]
EXCLUDE_SET = {norm(t) for t in EXCLUDE.replace(" ", ",").split(",") if t.strip()}
ALL_MODE = "ALL" in SYMBOLS
MIN_VOLUME = float(env("MIN_VOLUME", "2000000"))    # أقل حجم تداول يومي بالدولار لإدراج العملة
MAX_COINS = int(env("MAX_COINS", "200"))           # أقصى عدد عملات
STABLES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "AEUR", "EUR", "USDE",
    "XUSD", "USD1", "BFUSD", "PYUSD", "UST", "EURI", "USDS", "RLUSD",
}
TIMEFRAMES = [t.strip() for t in env("TIMEFRAMES", "15m,1h,4h,1d").split(",") if t.strip()]
TREND_FILTER = env("TREND_FILTER", "1") == "1"      # السعر فوق EMA200 إلزامي
HTF_FILTER = env("HTF_FILTER", "1") == "1"          # اتجاه الإطار الأعلى إلزامي
BTC_FILTER = env("BTC_FILTER", "0") == "1"          # اتجاه BTC إلزامي للعملات البديلة
HTF_MAP = dict(x.split(":") for x in env("HTF_MAP", "15m:1h,1h:4h,4h:1d").split(",") if ":" in x)
IMPULSE_ATR = float(env("IMPULSE_ATR", "3"))        # تجاهل شمعة أكبر من هذا × ATR
MIN_SCORE = int(env("MIN_SCORE", "5"))              # أقل نقاط تحليل من 8 (0 = بدون)
VOL_MULT = float(env("VOL_MULT", "1.2"))            # حجم الشمعة مقابل متوسط 20 شمعة
MIN_WINRATE = float(env("MIN_WINRATE", "0"))        # حد أدنى لنسبة النجاح التاريخية (0 = تلقائي)
MIN_TRADES = int(env("MIN_TRADES", "5"))            # أقل صفقات تاريخية لقبول النسبة
POSITION_PCT = float(env("POSITION_PCT", "2"))      # نسبة الدخول من رأس المال %
ENTRY2_ATR = float(env("ENTRY2_ATR", "1.0"))        # الدخول الثاني تحت الأول (× ATR)
STOP_ATR = float(env("STOP_ATR", "2.2"))            # وقف الخسارة (× ATR)
TARGET_R = [float(x) for x in env("TARGET_R", "1,2,3.5,5").split(",")]   # الأهداف بمضاعفات المخاطرة
ENTRY_WAIT = int(env("ENTRY_WAIT", "6"))            # شموع انتظار الدخول الثاني
BE_AFTER = int(env("BE_AFTER", "1"))                # ينتقل الوقف إلى نقطة الدخول بعد تحقق هذا الهدف (0 = لا ينتقل أبدًا)
MACD_EXIT = env("MACD_EXIT", "1") == "1"            # خروج مبكر عند انعكاس MACD (بشروط تمنع الخروج السريع)
MIN_HOLD = int(env("MIN_HOLD", "4"))                # لا خروج MACD قبل مرور هذا العدد من الشموع
LOOP_MINUTES = float(env("LOOP_MINUTES", "14"))     # مدة بقاء التشغيل يفحص كل دقيقة
WORKERS = int(env("WORKERS", "8"))                  # طلبات متوازية لجلب البيانات
if ALL_MODE:   # مع مئات العملات نشدد الفلتر تلقائيًا لتقليل الإشارات الضعيفة
    MIN_WINRATE = MIN_WINRATE if MIN_WINRATE > 0 else 50.0
    MIN_TRADES = max(MIN_TRADES, 8)
FEE = 0.1          # % لكل جهة (سبوت Binance)
WARM = 210         # شموع الإحماء (EMA200)
STATE_FILE = "state.json"
CHUNK = 20                       # عدد العملات في كل دفعة (للتحكم بالذاكرة)
DAY_MS = 86_400_000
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


_PRE = {}        # نتائج جلب مسبق لدفعة العملات الحالية (تُفرَّغ بعد كل دفعة)


def _net_klines(symbol, tf, limit=1000):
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


def klines(symbol, tf, limit=1000):
    r = _PRE.get((symbol, tf, limit))
    if r is not None:
        if isinstance(r, Exception):
            raise r
        return r
    return _net_klines(symbol, tf, limit)


def prefetch(pairs):
    """يجلب شموع عدة (رمز، فريم) بالتوازي ويخزّنها في _PRE."""
    todo = [p for p in dict.fromkeys(pairs) if (p[0], p[1], 1000) not in _PRE]

    def job(p):
        try:
            return p, _net_klines(p[0], p[1], 1000)
        except Exception as e:
            return p, e

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for p, res in ex.map(job, todo):
            _PRE[(p[0], p[1], 1000)] = res


def prefetch_round(chunk, st, now_ms, manual, skipped):
    """يحدد ما سيُفحص فعلًا في هذه الجولة (شمعة جديدة أغلقت) ويجلبه مسبقًا بالتوازي."""
    ltf, htf_need = set(), set()
    for sym in chunk:
        if sym in skipped:
            continue
        for tf in TIMEFRAMES:
            old = st.get(f"{sym}|{tf}")
            if not (manual or not old or now_ms >= old["last"] + 2 * TF_MS[tf]):
                continue
            ltf.add((sym, tf))
            h = HTF_MAP.get(tf)
            if not h:
                continue
            srcs = []
            if HTF_FILTER:
                srcs.append(sym)
            if BTC_FILTER and sym != "BTCUSDT":
                srcs.append("BTCUSDT")
            for src in srcs:
                c = _CACHE.get((src, h))
                if not (c and now_ms < c["next"]):
                    htf_need.add((src, h))
    prefetch(sorted(ltf | htf_need))


def resolve_symbols():
    """يوسّع كلمة ALL إلى كل أزواج USDT السائلة، ويستثني ما في EXCLUDE."""
    syms = [x for x in SYMBOLS if x != "ALL" and x not in EXCLUDE_SET]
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
        exclude = EXCLUDE_SET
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


def sma_list(v, n):
    out = []
    for i in range(len(v)):
        w = v[max(0, i - n + 1):i + 1]
        out.append(sum(w) / len(w))
    return out


def stoch_rsi(r, n=14):
    raw = [50.0] * len(r)
    for i in range(n - 1, len(r)):
        w = r[i - n + 1:i + 1]
        lo, hi = min(w), max(w)
        raw[i] = 50.0 if hi == lo else (r[i] - lo) / (hi - lo) * 100
    k = sma_list(raw, 3)
    return k, sma_list(k, 3)


def squeeze(h, l, c, atr_v, n=20):
    """ضغط: عرض بولينجر داخل قناة كيلتنر. الزخم: إغلاق مقابل منتصف المدى."""
    on, mom = [False] * len(c), [0.0] * len(c)
    for i in range(n - 1, len(c)):
        win = c[i - n + 1:i + 1]
        basis = sum(win) / n
        sd = (sum((x - basis) ** 2 for x in win) / n) ** 0.5
        on[i] = atr_v[i] > 0 and 2 * sd < 1.5 * atr_v[i]
        mid = (max(h[i - n + 1:i + 1]) + min(l[i - n + 1:i + 1])) / 2
        mom[i] = c[i] - (mid + basis) / 2
    return on, mom


def prepare(closed):
    c = [float(k[4]) for k in closed]
    h = [float(k[2]) for k in closed]
    l = [float(k[3]) for k in closed]
    o = [float(k[1]) for k in closed]
    v = [float(k[5]) for k in closed]
    line = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    sig = ema(line, 9)
    r = rsi(c)
    a = atr(h, l, c)
    sk, sd = stoch_rsi(r)
    sq, mom = squeeze(h, l, c, a)
    n = len(c)
    return {
        "t": [k[0] for k in closed], "c": c, "h": h, "l": l, "o": o, "v": v,
        "ema20": ema(c, 20), "ema50": ema(c, 50),
        "diff": [x - y for x, y in zip(line, sig)],
        "rsi": r, "atr": a, "ema": ema(c, 200),
        "sk": sk, "sd": sd, "sq": sq, "mom": mom,
        "htf_ok": [True] * n, "btc_ok": [True] * n,
    }


# ---- فلاتر الإطار الأعلى وBTC (تُحسب مرة لكل إطار وتُخزَّن حتى إغلاق شمعته التالية)
_CACHE = {}


def series(sym, tf, now_ms):
    c = _CACHE.get((sym, tf))
    if c and now_ms < c["next"]:
        return c
    data = klines(sym, tf)
    closed = [k for k in data if k[6] < now_ms]
    if len(closed) < 230:
        c = {"t": None, "next": now_ms + TF_MS[tf]}
    else:
        d = prepare(closed)
        flags = [d["ema50"][j] > d["ema"][j] and d["c"][j] > d["ema"][j] for j in range(len(d["c"]))]
        c = {"t": d["t"], "flags": flags, "next": d["t"][-1] + 2 * TF_MS[tf]}
    _CACHE[(sym, tf)] = c
    return c


def aligned(d, tf, src, htf, now_ms):
    """لكل شمعة: هل كان اتجاه الإطار الأعلى (آخر شمعة أُغلقت قبلها) صاعدًا؟"""
    c = series(src, htf, now_ms)
    if not c["t"]:
        return [False] * len(d["t"])
    hm = TF_MS[htf]
    hclose = [t + hm - 1 for t in c["t"]]
    out = []
    for t in d["t"]:
        j = bisect_right(hclose, t + TF_MS[tf] - 1) - 1
        out.append(j >= 200 and c["flags"][j])
    return out


def prepare_full(sym, tf, closed, now_ms):
    d = prepare(closed)
    htf = HTF_MAP.get(tf)
    if htf and HTF_FILTER:
        d["htf_ok"] = aligned(d, tf, sym, htf, now_ms)
    if htf and BTC_FILTER and sym != "BTCUSDT":
        d["btc_ok"] = aligned(d, tf, "BTCUSDT", htf, now_ms)
    return d


# ------------------------------------------------------------ الاستراتيجية
def analysis(d, i):
    """8 فحوصات لجودة الدخول. تعيد قائمة (نجح؟، نص)."""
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

    k, kd, kp = d["sk"][i], d["sd"][i], d["sk"][i - 1]
    released = (any(d["sq"][i - j] for j in range(1, 7)) and not d["sq"][i]
                and d["mom"][i] > 0 and d["mom"][i] > d["mom"][i - 1])
    ok = released or (k > kd and k < 80 and k > kp)
    if ok:
        txt = "انفجار ضغط (Squeeze) بزخم صاعد" if released else f"Stoch RSI يتجه للأعلى (K={k:.0f})"
    else:
        txt = f"توقيت ضعيف (Stoch RSI K={k:.0f})"
    res.append((ok, txt))

    ok = min(d["l"][i - 7:i + 1]) > min(d["l"][i - 15:i - 7])
    res.append((ok, "هيكل السوق: قيعان أعلى" if ok else "هيكل السوق: لا قيعان أعلى"))
    return res


def analysis_text(d, i):
    res = analysis(d, i)
    lines = [("✔ " if ok else "✖ ") + t for ok, t in res]
    return f"تحليل الدخول ({sum(1 for ok, _ in res if ok)}/{len(res)}):\n" + "\n".join(lines)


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
    if not d["htf_ok"][i] or not d["btc_ok"][i]:      # اتجاه الإطار الأعلى وBTC
        return False
    if d["h"][i] - d["l"][i] > IMPULSE_ATR * d["atr"][i]:   # شمعة اندفاعية: دخول متأخر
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
        if BE_AFTER and pos["hit"] == BE_AFTER:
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
    # خروج MACD: تقاطع هبوطي + إغلاق تحت EMA20 + مرور حد أدنى من الشموع (لتفادي الانعكاس السريع)
    if (MACD_EXIT and pos["age"] >= MIN_HOLD and d["diff"][i - 1] >= 0 > d["diff"][i]
            and d["c"][i] < d["ema20"][i]):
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
        f"نسبة النجاح (داخل نفس العينة، تفاؤلية): {s['wr']:.0f}% من {s['n']} صفقة{note}\n"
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


def filters_text(sym, tf):
    htf = HTF_MAP.get(tf)
    parts = []
    if htf and HTF_FILTER:
        parts.append(f"اتجاه {htf} صاعد")
    if htf and BTC_FILTER and sym != "BTCUSDT":
        parts.append(f"BTC صاعد ({htf})")
    parts.append("لا شمعة اندفاعية")
    return "الفلاتر الإلزامية ✔ " + " | ".join(parts)


def be_line():
    return f"بعد الهدف {BE_AFTER}: انقل الوقف إلى نقطة الدخول\n" if BE_AFTER else ""


def entry_text(sym, tf, d, i, p, sts):
    avg = (p["e1"] + p["e2"]) / 2
    tps = "\n".join(
        f"الهدف {k}: {fmt(t)} ({(t / avg - 1) * 100:+.1f}%)" for k, t in enumerate(p["tp"], 1)
    )
    stop_pct = (p["stop"] / avg - 1) * 100
    return (
        f"🟢 {pair_name(sym)} — فريم {tf}\n"
        f"🛑 خطورة {risk_label(p['atr_pct'])} — التزم بنسبة الدخول\n\n"
        f"الدخول الأول (فوري): {fmt(p['e1'])}\n"
        f"الدخول الثاني (أمر معلّق): {fmt(p['e2'])}\n"
        f"{tps}\n"
        f"وقف الخسارة: {fmt(p['stop'])} ({stop_pct:+.1f}%)\n\n"
        f"نسبة الدخول: {POSITION_PCT:g}% من رأس المال\n"
        f"أقصى خسارة عند الوقف: نحو {POSITION_PCT * abs(stop_pct) / 100:.2f}% من رأس المال\n"
        f"{be_line()}"
        f"خروج مبكر: تقاطع MACD هبوطي مع إغلاق تحت EMA20 بعد {MIN_HOLD} شموع على الأقل\n\n"
        f"{filters_text(sym, tf)}\n"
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
        note = "\nانقل وقف الخسارة إلى نقطة الدخول." if BE_AFTER and e[1] == BE_AFTER else ""
        return f"🎯 {name}\nتحقق الهدف {e[1]} عند {fmt(e[2])} ({pct:+.1f}%){note}" + tail
    if kind == "SL":
        return f"🛑 {name}\nضُرب وقف الخسارة عند {fmt(e[1])}" + tail
    if kind == "BE":
        return f"⚪ {name}\nأُغلق الجزء المتبقي عند نقطة الدخول (الوقف المعدّل) {fmt(e[1])}" + tail
    if kind == "DONE":
        return f"✅ {name}\nتحققت كل الأهداف، الصفقة مغلقة" + tail
    return f"🔴 {name}\nخروج مبكر: تقاطع MACD هبوطي وإغلاق تحت EMA20 عند {fmt(e[1])}" + tail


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
    d = prepare_full(sym, tf, closed, now_ms)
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
    for start in range(0, len(symbols), CHUNK):
        chunk = symbols[start:start + CHUNK]
        prefetch_round(chunk, {}, now_ms, True, [])
        for sym in chunk:
            for tf in TIMEFRAMES:
                try:
                    data = klines(sym, tf)
                    closed = [k for k in data if k[6] < now_ms]
                    if len(closed) < WARM + 20:
                        continue
                    d = prepare_full(sym, tf, closed, now_ms)
                except InvalidSymbol:
                    skipped.append(sym)
                    break
                except Exception as e:
                    print(f"{sym} {tf}: خطأ: {e}")
                    continue
                tested += 1
                s = stats(backtest(d, len(closed) - 1))
                if s and s["n"] >= 10:
                    rows.append((sym, tf, s))
        _PRE.clear()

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


def simulate(d, end, cutoff_ms, tf_ms):
    """يعيد (صفقات أُغلقت خلال آخر 24 ساعة، صفقة مفتوحة أو None) بمحاكاة قواعد البوت."""
    t = d["t"]
    start = max(WARM, bisect_left(t, cutoff_ms - 3 * DAY_MS))   # نبدأ قبل 3 أيام لالتقاط ما يمتد
    done_trades, pos = [], None
    for i in range(start, end + 1):
        if pos:
            ev, done = step(d, i, pos)
            if done:
                if t[i] + tf_ms - 1 >= cutoff_ms:
                    done_trades.append({"res": trade_result(pos, ev[-1][-1])})
                pos = None
        if not pos and entry_at(d, i):
            sts = stats(backtest(d, i))          # نفس فلتر نسبة النجاح الذي يطبقه البوت
            weak = MIN_WINRATE and (not sts or sts["n"] < MIN_TRADES or sts["wr"] < MIN_WINRATE)
            if not weak:
                pos = levels(d, i)
    open_trade = {"res": trade_result(pos, d["c"][end])} if pos else None
    return done_trades, open_trade


def report():
    """ملخص ربح وخسارة آخر 24 ساعة (محاكاة بنفس قواعد البوت) يُرسل إلى تيليجرام."""
    now_ms = int(time.time() * 1000)
    cutoff = now_ms - DAY_MS
    symbols = resolve_symbols()
    done_trades, open_trades, tested, errors = [], [], 0, 0
    for start in range(0, len(symbols), CHUNK):
        chunk = symbols[start:start + CHUNK]
        prefetch_round(chunk, {}, now_ms, True, [])
        for sym in chunk:
            for tf in TIMEFRAMES:
                try:
                    data = klines(sym, tf)
                    closed = [k for k in data if k[6] < now_ms]
                    if len(closed) < WARM + 20:
                        continue
                    d = prepare_full(sym, tf, closed, now_ms)
                except InvalidSymbol:
                    break
                except Exception as e:
                    errors += 1
                    print(f"{sym} {tf}: تعذّر: {e}")
                    continue
                tested += 1
                trades, op = simulate(d, len(closed) - 1, cutoff, TF_MS[tf])
                for tr in trades:
                    tr.update(sym=sym, tf=tf)
                    done_trades.append(tr)
                if op:
                    op.update(sym=sym, tf=tf)
                    open_trades.append(op)
        _PRE.clear()

    lines = ["📊 ملخص آخر 24 ساعة (محاكاة بنفس قواعد البوت)"]
    if done_trades:
        wins = [x for x in done_trades if x["res"] > 0]
        total = sum(x["res"] for x in done_trades)
        best = max(done_trades, key=lambda x: x["res"])
        worst = min(done_trades, key=lambda x: x["res"])
        lines += [
            f"صفقات مغلقة: {len(done_trades)} | رابحة {len(wins)} | خاسرة {len(done_trades) - len(wins)}"
            f" | نجاح {100 * len(wins) / len(done_trades):.0f}%",
            f"مجموع النتائج: {total:+.2f}% | المتوسط: {total / len(done_trades):+.2f}%",
            f"الأثر على رأس المال ({POSITION_PCT:g}% للصفقة): {total * POSITION_PCT / 100:+.2f}%",
            f"أفضل صفقة: {pair_name(best['sym'])} {best['tf']} {best['res']:+.2f}%",
            f"أسوأ صفقة: {pair_name(worst['sym'])} {worst['tf']} {worst['res']:+.2f}%",
        ]
    else:
        lines.append("لا توجد صفقات أُغلقت خلال آخر 24 ساعة.")
    if open_trades:
        unreal = sum(x["res"] for x in open_trades)
        lines.append(
            f"صفقات مفتوحة: {len(open_trades)} | غير محققة: {unreal:+.2f}% "
            f"(≈ {unreal * POSITION_PCT / 100:+.2f}% من رأس المال)"
        )
    lines += [
        f"عدد الاختبارات: {tested}" + (f" | أخطاء جلب: {errors}" if errors else ""),
        "⚠️ تقديري: لا يشمل الانزلاق ولا تأخر التنفيذ، ولا يعني أنك دخلت كل هذه الصفقات.",
    ]
    text = "\n".join(lines)
    print(text)
    send(text)


def audit_trades(d, end):
    """مثل backtest لكن تعيد (النتيجة %، سبب الخروج) لكل صفقة، وبلا فلتر نسبة النجاح."""
    out, pos = [], None
    for i in range(WARM, end + 1):
        if pos:
            ev, done = step(d, i, pos)
            if done:
                out.append((trade_result(pos, ev[-1][-1]), ev[-1][0]))
                pos = None
        if not pos and entry_at(d, i):
            pos = levels(d, i)
    return out


def audit():
    """تدقيق صادق: نتائج القواعد على كل العملات بلا انتقاء، لكل فريم ولكل صيغة، مع توزيع أسباب الخروج."""
    now_ms = int(time.time() * 1000)
    symbols = resolve_symbols()
    data = {tf: [] for tf in TIMEFRAMES}
    for start in range(0, len(symbols), CHUNK):
        chunk = symbols[start:start + CHUNK]
        prefetch_round(chunk, {}, now_ms, True, [])
        for sym in chunk:
            for tf in TIMEFRAMES:
                try:
                    raw = klines(sym, tf)
                    closed = [k for k in raw if k[6] < now_ms]
                    if len(closed) < WARM + 20:
                        continue
                    data[tf].append(prepare_full(sym, tf, closed, now_ms))
                except InvalidSymbol:
                    break
                except Exception as e:
                    print(f"{sym} {tf}: تعذّر: {e}")
        _PRE.clear()

    variants = [
        ("الحالي", {}),
        ("بدون خروج MACD", {"MACD_EXIT": False}),
        ("الوقف إلى الدخول بعد الهدف 2", {"BE_AFTER": 2}),
        ("وقف أوسع 3 ATR", {"STOP_ATR": 3.0}),
    ]
    names = {"SL": "وقف", "BE": "تعادل", "MACD": "MACD", "DONE": "كل الأهداف"}
    lines = ["🔎 تدقيق القواعد على كل العملات (بلا انتقاء، آخر ~1000 شمعة لكل فريم)"]
    for tf in TIMEFRAMES:
        if not data[tf]:
            continue
        lines.append(f"— فريم {tf} ({len(data[tf])} عملة)")
        for label, over in variants:
            saved = {k: globals()[k] for k in over}
            globals().update(over)
            try:
                res = [t for d in data[tf] for t in audit_trades(d, len(d["c"]) - 1)]
            finally:
                globals().update(saved)
            if not res:
                lines.append(f"{label}: لا صفقات")
                continue
            vals = [r for r, _ in res]
            wins = [v for v in vals if v > 0]
            loss = -sum(v for v in vals if v <= 0)
            pf = "∞" if loss == 0 else f"{sum(wins) / loss:.2f}"
            mix = {}
            for _, kind in res:
                mix[kind] = mix.get(kind, 0) + 1
            mix_txt = " ".join(f"{names.get(k, k)} {100 * v / len(res):.0f}%" for k, v in sorted(mix.items(), key=lambda x: -x[1]))
            lines.append(
                f"{label}: {len(res)} صفقة | ربح {100 * len(wins) / len(res):.0f}% | "
                f"متوسط {sum(vals) / len(vals):+.2f}% | PF {pf} | {mix_txt}"
            )
    lines += [
        "المتوسط السالب في كل الصيغ يعني أن القواعد نفسها بلا ميزة بعد الرسوم.",
        "⚠️ عينة قصيرة من فترة واحدة، ولا تثبت شيئًا نهائيًا.",
    ]
    text = "\n".join(lines)
    print(text)
    send(text)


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
        for start in range(0, len(symbols), CHUNK):
            chunk = symbols[start:start + CHUNK]
            prefetch_round(chunk, st, now_ms, manual, skipped)     # جلب متوازٍ لما سيُفحص فقط
            for sym in chunk:
                if sym in skipped:
                    continue
                rep_lines, dirty = [], False
                for tf in TIMEFRAMES:
                    try:
                        dirty = bool(process(sym, tf, st, now_ms, manual, rep_lines)) or dirty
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
                    reports[sym] = rep_lines
            _PRE.clear()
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
    elif "report" in sys.argv[1:]:
        report()
    elif "audit" in sys.argv[1:]:
        audit()
    else:
        main()
