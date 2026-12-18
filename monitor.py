"""
مراقب سبوت (شراء فقط) متعدد الفريمات مع تنبيهات تيليجرام.

الاستراتيجية:
  دخول : تقاطع MACD صعودي + RSI < 70 + السعر فوق EMA200 (اختياري)
  وقف الخسارة : الدخول - ATR * ATR_MULT
  الهدف       : الدخول + RR * المخاطرة
  خروج مبكر   : تقاطع MACD هبوطي عند إغلاق الشمعة

نسبة النجاح = نتيجة نفس الاستراتيجية على آخر ~1000 شمعة (اختبار تاريخي)،
وليست ضمانًا للمستقبل. الرسوم محتسبة 0.1% لكل جهة.

المتغيرات البيئية:
  TELEGRAM_TOKEN, TELEGRAM_CHAT_ID  (إلزامية)
  halal.txt     قائمة العملات (سطر لكل عملة). إن لم يوجد يُستخدم SYMBOLS
  كلمة ALL داخل halal.txt = كل أزواج USDT السائلة (حجم 24 ساعة >= MIN_VOLUME)
  exclude.txt   عملات تستثنيها من ALL (سطر لكل عملة)
  MIN_VOLUME    أقل حجم تداول يومي بالدولار (2000000) | MAX_COINS (150)
  SYMBOLS       احتياطي، مثل: DYDXUSDT,BTCUSDT
  MIN_WINRATE   حد أدنى لنسبة النجاح التاريخية لإرسال التنبيه (0 = بدون فلترة)
  MIN_TRADES    أقل عدد صفقات تاريخية لقبول النسبة (5)
  TIMEFRAMES    مثل: 15m,1h,4h,1d
  TREND_FILTER  1 أو 0   | ATR_MULT (1.5) | RR (2)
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
ATR_MULT = float(os.environ.get("ATR_MULT", "1.5"))
RR = float(os.environ.get("RR", "2"))
MIN_WINRATE = float(os.environ.get("MIN_WINRATE", "0"))   # 0 = لا فلترة
MIN_TRADES = int(os.environ.get("MIN_TRADES", "5"))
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
REASONS = {"SL": "وقف الخسارة", "TP": "جني الأرباح", "MACD": "تقاطع MACD هبوطي"}


# ------------------------------------------------------------ الشبكة
class InvalidSymbol(Exception):
    pass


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


def klines(symbol, tf):
    last_err = None
    for host in HOSTS:
        try:
            return get_json(f"{host}/api/v3/klines?symbol={symbol}&interval={tf}&limit=1000")
        except urllib.error.HTTPError as e:
            if e.code == 400:
                raise InvalidSymbol(symbol)
            last_err = e
        except Exception as e:
            last_err = e
    raise last_err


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


def send(text):
    token = os.environ["TELEGRAM_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    urllib.request.urlopen(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20
    )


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
    line = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    sig = ema(line, 9)
    return {
        "t": [k[0] for k in closed], "c": c, "h": h, "l": l,
        "diff": [a - b for a, b in zip(line, sig)],
        "rsi": rsi(c), "atr": atr(h, l, c), "ema": ema(c, 200),
    }


# ------------------------------------------------------------ الاستراتيجية
def entry_at(d, i):
    if i < WARM or i < 1:
        return False
    if not (d["diff"][i - 1] <= 0 < d["diff"][i]):
        return False
    if d["rsi"][i] >= 70:
        return False
    if TREND_FILTER and d["c"][i] <= d["ema"][i]:
        return False
    return d["atr"][i] > 0


def levels(d, i):
    entry = d["c"][i]
    risk = min(ATR_MULT * d["atr"][i], entry * 0.99)
    return {"entry": entry, "sl": entry - risk, "tp": entry + RR * risk}


def check_exit(d, i, pos):
    if d["l"][i] <= pos["sl"]:        # عند تحقق الاثنين في نفس الشمعة نفترض الخسارة أولًا
        return "SL", pos["sl"]
    if d["h"][i] >= pos["tp"]:
        return "TP", pos["tp"]
    if d["diff"][i - 1] >= 0 > d["diff"][i]:
        return "MACD", d["c"][i]
    return None


def pnl(entry, exit_price):
    return (exit_price / entry - 1) * 100 - 2 * FEE


def backtest(d, end):
    trades, pos = [], None
    for i in range(WARM, end + 1):
        if pos:
            ex = check_exit(d, i, pos)
            if ex:
                trades.append(pnl(pos["entry"], ex[1]))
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
            if s["pos"]:
                ex = check_exit(d, i, s["pos"])
                if ex:
                    p = s["pos"]
                    res = pnl(p["entry"], ex[1])
                    send(
                        f"🔴 خروج (سبوت) — {sym} | {tf}\n"
                        f"السبب: {REASONS[ex[0]]}\n"
                        f"الدخول {fmt(p['entry'])} ← الخروج {fmt(ex[1])}\n"
                        f"النتيجة بعد الرسوم: {res:+.2f}%"
                    )
                    s["pos"] = None
            if not s["pos"] and entry_at(d, i):
                p = levels(d, i)
                sts = stats(backtest(d, i))
                weak = MIN_WINRATE and (not sts or sts["n"] < MIN_TRADES or sts["wr"] < MIN_WINRATE)
                if not weak:
                    s["pos"] = p
                    send(
                        f"🟢 شراء (سبوت) — {sym} | {tf}\n"
                        f"الدخول: {fmt(p['entry'])}\n"
                        f"وقف الخسارة: {fmt(p['sl'])} ({(p['sl'] / p['entry'] - 1) * 100:+.2f}%)\n"
                        f"الهدف: {fmt(p['tp'])} ({(p['tp'] / p['entry'] - 1) * 100:+.2f}%)\n"
                        f"{stats_text(sts)}\n"
                        f"خروج مبكر إذا حدث تقاطع MACD هبوطي.\n"
                        f"⚠️ نتائج الماضي لا تضمن المستقبل"
                    )
            s["last"] = d["t"][i]

    st[key] = s
    if manual:
        side = "فوق" if d["diff"][-1] > 0 else "تحت"
        pos_txt = "صفقة مفتوحة" if s["pos"] else "لا صفقة"
        st_all = stats(backtest(d, len(closed) - 1))
        wr = f"{st_all['wr']:.0f}% / {st_all['n']} صفقة" if st_all else "لا صفقات"
        report.append(f"{tf}: MACD {side} Signal | {pos_txt} | تاريخيًا {wr}")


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


def main():
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    now_ms = int(time.time() * 1000)
    st = load_state()
    failed = False
    skipped = []
    reports = {}
    symbols = resolve_symbols()

    for sym in symbols:
        report = []
        for tf in TIMEFRAMES:
            try:
                process(sym, tf, st, now_ms, manual, report)
                save_state(st)
            except InvalidSymbol:
                print(f"{sym}: رمز غير موجود في Binance سبوت، تم تخطيه")
                skipped.append(sym)
                break
            except Exception as e:
                print(f"{sym} {tf}: خطأ: {e}")
                failed = True
        reports[sym] = report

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

    if failed:
        sys.exit(1)


if __name__ == "__main__":
    if "rank" in sys.argv[1:]:
        rank()
    else:
        main()
