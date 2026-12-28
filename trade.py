"""9:20 prices and real orders. Order requests are never retried automatically."""
import functools, json, os, threading, time
from datetime import datetime
from pathlib import Path
import requests
import broker
import feed
import dataset
import holidays
from logs_setup import log

LIVE = os.getenv("LIVE_ORDERS", "no").lower() == "yes"
MAX_VALUE = float(os.getenv("MAX_ORDER_VALUE", "2000"))
MAX_ENTRIES = int(os.getenv("MAX_ENTRIES_PER_DAY", "1"))
OPEN = ("open", "trigger pending")
DONE = ("complete", "rejected", "cancelled")
LOCK, STATE = threading.Lock(), {"thread": None, "error": ""}


def now():
    return datetime.now(broker.IST)


def load(name, default):
    p = Path(name)
    return json.loads(p.read_text()) if p.exists() else default


FILE_LOCK = threading.Lock()


def persist(new=None):
    """Merge live-captured prices into today's file. Atomic, so reads never see half a file."""
    day = now().date()
    path = f"open920_{day}.json"
    with FILE_LOCK:
        saved = load(path, {})
        fresh = {t: p for (d, t), p in list(feed.AT920.items()) if d == day}
        fresh.update(new or {})
        added = {t: p for t, p in fresh.items() if t not in saved}
        if added:
            saved.update(added)
            Path(path + ".tmp").write_text(json.dumps(saved))
            os.replace(path + ".tmp", path)
    return saved


def fetch_missing(api, token_map):
    """Only on request: read missed 9:20 prices from candles, one stock at a time."""
    day = str(now().date())

    def fetch(name, token):
        data = broker.check(api.getCandleData({
            "exchange": "NSE", "symboltoken": token, "interval": "ONE_MINUTE",
            "fromdate": f"{day} 09:20", "todate": f"{day} 09:20"}))
        bar = [c for c in data or [] if c[0][11:16] == "09:20"]
        if bar:
            persist({token: bar[0][1]})
        else:
            log.warning("%s: no 9:20 candle", name)

    def work():
        todo, in_a_row = list(token_map.items()), 0
        for attempt in (1, 2):                   # second pass retries the failures
            failed = []
            for name, token in todo:
                if token in persist():
                    continue
                try:
                    fetch(name, token)
                    in_a_row, STATE["error"] = 0, ""
                    time.sleep(1)
                except Exception as e:
                    failed.append((name, token))
                    in_a_row += 1
                    STATE["error"] = f"{name}: {e}"
                    log.error("9:20 fetch failed (pass %d), %s", attempt, STATE["error"])
                    if in_a_row >= 5:
                        STATE["error"] = f"Stopped after 5 failures in a row: {e}"
                        log.error(STATE["error"])
                        return
                    time.sleep(5 * 2 ** (in_a_row - 1))     # 5, 10, 20, 40 s
            todo = failed
        log.info("9:20 fetch finished, %d failed", len(todo))

    if not (STATE["thread"] and STATE["thread"].is_alive()):
        STATE["thread"] = threading.Thread(target=work, daemon=True)
        STATE["thread"].start()


def ticks():
    rows = requests.get(broker.MASTER, timeout=60).json()
    return {r["token"]: float(r["tick_size"]) / 100 for r in rows if r["exch_seg"] == "NSE"}


def rounded(price, tick):
    return round(round(price / tick) * tick, 2)


def send(api, symbol, token, side, qty, price, trigger=None):
    params = {"variety": "STOPLOSS" if trigger else "NORMAL", "tradingsymbol": symbol,
              "symboltoken": token, "transactiontype": side, "exchange": "NSE",
              "ordertype": "STOPLOSS_LIMIT" if trigger else "LIMIT", "producttype": "INTRADAY",
              "duration": "DAY", "price": str(price), "quantity": str(qty)}
    if trigger:
        params["triggerprice"] = str(trigger)
    log.info("Sending order: %s", params)
    order_id = broker.check(api.placeOrderFullResponse(params))["orderid"]
    log.info("Order accepted: %s", order_id)
    return order_id


def order(api, order_id):
    book = broker.check(api.orderBook()) or []
    return next((o for o in book if o["orderid"] == order_id), {})


