"""
NSE Alert Bot v2: runs 24/7
  - 08:30 IST (Mon-Fri): PRE-MARKET briefing (global cues, top setups, overnight news)
  - 09:15-15:30 IST: scans Nifty 50 every 15 min, alerts with entry / SL / target
  - All other times (nights, weekends): news watch, alerts on strongly positive/negative headlines

SETUP
  pip install yfinance pandas feedparser vaderSentiment twilio
  Env vars (any one channel is enough; both can be set):
    WhatsApp (Twilio): TWILIO_SID, TWILIO_TOKEN, TWILIO_FROM=whatsapp:+14155238886, WHATSAPP_TO=whatsapp:+91XXXXXXXXXX
    Telegram:          TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
  No keys set = dry run (prints to console).

RUN
  python nse_bot.py --premarket   # test the morning briefing now
  python nse_bot.py --scan        # test one market scan now
  python nse_bot.py --news        # test one news watch now
  python nse_bot.py               # run 24/7

NOT FINANCIAL ADVICE. Rule-based signals can be wrong. Always use the stop-loss.
"""
import os, sys, json, time, urllib.request, urllib.parse, datetime as dt
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf
import feedparser
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

# ---------- CONFIG ----------
# Nifty 50 (index changes now and then, so edit freely; bad tickers are skipped)
NIFTY50 = ["ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BAJAJ-AUTO",
           "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL", "CIPLA", "COALINDIA", "DRREDDY",
           "EICHERMOT", "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HEROMOTOCO",
           "HINDALCO", "HINDUNILVR", "ICICIBANK", "INDUSINDBK", "INFY", "ITC", "JIOFIN",
           "JSWSTEEL", "KOTAKBANK", "LT", "M&M", "MARUTI", "NESTLEIND", "NTPC", "ONGC",
           "POWERGRID", "RELIANCE", "SBILIFE", "SBIN", "SHRIRAMFIN", "SUNPHARMA",
           "TATACONSUM", "TATASTEEL", "TCS", "TECHM", "TITAN", "TRENT", "ULTRACEMCO", "WIPRO"]
WATCHLIST = [s + ".NS" for s in NIFTY50]

GLOBAL = {"S&P 500": "^GSPC", "Nasdaq": "^IXIC", "Nikkei": "^N225", "Hang Seng": "^HSI",
          "Brent crude": "BZ=F", "USD/INR": "INR=X", "India VIX": "^INDIAVIX", "Nifty 50": "^NSEI"}

MIN_SCORE = 3            # alert when |score| >= this
SL_ATR, TARGET_ATR = 1.5, 3.0   # stop / target distance in ATRs (1:2 risk-reward)
STRONG_NEWS = 0.6        # |sentiment| of a single headline to trigger a night/weekend news alert
SCAN_EVERY_MIN, NEWS_EVERY_MIN = 15, 60
PREMARKET_AT = dt.time(8, 30)
OPEN, CLOSE = dt.time(9, 15), dt.time(15, 30)
IST = ZoneInfo("Asia/Kolkata")
STATE_FILE = "bot_state.json"

sia = SentimentIntensityAnalyzer()

