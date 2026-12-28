"""50-day moving average of completed daily closes. Flags only, never trades."""
import json, threading, time
from datetime import datetime
from pathlib import Path
import broker
from logs_setup import log

STATE = {"thread": None, "error": ""}


def path():
    return Path(f"dma_{datetime.now(broker.IST).date()}.json")


def load():
    try:
        return json.loads(path().read_text())
    except (OSError, ValueError):
        return {}


def averages(closes):
    """[dma, previous dma, previous close] or None if there is too little history."""
    if len(closes) < 51:
        return None
    return [sum(closes[-50:]) / 50, sum(closes[-51:-1]) / 50, closes[-1]]


def flag(values, price, min_gap=3.0):
    if not values or not price:
        return ""
    dma, before, close = values
    if price <= dma or (price / dma - 1) * 100 < min_gap:
        return ""
    return "NEW cross above" if close <= before else "Above"


def fetch(api, token_map):
    if STATE["thread"] and STATE["thread"].is_alive():
        return

    def work():
        done, fails, today = load(), 0, datetime.now(broker.IST).date()
        STATE["error"] = ""
        for name, token in token_map.items():
            if token in done:
                continue
            try:
                df = broker.candles(api, token, 110)
                done[token] = averages([float(c) for c in df[df.Date < today].Close])
                path().write_text(json.dumps(done))
                fails = 0
                time.sleep(1)
            except Exception as e:
                fails += 1
                log.error("50 DMA failed for %s: %s", name, e)
                if fails >= 5:
                    STATE["error"] = f"50 DMA stopped after 5 failures: {e}. Press again later."
                    return
                time.sleep(5 * 2 ** (fails - 1))
        log.info("50 DMA ready for %d stocks", len(done))

    STATE["thread"] = threading.Thread(target=work, daemon=True)
    STATE["thread"].start()