def logged(action):
    """Write the result of every order action to the log."""
    @functools.wraps(action)
    def run(*args, **kwargs):
        log.info("%s started", action.__name__)
        try:
            result = action(*args, **kwargs)
        finally:
            BOOK["api"] = None          # orders changed: read again next time
        level = log.error if result[0] == "error" else log.info
        level("%s result: %s: %s", action.__name__, *result)
        return result
    return run


SEEN = {}
ROBO = os.getenv("EXIT_MODE", "ROBO").upper() == "ROBO"     # target and stop at Angel One
BATCH = max(1, min(5, int(os.getenv("BATCH_SIZE", "3"))))
BOOK = {"at": 0.0, "rows": [], "api": None}


def cached_book(api, age=5):
    """For screens and logs only. Safety checks always read a fresh copy."""
    if BOOK["api"] is not api or time.monotonic() - BOOK["at"] > age:
        rows = broker.check(api.orderBook()) or []
        BOOK.update(api=api, at=time.monotonic(), rows=rows)
    return BOOK["rows"]


def log_changes(api):
    """Log each order status change, so triggered stops show up."""
    for o in cached_book(api):
        state = (o.get("status"), str(o.get("filledshares")), str(o.get("triggerprice")))
        if SEEN.get(o["orderid"]) != state:
            SEEN[o["orderid"]] = state
            log.info("Order %s %s %s %s: status=%s filled=%s/%s avg=%s trigger=%s %s",
                     o["orderid"], o.get("transactiontype"), o.get("tradingsymbol"),
                     o.get("variety"), o.get("status"), o.get("filledshares"),
                     o.get("quantity"), o.get("averageprice"), o.get("triggerprice"),
                     o.get("text", ""))


def settle(api, order_id):
    """Wait for a fill, cancel the rest. Returns (filled quantity, average price)."""
    done = ("complete", "rejected", "cancelled")
    for attempt in range(10):
        time.sleep(1.2)
        o = order(api, order_id)
        if o.get("status") in done:
            return int(o.get("filledshares") or 0), float(o.get("averageprice") or 0)
        if attempt == 5:
            api.cancelOrder(order_id, "NORMAL")
    raise RuntimeError(f"Order {order_id} status is unknown. Check the Angel One app now.")


def place_stop(api, symbol, token, exit_side, qty, stop, tick):
    sign = -1 if exit_side == "SELL" else 1
    trigger = rounded(stop, tick)
    return send(api, symbol, token, exit_side, qty, rounded(trigger * (1 + sign * .005), tick), trigger)


def retry(call, tries=4):
    """For read-only calls and cancels. Never use it to send an order."""
    for i in range(tries):
        try:
            return call()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1.5 * (i + 1))


def orders(api, symbol):
    return [o for o in broker.check(api.orderBook()) or []
            if o["tradingsymbol"] == symbol and o["producttype"] == "INTRADAY"]


def net_position(api, symbol):
    """(net quantity, row) of the intraday position."""
    rows = [p for p in broker.check(api.position()) or []
            if p["tradingsymbol"] == symbol and p["producttype"] == "INTRADAY"]
    return sum(int(p["netqty"]) for p in rows), (rows[0] if rows else {})


def cancel_open(api, symbol):
    """Cancel every open order for the stock and confirm that none is left."""
    for o in retry(lambda: orders(api, symbol)):
        if o["status"] not in DONE:
            try:
                broker.check(api.cancelOrder(o["orderid"], o["variety"]))
            except Exception:
                log.exception("Cancel failed for %s", o["orderid"])
    time.sleep(1.5)
    if any(o["status"] not in DONE for o in retry(lambda: orders(api, symbol))):
        raise RuntimeError("could not confirm that open orders are cancelled")


