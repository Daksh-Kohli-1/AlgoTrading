"""Read-only Angel One SmartAPI access. Orders are in trade.py."""
import os, threading, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import pyotp, requests
from dotenv import load_dotenv
from symbols import SYMBOLS
import holidays
from logs_setup import log

load_dotenv()
IST = ZoneInfo("Asia/Kolkata")
LIST_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"


def universe():
    """Nifty 500 from nifty500.csv (downloaded once), else the built-in list."""
    from pathlib import Path
    path = Path("nifty500.csv")
    try:
        if not path.exists():
            r = requests.get(LIST_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            r.raise_for_status()
            if "Symbol" not in r.text[:200]:
                raise ValueError("unexpected file")
            path.write_text(r.text, encoding="utf-8")
        return pd.read_csv(path)["Symbol"].str.strip().tolist()
    except Exception as e:
        log.warning("Nifty 500 list unavailable (%s). Using the built-in list.", e)
        return [s.removesuffix(".NS") for s in SYMBOLS]
MASTER = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
KEYS = ["ANGEL_API_KEY", "ANGEL_CLIENT_ID", "ANGEL_PIN", "ANGEL_TOTP_SECRET"]


def missing_keys():
    return [k for k in KEYS if not os.getenv(k)]


def check(response):
    if not response or not response.get("status"):
        log.error("Angel One rejected a request: %s", response)
        raise RuntimeError((response or {}).get("message", "No response from Angel One"))
    return response.get("data")


def paced(call, gap=1.1):
    """Space out calls from all threads so Angel One's rate limit is not hit."""
    lock, last = threading.Lock(), [0.0]

    def run():
        with lock:
            time.sleep(max(0.0, gap - (time.monotonic() - last[0])))
            try:
                return call()
            finally:
                last[0] = time.monotonic()
    return run


def login():
    from SmartApi import SmartConnect
    api = SmartConnect(api_key=os.getenv("ANGEL_API_KEY"))
    data = check(api.generateSession(os.getenv("ANGEL_CLIENT_ID"), os.getenv("ANGEL_PIN"),
                                     pyotp.TOTP(os.getenv("ANGEL_TOTP_SECRET")).now()))
    api.orderBook, api.position = paced(api.orderBook), paced(api.position)
    return api, data["refreshToken"]


_SESSION, _LOCK = {}, threading.Lock()


def shared(force=False):
    """One login for the dashboard and the capture. Renewed daily on the same object."""
    with _LOCK:
        today = datetime.now(IST).date()
        if force or _SESSION.get("day") != today:
            api = _SESSION.get("api")
            if api:
                data = check(api.generateSession(
                    os.getenv("ANGEL_CLIENT_ID"), os.getenv("ANGEL_PIN"),
                    pyotp.TOTP(os.getenv("ANGEL_TOTP_SECRET")).now()))
                refresh = data["refreshToken"]
            else:
                api, refresh = login()
            _SESSION.update(api=api, refresh=refresh, day=today)
            log.info("Logged in to Angel One")
        return _SESSION["api"], _SESSION["refresh"]


def tokens():
    """{name: instrument token} for our NSE stocks."""
    wanted = {f"{n}-EQ": n for n in universe()}
    rows = requests.get(MASTER, timeout=60).json()
    return {wanted[r["symbol"]]: r["token"] for r in rows
            if r["exch_seg"] == "NSE" and r["symbol"] in wanted}


def quotes(api, token_map):
    """Quotes for all stocks; the API takes 50 tokens per request."""
    ids, out = list(token_map.values()), []
    for i in range(0, len(ids), 50):
        out += check(api.getMarketData("FULL", {"NSE": ids[i:i + 50]}))["fetched"]
        time.sleep(1.1)
    return pd.DataFrame(out)


def candles(api, token, days):
    end = datetime.now(IST)
    data = check(api.getCandleData({
        "exchange": "NSE", "symboltoken": token, "interval": "ONE_DAY",
        "fromdate": (end - timedelta(days=days)).strftime("%Y-%m-%d 09:15"),
        "todate": end.strftime("%Y-%m-%d %H:%M")}))
    df = pd.DataFrame(data or [], columns=["Date", "Open", "High", "Low", "Close", "Volume"])
    df["Date"] = pd.to_datetime(df["Date"]).dt.date
    return df


def market_status(last_feed=None):
    now = datetime.now(IST)
    in_hours = holidays.trading_day(now.date()) and "09:15" <= now.strftime("%H:%M") <= "15:30"
    if in_hours and last_feed and last_feed.date() != now.date():
        return False, "Market closed today (holiday or no trades yet)"
    return (True, "Market open") if in_hours else (False, "Market closed")


def intraday(api, token, days):
    """5-minute candles grouped by date, fetched in 90-day chunks."""
    end, out = datetime.now(IST), {}
    start = end - timedelta(days=days)
    while start < end:
        stop = min(start + timedelta(days=90), end)
        data = check(api.getCandleData({
            "exchange": "NSE", "symboltoken": token, "interval": "FIVE_MINUTE",
            "fromdate": start.strftime("%Y-%m-%d 09:15"),
            "todate": stop.strftime("%Y-%m-%d 15:30")})) or []
        for bar in data:
            out.setdefault(bar[0][:10], []).append(bar)
        start = stop + timedelta(days=1)
        time.sleep(1)
    return out


def backtest(df, bars, min_gap, target, cost=0.3, side="BUY"):
    """side SELL tests gap-downs sold short.
    Buy at 9:20, stop at previous close, exit by 15:15. Stop is counted first.
    cost: assumed round-trip charges plus slippage, in % of trade value."""
    rows = []
    for prev, date in zip(df["Close"].shift()[1:], df["Date"][1:]):
        day = [x for x in bars.get(str(date), []) if "09:20" <= x[0][11:16] < "15:15"]
        if not day or day[0][0][11:16] != "09:20" or day[-1][0][11:16] < "15:10":
            continue
        entry = day[0][1]
        gap = (entry / prev - 1) * 100
        sign = 1 if side == "BUY" else -1
        if gap * sign <= 0 or gap * sign < min_gap:
            continue
        goal = entry * (1 + sign * target / 100)
        result, price = "Closed at 15:15", day[-1][4]
        for x in day:
            low, high = x[3], x[2]
            if (low <= prev) if sign > 0 else (high >= prev):
                result, price = "Stop loss", prev
                break
            if (high >= goal) if sign > 0 else (low <= goal):
                result, price = "Target", goal
                break
        rows.append({"Date": date, "Gap %": round(gap, 2), "Result": result,
                     "Return %": round((price / entry - 1) * 100 * sign - cost, 2)})
    return pd.DataFrame(rows)