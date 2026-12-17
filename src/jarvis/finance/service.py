"""Standalone paper-trading service. No private exchange APIs or AI tools."""
from __future__ import annotations

import hmac
import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .engine import FinanceEngine, FinanceSettings
from .market import CoinDCXMarket, DemoMarket

STATIC = Path(__file__).parent / "static"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class FinanceService:
    """Serializes updates so the scheduler and manual controls cannot race."""

    def __init__(self, engine: FinanceEngine, market: Any, source: str, poll_seconds: int = 15):
        if not 5 <= poll_seconds <= 3600:
            raise ValueError("poll_seconds must be in [5, 3600]")
        if source not in {"demo", "coindcx"}:
            raise ValueError("unsupported market source")
        self.engine, self.market, self.source = engine, market, source
        self.poll_seconds = poll_seconds
        self._lock = threading.RLock()
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None
        self._error: str | None = None
        self._last_success: str | None = None

    def status(self) -> dict:
        with self._lock:
            return {**self.engine.status(), "source": self.source, "service_error": self._error,
                    "last_success": self._last_success, "poll_seconds": self.poll_seconds,
                    "live_execution": False, "withdrawals": False}

    def step(self) -> dict:
        # Serialize the fetch and submission with the controls, which wait at most
        # for the bounded quote request. Never submit a stale quote after a stop.
        with self._lock:
            try:
                quote = self.market.fetch()
                if quote.symbol != self.engine.status()["symbol"]:
                    raise ValueError("quote symbol mismatch")
                if quote.source != self.source or quote.timestamp.tzinfo is None or quote.timestamp.utcoffset() is None:
                    raise ValueError("quote source or timezone mismatch")
                ts = quote.timestamp.astimezone(timezone.utc)
                age = (datetime.now(timezone.utc) - ts).total_seconds()
                if not -5 <= age <= 60:
                    raise ValueError("stale or future quote")
                result = self.engine.tick(quote.price, timestamp=ts, tick_id=f"{quote.source}:{quote.symbol}:{ts.isoformat()}")
                self._error = None
                self._last_success = datetime.now(timezone.utc).isoformat()
                return {**result, "status": self.status()}
            except Exception as exc:
                # No exception messages with HTTP details or secrets reach the UI.
                self._error = f"Quote or engine rejected update ({type(exc).__name__}). Check the paper ledger before retrying; real orders are unavailable."
                raise RuntimeError(self._error) from exc

    def control(self, command: str) -> dict:
        with self._lock:
            if command == "start":
                self.engine.start()
            elif command == "pause":
                self.engine.pause()
            elif command == "stop":
                self.engine.stop()
            elif command == "rearm":
                self.engine.rearm()
            else:
                raise ValueError("invalid control")
            return self.status()

    def history(self, limit: int = 50) -> dict:
        with self._lock:
            return self.engine.history(limit=limit)

    def _loop(self):
        while not self._shutdown.wait(self.poll_seconds):
            with self._lock:
                if self._shutdown.is_set() or not self.engine.status()["running"]:
                    continue
                try:
                    self.step()
                except Exception:
                    # Explicit failure: do not invent replacement data. Retry next interval.
                    continue

    def open(self):
        # A process restart never silently restarts unattended trading.
        if self.engine.status()["running"]:
            self.engine.pause()
        self._shutdown.clear()
        self._thread = threading.Thread(target=self._loop, name="finance-paper-poller", daemon=True)
        self._thread.start()

    def close(self):
        self._shutdown.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        if self.engine.status()["running"]:
            self.control("pause")


def create_app(service: FinanceService, token: str) -> FastAPI:
    """Local UI/API. Required operator token; anonymous requests cannot read state or mutate it."""
    if len(token) < 24 or not token.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("FINANCE_API_TOKEN must be at least 24 printable non-space ASCII characters")

    @asynccontextmanager
    async def lifespan(_app):
        service.open()
        try:
            yield
        finally:
            service.close()

    app = FastAPI(title="JARVIS Finance (paper only)", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.url.hostname
        if host not in LOOPBACK_HOSTS:
            return JSONResponse({"detail": "Host not allowed"}, status_code=403)
        origin = request.headers.get("origin")
        if origin:
            try:
                parsed = urlsplit(origin)
                if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
                    raise ValueError("cross-origin")
            except ValueError:
                return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
        return response

    def authorize(request: Request):
        candidate = request.headers.get("authorization", "")
        if not candidate.isascii() or not hmac.compare_digest(candidate, token):
            raise HTTPException(403, "Operator token required")

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(STATIC / "index.html")

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "paper"}

    @app.get("/api/status", dependencies=[Depends(authorize)])
    def status():
        return service.status()

    @app.get("/api/history", dependencies=[Depends(authorize)])
    def history():
        return service.history()

    @app.post("/api/tick", dependencies=[Depends(authorize)])
    def tick():
        try:
            return service.step()
        except RuntimeError:
            raise HTTPException(503, service.status()["service_error"])

    def control(command: str):
        try:
            return service.control(command)
        except (ValueError, RuntimeError):
            raise HTTPException(409, "Control rejected in current state")

    @app.post("/api/start", dependencies=[Depends(authorize)])
    def start():
        return control("start")

    @app.post("/api/pause", dependencies=[Depends(authorize)])
    def pause():
        return control("pause")

    @app.post("/api/stop", dependencies=[Depends(authorize)])
    def stop():
        return control("stop")

    @app.post("/api/rearm", dependencies=[Depends(authorize)])
    def rearm():
        return control("rearm")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def build_service(db_path: str, source: str, poll_seconds: int = 15, settings: FinanceSettings | None = None) -> FinanceService:
    if source not in {"demo", "coindcx"}:
        raise ValueError("unsupported market source")
    if db_path in (":memory:", ""):
        raise ValueError("durable database path required")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    # Do not let a synthetic price series pollute a real-market paper book.
    with closing(sqlite3.connect(db_path, timeout=10)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS finance_source (id INTEGER PRIMARY KEY CHECK(id=1), source TEXT NOT NULL)")
        row = conn.execute("SELECT source FROM finance_source WHERE id=1").fetchone()
        if row is not None and row[0] != source:
            raise ValueError("Database belongs to another quote source; choose a new --db")
        conn.execute("INSERT OR IGNORE INTO finance_source VALUES (1, ?)", (source,))
    engine = FinanceEngine(db_path, settings=settings)
    market = DemoMarket(symbol=engine.status()["symbol"]) if source == "demo" else CoinDCXMarket(symbol=engine.status()["symbol"])
    return FinanceService(engine, market, source, poll_seconds)