def protect(api, symbol, token, exit_side, qty, stop, tick):
    """Place one stop and confirm it. Returns (ok, message). Never sends twice."""
    error = ""
    try:
        place_stop(api, symbol, token, exit_side, qty, stop, tick)
    except Exception as e:           # it may still have reached the exchange
        error = str(e)
        log.exception("Stop order call failed for %s", symbol)
    try:
        time.sleep(1.5)
        found = retry(lambda: orders(api, symbol))
        if any(o["variety"] == "STOPLOSS" and o["status"] in OPEN
               and o["transactiontype"] == exit_side for o in found):
            return True, "Stop loss is in place."
        error = error or next((o.get("text", "") for o in reversed(found)
                               if o["variety"] == "STOPLOSS"), "")
    except Exception as e:
        error = error or str(e)
    return False, f"NO CONFIRMED STOP LOSS ({error}). Check the Angel One app now."


def recover(api, symbol, sign):
    """Entry outcome unknown: cancel what is open, then read the real position."""
    filled, price, notes = 0, 0.0, []
    try:
        cancel_open(api, symbol)
    except Exception as e:
        notes.append(str(e))
        log.exception("Could not cancel the entry for %s", symbol)
    try:
        for _ in range(3):
            net, row = retry(lambda: net_position(api, symbol))
            if net * sign > 0:
                filled = net * sign
                price = float(row.get("buyavgprice" if sign > 0 else "sellavgprice") or 0)
                break
            time.sleep(2)
    except Exception as e:
        notes.append(str(e))
    return filled, price, "; ".join(notes)


def trail_jump(price, tick):
    return max(tick, rounded(price * settings()["trail"] / 100, tick))


def send_robo(api, row, limit, tick):
    order = {"variety": "ROBO", "tradingsymbol": row["name"] + "-EQ" if not row["name"].endswith("-EQ") else row["name"],
             "symboltoken": row["token"], "transactiontype": row["side"], "exchange": "NSE",
             "ordertype": "LIMIT", "producttype": "BO", "duration": "DAY",
             "quantity": str(row["qty"]), "price": str(limit),
             "squareoff": str(rounded(row["price"] * settings()["target"] / 100, tick)),
             "stoploss": str(rounded(abs(row["price"] - row["stop"]), tick))}
    if settings()["trail"] > 0:     # Angel One moves the stop in jumps of this size
        order["trailingStopLoss"] = str(trail_jump(row["price"], tick))
    log.info("Sending Robo order: %s", order)
    reply = api.placeOrderFullResponse(order)
    return broker.check(reply)["orderid"]


def all_orders(api):
    return {o["orderid"]: o for o in retry(lambda: broker.check(api.orderBook()) or [])}


def wait_for(api, ids, variety):
    """Wait for entry orders, cancel what is left open, return the latest order rows."""
    book = {}
    for attempt in range(8):
        time.sleep(1)
        book = all_orders(api)
        open_ids = [i for i in ids if book.get(i, {}).get("status") not in DONE]
        if not open_ids:
            break
        if attempt == 4:
            for i in open_ids:
                try:
                    broker.check(api.cancelOrder(i, variety))
                except Exception:
                    log.exception("Cancel failed for %s", i)
    return book


REFUSED = ("cautionary", "not allowed", "blocked")   # definite refusals: nothing was placed


def release(path, name):
    used = load(path, [])
    if name in used:
        used.remove(name)
        Path(path).write_text(json.dumps(used))


