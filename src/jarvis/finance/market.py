"""Read-only, credential-free spot ticker data for the paper trading engine.

CoinDCX reference: https://docs.coindcx.com/ (Public endpoints → Ticker).
No authenticated API, user-provided URLs, orders, or withdrawals are supported.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, InvalidOperation
from http.client import HTTPException
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

TICKER_URL = "https://api.coindcx.com/exchange/ticker"
SUPPORTED_SYMBOLS = frozenset({"BTCINR", "ETHINR", "SOLINR"})
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_PRICE = Decimal("1000000000000")
MIN_PRICE = Decimal("0.00000001")
_NUMERIC = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,2})?$")


class MarketDataError(RuntimeError):
    """Unusable market data. A caller must not substitute a demo quote."""


def validate_symbol(symbol: str) -> str:
    if not isinstance(symbol, str) or symbol not in SUPPORTED_SYMBOLS:
        raise ValueError(f"Symbol must be one of {', '.join(sorted(SUPPORTED_SYMBOLS))}")
    return symbol


def parse_price(value: object) -> Decimal:
    """Accept positive bounded decimal prices; reject nonfinite and oversize input."""
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise ValueError("Price must be a decimal number")
    text = str(value)
    if len(text) > 64 or not _NUMERIC.fullmatch(text):
        raise ValueError("Invalid price")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Invalid price") from exc
    if not amount.is_finite() or not MIN_PRICE <= amount <= MAX_PRICE:
        raise ValueError("Price is out of bounds")
    if amount.as_tuple().exponent < -12:
        raise ValueError("Price has more than 12 decimal places")
    return amount


def parse_utc_timestamp(value: str) -> datetime:
    """Timezone-aware ISO-8601 timestamps only, normalized to UTC."""
    if not isinstance(value, str) or len(value) > 45:
        raise ValueError("Expected an ISO-8601 timestamp including timezone")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Timezone is required")
        parsed = parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Expected an ISO-8601 timestamp including timezone") from exc
    return parsed


def parse_milliseconds(value: object) -> datetime:
    if isinstance(value, bool):
        raise ValueError("Invalid ticker timestamp")
    if isinstance(value, str):
        if len(value) > 14 or not re.fullmatch(r"[0-9]+", value):
            raise ValueError("Invalid ticker timestamp")
        value = int(value)
    if not isinstance(value, int) or not 0 < value < 10**14:
        raise ValueError("Invalid ticker timestamp")
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
    except OverflowError as exc:
        raise ValueError("Invalid ticker timestamp") from exc


@dataclass(frozen=True)
class MarketQuote:
    symbol: str
    price: Decimal
    timestamp: datetime
    source: str

    @property
    def tick_id(self) -> str:
        return f"{self.source}:{self.symbol}:{self.timestamp.isoformat()}"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MarketDataError("Unexpected ticker redirect")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key")
        obj[key] = value
    return obj


def _bad_constant(_: str):
    raise ValueError("Nonfinite JSON number")


class CoinDCXMarket:
    """Fetch public INR spot ticker data using a single fixed HTTPS endpoint.

    API timestamps describe ticker generation, not guaranteed executable prices.
    Missing, stale, malformed or future data raises MarketDataError; no fallback.
    """

    def __init__(
        self,
        symbol: str = "BTCINR",
        timeout_seconds: float = 5,
        max_age_seconds: int = 60,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.symbol = validate_symbol(symbol)
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 15:
            raise ValueError("Timeout must be in (0, 15] seconds")
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 600:
            raise ValueError("Max age must be between 1 and 600 seconds")
        self.timeout_seconds = timeout_seconds
        self.max_age_seconds = max_age_seconds
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # Disable redirects and environment-provided proxies. TLS verification
        # remains enabled using Python's normal trust store.
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _load(self) -> list:
        request = Request(
            TICKER_URL,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "JARVISFinance-Paper/1.0",
            },
            method="GET",
        )
        deadline = time.monotonic() + self.timeout_seconds
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                if response.geturl() != TICKER_URL or response.status != 200:
                    raise MarketDataError("Unexpected ticker response")
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdigit() or int(length) > MAX_RESPONSE_BYTES):
                    raise MarketDataError("Ticker response is too large")
                chunks = bytearray()
                reader = getattr(response, "read1", response.read)
                while True:
                    if time.monotonic() >= deadline:
                        raise MarketDataError("Ticker response timed out")
                    chunk = reader(min(65536, MAX_RESPONSE_BYTES + 1 - len(chunks)))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > MAX_RESPONSE_BYTES:
                        raise MarketDataError("Ticker response is too large")
                if time.monotonic() >= deadline:
                    raise MarketDataError("Ticker response timed out")
            result = json.loads(
                chunks,
                parse_float=Decimal,
                parse_constant=_bad_constant,
                object_pairs_hook=_unique_object,
            )
        except MarketDataError:
            raise
        except (HTTPError, URLError, TimeoutError, OSError, HTTPException, ValueError, DecimalException, RecursionError) as exc:
            raise MarketDataError("Ticker request failed or returned invalid JSON") from exc
        if not isinstance(result, list):
            raise MarketDataError("Ticker response is not an array")
        return result

    def fetch(self, symbol: str | None = None) -> MarketQuote:
        selected = validate_symbol(self.symbol if symbol is None else symbol)
        entries = [
            item for item in self._load()
            if isinstance(item, dict) and item.get("market") == selected
        ]
        if len(entries) != 1:
            raise MarketDataError("Expected exactly one matching spot ticker")
        try:
            timestamp = parse_milliseconds(entries[0]["timestamp"])
            price = parse_price(entries[0]["last_price"])
        except (KeyError, ValueError) as exc:
            raise MarketDataError("Ticker contains invalid price or timestamp") from exc
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise MarketDataError("Clock must include timezone")
        age = (now - timestamp).total_seconds()
        if age < -5 or age > self.max_age_seconds:
            raise MarketDataError("Ticker timestamp is stale or unexpectedly in the future")
        return MarketQuote(selected, price, timestamp, "coindcx")


# These are illustrative constants, not claims about present market prices.
_DEMO_BASE = {
    "BTCINR": Decimal("5000000"),
    "ETHINR": Decimal("250000"),
    "SOLINR": Decimal("10000"),
}
_DEMO_FACTORS = tuple(
    Decimal(value) for value in (
        "1.00", "1.01", "1.02", "1.03", "1.04", "1.05",
        "1.03", "1.01", ".99", ".97", ".98", "1.00",
    )
)


class DemoMarket:
    """Explicit offline synthetic data. Never marketed as actual price data."""

    def __init__(
        self,
        symbol: str = "BTCINR",
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.symbol = validate_symbol(symbol)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._index = 0
        self._last_timestamp: datetime | None = None

    def fetch(self, symbol: str | None = None) -> MarketQuote:
        selected = validate_symbol(self.symbol if symbol is None else symbol)
        price = _DEMO_BASE[selected] * _DEMO_FACTORS[self._index % len(_DEMO_FACTORS)]
        timestamp = self._clock()
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise MarketDataError("Clock must include timezone")
        timestamp = timestamp.astimezone(timezone.utc)
        if self._last_timestamp is not None and timestamp <= self._last_timestamp:
            timestamp = self._last_timestamp + timedelta(microseconds=1)
        self._last_timestamp = timestamp
        self._index += 1
        return MarketQuote(selected, price, timestamp, "demo")
