"""Fake broker only. No network, no real orders."""
import os, sys, tempfile, unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["EXIT_MODE"] = "APP"          # Robo tests switch it on themselves
import auth, broker, dataset, dma, history, holidays, trade

ok = lambda d: {"status": True, "data": d}


class Fake:
    def __init__(self, fail=(), fill=None, reject_stop=False):
        self.fail, self.fill, self.reject_stop = dict(fail), fill, reject_stop
        self.book, self.net = [], 0

    def boom(self, name):
        if self.fail.get(name, 0) > 0:
            self.fail[name] -= 1
            raise TimeoutError(name)

    def placeOrderFullResponse(self, p):
        stop = p["variety"] == "STOPLOSS"
        status = ("rejected" if self.reject_stop else "trigger pending") if stop else "complete"
        filled = 0 if stop else (int(p["quantity"]) if self.fill is None else self.fill)
        if not stop and filled < int(p["quantity"]):
            status = "open"
        self.net += filled if p["transactiontype"] == "BUY" else -filled
        oid = str(len(self.book))
        self.book.append({**p, "orderid": oid, "status": status, "filledshares": filled,
                          "averageprice": 100, "triggerprice": p.get("triggerprice", 0)})
        self.boom("stop_sent" if stop else "entry_sent")     # accepted, reply lost
        return ok({"orderid": oid})

    def orderBook(self):
        self.boom("book")
        return ok([dict(o) for o in self.book])

    def position(self):
        self.boom("position")
        return ok([{"tradingsymbol": "X", "producttype": "INTRADAY", "netqty": self.net,
                    "buyavgprice": 100, "sellavgprice": 100}])

    def cancelOrder(self, oid, variety):
        self.book[int(oid)]["status"] = "cancelled"
        return ok({})

    def stops(self):
        return [(o["transactiontype"], int(o["quantity"])) for o in self.book
                if o["status"] == "trigger pending"]


