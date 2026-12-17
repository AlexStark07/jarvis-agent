import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from jarvis.finance import FinanceEngine, FinanceSettings


class FinanceEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "paper.sqlite3"
        self.start_time = datetime(2023, 1, 1, tzinfo=timezone.utc)

    def engine(self, **settings):
        return FinanceEngine(self.path, FinanceSettings(**settings))

    def tick(self, engine, price, index):
        return engine.tick(price, self.start_time + timedelta(minutes=index), f"t{index}")

    def warm(self, engine):
        for idx, price in enumerate((100, 101, 102, 103, 104)):
            result = self.tick(engine, price, idx)
        return result

    def test_fresh_paper_book_paused_and_json_safe(self):
        engine = self.engine()
        status = engine.status()
        self.assertEqual(status["mode"], "paper")
        self.assertEqual(status["state"], "paused")
        self.assertEqual(Decimal(status["equity"]), Decimal("10000"))
        self.assertIsNone(status["price"])
        json.dumps(status, allow_nan=False)
        for idx in range(8):
            self.assertEqual(self.tick(engine, 100 + idx, idx)["action"], "hold")
        self.assertEqual(engine.status()["trades_count"], 0)
        self.assertEqual(len(engine.history()["ticks"]), 8)

    def test_warmup_trade_fee_and_accounting(self):
        engine = self.engine()
        engine.start()
        buy = self.warm(engine)
        self.assertEqual(buy["action"], "buy")
        status = buy["status"]
        self.assertGreater(Decimal(status["quantity"]), 0)
        trade = engine.history()["trades"][0]
        self.assertGreater(Decimal(trade["price"]), 104)
        self.assertGreater(Decimal(trade["fee"]), 0)
        self.assertLessEqual(Decimal(trade["notional"]), 1000)
        self.assertEqual(
            Decimal(status["cash"]),
            Decimal("10000") - Decimal(trade["notional"]) - Decimal(trade["fee"]),
        )
        self.assertEqual(
            Decimal(status["equity"]),
            Decimal(status["cash"]) + Decimal(status["position_value"]),
        )
        sold = False
        for idx, price in enumerate((103, 102, 101, 100), 5):
            result = self.tick(engine, price, idx)
            sold |= result["action"] == "sell"
        self.assertTrue(sold)
        status = engine.status()
        trades = engine.history()["trades"]
        self.assertEqual(Decimal(status["quantity"]), 0)
        self.assertEqual(Decimal(status["equity"]), Decimal(status["cash"]))
        self.assertEqual(Decimal(status["total_pnl"]), Decimal(status["realized_pnl"]))
        self.assertEqual(Decimal(status["fee_total"]), sum(Decimal(t["fee"]) for t in trades))
        self.assertEqual(len(trades), 2)

    def test_idempotency_and_restart_preserve_book(self):
        engine = self.engine()
        engine.start()
        buy = self.warm(engine)
        self.assertEqual(buy["action"], "buy")
        first = engine.status()
        reopened = FinanceEngine(self.path)
        duplicate = self.tick(reopened, 104, 4)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["status"], first)
        self.assertEqual(reopened.status(), first)
        self.assertEqual(len(reopened.history()["trades"]), 1)
        with self.assertRaises(ValueError):
            self.tick(reopened, 105, 4)
        with self.assertRaises(ValueError):
            reopened.tick(104, self.start_time + timedelta(minutes=4), "different-id")
        self.assertEqual(reopened.status(), first)

    def test_concurrent_duplicate_is_atomic(self):
        engine = self.engine()
        engine.start()
        for idx, price in enumerate((100, 101, 102, 103)):
            self.tick(engine, price, idx)
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: self.tick(engine, 104, 4), range(8)))
        self.assertEqual(sum(not r["duplicate"] for r in results), 1)
        self.assertEqual(engine.status()["trades_count"], 1)
        self.assertEqual(len(engine.history()["ticks"]), 5)

    def test_invalid_observations_do_not_mutate_state(self):
        engine = self.engine()
        before = engine.status()
        for price in ("NaN", "Infinity", "-1", 0, True, "1e-20", "1e100"):
            with self.subTest(price=price), self.assertRaises(ValueError):
                engine.tick(price, self.start_time, "bad")
        for bad_time in (
            datetime(2023, 1, 1),
            "not a timestamp",
            "2023-01-01",
            datetime.now(timezone.utc) + timedelta(days=10),
            float("inf"),
        ):
            with self.subTest(bad_time=bad_time), self.assertRaises(ValueError):
                engine.tick(100, bad_time, "bad")
        self.assertEqual(engine.status(), before)
        self.assertEqual(engine.history()["ticks"], [])

    def test_loss_halt_latches_and_rearm_preserves_daily_baseline(self):
        engine = self.engine()
        engine.start()
        self.warm(engine)
        result = self.tick(engine, 20, 5)
        self.assertEqual(result["status"]["state"], "halted")
        self.assertEqual(result["status"]["halt_reason"], "daily_loss_limit")
        self.assertLess(Decimal(result["status"]["daily_pnl"]), Decimal("-300"))
        self.assertEqual(result["action"], "hold")
        with self.assertRaises(ValueError):
            engine.start()
        reopened = FinanceEngine(self.path)
        self.assertEqual(reopened.status()["state"], "halted")
        self.assertEqual(reopened.rearm()["state"], "paused")
        reopened.start()
        self.assertEqual(self.tick(reopened, 20, 6)["status"]["state"], "halted")
        self.assertEqual(reopened.status()["trades_count"], 1)

    def test_stop_freezes_executions_until_explicit_rearm(self):
        engine = self.engine()
        engine.start()
        self.tick(engine, 100, 0)
        engine.kill()
        for idx in range(1, 9):
            self.assertEqual(self.tick(engine, 100 + idx, idx)["action"], "hold")
        self.assertEqual(engine.status()["state"], "stopped")
        self.assertEqual(engine.status()["trades_count"], 0)
        self.assertEqual(engine.pause()["state"], "stopped")
        with self.assertRaises(ValueError):
            engine.start()
        engine.rearm()
        engine.start()
        self.assertEqual(self.tick(engine, 109, 9)["action"], "buy")

    def test_limits_cap_notional_and_marked_entry_exposure(self):
        engine = self.engine(
            order_fraction="0.8", max_exposure="0.05", max_order_notional="450"
        )
        engine.start()
        buy = self.warm(engine)
        self.assertEqual(buy["action"], "buy")
        status = buy["status"]
        self.assertLessEqual(Decimal(engine.history()["trades"][0]["notional"]), 450)
        self.assertLessEqual(
            Decimal(status["position_value"]), Decimal(status["equity"]) * Decimal("0.05")
        )
        self.assertGreaterEqual(Decimal(status["cash"]), 0)

    def test_daily_order_cap_even_on_sell(self):
        engine = self.engine(max_orders_per_day=1)
        engine.start()
        self.assertEqual(self.warm(engine)["action"], "buy")
        reasons = []
        for idx, price in enumerate((103, 102, 101, 100), 5):
            reasons.append(self.tick(engine, price, idx)["reason"])
        self.assertIn("daily_order_limit", reasons)
        self.assertEqual(engine.status()["trades_count"], 1)
        next_day = self.tick(engine, 99, 1440)
        self.assertEqual(next_day["action"], "sell")
        self.assertEqual(next_day["status"]["orders_today"], 1)

    def test_overnight_loss_uses_prior_mark(self):
        engine = self.engine()
        engine.start()
        self.warm(engine)
        prior_equity = Decimal(engine.status()["equity"])
        result = self.tick(engine, 20, 1440)
        self.assertEqual(result["status"]["state"], "halted")
        self.assertEqual(Decimal(result["status"]["day_start_equity"]), prior_equity)

    def test_settings_validated_and_immutable_per_book(self):
        for kwargs in (
            {"initial_cash": "NaN"},
            {"fee_rate": "0.5"},
            {"short_window": 7, "long_window": 3},
            {"max_exposure": "-0.1"},
            {"max_orders_per_day": True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                FinanceSettings(**kwargs)
        self.engine(max_order_notional="500")
        self.assertEqual(FinanceEngine(self.path).settings.max_order_notional, Decimal("500"))
        with self.assertRaises(ValueError):
            self.engine(max_order_notional="600")


if __name__ == "__main__":
    unittest.main()