def enter_group(api, group, ticks_by_token):
    """Send a few entries together, then protect every fill.
    group rows: name, token, side, qty, price, stop. Returns [(name, kind, message)]."""
    results = {}

    def done(row, kind, text):
        results[row["name"]] = (row["name"], kind, text)
        (log.error if kind == "error" else log.info)("Entry %s: %s: %s", row["name"], kind, text)

    with LOCK:
        BOOK["api"] = None
        ready = []
        in_hours = (holidays.trading_day(now().date())
                    and "09:20" <= now().strftime("%H:%M") <= "15:00")
        for row in group:
            sign = 1 if row["side"] == "BUY" else -1
            if not in_hours:
                done(row, "error", "New trades are allowed only from 9:20 to 15:00 on market days.")
            elif row["qty"] < 1 or row["qty"] * row["price"] > MAX_VALUE:
                done(row, "error", f"Order value is above your limit of ₹{MAX_VALUE:,.0f}.")
            elif (row["price"] - row["stop"]) * sign <= 0:
                done(row, "error", "The stop loss is on the wrong side of the current price.")
            elif not LIVE:
                done(row, "info", "Dry run: no order sent. Set LIVE_ORDERS=yes in .env to trade.")
            else:
                ready.append(row)
        path = f"entries_{now().date()}.json"
        used = load(path, [])
        if ready:
            # start flat, so any position found later belongs to this batch
            held = {p["tradingsymbol"] for p in retry(lambda: broker.check(api.position()) or [])
                    if int(p["netqty"])}
            held |= {o["tradingsymbol"] for o in all_orders(api).values()
                     if o["status"] not in DONE}
            keep = []
            for row in ready:
                if row["name"] in held or row["name"] + "-EQ" in held:
                    done(row, "error", "Already has a position or open order. Nothing sent.")
                elif len(used) + len(keep) >= MAX_ENTRIES:
                    done(row, "error", "Daily trade limit reached.")
                else:
                    keep.append(row)
            ready = keep
            Path(path).write_text(json.dumps(used + [r["name"] for r in ready]))

        sent = []
        for row in ready:
            sign, tick = (1 if row["side"] == "BUY" else -1), ticks_by_token[row["token"]]
            limit = rounded(row["price"] * (1 + sign * .003), tick)
            order_id, problem = None, ""
            try:
                order_id = (send_robo(api, row, limit, tick) if ROBO else
                            send(api, row["name"], row["token"], row["side"], row["qty"], limit))
            except Exception as e:
                problem = str(e)
                log.exception("Entry send failed for %s", row["name"])
            sent.append((row, sign, tick, order_id, problem))
            time.sleep(.2)

        ids = [x[3] for x in sent if x[3]]
        book = {}
        if ids:
            try:
                book = wait_for(api, ids, "ROBO" if ROBO else "NORMAL")
            except Exception:
                log.exception("Could not read order status")

        filled_rows = []
        for row, sign, tick, order_id, problem in sent:
            order = book.get(order_id, {})
            if not order_id and any(w in problem.lower() for w in REFUSED):
                release(path, row["name"])
                done(row, "error", f"REJECTED by Angel One, nothing placed: {problem}")
                continue
            if order.get("status") in DONE:
                filled = int(order.get("filledshares") or 0)
                price = float(order.get("averageprice") or 0)
                if not filled:
                    done(row, "error", f"Entry not filled or rejected. {order.get('text', '')}")
                    continue
            elif ROBO:
                done(row, "error", f"ENTRY STATUS UNKNOWN: {problem}. Check the Angel One app now.")
                continue
            else:
                filled, price, notes = recover(api, row["name"], sign)
                problem = "; ".join(x for x in (problem or "order status unreadable", notes) if x)
                if not filled:
                    done(row, "error", f"ENTRY STATUS UNKNOWN: {problem}. "
                                       "Check orders and positions in the Angel One app now.")
                    continue
            filled_rows.append((row, sign, tick, filled, price, problem))

        # send every stop first, then confirm them all with one read
        errors = {}
        if not ROBO:
            for row, sign, tick, filled, price, problem in filled_rows:
                try:
                    place_stop(api, row["name"], row["token"], "SELL" if sign > 0 else "BUY",
                               filled, row["stop"], tick)
                except Exception as e:      # it may still have reached the exchange
                    errors[row["name"]] = str(e)
                    log.exception("Stop order call failed for %s", row["name"])
                time.sleep(.2)
        book = {}
        if filled_rows:
            time.sleep(1.5)
            try:
                book = all_orders(api)
            except Exception:
                log.exception("Could not confirm exits")

        for row, sign, tick, filled, price, problem in filled_rows:
            exit_side = "SELL" if sign > 0 else "BUY"
            exits = [o for o in book.values()
                     if o["tradingsymbol"] in (row["name"], row["name"] + "-EQ")
                     and o["transactiontype"] == exit_side and o["status"] in OPEN]
            if ROBO:
                for o in exits:
                    log.info("Robo exit leg: %s", o)
                ok = len(exits) >= 2
                message = ("Target and stop loss are pending at Angel One." if ok else
                           "COULD NOT CONFIRM both target and stop. Check the Angel One app now.")
            else:
                ok = any(o["variety"] == "STOPLOSS" for o in exits)
                message = ("Stop loss is in place." if ok else
                           f"NO CONFIRMED STOP LOSS ({errors.get(row['name'], '')}). "
                           "Check the Angel One app now.")
                try:
                    remember(row["name"], {"token": row["token"], "side": row["side"],
                             "entry": price, "target": settings()["target"], "done": False})
                except Exception:
                    log.exception("Could not save the trade; automatic target exit is off for it")
            text = f"Filled {filled} at {price}. {message}"
            if problem:
                text += f" There was a problem during entry ({problem}), so check the Angel One app."
            dataset.capture(row, filled, price, settings()["target"],
                            settings()["trail"] if ROBO else 0,
                            price or row["price"], ROBO)
            done(row, "success" if ok and not problem else "error", text)
        BOOK["api"] = None
    return [results[row["name"]] for row in group]


