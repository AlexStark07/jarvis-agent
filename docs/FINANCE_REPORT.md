# JARVIS Finance — implementation and verification report

**Date:** 17 December 2026 (IST)  
**Repository:** AlexStark07/jarvis-agent  
**Starting point:** default `main`, commit `8de911207d4e0a632eda52b61bf3d456c59371e8`  
**Delivery:** separate feature branch and draft pull request; existing main and JARVIS task runtime preserved.  
**Release classification:** functional local **paper-trading MVP**, not a live-money trading system.

## Executive summary

JARVIS Finance is now a separately runnable local trading console with a deterministic autonomous simulation engine, read-only exchange-market data, a reproducible offline demo, SQLite portfolio/trade history, historical replay, independently enforced risk controls and an authenticated local dashboard. The optional AI analyst is deliberately non-executing. There are no private exchange calls, actual orders, deposit workflows or withdrawal workflows, and no exchange credentials were requested or handled.

The user's request to use their personal dot could not be fulfilled directly because no dot invocation interface was available; work was divided among three coding collaborators (engine, market/backtest/advisor, and UI), with integration and GitHub delivery handled independently. The repository was inspected through the GitHub connector and materialized locally for verification.

## Delivered modules

| Module | What works |
|---|---|
| `src/jarvis/finance/engine.py` | SQLite atomic transactions, immutable paper settings, validation, idempotent quote events, deterministic moving averages, simulated long-only buys/sells, fees/slippage, position and P&L accounting, exposure/order/daily-loss controls, stop/pause/rearm |
| `market.py` | Fixed public HTTPS CoinDCX endpoint, bounded response parsing, explicit demo mode, no private keys, reject stale/future/malformed data, never substitute synthetic quotes on live-feed failure |
| `backtest.py` | Strict chronological CSV parsing; isolated replay of the same engine and settings, equity curve, net P&L, drawdown and fill history |
| `service.py` and `__main__.py` | Local FastAPI app and CLI, serialized quote/control operations, background polling while running, dedicated quote-source ledgers, paused-on-restart behavior, API auth, loopback host/Origin restrictions, CSP/no-store headers |
| `static/` | Responsive browser console, token held in memory, state and portfolio metrics, observed-price chart, fee/risk details, audit history and explicit stop/rearm controls |
| `advisor.py` | Optional local Ollama read-only commentary on bounded paper-trading metrics; not part of the automated trading decision or execution path |
| `tests/test_finance*.py` | Focused automated verification, independent of the existing JARVIS worker, Docker and cloud APIs |
| `examples/finance_prices.csv` | Synthetic reproducible development fixture (not actual historical prices) |
| `docs/FINANCE.md` | Windows startup, public data, simulation, backtesting, optional local AI, security model and future real-money prerequisites |

## Verification

- Unit and integration test discovery via `PYTHONPATH=src python -m unittest discover -s tests -p 'test_finance*.py' -v`: **37 of 37 tests passed**.
- Running CLI smoke test: launched real Uvicorn server on loopback, obtained dashboard/scripts/styles, verified token rejection, started background polling, observed autonomous scheduled tick, generated three simulated fills using additional demo observations, latched emergency stop, rejected unauthorized restart, and rearmed back to paused. **PASS**.
- Python `compileall` and Node `--check` for dashboard JavaScript: **PASS**.
- UI logic: DOM fixture with actual API schema covered invalid/valid token, in-memory token behavior, risk values, chart, tick/start/stop, cancel/confirm rearm and disconnect. **PASS**, not a full-browser visual test.
- Built Python wheel with `pip wheel --no-deps --no-build-isolation`; verified all three dashboard assets included. **PASS**. This does not certify a Windows installation on the user's machine.
- Existing JARVIS full regression suite: **not run**; the environment lacked pytest, LangGraph, Docker and OpenAI dependencies. No existing application code was modified, other than package-data metadata and documentation/ignore additions.
- CoinDCX public ticker: official documentation checked; HTTP responses tested with mocks. Real exchange network call and actual live price delivery were **not verified** in the restricted execution environment.
- Ollama local model: tested with mock transport only; actual on-device local model availability and inference were **not verified**.
- Browser visual rendering: **not verified**; the environment's Chromium executable was unavailable. Static assets and DOM logic were verified.

## Example backtest (synthetic, no money involved)

`python -m jarvis.finance backtest examples/finance_prices.csv` with default simulated settings, 24 synthetic samples:

| Measure | Result |
|---|---:|
| Initial virtual cash | ₹10,000.00 |
| Final marked equity | ₹9,946.59 |
| Net simulated P&L | −₹53.41 |
| Net return | −0.5341% |
| Modeled maximum drawdown | 0.6443% |
| Simulated fills | 5 |
| Modeled fees | ₹9.89 |

A synthetic losing replay is included honestly as a plumbing/logic check, not as performance evidence. There is no profit guarantee. Same-close simulated fills assume immediate execution; exchange order book depth, latency, partial fills, TDS, tax and actual fees are not modeled. Open positions are marked, not automatically liquidated at the end.

## Security decisions

- No real-money APIs, withdrawal endpoints, signing code or exchange secrets in this release.
- Only public allowlisted market-data URL with TLS, bounded HTTP read, no redirects, no environment proxy, and validated timestamps.
- Service listens on 127.0.0.1; required random operator token, strict Host/Origin validation, no CORS, no secret in storage/logging, CSP and anti-framing.
- No LLM has access to controls, filesystem/terminal tools or secrets; optional Ollama advisor must be local-only and never influences fills. Verify Ollama cloud disabled independently before use.
- Standalone process and database, not registered as a generic supervisor tool; do not treat same-user process separation as a credential-security boundary. The preexisting general JARVIS Docker-socket access remains a separate risk if real credentials were ever introduced.
- Risk rules use virtual funds only. Daily loss conditions latch the engine at the next accepted observation; a price gap or data outage means losses may exceed a threshold. Stops do not forcibly sell positions. Entry exposure caps do not continuously rebalance appreciating positions, and the daily order/notional caps also restrict exits. These are unacceptable as sole real-money risk controls.
- Daily windows are UTC, not Indian local midnight. The service pauses on restart intentionally. Use one service per database; backtesting is isolated from running paper ledgers.

## Remaining for live-money phase (not authorized or implemented here)

1. Select and verify a suitable exchange, account eligibility, fees, API security/permissions and current Indian regulatory/tax obligations.
2. Obtain independently reviewed secret storage in a restricted service account or VM, egress rules, IP allowlisting, trade-only API keys, and explicit operator-defined capital/loss budgets. Never grant withdrawal permission to the agent.
3. Validate sandbox/testnet protocol, authenticated order lifecycle, timestamp/nonce handling, idempotency, precision, partial fills, duplicate/unknown execution recovery, portfolio reconciliation, exit management and safe kill procedures.
4. Demonstrate a credible after-cost, out-of-sample strategy and complete extensive paper testing. A good automated software system can still be an unprofitable trading strategy.
5. Obtain explicit live activation approval and conduct supervised low-stakes trials before unattended real-money execution. Bank deposits and withdrawals remain manual.

**Recommendation:** run the default demo locally first, then public-market paper mode after installation. Do not deposit money for this MVP. Follow the [quickstart](FINANCE.md). Do not expose the dashboard publicly.
