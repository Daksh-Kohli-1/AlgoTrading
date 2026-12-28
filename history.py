"""Permanent record of executed trades, kept outside the project folder so that
a new app version keeps it. Angel One's trade book only covers the current day."""
import io, json, os, threading
from datetime import datetime
from pathlib import Path
import pandas as pd
import broker, holidays
from logs_setup import log

PATH = Path(os.getenv("HISTORY_FILE") or Path.home() / "angel_trade_history.json")
LOCK = threading.Lock()


def load():
    if not PATH.exists():
        return []
    return json.loads(PATH.read_text(encoding="utf-8"))   # a damaged file raises; never overwrite it


def sync(api):
    """Add today's executed trades that are not saved yet. Returns how many were added."""
    today = datetime.now(broker.IST).date()
    if not holidays.trading_day(today):
        return 0
    trades = broker.check(api.tradeBook()) or []
    with LOCK:
        saved = load()
        seen = {(t["date"], t["order_id"], t["fill_id"]) for t in saved}
        new = []
        for t in trades:
            row = {"date": str(today), "time": t.get("filltime", ""),
                   "stock": t.get("tradingsymbol", ""), "side": t.get("transactiontype", ""),
                   "quantity": int(float(t.get("fillsize") or 0)),
                   "price": float(t.get("fillprice") or 0),
                   "product": t.get("producttype", ""), "order_id": str(t.get("orderid", "")),
                   "fill_id": str(t.get("fillid", ""))}
            row["value"] = round(row["quantity"] * row["price"], 2)
            if (row["date"], row["order_id"], row["fill_id"]) not in seen:
                new.append(row)
        if new:
            temp = PATH.with_suffix(".tmp")
            temp.write_text(json.dumps(saved + new, indent=2), encoding="utf-8")
            temp.replace(PATH)
            log.info("Trade history: %d new trades saved to %s", len(new), PATH)
    return len(new)


def summary(rows):
    """Per day, stock and product. Profit only where bought and sold quantity match."""
    out = []
    df = pd.DataFrame(rows)
    for (day, stock, product), g in df.groupby(["date", "stock", "product"]):
        buy, sell = g[g.side == "BUY"], g[g.side == "SELL"]
        closed = buy.quantity.sum() == sell.quantity.sum()
        out.append({"date": day, "stock": stock, "product": product,
                    "bought": int(buy.quantity.sum()), "sold": int(sell.quantity.sum()),
                    "profit before charges": round(float(sell.value.sum() - buy.value.sum()), 2)
                    if closed else None})
    return pd.DataFrame(out)


def excel(rows):
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, sheet_name="Trades", index=False)
        summary(rows).to_excel(writer, sheet_name="Summary", index=False)
        import dataset      # imported here because dataset imports this module
        data = dataset.rows()
        pd.DataFrame(data).to_excel(writer, sheet_name="Dataset", index=False)
        pd.DataFrame(dataset.stats(data)).to_excel(writer, sheet_name="Stats", index=False)
    return buffer.getvalue()