class Safety(unittest.TestCase):
    def setUp(self):
        self.old = os.getcwd()
        os.chdir(tempfile.mkdtemp())
        os.environ["DATA_DIR"] = os.getcwd()
        day = datetime(2026, 12, 28, 10, 0, tzinfo=broker.IST)
        for p in (mock.patch.object(trade, "LIVE", True), mock.patch.object(trade, "now", lambda: day),
                  mock.patch.object(trade, "MAX_ENTRIES", 10),
                  mock.patch("time.sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(os.chdir, self.old)

    def enter(self, api):
        return trade.enter(api, "X", "1", "BUY", 5, 100, 98, .05)

    def test_normal(self):
        api = Fake()
        self.assertEqual(self.enter(api)[0], "success")
        self.assertEqual(api.stops(), [("SELL", 5)])

    def test_lost_entry_reply_still_gets_stop(self):
        api = Fake({"entry_sent": 1})
        self.assertEqual(self.enter(api)[0], "error")
        self.assertEqual(api.stops(), [("SELL", 5)])

    def test_partial_fill(self):
        api = Fake(fill=2)
        self.enter(api)
        self.assertEqual(api.stops(), [("SELL", 2)])

    def test_rejected_stop_is_reported(self):
        self.assertIn("NO CONFIRMED STOP", self.enter(Fake(reject_stop=True))[1])

    def test_lost_stop_reply_is_not_duplicated(self):
        api = Fake({"stop_sent": 1})
        self.enter(api)
        self.assertEqual(api.stops(), [("SELL", 5)])

    def test_exit_failure_restores_stop(self):
        api = Fake()
        self.enter(api)
        with mock.patch.object(trade, "settle", side_effect=RuntimeError("unknown")):
            api.fill = 0
            self.assertEqual(trade.exit_position(api, "X", "1", .05, 100)[0], "error")
        self.assertEqual(api.stops(), [("SELL", 5)])

    def test_total_outage_is_loud(self):
        api = Fake()
        self.enter(api)
        api.cancelOrder = mock.Mock(side_effect=lambda o, v: (api.book[int(o)].update(status="cancelled"),
                                    api.fail.update(position=99), ok({}))[2])
        self.assertIn("COULD NOT RESTORE", trade.exit_position(api, "X", "1", .05, 100)[1])

    def test_holidays(self):
        self.assertFalse(holidays.trading_day(datetime(2026, 12, 25).date()))
        self.assertTrue(holidays.trading_day(datetime(2026, 12, 28).date()))

    def plan(self, **kw):
        return [{"name": "X", "token": "1", "side": "BUY", "qty": 5, "price": 100,
                 "stop": 98, **kw}]

    def batch(self, api, plan, price=100, limit=None):
        return trade.enter_many(api, plan, lambda t: price, {"1": .05}, limit)

    def test_quantity_from_amount(self):
        self.assertEqual(trade.quantity(1000, 300), 3)
        self.assertEqual(trade.quantity(100, 300), 0)

    def test_batch_places_with_stop(self):
        api = Fake()
        self.assertEqual(self.batch(api, self.plan())[0][1], "success")
        self.assertEqual(api.stops(), [("SELL", 5)])

    def test_batch_skips_moved_and_expensive(self):
        api = Fake()
        self.assertIn("moved", self.batch(api, self.plan(), price=102)[0][2])
        self.assertIn("filter", self.batch(api, self.plan(), limit=50)[0][2])
        self.assertEqual(api.book, [])

    def test_batch_halts_when_unprotected(self):
        api = Fake(reject_stop=True)
        with mock.patch.object(trade, "BATCH", 1):
            out = self.batch(api, self.plan() + self.plan(name="Y"))
        self.assertIn("halted", out[1][2])

    def test_dma_flags(self):
        flat = dma.averages([100.0] * 51)
        self.assertEqual(dma.flag(flat, 104), "NEW cross above")
        self.assertEqual(dma.flag(flat, 99), "")
        self.assertIsNone(dma.averages([1.0] * 50))

    def test_group_of_three_all_get_stops(self):
        api = Fake()
        rows = [{"name": n, "token": "1", "side": "BUY", "qty": 1, "price": 100, "stop": 98}
                for n in "XYZ"]
        out = trade.enter_group(api, rows, {"1": .05})
        self.assertEqual([k for _, k, _ in out], ["success"] * 3)
        self.assertEqual(len(api.stops()), 3)

    def test_small_dma_difference_not_flagged(self):
        self.assertEqual(dma.flag([100, 100, 99], 101, 3), "")

    def test_robo_without_legs_is_loud(self):
        api = Fake()
        with mock.patch.object(trade, "ROBO", True):
            text = self.enter(api)[1]
        self.assertEqual(api.book[0]["producttype"], "BO")
        self.assertIn("COULD NOT CONFIRM", text)

    def test_robo_sends_target_stop_and_trail(self):
        api = Fake()
        with mock.patch.object(trade, "ROBO", True):
            self.enter(api)
        sent = api.book[0]
        self.assertEqual((sent["squareoff"], sent["stoploss"], sent["trailingStopLoss"]),
                         ("2.0", "2.0", "0.5"))

    def test_history_saves_once_and_exports(self):
        api = mock.Mock()
        api.tradeBook.return_value = ok([
            {"tradingsymbol": "X", "transactiontype": side, "fillsize": "1", "fillprice": price,
             "orderid": side, "fillid": "1", "producttype": "BO"}
            for side, price in (("BUY", "100"), ("SELL", "102"))])
        with mock.patch.object(history, "PATH", history.Path("h.json")), \
             mock.patch.object(history, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 28, 16, 0)
            self.assertEqual(history.sync(api), 2)
            self.assertEqual(history.sync(api), 0)
            rows = history.load()
        self.assertEqual(history.summary(rows)["profit before charges"][0], 2.0)
        self.assertGreater(len(history.excel(rows)), 1000)

    def test_dataset_outcome_and_stats(self):
        fill = lambda side, price, time: {"date": "2026-12-28", "time": time, "stock": "X-EQ",
                                          "side": side, "quantity": 5, "price": price,
                                          "value": 5 * price, "product": "BO"}
        self.enter(Fake())                      # saves the entry details
        signal = dataset.load("angel_signals.json", [])[0]
        trades = [fill("BUY", 100, "10:00"), fill("SELL", 103, "11:00")]
        with mock.patch.object(history, "load", lambda: trades):
            signal.update(date="2026-12-28")
            dataset.save("angel_signals.json", [signal])
            row = dataset.rows()[0]
        self.assertEqual((row["pnl"], row["success"], row["outcome"]), (15, 1, "TARGET"))
        self.assertEqual(dataset.stats([row])[0]["success_rate_pct"], 100)

    def test_volatility(self):
        flat = dataset.volatility([100] * 200, [101] * 200, [99] * 200)
        self.assertEqual((flat["vol_days"], flat["daily_return_std_pct"]), (180, 0))

    def test_next_trading_day(self):
        d = lambda *a: datetime(*a).date()
        self.assertEqual(holidays.next_trading_day(d(2026, 12, 24)), d(2026, 12, 28))
        self.assertEqual(holidays.next_trading_day(d(2027, 1, 25)), d(2027, 1, 27))
        self.assertEqual(holidays.upcoming(d(2026, 12, 27), 1), [d(2027, 1, 26)])

    def test_refusal_frees_the_slot_and_does_not_halt(self):
        api = Fake()
        api.placeOrderFullResponse = lambda p: {"status": False,
                                                "message": "token is under cautionary listings"}
        out = self.enter(api)
        self.assertIn("REJECTED", out[1])
        self.assertEqual(trade.load("entries_2026-12-28.json", []), [])

    def test_allow_list_and_localhost(self):
        with mock.patch.dict(os.environ, {"ALLOWED_EMAILS": "a@x.com"}):
            self.assertTrue(auth.allowed("A@x.com", True))
            self.assertFalse(auth.allowed("b@x.com", True))
            self.assertFalse(auth.allowed("a@x.com", False))
        self.assertFalse(auth.local("https://trade.example.com/"))
        self.assertTrue(auth.local("http://localhost:8501/"))


if __name__ == "__main__":
    unittest.main()
