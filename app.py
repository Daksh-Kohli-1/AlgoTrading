from datetime import datetime
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
import auth
import broker
import holidays
import dataset
import history as records
import dma
import os
import trade
import feed
from logs_setup import log

st.set_page_config(page_title="Trading dashboard", layout="wide")
auth.require_login()
st.markdown("""<style>
.stButton button{border:1px solid #cfe0f5;border-radius:8px;transition:background .15s}
.stButton button:hover{background:#dbeafe;border-color:#1d4ed8;color:#0b3d91}
.stButton button[kind="primary"]{background:#1d4ed8;color:#fff}
.stButton button[kind="primary"]:hover{background:#0b3d91;color:#fff}
[data-testid="stSidebar"]{background:#eff6ff}
[data-testid="stMetric"]{border:1px solid #cfe0f5;border-radius:10px;padding:12px}
[data-testid="stMetric"]:hover{background:#eff6ff}
.stSpinner i{border-top-color:#1d4ed8!important}
</style>""", unsafe_allow_html=True)
if broker.missing_keys():
    st.error("Add these to your .env file, then restart: " + ", ".join(broker.missing_keys()))
    st.stop()


def session():
    return broker.shared()


@st.cache_data(ttl=86400, show_spinner="Loading instrument list")
def tokens():
    return broker.tokens()


@st.cache_data(ttl=86400, show_spinner="Getting yesterday's closing prices (once a day)")
def day_quotes(day):
    return broker.quotes(session()[0], tokens())


def quotes():
    """Previous close is fixed for the day; live prices come from the WebSocket."""
    return day_quotes(str(datetime.now(broker.IST).date()))


@st.cache_data(ttl=30, show_spinner=False)
def account(method):
    return broker.check(getattr(session()[0], method)())


@st.cache_data(ttl=300, show_spinner="Getting history")
def history(name, days):
    return broker.candles(session()[0], tokens()[name], days)


def money(value):
    return f"₹{float(value or 0):,.2f}"


def table(data, empty):
    df = pd.DataFrame([] if data is None else data)
    if df.empty:
        st.info(empty)
    else:
        st.dataframe(df, hide_index=True)
    return df


