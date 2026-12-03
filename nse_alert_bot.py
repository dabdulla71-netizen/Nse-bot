"""
NSE Alert Bot: scans technicals + news, sends WhatsApp alerts with entry / stop-loss / target.

SETUP
  pip install yfinance pandas feedparser vaderSentiment twilio
  Twilio WhatsApp sandbox (free): twilio.com/whatsapp -> join sandbox from your phone.
  Set env vars:
    TWILIO_SID, TWILIO_TOKEN
    TWILIO_FROM=whatsapp:+14155238886      (sandbox number)
    WHATSAPP_TO=whatsapp:+91XXXXXXXXXX     (your number)
  If these are missing, alerts just print to the console (dry run).

RUN
  python nse_alert_bot.py --once     # single scan, good for testing
  python nse_alert_bot.py            # loops every 30 min during market hours (IST)

NOT FINANCIAL ADVICE. Signals are rule-based and can be wrong. Always use the stop-loss.
"""
import os, sys, json, time, datetime as dt
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf
import feedparser
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

# ---------- CONFIG ----------
WATCHLIST = {  # NSE symbol : name used for the news search
    "RELIANCE.NS": "Reliance Industries",
    "TCS.NS": "TCS",
    "HDFCBANK.NS": "HDFC Bank",
    "INFY.NS": "Infosys",
    "ICICIBANK.NS": "ICICI Bank",
    "SBIN.NS": "State Bank of India",
    "TATAMOTORS.NS": "Tata Motors",
    "ITC.NS": "ITC",
}
MIN_SCORE = 3          # alert only if score >= this (bullish) or <= -MIN_SCORE (bearish)
SL_ATR = 1.5           # stop-loss distance in ATRs
TARGET_ATR = 3.0       # target distance in ATRs (risk:reward = 1:2)
SCAN_EVERY_MIN = 30
IST = ZoneInfo("Asia/Kolkata")
STATE_FILE = "alerted.json"  # prevents repeat alerts on the same day

sia = SentimentIntensityAnalyzer()


# ---------- INDICATORS ----------
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    c, h, l = df["Close"], df["High"], df["Low"]
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - 100 / (1 + up / dn)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    df["hist"] = macd - macd.ewm(span=9, adjust=False).mean()
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df["volavg"] = df["Volume"].rolling(20).mean()
    return df


def news_sentiment(name: str):
    url = f"https://news.google.com/rss/search?q={name.replace(' ', '+')}+stock+when:1d&hl=en-IN&gl=IN&ceid=IN:en"
    items = feedparser.parse(url).entries[:8]
    if not items:
        return 0.0, None
    scores = [sia.polarity_scores(e.title)["compound"] for e in items]
    avg = sum(scores) / len(scores)
    top = items[scores.index(max(scores, key=abs))].title
    return avg, top


# ---------- SIGNAL LOGIC ----------
def analyze(symbol: str, name: str):
    df = yf.Ticker(symbol).history(period="6mo", interval="1d")
    if len(df) < 60:
        return None
    df = add_indicators(df)
    last, prev = df.iloc[-1], df.iloc[-2]
    sent, headline = news_sentiment(name)

    score, why = 0, []
    if last.Close > last.ema20 > last.ema50:
        score += 1; why.append("uptrend (price > EMA20 > EMA50)")
    elif last.Close < last.ema20 < last.ema50:
        score -= 1; why.append("downtrend (price < EMA20 < EMA50)")
    if prev.hist <= 0 < last.hist:
        score += 1; why.append("MACD bullish cross")
    elif prev.hist >= 0 > last.hist:
        score -= 1; why.append("MACD bearish cross")
    if 50 <= last.rsi <= 68:
        score += 1; why.append(f"RSI {last.rsi:.0f} (strong, not overbought)")
    elif last.rsi > 75:
        score -= 1; why.append(f"RSI {last.rsi:.0f} (overbought)")
    elif last.rsi < 30:
        score += 1; why.append(f"RSI {last.rsi:.0f} (oversold bounce?)")
    if last.Volume > 1.5 * last.volavg:
        score += 1 if last.Close > prev.Close else -1
        why.append("volume spike")
    if sent > 0.2:
        score += 1; why.append(f"positive news ({sent:+.2f})")
    elif sent < -0.2:
        score -= 1; why.append(f"negative news ({sent:+.2f})")

    if abs(score) < MIN_SCORE:
        return None

    px, atr = last.Close, last.atr
    if score > 0:
        side, sl, tgt = "BUY", px - SL_ATR * atr, px + TARGET_ATR * atr
    else:
        side, sl, tgt = "AVOID / EXIT", px + SL_ATR * atr, px - TARGET_ATR * atr
    return dict(symbol=symbol.replace(".NS", ""), side=side, score=score, px=px, sl=sl,
                tgt=tgt, why=why, headline=headline)


def format_msg(s: dict) -> str:
    lines = [f"*{s['side']}: {s['symbol']}* (score {s['score']:+d})",
             f"Entry ~ {s['px']:.2f}"]
    if s["side"] == "BUY":
        lines += [f"Stop-loss: {s['sl']:.2f}", f"Target: {s['tgt']:.2f} (1:2)"]
    else:
        lines += [f"Weakness: watch {s['sl']:.2f} as reversal level"]
    lines.append("Why: " + "; ".join(s["why"]))
    if s["headline"]:
        lines.append(f"News: {s['headline']}")
    lines.append("_Not advice. Use your stop-loss._")
    return "\n".join(lines)


# ---------- DELIVERY ----------
def send_whatsapp(text: str):
    sid, tok = os.getenv("TWILIO_SID"), os.getenv("TWILIO_TOKEN")
    frm, to = os.getenv("TWILIO_FROM"), os.getenv("WHATSAPP_TO")
    if not all([sid, tok, frm, to]):
        print("[DRY RUN]\n" + text + "\n")
        return
    from twilio.rest import Client
    Client(sid, tok).messages.create(body=text, from_=frm, to=to)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def scan():
    today = dt.datetime.now(IST).strftime("%Y-%m-%d")
    state = load_state()
    sent_today = state.get(today, [])
    for sym, name in WATCHLIST.items():
        try:
            s = analyze(sym, name)
        except Exception as e:
            print(f"{sym}: error {e}")
            continue
        key = f"{s['symbol']}:{s['side']}" if s else None
        if s and key not in sent_today:
            send_whatsapp(format_msg(s))
            sent_today.append(key)
    with open(STATE_FILE, "w") as f:
        json.dump({today: sent_today}, f)


def market_open() -> bool:
    n = dt.datetime.now(IST)
    return n.weekday() < 5 and dt.time(9, 15) <= n.time() <= dt.time(15, 30)


if __name__ == "__main__":
    if "--once" in sys.argv:
        scan()
    else:
        while True:
            if market_open():
                scan()
            time.sleep(SCAN_EVERY_MIN * 60)