# ---------- LANGUAGE ----------
# Set BOT_LANG=en for English. Default is Telugu. News headlines stay in their original language.
LANG = os.getenv("BOT_LANG", "te")
TXT = {
    "en": {
        "up": "uptrend (price > EMA20 > EMA50)", "down": "downtrend (price < EMA20 < EMA50)",
        "macd_up": "MACD bullish cross", "macd_dn": "MACD bearish cross",
        "rsi_strong": "RSI {v:.0f} (strong, not overbought)", "rsi_over": "RSI {v:.0f} (overbought)",
        "rsi_under": "RSI {v:.0f} (oversold bounce?)", "vol": "volume {v:.1f}x normal",
        "news_pos": "positive news ({v:+.2f})", "news_neg": "negative news ({v:+.2f})",
        "BUY": "BUY", "AVOID": "AVOID", "score": "score", "price": "Price", "entry": "Entry",
        "sl": "Stop-loss", "target": "Target", "weak": "Weak setup: avoid new longs / consider exiting",
        "why": "Why", "news": "News", "disc": "Not advice. Use your stop-loss.",
        "pre_title": "Pre-market briefing", "global": "Global cues", "headlines": "Headlines",
        "setups": "Top setups for today (entry / SL / target)", "none": "none meet the criteria",
        "avoid": "Weak, avoid",
        "pre_foot": "Levels based on last close. Reconfirm after the open. Not advice.",
        "pos_news": "Positive news", "neg_news": "Negative news", "sent": "sentiment",
        "news_foot": "Check before the open. Not advice.",
    },
    "te": {
        "up": "అప్‌ట్రెండ్ (ధర > EMA20 > EMA50)", "down": "డౌన్‌ట్రెండ్ (ధర < EMA20 < EMA50)",
        "macd_up": "MACD బుల్లిష్ క్రాస్", "macd_dn": "MACD బేరిష్ క్రాస్",
        "rsi_strong": "RSI {v:.0f} (బలంగా ఉంది, ఓవర్‌బాట్ కాదు)", "rsi_over": "RSI {v:.0f} (ఓవర్‌బాట్)",
        "rsi_under": "RSI {v:.0f} (ఓవర్‌సోల్డ్, రీబౌండ్ అవకాశం)", "vol": "వాల్యూమ్ సాధారణం కంటే {v:.1f} రెట్లు",
        "news_pos": "పాజిటివ్ వార్తలు ({v:+.2f})", "news_neg": "నెగటివ్ వార్తలు ({v:+.2f})",
        "BUY": "కొనండి (BUY)", "AVOID": "దూరంగా ఉండండి (AVOID)", "score": "స్కోర్", "price": "ధర",
        "entry": "ఎంట్రీ", "sl": "స్టాప్-లాస్", "target": "టార్గెట్",
        "weak": "బలహీన సెటప్: కొత్తగా కొనకండి / ఎగ్జిట్ పరిగణించండి",
        "why": "కారణాలు", "news": "వార్త", "disc": "ఇది పెట్టుబడి సలహా కాదు. స్టాప్-లాస్ తప్పక వాడండి.",
        "pre_title": "మార్కెట్ ముందు బ్రీఫింగ్", "global": "గ్లోబల్ సంకేతాలు", "headlines": "ముఖ్య వార్తలు",
        "setups": "ఈరోజు టాప్ సెటప్స్ (ఎంట్రీ / SL / టార్గెట్)", "none": "ఏవీ ప్రమాణాలకు సరిపోలేదు",
        "avoid": "బలహీనం, దూరంగా ఉండండి",
        "pre_foot": "లెవల్స్ నిన్నటి క్లోజ్ ఆధారంగా ఉన్నాయి. మార్కెట్ ఓపెన్ అయ్యాక మళ్లీ చూసుకోండి. పెట్టుబడి సలహా కాదు.",
        "pos_news": "పాజిటివ్ వార్త", "neg_news": "నెగటివ్ వార్త", "sent": "సెంటిమెంట్",
        "news_foot": "మార్కెట్ ఓపెన్ ముందు చూసుకోండి. పెట్టుబడి సలహా కాదు.",
    },
}


def tr(key, **kw):
    return TXT.get(LANG, TXT["en"])[key].format(**kw)


# ---------- DATA + INDICATORS ----------
def add_indicators(df):
    c, h, l = df["Close"], df["High"], df["Low"]
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - 100 / (1 + up / dn)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    df["macd_hist"] = macd - macd.ewm(span=9, adjust=False).mean()
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df["volavg"] = df["Volume"].shift(1).rolling(20).mean()  # prior 20 days, excludes today
    return df


def fetch(symbols, period="6mo"):
    raw = yf.download(symbols, period=period, interval="1d", group_by="ticker",
                      auto_adjust=True, progress=False, threads=True)
    out = {}
    for s in symbols:
        try:
            df = raw[s].dropna(subset=["Close"]).copy()
            if len(df) >= 60:
                out[s] = add_indicators(df)
        except Exception:
            print(f"skip {s}: no data")
    return out