def enter(api, symbol, token, side, qty, ltp, stop, tick):
    row = {"name": symbol, "token": token, "side": side, "qty": qty, "price": ltp, "stop": stop}
    return enter_group(api, [row], {token: tick})[0][1:]


def restore(api, symbol, token, side, old, tick):
    """After a failed exit: clear exit orders, then put the stop back on what is still open."""
    try:
        cancel_open(api, symbol)
        qty = retry(lambda: net_position(api, symbol))[0]
        if not qty:
            return "Position is closed."
        if not old:
            return f"{qty} shares open with NO STOP LOSS. Check the Angel One app now."
        side = "SELL" if qty > 0 else "BUY"
        return f"{abs(qty)} shares open. " + protect(api, symbol, token, side, abs(qty), old, tick)[1]
    except Exception as e:
        log.exception("Could not restore the stop for %s", symbol)
        return f"COULD NOT RESTORE THE STOP ({e}). Check the Angel One app now."


@logged
def exit_position(api, symbol, token, tick, ltp):
    """Cancel the stop first, then close; restore the stop if anything goes wrong."""
    with LOCK:
        if not LIVE:
            return "info", "Dry run: no order sent."
        # if this read fails, nothing has been cancelled yet
        old = next((float(o["triggerprice"]) for o in retry(lambda: orders(api, symbol))
                    if o["variety"] == "STOPLOSS" and o["status"] in OPEN), 0)
        side = None
        try:
            cancel_open(api, symbol)
            qty = retry(lambda: net_position(api, symbol))[0]
            if not qty:
                return "info", "Position is already closed."
            side, sign = ("SELL", -1) if qty > 0 else ("BUY", 1)
            order_id = send(api, symbol, token, side, abs(qty), rounded(ltp * (1 + sign * .003), tick))
            filled, price = settle(api, order_id)
            if filled >= abs(qty):
                return "success", f"Closed {filled} at {price}."
            problem = f"Only {filled} of {abs(qty)} closed"
        except Exception as e:
            log.exception("Exit failed for %s", symbol)
            problem = f"Exit failed: {e}"
        return "error", f"{problem}. {restore(api, symbol, token, side, old, tick)}"


