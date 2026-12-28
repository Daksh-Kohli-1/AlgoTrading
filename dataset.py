"""One row per completed trade, with outcome and volatility, for later model training.
P&L is before charges. Outcome is inferred from the exit price."""
import json, os, statistics, threading, time
from datetime import date, datetime
from pathlib import Path
import broker, history
from logs_setup import log

LOCK = threading.Lock()


def path(name):
    return Path(os.getenv("DATA_DIR") or Path.home()) / name


def load(name, default):
    p = path(name)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def save(name, data):
    temp = path(name).with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(path(name))


def capture(row, filled, price, target_pct, trail_pct, base, robo):
    """What was known at entry. Never allowed to disturb an order."""
    try:
        sign = 1 if row["side"] == "BUY" else -1
        now = datetime.now(broker.IST)
        gap, close = row.get("gap"), row.get("prev_close")
        # Robo: distances counted from the fill. App mode: the stop is a fixed price.
        target = base + sign * (row["price"] if robo else base) * target_pct / 100
        stop = base - sign * abs(row["price"] - row["stop"]) if robo else row["stop"]
        with LOCK:
            rows = load("angel_signals.json", [])
            rows.append({
                "date": str(now.date()), "time": now.strftime("%H:%M:%S"), "stock": row["name"],
                "side": row["side"], "quantity": filled, "entry_price": price,
                "gap_pct": gap, "prev_close": close,
                "price_920": round(close * (1 + gap / 100), 2) if close and gap is not None else None,
                "vs_dma50_pct": row.get("vs_dma"), "target_pct": target_pct,
                "target_price": round(target, 2), "stop_price": round(stop, 2), "trail_pct": trail_pct})
            save("angel_signals.json", rows)
    except Exception:
        log.exception("Could not save the entry details for %s", row.get("name"))


def round_trips(trades):
    """Join fills into completed trades: from flat, to flat again."""
    open_, done = {}, []
    for t in sorted(trades, key=lambda t: (t["date"], t["time"])):
        key = (t["date"], t["stock"].removesuffix("-EQ"), t["product"])
        fills = open_.setdefault(key, [])
        fills.append(t)
        if sum(f["quantity"] * (1 if f["side"] == "BUY" else -1) for f in fills):
            continue
        first = fills[0]["side"]
        entry = [f for f in fills if f["side"] == first]
        exit_ = [f for f in fills if f["side"] != first]
        qty = sum(f["quantity"] for f in entry)
        if not qty:
            open_.pop(key)
            continue
        paid = sum(f["value"] for f in entry)
        pnl = sum(f["value"] * (1 if f["side"] == "SELL" else -1) for f in fills)
        done.append({"date": key[0], "stock": key[1], "side": first, "quantity": qty,
                     "entry_time": entry[0]["time"], "exit_time": exit_[-1]["time"],
                     "entry_price": round(paid / qty, 2),
                     "exit_price": round(sum(f["value"] for f in exit_) / qty, 2),
                     "pnl": round(pnl, 2), "return_pct": round(pnl / paid * 100, 3),
                     "success": int(pnl > 0)})
        open_.pop(key)
    return done


def outcome(trip, signal):
    if not signal:
        return "UNKNOWN"
    sign = 1 if trip["side"] == "BUY" else -1
    price = trip["exit_price"]
    if (price - signal["target_price"]) * sign >= -.001 * price:
        return "TARGET"
    if (signal["stop_price"] - price) * sign >= -.001 * price:
        return "STOP"
    return "OTHER (trailing stop, manual or square-off)"


def volatility(closes, highs, lows):
    """Measures over up to 180 trading days."""
    closes, highs, lows = closes[-181:], highs[-180:], lows[-180:]
    if len(closes) < 31:
        return None
    moves = [(b / a - 1) * 100 for a, b in zip(closes, closes[1:])]
    std = statistics.stdev(moves)
    return {"vol_days": len(moves), "daily_return_std_pct": round(std, 3),
            "annual_volatility_pct": round(std * 252 ** .5, 2),
            "avg_daily_range_pct": round(statistics.mean(
                (h - l) / c * 100 for h, l, c in zip(highs, lows, closes[1:])), 3),
            "range_180d_pct": round((max(highs) / min(lows) - 1) * 100, 2),
            "mean_daily_return_pct": round(statistics.mean(moves), 3)}


def update_volatility(api, limit=5):
    """Fill missing volatility, using only candles from before the trade date."""
    cache = load("angel_volatility.json", {})
    missing = {f"{t['date']}|{t['stock']}" for t in round_trips(history.load())} - cache.keys()
    if not missing:
        return
    tokens = broker.tokens()
    for key in sorted(missing)[:limit]:
        day, stock = key.split("|")
        if stock not in tokens:
            continue
        day = date.fromisoformat(day)
        age = (datetime.now(broker.IST).date() - day).days
        df = broker.candles(api, tokens[stock], age + 290)
        df = df[df.Date < day]
        values = volatility(*([float(x) for x in df[c]] for c in ("Close", "High", "Low")))
        if values:
            cache[key] = values
            with LOCK:
                save("angel_volatility.json", cache)
        time.sleep(1)


def rows():
    signals = load("angel_signals.json", [])
    cache = load("angel_volatility.json", {})
    out, used = [], set()
    for trip in round_trips(history.load()):
        signal = None
        for i, s in enumerate(signals):
            if (i not in used and (s["date"], s["stock"].removesuffix("-EQ"), s["side"])
                    == (trip["date"], trip["stock"], trip["side"])):
                signal = s
                used.add(i)
                break
        extra = {k: (signal or {}).get(k) for k in
                 ("gap_pct", "prev_close", "price_920", "vs_dma50_pct", "target_pct",
                  "target_price", "stop_price", "trail_pct")}
        out.append({**trip, "outcome": outcome(trip, signal), **extra,
                    **cache.get(f"{trip['date']}|{trip['stock']}", {})})
    return out


def stats(data):
    groups = {"ALL": data}
    for r in data:
        groups.setdefault(r["stock"], []).append(r)
    out = []
    for name, g in groups.items():
        if not g:
            continue
        pnl = [r["pnl"] for r in g]
        out.append({"stock": name, "trades": len(g),
                    "success_rate_pct": round(100 * sum(r["success"] for r in g) / len(g), 1),
                    "target_hits": sum(r["outcome"] == "TARGET" for r in g),
                    "stop_hits": sum(r["outcome"] == "STOP" for r in g),
                    "total_pnl": round(sum(pnl), 2), "average_pnl": round(statistics.mean(pnl), 2),
                    "pnl_std_dev": round(statistics.stdev(pnl), 2) if len(pnl) > 1 else None})
    return out