def trade_history():
    st.subheader("Trade history")
    try:
        records.sync(session()[0])
    except Exception as e:
        st.warning(f"Could not fetch today's latest trades ({e}).")
    try:
        rows = records.load()
        if not rows:
            st.info("No trades recorded yet.")
            return
        try:
            dataset.update_volatility(session()[0])
        except Exception as e:
            st.warning(f"Volatility not updated yet ({e}).")
        data = dataset.rows()
        if data:
            st.write("**Results (before charges)**")
            st.dataframe(pd.DataFrame(dataset.stats(data)), hide_index=True)
        st.download_button(
            "Download trade history (Excel)", records.excel(rows), "trade_history.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        st.caption(f"{len(rows)} trades saved in {records.PATH}")
    except Exception as e:
        st.error(f"Could not read the history file {records.PATH}: {e}")


def market_calendar():
    today = datetime.now(broker.IST).date()
    with st.sidebar:
        st.markdown("**Today is a trading day**" if holidays.trading_day(today)
                    else "**Market is closed today**")
        nxt = holidays.next_trading_day(today)
        if nxt:
            st.caption(f"Next trading day: {nxt:%a, %d %b %Y}")
        with st.expander("Market holidays"):
            st.write("  \n".join(f"{d:%a, %d %b %Y}" for d in holidays.upcoming(today))
                     or "No dates listed. Add the new year's list to holidays.py.")
            st.caption("Saturdays and Sundays are also closed. Special sessions and "
                       "last-minute changes are not included: check NSE.")


def overview():
    trade_history()
    funds = account("rmsLimit") or {}
    held = account("allholding") or {}
    total = held.get("totalholding") or {}
    a, b, c, d = st.columns(4)
    a.metric("Available cash", money(funds.get("availablecash")))
    b.metric("Holdings value", money(total.get("totalholdingvalue")))
    c.metric("Invested", money(total.get("totalinvvalue")))
    d.metric("Holdings P&L", money(total.get("totalprofitandloss")),
             f"{float(total.get('totalpnlpercentage') or 0):.2f}%")
    df = pd.DataFrame(held.get("holdings") or [])
    if df.empty:
        st.info("No holdings yet. Charts will appear once you own shares.")
    else:
        for col in ["quantity", "ltp", "profitandloss"]:
            df[col] = pd.to_numeric(df[col])
        df["value"] = df.quantity * df.ltp
        left, right = st.columns(2)
        left.plotly_chart(px.pie(df, names="tradingsymbol", values="value", hole=.55,
                                 title="Allocation"))
        right.plotly_chart(px.bar(df.sort_values("profitandloss"), x="tradingsymbol",
                                  y="profitandloss", title="Profit or loss by stock"))
    with st.expander("All fund and margin figures"):
        st.dataframe(pd.DataFrame(funds.items(), columns=["Item", "Value"]).astype(str),
                     hide_index=True)


def holdings():
    table((account("allholding") or {}).get("holdings"), "No holdings.")


def activity():
    for title, method in [("Positions", "position"), ("Today’s orders", "orderBook"),
                          ("Today’s trades", "tradeBook")]:
        st.subheader(title)
        table(account(method), f"Nothing under {title.lower()}.")


MAX_PRICE = float(os.getenv("MAX_STOCK_PRICE", "1500"))


def price_filter(df, key):
    """Hide expensive stocks unless the box is ticked. Returns (rows, limit or None)."""
    a, b = st.columns(2)
    limit = a.number_input("Price filter ₹", 1.0, value=MAX_PRICE, step=100.0, key="max" + key)
    if b.checkbox(f"Show stocks above ₹{limit:,.0f}", key="all" + key):
        return df, None
    return df[df.ltp <= limit], limit


def scan():
    df = quotes().copy()
    df["ltp"] = df.symbolToken.map(feed.TICKS).fillna(df.ltp)
    saved = trade.persist()
    df["open920"] = pd.to_numeric(df.symbolToken.map(saved))
    df["Gap %"] = ((df.open920 / df.close - 1) * 100).round(2)
    df["Since 9:20 %"] = ((df.ltp / df.open920 - 1) * 100).round(2)
    averages = dma.load()
    df["vs DMA %"] = [round((p / v[0] - 1) * 100, 2) if (v := averages.get(t)) else None
                      for t, p in zip(df.symbolToken, df.ltp)]
    df["50 DMA"] = [round(v[0], 2) if (v := averages.get(t)) else None for t in df.symbolToken]
    df["DMA flag"] = [dma.flag(averages.get(t), p, st.session_state.get("dma_min", 3.0)) for t, p in zip(df.symbolToken, df.ltp)]
    return df, saved


def dma_button():
    st.session_state.dma_min = st.number_input(
        "Flag when price is this % or more above the 50 DMA", 0.0, 50.0,
        st.session_state.get("dma_min", 3.0), 0.5)
    if st.button("Calculate 50 DMA now (also runs by itself from 8:00, about 10 minutes)"):
        dma.fetch(session()[0], tokens())
    running = dma.STATE["thread"] and dma.STATE["thread"].is_alive()
    st.caption(f"50 DMA ready for {len(dma.load())} of {len(tokens())} stocks"
               + (", still working." if running else "."))
    if dma.STATE["error"]:
        st.warning(dma.STATE["error"])


def shaded(part, colour):
    st.dataframe(part.style.set_properties(**{"background-color": colour})
                 .format(precision=2), hide_index=True)


@st.fragment(run_every=5)
def market():
    df, saved = scan()
    total, got = len(tokens()), int(df.open920.notna().sum())
    if feed.STATE["connected"]:
        st.success("Live feed connected")
    else:
        st.error("Live feed not connected. " + feed.STATE["error"])
    st.progress(min(got / total, 1.0), text=f"9:20 price available for {got} of {total} stocks")
    if total < 400:
        st.warning("Nifty 500 list not loaded, scanning the built-in list. See README.")
    ready = datetime.now(broker.IST).strftime("%H:%M") >= "09:21"
    st.caption("Saved automatically in the 9:20 minute when the app was started with run.py. "
               f"The button reads today’s missed prices from candles, about "
               f"{(total - got) * 3 // 120 + 1} minutes for {total - got} stocks.")
    if st.button("Fetch missing 9:20 prices", disabled=not ready or got >= total):
        trade.fetch_missing(session()[0], tokens())
        st.toast("Fetching started")
    if trade.STATE["error"]:
        st.warning(trade.STATE["error"])
    min_gap = st.slider("Minimum gap %", 0.0, 5.0, 0.5, 0.1)
    dma_button()
    df, _ = price_filter(df, "scan")
    view = df.rename(columns={"tradingSymbol": "Stock", "close": "Prev close",
                              "open": "Open (9:15)", "open920": "9:20 price", "ltp": "Last price"})
    cols = ["Stock", "Gap %", "Prev close", "Open (9:15)", "9:20 price", "Last price", "Since 9:20 %", "50 DMA", "vs DMA %", "DMA flag"]
    for title, note, mask, colour in [
            ("Gap ups", "9:20 price above yesterday’s close. You would buy first.",
             (view["Gap %"] > 0) & (view["Gap %"] >= min_gap), "rgba(37,99,235,.10)"),
            ("Gap downs", "9:20 price below yesterday’s close. You would sell first (short).",
             (view["Gap %"] < 0) & (view["Gap %"] <= -min_gap), "rgba(245,158,11,.14)")]:
        part = view[mask].sort_values("Gap %", key=abs, ascending=False)[cols]
        st.subheader(f"{title}: {len(part)}")
        st.caption(note)
        if part.empty:
            st.info("None at this level.")
        else:
            shaded(part, colour)
    st.caption("Gap % compares 9:20 with yesterday’s close. Since 9:20 % is the move after that.")


@st.cache_data(ttl=86400)
def ticks():
    return trade.ticks()


def show_result():
    if "result" in st.session_state:
        kind, text = st.session_state.result
        getattr(st, kind)(text)


def trading():
    (st.error if trade.LIVE else st.info)(
        ("LIVE: orders use real money. " if trade.LIVE else "Dry run: no orders are sent. ")
        + f"Limit ₹{trade.MAX_VALUE:,.0f} per order, {trade.MAX_ENTRIES} new trade(s) a day.")
    used = len(trade.load(f"entries_{datetime.now(broker.IST).date()}.json", []))
    st.caption(f"New trades used today: {used} of {trade.MAX_ENTRIES}. Each stock counts as one.")
    if trade.ROBO:
        st.info("Robo mode: Angel One holds the target, stop and trailing stop. "
                "To exit early, use the Angel One app before 3:00 pm.")
    show_result()
    for name, kind, text in st.session_state.get("results", []):
        getattr(st, kind)(f"{name}: {text}")
    s = trade.settings()
    with st.expander("Exit rules", expanded=True):
        x, y = st.columns(2)
        target = x.number_input("Profit target %", 0.5, 10.0, float(s["target"]), 0.5)
        trail, auto = s["trail"], s["auto"]
        if trade.ROBO:
            trail = y.number_input("Trailing stop jump % (0 = off)", 0.0, 5.0, float(s["trail"]), 0.1,
                                   help="Angel One moves the stop by this step as the price moves your way.")
        else:
            auto = y.toggle("Sell automatically at target (no confirmation)", s["auto"])
        new = {**s, "target": target, "trail": trail, "auto": auto}
        if new != s:
            trade.save_settings(new)
    for key in ["note", "watch_error"]:
        if trade.STATE.get(key):
            st.warning(trade.STATE[key])
    dma_button()
    order_table()
    positions()


def order_table():
    st.subheader("1. Tick the stocks")
    kinds = st.multiselect("Show", ["Gap up: buy", "Gap down: sell short"],
                           ["Gap up: buy", "Gap down: sell short"])
    amount = st.number_input("Amount per stock ₹", 100.0, value=min(1500.0, trade.MAX_VALUE), step=100.0)
    df, _ = scan()
    df, limit = price_filter(df, "trade")
    wanted = (((df["Gap %"] >= .5) & ("Gap up: buy" in kinds))
              | ((df["Gap %"] <= -.5) & ("Gap down: sell short" in kinds)))
    key = (tuple(kinds), limit, amount, st.session_state.get("dma_min"))
    # the list is frozen until refreshed, so ticks are not lost while prices move
    if st.button("Refresh list and prices") or st.session_state.get("list_key") != key:
        found = df[wanted].sort_values("Gap %", key=abs, ascending=False)
        st.session_state.list_key = key
        st.session_state.version = st.session_state.get("version", 0) + 1
        st.session_state.rows = pd.DataFrame({
            "Select": False, "Stock": found.tradingSymbol, "token": found.symbolToken,
            "Side": ["BUY" if g > 0 else "SELL" for g in found["Gap %"]],
            "Gap %": found["Gap %"], "Price": found.ltp, "vs DMA %": found["vs DMA %"], "DMA flag": found["DMA flag"],
            "Amount ₹": amount, "Stop": found.close, "close": found.close}).reset_index(drop=True)
    rows = st.session_state.rows
    if rows.empty:
        st.info("No stocks match. Press refresh after 9:20.")
        return
    edited = st.data_editor(
        rows, hide_index=True, key=f"ed{st.session_state.version}",
        column_config={"token": None, "close": None},
        disabled=["Stock", "Side", "Gap %", "Price", "vs DMA %", "DMA flag"])
    plan = []
    for r in edited[edited.Select].to_dict("records"):
        sign = 1 if r["Side"] == "BUY" else -1
        money_in, stop, price = float(r["Amount ₹"] or 0), float(r["Stop"] or 0), float(r["Price"])
        qty = trade.quantity(money_in, price)
        problem = ("amount below one share" if qty < 1
                   else "above per-order limit" if qty * price > trade.MAX_VALUE
                   else "stop on the wrong side" if stop <= 0 or (price - stop) * sign <= 0 else "")
        plan.append({"name": r["Stock"], "token": r["token"], "side": r["Side"], "qty": qty,
                     "price": price, "stop": stop, "problem": problem,
                     "gap": float(r["Gap %"]), "prev_close": float(r["close"]),
                     "vs_dma": float(r["vs DMA %"]) if pd.notna(r["vs DMA %"]) else None})
    if not plan:
        return
    target = trade.settings()["target"]
    st.subheader("2. Check and confirm")
    st.dataframe(pd.DataFrame([{
        "Stock": p["name"], "Side": p["side"], "Qty": p["qty"], "Price": p["price"],
        "Value ₹": round(p["qty"] * p["price"], 2), "Stop": p["stop"],
        "Target": round(p["price"] * (1 + (1 if p["side"] == "BUY" else -1) * target / 100), 2),
        "Trail jump ₹": trade.trail_jump(p["price"], ticks()[p["token"]]) if trade.ROBO and target and trade.settings()["trail"] else 0,
        "Loss at stop ₹": round(abs(p["price"] - p["stop"]) * p["qty"], 2),
        "Skipped because": p["problem"]} for p in plan]), hide_index=True)
    good = [p for p in plan if not p["problem"]]
    total = sum(p["qty"] * p["price"] for p in good)
    loss = sum(abs(p["price"] - p["stop"]) * p["qty"] for p in good)
    st.write(f"**{len(good)} orders, total {money(total)}, loss if all stops hit {money(loss)}** "
             "(before charges and slippage)")
    sure = st.checkbox("I want to place all of these orders",
                       key="ok" + str([(p["name"], p["qty"], p["stop"]) for p in good]))
    if st.button("Place all ticked orders", type="primary", disabled=not (sure and good)):
        with st.spinner("Placing orders one by one, do not close this page"):
            st.session_state.results = trade.enter_many(
                session()[0], good, feed.TICKS.get if feed.STATE["connected"] else lambda t: None,
                ticks(), limit)
        st.session_state.pop("list_key", None)      # untick everything
        st.cache_data.clear()
        st.rerun()


def run(action, *args):
    try:
        with st.spinner("Working with Angel One, do not close this page"):
            st.session_state.result = action(*args)
    except Exception as e:
        log.exception("Order action failed")
        st.session_state.result = ("error", f"{e}. Check orders in the Angel One app before retrying.")
    st.cache_data.clear()
    st.rerun()


@st.fragment(run_every=20)
def positions():
    try:
        show_positions()
    except Exception as e:
        log.warning("Open positions not refreshed: %s", e)
        st.warning(f"Could not refresh positions ({e}). Check the Angel One app.")


def show_positions():
    if trade.ROBO:
        st.subheader("Open Robo positions")
        rows = [p for p in broker.check(session()[0].position()) or []
                if p["producttype"] in ("BO", "INTRADAY") and int(p["netqty"])]
        table([{"Stock": p["tradingsymbol"], "Qty": p["netqty"], "Price now": p["ltp"]}
               for p in rows], "No open positions.")
        st.caption("Exit these in the Angel One app.")
        return
    st.subheader("Open positions")
    st.caption("Return is before charges. Exit now cancels the stop loss, then closes the position. Exit before 15:15.")
    api = session()[0]
    held = [p for p in broker.check(api.position()) or []
            if p["producttype"] == "INTRADAY" and int(p["netqty"])]
    if not held:
        st.info("No open positions.")
    for p in held:
        qty, ltp = int(p["netqty"]), float(p["ltp"])
        avg = float(p.get("buyavgprice" if qty > 0 else "sellavgprice") or 0)
        gain = (ltp / avg - 1) * 100 * (1 if qty > 0 else -1) if avg else 0
        a, b = st.columns([4, 1])
        a.write(f"**{p['tradingsymbol']}** qty {qty}, entry {avg}, now {ltp}, return {money((ltp - avg) * qty if avg else 0)} ({gain:+.2f}%)")
        target = trade.settings()["target"]
        if gain >= target:
            a.success(f"{target:g}% target reached. Confirm with the exit button.")
        if trade.LIVE:
            stop = trade.open_stop(api, p["tradingsymbol"])
            if not stop:
                a.error("No pending stop loss. Check the Angel One app.")
            else:
                new = a.number_input("Stop loss (tighten only)", 0.05,
                                     value=float(stop["triggerprice"]), key="m" + p["symboltoken"])
                if a.button("Update stop", key="u" + p["symboltoken"]):
                    run(trade.move_stop, api, p, new, ticks()[p["symboltoken"]])
        if b.button("Exit now", key="x" + p["symboltoken"]):
            run(trade.exit_position, api, p["tradingsymbol"], p["symboltoken"],
                ticks()[p["symboltoken"]], ltp)


@st.cache_data(ttl=3600, show_spinner="Getting 5-minute history")
def intraday(name, days):
    return broker.intraday(session()[0], tokens()[name], days)


def historical():
    a, b, c, d = st.columns(4)
    name = a.selectbox("Stock", sorted(tokens()))
    days = b.selectbox("Period (days)", [30, 90, 180, 365], index=1)
    min_gap = c.number_input("Minimum gap %", 0.0, 10.0, 0.5)
    target = d.number_input("Target %", 0.5, 10.0, 2.0)
    df = history(name, days)
    if df.empty:
        st.info("No historical data returned.")
        return
    st.caption(f"Historical daily data, {df.Date.iloc[0]} to {df.Date.iloc[-1]}")
    fig = go.Figure(go.Candlestick(x=df.Date, open=df.Open, high=df.High, low=df.Low, close=df.Close))
    fig.update_layout(title=f"{name} price", xaxis_rangeslider_visible=False)
    st.plotly_chart(fig)
    st.plotly_chart(px.bar(df, x="Date", y="Volume", title="Volume", height=250))
    result = broker.backtest(df, intraday(name, days), min_gap, target)
    st.subheader("Gap-up backtest for this stock")
    if result.empty:
        st.info("No gap-up days at this level.")
    else:
        e, f, g, h = st.columns(4)
        e.metric("Trades", len(result))
        f.metric("Targets hit", int((result.Result == "Target").sum()))
        g.metric("Stops hit", int((result.Result == "Stop loss").sum()))
        h.metric("Sum of returns", f"{result['Return %'].sum():.2f}%")
        st.caption("After an assumed 0.3% for charges and slippage. If a day touched both, the stop is counted.")
        st.dataframe(result, hide_index=True)
    with st.expander("Price table"):
        st.dataframe(df, hide_index=True)


@st.fragment(run_every=1)
def live_chart():
    names = tokens()
    name = st.selectbox("Stock", sorted(names))
    token = names[name]
    past = minute_history(token)
    bars = {t: v for t, v in past.items()}
    for t, v in list(feed.BARS.get(token, {}).items()):
        if t in bars:      # keep the historical open, extend with live prices
            o, h, l, _ = bars[t]
            v = [o, max(h, v[1]), min(l, v[2]), v[3]]
        bars[t] = v
    if not bars:
        st.info("No candles yet for today.")
        return
    times = sorted(bars)
    o, h, l, c = zip(*[bars[t] for t in times])
    st.metric("Live price", money(feed.TICKS.get(token, c[-1])))
    fig = go.Figure(go.Candlestick(x=[t.replace(tzinfo=None) for t in times],
                                   open=o, high=h, low=l, close=c))
    fig.update_layout(title=f"{name}, 1 minute", xaxis_rangeslider_visible=False,
                      uirevision=name, height=520)
    st.plotly_chart(fig, key="live")


@st.cache_data(ttl=60, show_spinner="Getting today’s candles")
def minute_history(token):
    day = datetime.now(broker.IST).date()
    data = broker.check(session()[0].getCandleData({
        "exchange": "NSE", "symboltoken": token, "interval": "ONE_MINUTE",
        "fromdate": f"{day} 09:15", "todate": f"{day} 15:30"})) or []
    return {datetime.fromisoformat(x[0]).astimezone(broker.IST): x[1:5] for x in data}


PAGES = {"Live chart": live_chart, "Overview": overview, "Gap scanner": market, "Trade": trading, "Historical data": historical,
         "Holdings": holdings, "Positions and orders": activity}
st.sidebar.title("Trading dashboard")
page = st.session_state.setdefault("page", "Overview")
for label in PAGES:
    if st.sidebar.button(label, width="stretch", type="primary" if label == page else "secondary"):
        st.session_state.page = label
        st.rerun()
st.sidebar.divider()
market_calendar()
if st.sidebar.button("Refresh data"):
    st.cache_data.clear()
if st.sidebar.button("Log in again"):
    broker.shared(force=True)
    st.cache_data.clear()
st.sidebar.caption("Live orders ON" if trade.LIVE else "Dry run")
try:
    api, refresh = session()
    trade.watch(api, ticks())
    feed.start(api, list(tokens().values()))
    profile = broker.check(api.getProfile(refresh))
    st.sidebar.write(f"**{profile.get('name', '')}**  \n{profile.get('clientcode', '')}")
    is_open, label = broker.market_status()
    st.title(page)
    st.caption(f"{label} · {datetime.now(broker.IST):%d %b %Y, %H:%M} IST")
    PAGES[page]()
except Exception as e:
    log.exception("Page %s failed", page)
    st.error(f"Could not load data: {e}. Try “Log in again” in the sidebar.")
