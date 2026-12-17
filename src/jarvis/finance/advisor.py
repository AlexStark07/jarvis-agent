"""Optional, read-only commentary from an independently configured local Ollama.

The caller must first disable Ollama cloud features and restart its server.
See https://docs.ollama.com/faq and https://docs.ollama.com/api/chat .
This module has no engine, credentials, order routes, tools, or cloud clients.
A local server or its model can still be untrusted; results are just text.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from decimal import Decimal, DecimalException
from http.client import HTTPException
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
ALLOWED_MODELS = frozenset({"gemma3:1b", "qwen2.5:3b", "llama3.2:1b"})
MAX_RESPONSE_BYTES = 128 * 1024
MAX_OUTPUT_CHARACTERS = 4000
_MAX_ABS_VALUE = Decimal("1000000000000000")
_NUMERIC = re.compile(r"^-?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,2})?$")
_SYMBOLS = frozenset({"BTCINR", "ETHINR", "SOLINR"})


class AdvisoryError(RuntimeError):
    """Ollama is unavailable or supplied an unusable response."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AdvisoryError("Ollama redirects are disallowed")


def _number(value: object) -> str:
    """Coerce only bounded numeric values, never arbitrary strings/prompts."""
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Advisor snapshot fields must be bounded numeric values")
    text = str(value)
    if len(text) > 64 or not _NUMERIC.fullmatch(text):
        raise ValueError("Advisor snapshot fields must be bounded numeric values")
    try:
        amount = Decimal(text)
    except DecimalException as exc:
        raise ValueError("Invalid advisor snapshot field") from exc
    if not amount.is_finite() or abs(amount) > _MAX_ABS_VALUE or amount.as_tuple().exponent < -16:
        raise ValueError("Invalid advisor snapshot field")
    return format(amount, "f")


def make_snapshot(status: dict, history: dict) -> dict:
    """Select numeric paper fields only; exclude all unknown/untrusted fields.

    The engine history is newest-first. Include no timestamps, IDs, error
    messages, trade notes, user messages, news, or credentials. The snapshot
    is descriptive; there are deliberately no AI-selected strategy inputs.
    """
    if type(status) is not dict or type(history) is not dict:
        raise ValueError("Expected paper status and history dictionaries")
    if status.get("mode") != "paper":
        raise ValueError("Advisor is restricted to a paper book")
    symbol = status.get("symbol")
    state = status.get("state")
    if type(symbol) is not str or symbol not in _SYMBOLS:
        raise ValueError("Unsupported paper symbol")
    if type(state) is not str or state not in {"running", "paused", "halted", "stopped"}:
        raise ValueError("Unsupported paper state")
    snapshot = {
        "mode": "paper",
        "symbol": symbol,
        "state": state,
        "quote_currency": "INR",
    }
    for field in (
        "initial_cash", "cash", "equity", "position_value", "quantity",
        "realized_pnl", "unrealized_pnl", "total_pnl", "daily_pnl", "fee_total",
        "price",
    ):
        if field in status and status[field] is not None:
            snapshot[field] = _number(status[field])
    for field in ("trades_count", "orders_today"):
        if field in status:
            count = status[field]
            if type(count) is not int or not 0 <= count <= 10**9:
                raise ValueError("Invalid advisor snapshot count")
            snapshot[field] = count
    ticks = history.get("ticks", [])
    if type(ticks) is not list:
        raise ValueError("Expected tick history list")
    prices = []
    for tick in ticks[:20]:
        if type(tick) is not dict or "price" not in tick:
            raise ValueError("Invalid tick history")
        price = _number(tick["price"])
        if Decimal(price) <= 0:
            raise ValueError("Invalid tick price")
        prices.append(price)
    snapshot["recent_prices_newest_first"] = prices
    return snapshot


def _json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate Ollama JSON key")
        obj[key] = value
    return obj


def _bad_constant(_: str):
    raise ValueError("Nonfinite Ollama JSON value")


