"""Deterministic, durable paper trading. No credentials or exchange writes.

One spot symbol, one long-only position, a moving average demonstration
strategy and a SQLite transaction for every market observation. This module
deliberately cannot place real-money orders.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, ROUND_DOWN, ROUND_UP, localcontext
from pathlib import Path
from typing import Iterator

ZERO = Decimal("0")
ONE = Decimal("1")
PRECISION = Decimal("0.00000001")
MAX_NUMBER = Decimal("1000000000000")


def _number(value, name: str, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite decimal")
    try:
        result = Decimal(str(value))
    except (DecimalException, ValueError, TypeError) as exc:
        raise ValueError(f"{name} must be a finite decimal") from exc
    if (
        not result.is_finite()
        or abs(result) > MAX_NUMBER
        or len(result.as_tuple().digits) > 40
        or result.as_tuple().exponent < -12
        or (positive and result <= ZERO)
    ):
        raise ValueError(f"{name} must be a bounded finite decimal")
    return result


def _money(value: Decimal, rounding=ROUND_DOWN) -> Decimal:
    return value.quantize(PRECISION, rounding=rounding)


def _fmt(value: Decimal) -> str:
    return format(value, "f")


def _stamp(value=None) -> str:
    """Return a canonical, sortable UTC timestamp. Never guess a timezone."""
    try:
        if value is None:
            parsed = datetime.now(timezone.utc)
        elif isinstance(value, datetime):
            parsed = value
        elif isinstance(value, (float, int, Decimal)) and not isinstance(value, bool):
            if not math.isfinite(float(value)):
                raise ValueError("timestamp must be finite")
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            raise ValueError("timestamp must be an ISO UTC timestamp or epoch seconds")
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        parsed = parsed.astimezone(timezone.utc)
        # Future-dated observations can jump the daily risk window.
        if (parsed - datetime.now(timezone.utc)).total_seconds() > 300:
            raise ValueError("timestamp is too far in the future")
        return parsed.isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise ValueError("invalid timestamp: use a timezone-aware ISO date or Unix seconds") from exc


@dataclass(frozen=True)
class FinanceSettings:
    symbol: str = "BTCINR"
    quote_currency: str = "INR"
    initial_cash: Decimal | str = Decimal("10000")
    short_window: int = 3
    long_window: int = 5
    order_fraction: Decimal | str = Decimal("0.10")
    max_exposure: Decimal | str = Decimal("0.25")
    max_daily_loss: Decimal | str = Decimal("0.03")
    fee_rate: Decimal | str = Decimal("0.002")
    slippage_rate: Decimal | str = Decimal("0.001")
    max_order_notional: Decimal | str = Decimal("1000")
    max_orders_per_day: int = 12

    def __post_init__(self):
        if not isinstance(self.symbol, str) or not re.fullmatch(r"[A-Z0-9_-]{2,32}", self.symbol):
            raise ValueError("symbol must be an uppercase spot symbol")
        if not isinstance(self.quote_currency, str) or not re.fullmatch(r"[A-Z0-9]{2,12}", self.quote_currency):
            raise ValueError("invalid quote currency")
        if not self.symbol.endswith(self.quote_currency):
            raise ValueError("symbol must end with its quote currency")
        if (
            type(self.short_window) is not int
            or type(self.long_window) is not int
            or not 2 <= self.short_window < self.long_window <= 1000
        ):
            raise ValueError("strategy requires 2 <= short_window < long_window <= 1000")
        if type(self.max_orders_per_day) is not int or not 1 <= self.max_orders_per_day <= 1000:
            raise ValueError("max_orders_per_day must be an integer from 1 to 1000")
        for key in (
            "initial_cash", "order_fraction", "max_exposure", "max_daily_loss",
            "fee_rate", "slippage_rate", "max_order_notional",
        ):
            value = _number(getattr(self, key), key)
            object.__setattr__(self, key, value)
        if self.initial_cash < PRECISION or self.max_order_notional < PRECISION:
            raise ValueError("initial cash and order cap must be positive")
        for key in ("order_fraction", "max_exposure", "max_daily_loss"):
            if not ZERO < getattr(self, key) <= ONE:
                raise ValueError(f"{key} must be between 0 and 1")
        for key in ("fee_rate", "slippage_rate"):
            if not ZERO <= getattr(self, key) <= Decimal("0.1"):
                raise ValueError(f"{key} must be between 0 and 0.1")

    def as_json(self) -> dict:
        return {
            key: _fmt(value) if isinstance(value, Decimal) else value
            for key, value in asdict(self).items()
        }


class FinanceEngine:
    """Persisted paper portfolio, risk limits and operator controls.

    A fresh book starts paused. STOP/HALTED cannot be silently rearmed.
    Historical observations are permitted to support deterministic replay, but
    timestamps cannot go backwards. Live data callers must additionally apply
    source freshness checks before forwarding quotes.
    """

    def __init__(self, db_path: str | Path, settings: FinanceSettings | None = None):
        self.db_path = str(db_path)
        if self.db_path in (":memory:", ""):
            raise ValueError("paper engine requires a durable database path")
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.settings = settings or FinanceSettings()
        self._init_db(settings)

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self, requested_settings: FinanceSettings | None):
        # DDL and initial state use one explicit SQLite transaction.
        with self._connection(write=True) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS finance_book (
                id INTEGER PRIMARY KEY CHECK (id=1),
                config TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('paused','running','halted','stopped')),
                halt_reason TEXT,
                cash TEXT NOT NULL, quantity TEXT NOT NULL,
                basis TEXT NOT NULL, realized TEXT NOT NULL, fees TEXT NOT NULL,
                price TEXT, last_tick_at TEXT, day TEXT, day_start_equity TEXT
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS finance_ticks (
                tick_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL UNIQUE,
                price TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS finance_trades (
                trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                tick_id TEXT NOT NULL UNIQUE, timestamp TEXT NOT NULL,
                side TEXT NOT NULL CHECK (side IN ('buy','sell')),
                quantity TEXT NOT NULL, price TEXT NOT NULL,
                notional TEXT NOT NULL, fee TEXT NOT NULL, realized_pnl TEXT NOT NULL
            )""")
            row = conn.execute("SELECT config FROM finance_book WHERE id=1").fetchone()
            if row is None:
                conn.execute(
                    """INSERT INTO finance_book
                       (id,config,state,cash,quantity,basis,realized,fees)
                       VALUES(1,?,'paused',?,'0','0','0','0')""",
                    (json.dumps(self.settings.as_json(), sort_keys=True),
                     _fmt(self.settings.initial_cash)),
                )
            else:
                stored = FinanceSettings(**json.loads(row["config"]))
                if requested_settings is not None and stored != requested_settings:
                    raise ValueError("settings differ from this existing paper book")
                self.settings = stored

    def _book(self, conn) -> dict:
        return dict(conn.execute("SELECT * FROM finance_book WHERE id=1").fetchone())

    def _values(self, book: dict, price: Decimal | None = None) -> dict:
        cash, qty, basis = (Decimal(book[key]) for key in ("cash", "quantity", "basis"))
        mark = price if price is not None else (
            Decimal(book["price"]) if book["price"] is not None else ZERO
        )
        exposure = _money(qty * mark)
        equity = cash + exposure
        return {
            "cash": cash, "quantity": qty, "basis": basis, "position_value": exposure,
            "equity": equity, "unrealized_pnl": exposure - basis if qty else ZERO,
            "realized_pnl": Decimal(book["realized"]), "fee_total": Decimal(book["fees"]),
            "total_pnl": equity - self.settings.initial_cash,
            "daily_pnl": equity - Decimal(book["day_start_equity"])
            if book["day_start_equity"] is not None else ZERO,
        }

    def _status(self, conn) -> dict:
        book = self._book(conn)
        values = self._values(book)
        trades_count = conn.execute("SELECT COUNT(*) FROM finance_trades").fetchone()[0]
        day_orders = conn.execute(
            "SELECT COUNT(*) FROM finance_trades WHERE substr(timestamp,1,10)=?",
            (book["day"],),
        ).fetchone()[0]
        result = {
            key: _fmt(value) for key, value in values.items() if key != "basis"
        }
        result.update({
            "mode": "paper",
            "state": book["state"],
            "running": book["state"] == "running",
            "halt_reason": book["halt_reason"],
            "symbol": self.settings.symbol,
            "quote_currency": self.settings.quote_currency,
            "initial_cash": _fmt(self.settings.initial_cash),
            "price": book["price"],
            "last_tick_at": book["last_tick_at"],
            "day": book["day"],
            "day_start_equity": book["day_start_equity"],
            "trades_count": trades_count,
            "orders_today": day_orders,
            "limits": self.settings.as_json(),
            "strategy": "moving_average_long_only",
        })
        return result

    def status(self) -> dict:
        with self._connection() as conn, localcontext() as ctx:
            ctx.prec = 50
            return self._status(conn)

    def _control(self, action: str) -> dict:
        with self._connection(write=True) as conn, localcontext() as ctx:
            ctx.prec = 50
            book = self._book(conn)
            current = book["state"]
            if action == "start":
                if current in ("halted", "stopped"):
                    raise ValueError("paper book is latched; use explicit rearm() while stopped")
                target, reason = "running", None
            elif action == "pause":
                if current in ("halted", "stopped"):
                    return self._status(conn)
                target, reason = "paused", None
            elif action == "stop":
                target, reason = "stopped", "operator_stop"
            elif action == "rearm":
                if current not in ("halted", "stopped"):
                    raise ValueError("only a halted or stopped book can be rearmed")
                # A loss limit is not erased by acknowledgment. The same
                # trading day can remain blocked until the next observation.
                target, reason = "paused", None
            else:
                raise ValueError("invalid control")
            conn.execute("UPDATE finance_book SET state=?, halt_reason=? WHERE id=1", (target, reason))
            return self._status(conn)

    def start(self) -> dict:
        return self._control("start")

    def pause(self) -> dict:
        return self._control("pause")

    def stop(self) -> dict:
        return self._control("stop")

    def kill(self) -> dict:
        return self.stop()

    def rearm(self) -> dict:
        """Explicit local operator acknowledgment. Does not erase loss history."""
        return self._control("rearm")

    def history(self, limit: int = 50) -> dict:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("history limit must be an integer between 1 and 1000")
        with self._connection() as conn:
            ticks = conn.execute(
                "SELECT * FROM finance_ticks ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            trades = conn.execute(
                "SELECT * FROM finance_trades ORDER BY trade_id DESC LIMIT ?", (limit,)
            ).fetchall()
            return {"ticks": [dict(row) for row in ticks], "trades": [dict(row) for row in trades]}

    def _signal(self, conn, mark: Decimal, quantity: Decimal) -> tuple[str, str]:
        rows = conn.execute(
            "SELECT price FROM finance_ticks ORDER BY timestamp DESC LIMIT ?",
            (self.settings.long_window - 1,),
        ).fetchall()
        marks = [mark, *(Decimal(row["price"]) for row in rows)]
        if len(marks) < self.settings.long_window:
            return "hold", "warming_up"
        short = sum(marks[: self.settings.short_window], ZERO) / self.settings.short_window
        long = sum(marks, ZERO) / self.settings.long_window
        if short > long and quantity == ZERO:
            return "buy", "short_average_above_long"
        if short < long and quantity > ZERO:
            return "sell", "short_average_below_long"
        return "hold", "no_entry_or_exit"

    def _daily_halt(self, book: dict, price: Decimal) -> bool:
        base = Decimal(book["day_start_equity"])
        equity = self._values(book, price)["equity"]
        return base <= ZERO or equity <= base * (ONE - self.settings.max_daily_loss)

    def _persist_book(self, conn, book):
        keys = (
            "state", "halt_reason", "cash", "quantity", "basis", "realized",
            "fees", "price", "last_tick_at", "day", "day_start_equity",
        )
        conn.execute(
            "UPDATE finance_book SET " + ",".join(f"{key}=?" for key in keys) + " WHERE id=1",
            tuple(book[key] for key in keys),
        )

    def _order(self, conn, book, side, mark, stamp, tick_id) -> tuple[str, str]:
        settings = self.settings
        values = self._values(book, mark)
        cash = values["cash"]
        quantity = values["quantity"]
        basis = values["basis"]
        equity = values["equity"]
        if side == "buy":
            # Cap quote notional by capital, exposure, maximum order size, and
            # cash available including estimated fees. With slippage, using
            # executed notional is conservative relative to marked exposure.
            budget = min(
                equity * settings.order_fraction,
                equity * settings.max_exposure - values["position_value"],
                settings.max_order_notional,
                cash / (ONE + settings.fee_rate),
            )
            execution_price = mark * (ONE + settings.slippage_rate)
            if budget <= ZERO:
                return "hold", "capital_or_exposure_limit"
            lot = _money(budget / execution_price)
            if lot <= ZERO:
                return "hold", "quantity_below_precision"
            notional = _money(lot * execution_price, ROUND_UP)
            fee = _money(notional * settings.fee_rate, ROUND_UP)
            new_cash = cash - notional - fee
            new_qty = quantity + lot
            new_basis = basis + notional + fee
            realized = ZERO
            # Rounding must never permit an extra unit of cash or exposure.
            equity_after = new_cash + _money(new_qty * mark)
            if (
                new_cash < ZERO
                or notional > settings.max_order_notional
                or _money(new_qty * mark) > equity_after * settings.max_exposure
                or equity_after <= Decimal(book["day_start_equity"]) * (ONE - settings.max_daily_loss)
            ):
                return "hold", "risk_limit_after_costs"
        else:
            execution_price = mark * (ONE - settings.slippage_rate)
            # Exit legs obey the same order notional cap. Very large positions
            # may need multiple observations to exit; the remaining basis is
            # retained proportionally.
            lot = min(quantity, _money(settings.max_order_notional / execution_price))
            if lot <= ZERO:
                return "hold", "quantity_below_precision"
            notional = _money(lot * execution_price)
            fee = _money(notional * settings.fee_rate, ROUND_UP)
            if fee > notional:
                return "hold", "proceeds_below_fee_precision"
            released_basis = basis if lot == quantity else _money(basis * lot / quantity)
            realized = notional - fee - released_basis
            new_cash, new_qty, new_basis = cash + notional - fee, quantity - lot, basis - released_basis

        conn.execute(
            """INSERT INTO finance_trades
               (tick_id,timestamp,side,quantity,price,notional,fee,realized_pnl)
               VALUES(?,?,?,?,?,?,?,?)""",
            (tick_id, stamp, side, _fmt(lot), _fmt(execution_price), _fmt(notional),
             _fmt(fee), _fmt(realized)),
        )
        book.update({
            "cash": _fmt(new_cash), "quantity": _fmt(new_qty), "basis": _fmt(new_basis),
            "realized": _fmt(values["realized_pnl"] + realized),
            "fees": _fmt(values["fee_total"] + fee),
        })
        return side, "simulated_fill"

    def tick(self, price, timestamp=None, tick_id: str | None = None) -> dict:
        mark = _number(price, "price", positive=True)
        if mark < PRECISION:
            raise ValueError("price is below supported paper precision")
        stamp = _stamp(timestamp)
        if tick_id is None:
            tick_id = stamp
        if not isinstance(tick_id, str) or not tick_id.strip() or len(tick_id) > 128:
            raise ValueError("tick_id must be a nonempty string of at most 128 characters")
        with self._connection(write=True) as conn, localcontext() as ctx:
            ctx.prec = 50
            duplicate = conn.execute(
                "SELECT * FROM finance_ticks WHERE tick_id=?", (tick_id,)
            ).fetchone()
            if duplicate is not None:
                # With omitted timestamp, the ID is sufficient for retries.
                if Decimal(duplicate["price"]) != mark or (
                    timestamp is not None and duplicate["timestamp"] != stamp
                ):
                    raise ValueError("tick_id already used for different market data")
                return {
                    "duplicate": True, "tick_id": tick_id,
                    "action": duplicate["action"], "reason": duplicate["reason"],
                    "status": self._status(conn),
                }
            book = self._book(conn)
            if book["last_tick_at"] is not None and stamp <= book["last_tick_at"]:
                raise ValueError("market observation must be strictly newer than previous tick")

            day = stamp[:10]
            if book["day"] != day:
                # Mark the day's opening balance at the prior observed price.
                # This ensures loss on an overnight gap is counted, rather
                # than disappearing from daily P&L.
                book["day"] = day
                book["day_start_equity"] = _fmt(self._values(book)["equity"])
            book["price"], book["last_tick_at"] = _fmt(mark), stamp
            action, reason = "hold", book["state"]
            if book["state"] == "running":
                if self._daily_halt(book, mark):
                    book.update(state="halted", halt_reason="daily_loss_limit")
                    reason = "daily_loss_limit"
                else:
                    side, reason = self._signal(conn, mark, Decimal(book["quantity"]))
                    count = conn.execute(
                        "SELECT COUNT(*) FROM finance_trades WHERE substr(timestamp,1,10)=?",
                        (day,),
                    ).fetchone()[0]
                    if side != "hold":
                        if count >= self.settings.max_orders_per_day:
                            reason = "daily_order_limit"
                        else:
                            action, reason = self._order(conn, book, side, mark, stamp, tick_id)
                            if self._daily_halt(book, mark):
                                book.update(state="halted", halt_reason="daily_loss_limit")
            conn.execute(
                "INSERT INTO finance_ticks VALUES(?,?,?,?,?)",
                (tick_id, stamp, _fmt(mark), action, reason),
            )
            self._persist_book(conn, book)
            return {
                "duplicate": False, "tick_id": tick_id, "action": action,
                "reason": reason, "status": self._status(conn),
            }
