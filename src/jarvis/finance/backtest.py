"""Replay historical observations against a fresh, isolated PAPER portfolio.

The same risk controls, strategy and accounting as the running engine are
used. Simulated fills occur at the observed close adjusted by configured
slippage and fees. This is not a predictive model or exchange execution.
"""
from __future__ import annotations

import csv
import io
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from .engine import FinanceEngine, FinanceSettings
from .market import parse_milliseconds, parse_price, parse_utc_timestamp

MAX_CSV_CHARACTERS = 512 * 1024
MAX_CSV_ROWS = 1000


def parse_csv(csv_text: str) -> list[tuple[datetime, Decimal]]:
    """Validate ordered observations; refuse duplicates and future observations.

    Required columns are timestamp and close. Timestamps must be timezone-aware
    ISO-8601 or epoch milliseconds. Extra columns are ignored. All observations
    must refer to a single market and quote currency selected by the operator.
    """
    if not isinstance(csv_text, str) or not 0 < len(csv_text) <= MAX_CSV_CHARACTERS:
        raise ValueError("CSV must be nonempty and no greater than 512 Ki characters")
    if "\x00" in csv_text:
        raise ValueError("CSV must not contain NUL bytes")
    try:
        reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff"), newline=""), strict=True)
        headers = [header.strip() for header in next(reader, [])]
        if (
            not headers
            or len(headers) > 64
            or any(not header for header in headers)
            or len(headers) != len(set(headers))
            or "timestamp" not in headers
            or "close" not in headers
        ):
            raise ValueError("CSV requires unique timestamp and close columns")
        time_idx, price_idx = headers.index("timestamp"), headers.index("close")
        rows: list[tuple[datetime, Decimal]] = []
        now = datetime.now(timezone.utc)
        for row_number, row in enumerate(reader, start=2):
            if not row or all(not value.strip() for value in row):
                continue
            if len(rows) >= MAX_CSV_ROWS:
                raise ValueError("CSV supports at most 1000 observations")
            if len(row) != len(headers):
                raise ValueError(f"Incorrect column count on row {row_number}")
            try:
                raw_time = row[time_idx].strip()
                timestamp = (
                    parse_milliseconds(raw_time)
                    if raw_time.isdecimal()
                    else parse_utc_timestamp(raw_time)
                )
                close = parse_price(row[price_idx].strip())
                # Match the paper engine's own input precision/range contract.
                if close < Decimal("0.00000001") or close > Decimal("1000000000000"):
                    raise ValueError("Price is outside paper engine limits")
                if close.as_tuple().exponent < -12:
                    raise ValueError("Price has too many decimal places")
            except ValueError as exc:
                raise ValueError(f"Invalid timestamp or close on row {row_number}") from exc
            if timestamp > now + timedelta(seconds=5):
                raise ValueError(f"Future observation on row {row_number}")
            if rows and timestamp <= rows[-1][0]:
                raise ValueError(f"Timestamps must be strictly increasing (row {row_number})")
            rows.append((timestamp, close))
        if len(rows) < 2:
            raise ValueError("At least two chronological historical observations are required")
        return rows
    except csv.Error as exc:
        raise ValueError("Invalid CSV formatting") from exc


def run_backtest(csv_text: str, settings: FinanceSettings | None = None) -> dict:
    """Run chronological replay without sharing state with the active paper book.

    Every signal only sees the current observation and its predecessors; no
    future observations are passed to the engine. Simulating a fill at that
    same observation's adjusted close is optimistic when execution is delayed.
    """
    observations = parse_csv(csv_text)
    config = settings or FinanceSettings()
    with tempfile.TemporaryDirectory(prefix="jarvis-backtest-") as directory:
        engine = FinanceEngine(Path(directory) / "history.db", config)
        starting = engine.start()
        initial = Decimal(starting["equity"])
        max_equity = initial
        max_drawdown = Decimal(0)
        equity_curve = []
        with localcontext() as ctx:
            ctx.prec = 50
            for index, (timestamp, close) in enumerate(observations):
                result = engine.tick(close, timestamp=timestamp, tick_id=f"backtest:{index}")
                status = result["status"]
                equity = Decimal(status["equity"])
                max_equity = max(max_equity, equity)
                drawdown = (max_equity - equity) / max_equity if max_equity > 0 else Decimal(0)
                max_drawdown = max(max_drawdown, drawdown)
                equity_curve.append({
                    "timestamp": timestamp.isoformat(),
                    "close": format(close, "f"),
                    "equity": status["equity"],
                    "action": result["action"],
                    "state": status["state"],
                })
            final = engine.status()
            trades = list(reversed(engine.history(limit=MAX_CSV_ROWS)["trades"]))
            final_equity = Decimal(final["equity"])
            return {
                "mode": "historical_paper_simulation",
                "symbol": config.symbol,
                "quote_currency": config.quote_currency,
                "initial_cash": starting["initial_cash"],
                "final_equity": final["equity"],
                "net_pnl": final["total_pnl"],
                "net_return_pct": format(
                    ((final_equity - initial) / initial * 100).quantize(Decimal("0.0001")), "f"
                ),
                "max_drawdown_pct": format(
                    (max_drawdown * 100).quantize(Decimal("0.0001")), "f"
                ),
                "total_trades": final["trades_count"],
                "total_fees": final["fee_total"],
                "ending_cash": final["cash"],
                "ending_quantity": final["quantity"],
                "ending_position_value": final["position_value"],
                "realized_pnl": final["realized_pnl"],
                "unrealized_pnl": final["unrealized_pnl"],
                "ending_state": final["state"],
                "halt_reason": final["halt_reason"],
                "observations": len(observations),
                "start_at": observations[0][0].isoformat(),
                "end_at": observations[-1][0].isoformat(),
                "settings": config.as_json(),
                "trades": trades,
                "equity_curve": equity_curve,
                "assumptions": [
                    "User-provided history; source, symbol, quote currency, intervals and completeness are not independently verified.",
                    "Only the current close and earlier closes are visible to the strategy. Fills at the same observed close adjusted by modeled slippage are optimistic in the presence of real execution latency.",
                    "Configured fees and slippage are modeled, but taxes/TDS, liquidity, partial fills, spread changes and exchange outages are not.",
                    "Any remaining position is marked to the last close, not forced to liquidate. Reported P&L is not realized cash.",
                    "The same paper engine risk limits and latched stop behavior apply; a halted replay does not automatically resume.",
                    "Historical performance does not imply future profits; no real funds were used.",
                ],
            }
