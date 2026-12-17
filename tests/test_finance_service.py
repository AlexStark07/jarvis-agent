import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient
from jarvis.finance.engine import FinanceEngine
from jarvis.finance.market import MarketQuote
from jarvis.finance.service import FinanceService, create_app, build_service
from decimal import Decimal

TOKEN = "test-operator-token-not-production-123"
AUTH = {"Authorization": TOKEN}


class FinanceServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / "paper.db")
        self.engine = FinanceEngine(self.db)
        self.market = Mock()
        self.market.fetch.return_value = MarketQuote(symbol=self.engine.status()["symbol"], price=Decimal("100"), timestamp=datetime.now(timezone.utc), source="demo")
        self.service = FinanceService(self.engine, self.market, "demo", 60)
        self.client = TestClient(create_app(self.service, TOKEN), base_url="http://localhost")
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def test_auth_and_cross_origin(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/api/status").status_code, 403)
        self.assertEqual(self.client.post("/api/start").status_code, 403)
        self.assertEqual(self.client.post("/api/start", headers={**AUTH, "Origin":"https://evil.example"}).status_code, 403)
        self.assertEqual(self.client.get("/api/status", headers={**AUTH, "Host":"evil.example"}).status_code, 403)
        result = self.client.get("/api/status", headers=AUTH)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["mode"], "paper")
        self.assertFalse(result.json()["live_execution"])
        self.assertFalse(result.json()["withdrawals"])

    def test_run_pause_tick_history(self):
        self.assertEqual(self.client.post("/api/start", headers=AUTH).status_code, 200)
        self.assertTrue(self.client.get("/api/status", headers=AUTH).json()["running"])
        self.assertEqual(self.client.post("/api/tick", headers=AUTH).status_code, 200)
        self.assertEqual(self.client.get("/api/history", headers=AUTH).status_code, 200)
        self.assertEqual(self.client.post("/api/pause", headers=AUTH).status_code, 200)
        self.assertFalse(self.client.get("/api/status", headers=AUTH).json()["running"])
        self.assertEqual(self.client.post("/api/stop", headers=AUTH).status_code, 200)
        self.assertFalse(self.client.get("/api/status", headers=AUTH).json()["running"])
        self.assertEqual(self.client.post("/api/start", headers=AUTH).status_code, 409)
        self.assertEqual(self.client.post("/api/rearm", headers=AUTH).status_code, 200)
        self.assertFalse(self.client.get("/api/status", headers=AUTH).json()["running"])

    def test_stale_market_and_failure_no_trade(self):
        self.client.post("/api/start", headers=AUTH)
        self.market.fetch.return_value = MarketQuote(symbol=self.engine.status()["symbol"], price=Decimal("100"), timestamp=datetime.now(timezone.utc)-timedelta(minutes=3), source="demo")
        self.assertEqual(self.client.post("/api/tick", headers=AUTH).status_code, 503)
        self.assertEqual(self.client.get("/api/status", headers=AUTH).json()["trades_count"], 0)
        self.market.fetch.side_effect = RuntimeError("sensitive error detail")
        response = self.client.post("/api/tick", headers=AUTH)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("sensitive error detail", response.text)

    def test_dashboard_and_no_withdrawal_route(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        self.assertEqual(self.client.post("/api/withdraw", headers=AUTH).status_code, 404)

    def test_durable_startup_pauses_and_source_cannot_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "mode.db")
            first = build_service(db, "demo", 60)
            first.engine.start()
            second = build_service(db, "demo", 60)
            second.open()
            try:
                self.assertFalse(second.status()["running"])
            finally:
                second.close()
            with self.assertRaises(ValueError):
                build_service(db, "coindcx", 60)

    def test_token_required(self):
        with self.assertRaises(ValueError):
            create_app(self.service, "short")


if __name__ == "__main__":
    unittest.main()
