"""One WebSocket to Angel One: latest prices, 1-minute candles, live 9:20 capture."""
import json, threading, time
from datetime import datetime
from pathlib import Path
import broker
from logs_setup import log

TICKS, BARS, AT920 = {}, {}, {}
STATE = {"thread": None, "connected": False, "error": "", "last": None}


def on_tick(wsapp, m):
    try:
        token, price = m["token"], m["last_traded_price"] / 100   # feed sends paise
        t = datetime.fromtimestamp(m["exchange_timestamp"] / 1000, broker.IST)
        TICKS[token], STATE["last"] = price, t
        if t.date() != datetime.now(broker.IST).date():
            return
        minute = t.replace(second=0, microsecond=0)
        bar = BARS.setdefault(token, {}).setdefault(minute, [price] * 4)
        bar[1], bar[2], bar[3] = max(bar[1], price), min(bar[2], price), price
        # accept only if the feed was already running before 9:20
        if t.strftime("%H:%M") == "09:20" and STATE["first"].strftime("%H:%M") < "09:20":
            AT920.setdefault((t.date(), token), price)
    except Exception:
        log.exception("Bad tick: %s", m)


def start(api, token_list):
    today = datetime.now(broker.IST).date()
    if STATE["thread"] and STATE["thread"].is_alive():
        if STATE.get("day") != today:       # new day: reconnect with the new session
            STATE["day"] = today
            if STATE.get("ws"):
                STATE["ws"].close_connection()
        return
    STATE["day"] = today
    from SmartApi.smartWebSocketV2 import SmartWebSocketV2

    def work():
        while True:
            try:
                ws = SmartWebSocketV2(api.access_token, api.api_key, api.userId or
                                      __import__("os").getenv("ANGEL_CLIENT_ID"),
                                      api.getfeedToken(), max_retry_attempt=0)

                def opened(wsapp):
                    STATE.update(connected=True, error="")
                    if STATE["first"].date() != datetime.now(broker.IST).date():
                        STATE["first"] = datetime.now(broker.IST)
                    ws.subscribe("gapfeed", 2, [{"exchangeType": 1, "tokens": token_list}])
                    log.info("WebSocket connected, subscribed to %d stocks", len(token_list))

                def failed(*args):
                    STATE["error"] = " ".join(str(a) for a in args[-2:])
                    log.error("WebSocket error: %s", STATE["error"])

                ws.on_open, ws.on_data, ws.on_error = opened, on_tick, failed
                ws.on_close = lambda *a: log.warning("WebSocket closed, will reconnect in 10 s")
                STATE["ws"] = ws
                ws.connect()                      # blocks until disconnected
            except Exception as e:
                STATE["error"] = str(e)
                log.exception("WebSocket failed")
            STATE["connected"] = False
            time.sleep(10)

    STATE["first"] = datetime.now(broker.IST)
    STATE["thread"] = threading.Thread(target=work, daemon=True)
    STATE["thread"].start()