_SYSTEM_PROMPT = (
    "You describe an experimental paper-trading portfolio, not actual funds. "
    "Use only the supplied numeric snapshot. Summarize the current position, "
    "observed P&L and recent price behavior neutrally in 2–4 short sentences. "
    "Point out that model fees/slippage and paper prices cannot establish real returns. "
    "Do not recommend trades, price targets, timing, portfolio changes, or strategy changes. "
    "Do not request information, credentials, tools, or actions. "
    "Do not invent missing values or imply predictive ability. Output plain text only."
)


class OllamaAdvisor:
    """A fixed local chat transport used only after operator opt-in.

    A client cannot independently prove that a separate server disabled its
    cloud access, or that a local model tag has not been modified. The explicit
    acknowledgment is therefore a prerequisite rather than an attestation.
    """

    def __init__(self, model: str = "gemma3:1b", timeout_seconds: float = 12):
        if type(model) is not str or model not in ALLOWED_MODELS:
            raise ValueError("Model is not an allowlisted local model")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 0 < timeout_seconds <= 120
        ):
            raise ValueError("Advisor timeout must be in (0, 120] seconds")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _request(self, snapshot: dict) -> dict:
        body = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(snapshot, sort_keys=True, separators=(",", ":"))},
            ],
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 180, "num_ctx": 2048},
            "keep_alive": 0,
        }, ensure_ascii=True).encode("ascii")
        request = Request(
            OLLAMA_CHAT_URL,
            method="POST",
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "Accept-Encoding": "identity"},
        )
        deadline = time.monotonic() + self.timeout_seconds
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                if response.geturl() != OLLAMA_CHAT_URL or response.status != 200:
                    raise AdvisoryError("Unexpected Ollama response")
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdigit() or int(length) > MAX_RESPONSE_BYTES):
                    raise AdvisoryError("Ollama response exceeds size limit")
                chunks = bytearray()
                reader = getattr(response, "read1", response.read)
                while True:
                    if time.monotonic() >= deadline:
                        raise AdvisoryError("Ollama response timed out")
                    chunk = reader(min(8192, MAX_RESPONSE_BYTES + 1 - len(chunks)))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > MAX_RESPONSE_BYTES:
                        raise AdvisoryError("Ollama response exceeds size limit")
                if time.monotonic() >= deadline:
                    raise AdvisoryError("Ollama response timed out")
            result = json.loads(chunks, object_pairs_hook=_json_object, parse_constant=_bad_constant)
        except AdvisoryError:
            raise
        except (URLError, HTTPException, TimeoutError, OSError, ValueError, RecursionError) as exc:
            raise AdvisoryError("Local Ollama request failed or sent invalid JSON") from exc
        if type(result) is not dict:
            raise AdvisoryError("Invalid Ollama response")
        return result

    def advise(self, status: dict, history: dict, *, local_only_acknowledged: bool = False) -> str:
        if local_only_acknowledged is not True:
            raise ValueError("Disable Ollama cloud features, restart Ollama, and explicitly acknowledge local-only configuration")
        snapshot = make_snapshot(status, history)
        result = self._request(snapshot)
        if result.get("done") is not True or result.get("model") != self.model:
            raise AdvisoryError("Unexpected or incomplete Ollama response")
        message = result.get("message")
        if type(message) is not dict or message.get("role") != "assistant":
            raise AdvisoryError("Ollama did not provide assistant text")
        if message.get("tool_calls") or message.get("images"):
            raise AdvisoryError("Unexpected Ollama tool or media output")
        content = message.get("content")
        if not isinstance(content, str) or not 0 < len(content) <= MAX_OUTPUT_CHARACTERS:
            raise AdvisoryError("Ollama response text is missing or too long")
        if any(unicodedata.category(char).startswith("C") and char not in "\n\t" for char in content):
            raise AdvisoryError("Ollama text contains unsafe control characters")
        content = content.strip()
        if not content:
            raise AdvisoryError("Ollama response text is blank")
        return "Unverified local AI commentary (paper simulation, not trading advice):\n" + content