# ---------- SCORING (shared with backtest.py) ----------
def tech_score(last, prev, vol_ratio):
    score, why = 0, []
    if last.Close > last.ema20 > last.ema50:
        score += 1; why.append(tr("up"))
    elif last.Close < last.ema20 < last.ema50:
        score -= 1; why.append(tr("down"))
    if prev.macd_hist <= 0 < last.macd_hist:
        score += 1; why.append(tr("macd_up"))
    elif prev.macd_hist >= 0 > last.macd_hist:
        score -= 1; why.append(tr("macd_dn"))
    if 50 <= last.rsi <= 68:
        score += 1; why.append(tr("rsi_strong", v=last.rsi))
    elif last.rsi > 75:
        score -= 1; why.append(tr("rsi_over", v=last.rsi))
    elif last.rsi < 30:
        score += 1; why.append(tr("rsi_under", v=last.rsi))
    if vol_ratio >= 1.5:
        score += 1 if last.Close > prev.Close else -1
        why.append(tr("vol", v=vol_ratio))
    return score, why


def levels(side, px, atr):
    if side == "BUY":
        return px - SL_ATR * atr, px + TARGET_ATR * atr
    return px + SL_ATR * atr, px - TARGET_ATR * atr


# ---------- NEWS ----------
_news_cache = {}


