"""Runs inside the app process: logs in each day, connects the feed, saves 9:20 prices."""
import threading, time
from datetime import datetime
import broker, cloud, dataset, dma, feed, history, holidays, trade
from logs_setup import log


def step(state):
    now = datetime.now(broker.IST)
    hhmm, day = now.strftime("%H:%M"), now.date()
    # trading days, fresh session and socket from 9:05, so both are ready before 9:20
    if holidays.trading_day(day) and "09:05" <= hhmm <= "15:30" and state.get("ready") != day:
        api = broker.shared()[0]
        tokens = broker.tokens()
        feed.start(api, list(tokens.values()))
        trade.watch(api, trade.ticks())     # target and stop rules, no browser needed
        state.update(ready=day, total=len(tokens))
        log.info("Automatic capture ready for %s, %d stocks", day, len(tokens))
    if state.get("ready") == day:
        saved = trade.persist()
        if hhmm >= "09:21" and state.get("reported") != day:
            state["reported"] = day
            log.info("9:20 prices saved: %d of %d", len(saved), state["total"])
            missing = [n for n, t in broker.tokens().items() if t not in saved]
            if missing:
                log.warning("No 9:20 price for %d stocks: %s", len(missing), ", ".join(missing))
        if "09:15" <= hhmm <= "15:30" and state.get("beat") != hhmm:
            state["beat"] = hhmm
            last = feed.STATE["last"]
            log.info("Heartbeat: connected=%s, stocks with a price=%d, last tick=%s",
                     feed.STATE["connected"], len(feed.TICKS),
                     f"{last:%H:%M:%S}" if last else "none")


def record(state):
    """Save new trades about once a minute on market days, also after closing."""
    now = datetime.now(broker.IST)
    if (holidays.trading_day(now.date()) and now.strftime("%H:%M") >= "09:15"
            and time.monotonic() - state.get("saved_at", -60) >= 60):
        state["saved_at"] = time.monotonic()
        try:
            history.sync(broker.shared()[0])
            dataset.update_volatility(broker.shared()[0])
            backup()
        except Exception as e:
            log.warning("Trade history not updated: %s", e)


def daily_dma(state):
    """Calculate the 50 DMA once each market day, from 8:00, retrying every 10 minutes."""
    now = datetime.now(broker.IST)
    if (holidays.trading_day(now.date()) and now.strftime("%H:%M") >= "08:00"
            and time.monotonic() - state.get("dma_at", -600) >= 600):
        state["dma_at"] = time.monotonic()
        tokens = broker.tokens()
        if set(tokens.values()) - dma.load().keys():
            dma.fetch(broker.shared()[0], tokens)


def backup():
    try:
        cloud.backup()
    except Exception as e:
        log.warning("DynamoDB backup failed: %s", e)


def run():
    state = {}
    while True:
        try:
            record(state)
            step(state)
            daily_dma(state)
        except Exception:
            log.exception("Automatic capture failed, retrying")
            time.sleep(30)
        time.sleep(10)


def start():
    threading.Thread(target=run, daemon=True).start()
