import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from jarvis.finance.backtest import parse_csv, run_backtest
from jarvis.finance.engine import FinanceSettings
from jarvis.finance.market import (
    CoinDCXMarket,
    DemoMarket,
    MarketDataError,
    TICKER_URL,
    parse_price,
)


NOW = datetime(2025, 4, 1, tzinfo=timezone.utc)


def timestamp_ms(value=NOW):
    return int(value.timestamp()) * 1000 + value.microsecond // 1000


class FakeHTTP(io.BytesIO):
    def __init__(self, payload, *, url=TICKER_URL, headers=None, status=200):
        super().__init__(payload)
        self._url = url
        self.headers = headers or {}
        self.status = status

    def geturl(self):
        return self._url


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return self.response


def ticker(**changes):
    row = {"market": "BTCINR", "last_price": "4000000.125", "timestamp": timestamp_ms()}
    row.update(changes)
    return row


def feed(rows=None, **kwargs):
    instance = CoinDCXMarket(clock=lambda: NOW)
    payload = kwargs.pop("payload", None)
    instance._opener = FakeOpener(
        FakeHTTP(json.dumps(rows).encode() if payload is None else payload, **kwargs)
    )
    return instance


class MarketTests(unittest.TestCase):
    def test_fixed_public_url_and_quote(self):
        market = feed([ticker(market="ETHINR"), ticker()])
        quote = market.fetch()
        request, timeout = market._opener.requests[0]
        self.assertEqual(request.full_url, TICKER_URL)
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(timeout, 5)
        self.assertNotIn("Authorization", dict(request.header_items()))
        self.assertEqual(quote.symbol, "BTCINR")
        self.assertEqual(quote.price, Decimal("4000000.125"))
        self.assertEqual(quote.timestamp, NOW)
        self.assertEqual(quote.source, "coindcx")
        self.assertTrue(quote.tick_id.startswith("coindcx:BTCINR:"))

    def test_stale_future_and_invalid_prices(self):
        for row in (
            ticker(timestamp=timestamp_ms(NOW - timedelta(seconds=61))),
            ticker(timestamp=timestamp_ms(NOW + timedelta(seconds=6))),
            ticker(timestamp=True),
            ticker(last_price="NaN"),
            ticker(last_price="Infinity"),
            ticker(last_price="-1"),
            ticker(last_price="0"),
            ticker(last_price="1e99"),
            ticker(last_price=True),
            ticker(last_price="0.000000001"),
        ):
            with self.subTest(row=row), self.assertRaises(MarketDataError):
                feed([row]).fetch()

    def test_missing_duplicate_and_unexpected_structure_rejected(self):
        for rows in ([ticker(market="ETHINR")], [ticker(), ticker()], {}, []):
            with self.subTest(rows=rows), self.assertRaises(MarketDataError):
                feed(rows).fetch()
        with self.assertRaises(MarketDataError):
            feed(payload=b'{"x":1,"x":2}').fetch()

    def test_non_allowlisted_symbol_rejected_without_network(self):
        with self.assertRaises(ValueError):
            CoinDCXMarket(symbol="https://example.com")
        market = feed([ticker()])
        with self.assertRaises(ValueError):
            market.fetch("BTCUSDT")
        self.assertEqual(market._opener.requests, [])

    def test_response_redirect_status_and_size_rejected(self):
        for kwargs in (
            {"url": "http://elsewhere.example/ticker"},
            {"status": 500},
            {"headers": {"Content-Length": "999999999"}},
            {"payload": b"Invalid JSON"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(MarketDataError):
                feed([ticker()], **kwargs).fetch()
        with patch("jarvis.finance.market.MAX_RESPONSE_BYTES", 10):
            with self.assertRaises(MarketDataError):
                feed([ticker()]).fetch()

    def test_demo_is_deterministic_distinct_from_public(self):
        a = DemoMarket(clock=lambda: NOW)
        b = DemoMarket(clock=lambda: NOW)
        first = [a.fetch() for _ in range(8)]
        second = [b.fetch() for _ in range(8)]
        self.assertEqual(first, second)
        self.assertEqual(first[0].source, "demo")
        self.assertNotEqual(first[0].price, first[1].price)
        self.assertGreater(first[1].timestamp, first[0].timestamp)
        self.assertEqual(len({item.tick_id for item in first}), 8)

    def test_precise_decimal_parsing(self):
        self.assertEqual(parse_price("123.012345678901"), Decimal("123.012345678901"))
        self.assertEqual(parse_price("1e-8"), Decimal("0.00000001"))
        for value in ("1e-9", "123.0123456789012", "0", 4.12, "NaN", "9" * 100, "1000000000001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_price(value)


def make_csv(values):
    lines = ["timestamp,close"]
    for index, price in enumerate(values):
        timestamp = NOW + timedelta(minutes=index)
        lines.append(f"{timestamp.isoformat()},{price}")
    return "\n".join(lines)


class BacktestTests(unittest.TestCase):
    def test_csv_with_epoch_milliseconds_and_extra_columns(self):
        data = (
            f"timestamp,open,close\n{timestamp_ms()},99,100\n"
            f"{timestamp_ms(NOW+timedelta(minutes=1))},100,101\n"
        )
        self.assertEqual(parse_csv(data)[0], (NOW, Decimal("100")))

    def test_invalid_and_nonchronological_csv(self):
        samples = (
            "time,price\n1,2",
            "timestamp,close,close\n1,2,3",
            "timestamp,close\n2026-01-01,100\n2026-01-02,101\n",
            "timestamp,close\n2099-01-01T00:00:00Z,100\n2099-01-02T00:00:00Z,101\n",
            "timestamp,close\n2025-01-02T00:00:00Z,100\n2025-01-01T00:00:00Z,101\n",
            "timestamp,close\n2025-01-02T00:00:00Z,100\n2025-01-02T00:00:00Z,101\n",
            make_csv(["NaN", "100"]),
            make_csv([100]),
            make_csv(["100"] * 1001),
            "a" * (512 * 1024 + 1),
        )
        for sample in samples:
            with self.subTest(sample=sample[:100]), self.assertRaises(ValueError):
                parse_csv(sample)

    def test_replay_has_no_future_visibility(self):
        prefix = [100, 101, 102, 103, 104]
        first = run_backtest(make_csv(prefix))
        second = run_backtest(make_csv(prefix + [93, 92]))
        self.assertEqual(first["equity_curve"], second["equity_curve"][:len(prefix)])
        self.assertEqual(first["total_trades"], 1)
        self.assertEqual(second["total_trades"], 2)
        self.assertEqual(first["trades"][0], second["trades"][0])
        self.assertEqual(second["observations"], 7)
        self.assertEqual(second["mode"], "historical_paper_simulation")
        json.dumps(second)  # report is JSON-safe

    def test_fee_and_slippage_affect_simulated_pnl(self):
        csv_data = make_csv([100, 101, 102, 103, 104, 93, 92])
        free = run_backtest(csv_data, FinanceSettings(fee_rate="0", slippage_rate="0"))
        charged = run_backtest(csv_data, FinanceSettings(fee_rate="0.002", slippage_rate="0.001"))
        self.assertEqual(Decimal(free["total_fees"]), Decimal("0"))
        self.assertGreater(Decimal(charged["total_fees"]), Decimal("0"))
        self.assertGreater(Decimal(charged["max_drawdown_pct"]), Decimal("0"))
        self.assertLess(Decimal(charged["net_pnl"]), Decimal(free["net_pnl"]))

    def test_latched_loss_limit_replayed(self):
        report = run_backtest(make_csv([100, 101, 102, 103, 104, 1, 120, 121]))
        self.assertEqual(report["ending_state"], "halted")
        self.assertEqual(report["halt_reason"], "daily_loss_limit")
        self.assertEqual(report["total_trades"], 1)
        self.assertGreater(Decimal(report["ending_quantity"]), Decimal("0"))
        self.assertEqual(report["equity_curve"][-1]["action"], "hold")

    def test_replay_is_deterministic_and_isolated(self):
        data = make_csv([100, 101, 102, 103, 104, 93, 92])
        self.assertEqual(run_backtest(data), run_backtest(data))


if __name__ == "__main__":
    unittest.main()