def quantity(amount, price):
    return int(amount // price) if price > 0 else 0


def enter_many(api, plan, price_now, ticks_by_token, max_price=None):
    """Place reviewed orders in groups of BATCH. Halts if anything is uncertain."""
    out, halted = [], False
    for i in range(0, len(plan), BATCH):
        group = []
        for row in plan[i:i + BATCH]:
            price = price_now(row["token"])
            why = ("the batch was halted" if halted else
                   "no live price" if not price else
                   "price moved over 0.5% since review. Refresh" if abs(price / row["price"] - 1) > .005 else
                   "above the price filter" if max_price and price > max_price else
                   "amount is below one share" if row["qty"] < 1 else "")
            if why:
                out.append((row["name"], "error", f"Not sent: {why}."))
                log.info("Batch %s not sent: %s", row["name"], why)
            else:
                group.append({**row, "price": price})
        if not group:
            continue
        try:
            results = enter_group(api, group, ticks_by_token)
        except Exception as e:
            log.exception("Batch failed")
            results = [(r["name"], "error", f"ENTRY STATUS UNKNOWN: {e}. Check the Angel One app.")
                       for r in group]
        out += results
        halted = any(w in text for _, _, text in results
                     for w in ("UNKNOWN", "NO CONFIRMED", "COULD NOT CONFIRM", "problem during entry"))
    return out


DEFAULTS = {"target": 2.0, "auto": True, "trail": 0.5}


def settings():
    return {**DEFAULTS, **load("settings.json", {})}


def save_settings(values):
    Path("settings.json").write_text(json.dumps(values))


def open_stop(api, symbol):
    return next((o for o in cached_book(api)
                 if o["tradingsymbol"] == symbol and o["variety"] == "STOPLOSS"
                 and o["status"] == "trigger pending"), None)


@logged
def move_stop(api, position, new_stop, tick):
    """Modify the pending stop. Only ever tightens it."""
    with LOCK:
        if not LIVE:
            return "info", "Dry run: stop not changed."
        symbol, qty = position["tradingsymbol"], int(position["netqty"])
        o = open_stop(api, symbol)
        if not o:
            return "error", f"{symbol}: NO PENDING STOP LOSS. Check the Angel One app."
        sign = 1 if qty > 0 else -1
        trigger = rounded(new_stop, tick)
        if (trigger - float(o["triggerprice"])) * sign <= 0:
            return "info", "The stop can only be tightened, not loosened."
        if (float(position["ltp"]) - trigger) * sign <= 0:
            return "error", "That stop has already been crossed by the current price."
        broker.check(api.modifyOrder({
            "variety": "STOPLOSS", "orderid": o["orderid"], "ordertype": "STOPLOSS_LIMIT",
            "producttype": "INTRADAY", "duration": "DAY", "exchange": "NSE",
            "tradingsymbol": symbol, "symboltoken": position["symboltoken"],
            "quantity": str(abs(qty)), "triggerprice": str(trigger),
            "price": str(rounded(trigger * (1 - sign * .005), tick))}))
        return "success", f"{symbol}: stop moved to {trigger}."


def owned():
    return load(f"bought_{now().date()}.json", {})


def remember(symbol, info):
    """Trades opened by this app today. Only these are sold automatically."""
    path = f"bought_{now().date()}.json"
    data = {**owned(), symbol: info}
    Path(path + ".tmp").write_text(json.dumps(data))
    os.replace(path + ".tmp", path)


def auto_target(api, tick_map):
    """Sell (or buy back) as soon as the live price reaches the target. One attempt only."""
    if not (LIVE and settings()["auto"] and feed.STATE["connected"]
            and "09:20" <= now().strftime("%H:%M") <= "15:10"):
        return
    for symbol, t in owned().items():
        price = feed.TICKS.get(t["token"])
        if t["done"] or not price or not t["entry"]:
            continue
        sign = 1 if t["side"] == "BUY" else -1
        if (price / t["entry"] - 1) * 100 * sign < t["target"] - 1e-9:
            continue
        remember(symbol, {**t, "done": True})       # mark first so it is never sent twice
        log.info("%s reached %s%% at %s, closing", symbol, t["target"], price)
        try:
            result = exit_position(api, symbol, t["token"], tick_map[t["token"]], price)
        except Exception as e:
            log.exception("Automatic exit failed for %s", symbol)
            result = ("error", f"{e}. Check the Angel One app now.")
        STATE["note"] = f"{now():%H:%M} {symbol} target exit: {result[1]}"
        log.info(STATE["note"])


def watch(api, tick_map):
    """One background loop; runs while the app is running."""
    STATE["api"], STATE["ticks"] = api, tick_map

    def work():
        count = 0
        while True:
            try:
                auto_target(STATE["api"], STATE["ticks"])      # every 2 s, uses the live feed
                if count % 15 == 0:                             # every 30 s
                    persist()
                    if LIVE:
                        log_changes(STATE["api"])
                    STATE["watch_error"] = ""
            except Exception as e:
                STATE["watch_error"] = str(e)
                log.exception("Watcher failed")
            count += 1
            time.sleep(2)

    if not STATE.get("watcher"):
        STATE["watcher"] = threading.Thread(target=work, daemon=True)
        STATE["watcher"].start()