def get_news(query, ttl_min=30):
    now = time.time()
    if query in _news_cache and now - _news_cache[query][0] < ttl_min * 60:
        return _news_cache[query][1]
    q = urllib.parse.quote(query + " when:1d")
    feed = feedparser.parse(f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en")
    items = [(e.title, sia.polarity_scores(e.title)["compound"]) for e in feed.entries[:8]]
    _news_cache[query] = (now, items)
    return items


def stock_news(sym):
    items = get_news(sym.replace(".NS", "") + " share NSE")
    if not items:
        return 0.0, None
    avg = sum(s for _, s in items) / len(items)
    top = max(items, key=lambda x: abs(x[1]))[0]
    return avg, top


# ---------- ANALYSIS ----------
def analyze(sym, df, vol_frac=1.0):
    last, prev = df.iloc[-1], df.iloc[-2]
    if not last.volavg or pd.isna(last.volavg):
        return None
    vol_ratio = last.Volume / (last.volavg * vol_frac)
    score, why = tech_score(last, prev, vol_ratio)
    headline = None
    if abs(score) >= MIN_SCORE - 1:  # only spend a news lookup when it could matter
        sent, headline = stock_news(sym)
        if sent > 0.2:
            score += 1; why.append(tr("news_pos", v=sent))
        elif sent < -0.2:
            score -= 1; why.append(tr("news_neg", v=sent))
    side = "BUY" if score > 0 else "AVOID"
    sl, tgt = levels(side, last.Close, last.atr)
    return dict(symbol=sym.replace(".NS", ""), side=side, score=score, px=last.Close,
                sl=sl, tgt=tgt, why=why, headline=headline)


def qualifies(s):
    return s and abs(s["score"]) >= MIN_SCORE


def format_alert(s):
    out = [f"*{tr(s['side'])}: {s['symbol']}* ({tr('score')} {s['score']:+d})", f"{tr('price')} ~ {s['px']:.2f}"]
    if s["side"] == "BUY":
        out += [f"{tr('entry')}: {s['px']:.2f}", f"{tr('sl')}: {s['sl']:.2f}", f"{tr('target')}: {s['tgt']:.2f} (1:2)"]
    else:
        out.append(tr("weak"))
    out.append(f"{tr('why')}: " + "; ".join(s["why"]))
    if s["headline"]:
        out.append(f"{tr('news')}: {s['headline']}")
    out.append(tr("disc"))
    return "\n".join(out)


# ---------- DELIVERY ----------
def notify(text):
    sent = False
    for chunk in [text[i:i + 1500] for i in range(0, len(text), 1500)]:
        sid, tok = os.getenv("TWILIO_SID"), os.getenv("TWILIO_TOKEN")
        frm, to = os.getenv("TWILIO_FROM"), os.getenv("WHATSAPP_TO")
        if all([sid, tok, frm, to]):
            from twilio.rest import Client
            Client(sid, tok).messages.create(body=chunk, from_=frm, to=to)
            sent = True
        tg, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
        if tg and chat:
            data = urllib.parse.urlencode({"chat_id": chat, "text": chunk}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{tg}/sendMessage", data, timeout=20)
            sent = True
        if not sent:
            print("[DRY RUN]\n" + chunk + "\n")


# ---------- STATE (dedupe) ----------
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return []


def save_state(sent):
    with open(STATE_FILE, "w") as f:
        json.dump(sent[-1000:], f)


# ---------- JOBS ----------
def pct(t):
    h = yf.Ticker(t).history(period="5d")["Close"].dropna()
    return h.iloc[-1], (h.iloc[-1] / h.iloc[-2] - 1) * 100


def premarket():
    today = dt.datetime.now(IST).strftime("%Y-%m-%d")
    sent = load_state()
    if f"{today}:PREMARKET" in sent:
        return
    lines = [f"*{tr('pre_title')}, {today}*", "", f"*{tr('global')}*"]
    for name, t in GLOBAL.items():
        try:
            lvl, ch = pct(t)
            lines.append(f"{name}: {lvl:,.2f} ({ch:+.2f}%)")
        except Exception:
            pass
    heads = [t for t, _ in get_news("Sensex Nifty market today", ttl_min=0)[:3]]
    if heads:
        lines += ["", f"*{tr('headlines')}*"] + [f"- {h}" for h in heads]

    data = fetch(WATCHLIST)
    res = [r for r in (analyze(s, d) for s, d in data.items()) if r]
    buys = sorted([r for r in res if r["score"] >= MIN_SCORE], key=lambda r: -r["score"])[:5]
    avoid = sorted([r for r in res if r["score"] <= -MIN_SCORE], key=lambda r: r["score"])[:3]
    lines += ["", f"*{tr('setups')}*"]
    lines += [f"- {r['symbol']} {r['px']:.1f} / {r['sl']:.1f} / {r['tgt']:.1f} (score {r['score']:+d})"
              for r in buys] or [f"- {tr('none')}"]
    if avoid:
        lines += ["", f"*{tr('avoid')}*"] + [f"- {r['symbol']} (score {r['score']:+d})" for r in avoid]
    lines += ["", tr("pre_foot")]
    notify("\n".join(lines))
    sent.append(f"{today}:PREMARKET")
    save_state(sent)


def scan():
    now = dt.datetime.now(IST)
    mins = (now.hour * 60 + now.minute) - (OPEN.hour * 60 + OPEN.minute)
    frac = min(max(mins / 375, 0.1), 1.0)  # share of the trading day elapsed
    sent = load_state()
    today = now.strftime("%Y-%m-%d")
    for sym, df in fetch(WATCHLIST).items():
        s = analyze(sym, df, frac)
        if qualifies(s):
            key = f"{today}:{s['symbol']}:{s['side']}"
            if key not in sent:
                notify(format_alert(s))
                sent.append(key)
    save_state(sent)


def news_watch():
    sent = load_state()
    alerts = 0
    for sym in WATCHLIST:
        for title, score in get_news(sym.replace(".NS", "") + " share NSE"):
            if abs(score) >= STRONG_NEWS and title not in sent and alerts < 5:
                tag = tr("pos_news") if score > 0 else tr("neg_news")
                notify(f"*{tag}: {sym.replace('.NS', '')}*\n{title}\n({tr('sent')} {score:+.2f})\n{tr('news_foot')}")
                sent.append(title)
                alerts += 1
    save_state(sent)


def market_open(now):
    return now.weekday() < 5 and OPEN <= now.time() <= CLOSE


# ---------- 24/7 LOOP ----------
def run_forever():
    last = {"scan": 0, "news": 0}
    print("Bot running 24/7. Ctrl+C to stop.")
    while True:
        try:
            now = dt.datetime.now(IST)
            t = time.time()
            if now.weekday() < 5 and PREMARKET_AT <= now.time() < OPEN:
                premarket()  # no-op if already sent today
            if market_open(now):
                if t - last["scan"] >= SCAN_EVERY_MIN * 60:
                    scan(); last["scan"] = t
            elif t - last["news"] >= NEWS_EVERY_MIN * 60:
                news_watch(); last["news"] = t
        except Exception as e:
            print("loop error:", e)
        time.sleep(30)


if __name__ == "__main__":
    if "--premarket" in sys.argv:
        premarket()
    elif "--scan" in sys.argv:
        scan()
    elif "--news" in sys.argv:
        news_watch()
    else:
        run_forever()
