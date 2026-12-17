# JARVIS Finance — local paper-trading console

This is an independent local service in the existing JARVIS repository. It exercises autonomous spot trading on **virtual money only**. It never signs private exchange requests, places real orders, deposits, withdraws, or requests an exchange key. No claim is made about profitability. The original JARVIS task system and its database are unchanged.

## Run on Windows (PowerShell)

From the repository root, use a separate virtual environment (Python 3.11+):

```powershell
py -3 -m venv .finance-venv
.\.finance-venv\Scripts\Activate.ps1
python -m pip install 'fastapi>=0.100,<1' 'uvicorn>=0.23,<1' 'httpx>=0.24,<1'
$env:PYTHONPATH = 'src'
$env:FINANCE_API_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:FINANCE_API_TOKEN | Set-Clipboard
python -m jarvis.finance serve --source demo
```

Open <http://127.0.0.1:8765> in your browser and paste the local operator token (not an exchange API key). Clear the clipboard after connecting (`Set-Clipboard -Value ''` in a second PowerShell window if needed). Do not put the token in a repository, prompt, screenshots, or shared logs. The token is kept in the dashboard's page memory, and a browser refresh requires reconnecting. No token is written to the ledger by this service.

For macOS/Linux, use `python3 -m venv .finance-venv`, `source .finance-venv/bin/activate`, then the same pip install and `export PYTHONPATH=src`; set `FINANCE_API_TOKEN` with `export FINANCE_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"` and copy it privately from your own terminal. The service binds only to 127.0.0.1; do not expose it using a tunnel, reverse proxy, public server or port forwarding.

### What you see

- **Demo** uses a clearly labeled, synthetic deterministic price sequence (not market prices). The engine starts paused. Connect, then click **Start** to run the scheduler. Tick now reads a quote without waiting for the next interval. A tick while paused/stopped can update the last observed mark but cannot trade.
- **CoinDCX public** uses real public prices with a virtual book; no exchange account or key is necessary. Run a distinct server/book (stop the first server or use a separate port):

```powershell
python -m jarvis.finance serve --source coindcx --port 8765
```

Public data requires outbound HTTPS to the documented [CoinDCX ticker endpoint](https://docs.coindcx.com/). API access and freshness depend on the exchange/network; failures are displayed and no synthetic fallback is used. The quote is an indicative last price, not an executable bid/ask or fill. The data path rejects stale, future, malformed, duplicated market entries and unsupported symbols. Default market is BTCINR. For a new paper ledger choose optional `--symbol ETHINR` or `--symbol SOLINR`, `--initial-cash 5000`, and a distinct `--db data/my-paper.db`. Source and settings cannot be silently changed in the same book. Poll interval defaults to 15 seconds (`--poll-seconds 5` through `3600`).

- **Pause** prevents simulated fills. **Emergency stop** latches the book, without liquidating a virtual position. Rearm acknowledges a stopped/halted state but leaves it paused and does not erase losses. Start is a separate deliberate action. The same-day loss cap can still stop it again. Restart pauses an active ledger; restart never automatically resumes trading. Keep only one service per ledger.

## What runs where

```
Local dashboard (operator token)
      -> standalone FastAPI service, loopback only
          -> read-only, public market adapter OR explicit demo feed
          -> deterministic moving-average signal
          -> independent paper risk checks
          -> atomic paper ledger (separate SQLite file)
          -> virtual trades / event history
```

The trading service does not use LLMs, the existing Docker socket, arbitrary agent tools, a shell, or exchange secrets. It is intentionally not registered as an executable money-moving tool for the general JARVIS supervisor. For future real trading, a separate restricted Windows user or dedicated VM is necessary: a process on the same OS user or a general agent with Docker/host access is not a strong security boundary.

## Demo strategy and paper risk rules

Default configuration: virtual ₹10,000 book, 3/5 observation moving averages, long-only, no leverage, 10% order sizing (maximum ₹1,000 notional), 25% exposure cap on entry, 3% daily mark-to-market loss halt, maximum 12 fills per UTC calendar day, 0.2% modeled fee and 0.1% modeled slippage per fill. These are illustrative simulation parameters, not recommendations and not actual exchange fees.

The signal uses only received observations. Trades are simulated at the observed price adjusted for slippage, with estimated fees. Cash cannot go negative. Ledger writes and duplicate IDs are transactional. Risk halts prevent further fills; they do not force exit and cannot guarantee a drawdown bound during a price gap. A marked position may appreciate above the entry exposure cap, and order limits also restrict exits. A fiat balance or realized paper profit is **not** money withdrawable to a bank or crypto wallet.

## Backtest historical prices

CSV must have `timestamp,close` columns (extra columns allowed), strictly increasing timezone-aware UTC timestamps (ISO-8601 or epoch milliseconds), positive bounded prices, and at most 1,000 observations / 512 Ki characters. Example file is synthetic for demonstration, not historical data:

```powershell
python -m jarvis.finance backtest examples/finance_prices.csv
```

Output is JSON with equity curve, end state, fees, drawdown, fills, and assumptions. It reuses the paper engine and a temporary ledger. Same-close simulated fills are optimistic; actual trading involves spread, liquidity, execution latency, rejected orders, partial fills and taxes. Do not interpret a favorable backtest as evidence of future income. India VDA taxes/TDS are not simulated; consult relevant tax rules and an adviser before real trading.

## Optional local AI analyst (read-only)

You may ask an installed local Ollama model to explain the paper ledger separately from the automated trading engine. This sends a bounded, whitelisted snapshot to the local Ollama listener, not API secrets or a prompt containing untrusted news. The model has no tools and cannot submit orders, change the ledger or control the engine. Its text may be wrong; it is not financial advice.

Before using it, follow [Ollama's local-only configuration](https://github.com/ollama/ollama/blob/main/docs/faq.mdx#how-do-i-disable-ollamas-cloud-features): disable cloud features (`OLLAMA_NO_CLOUD=1` in the server environment), restart Ollama, and verify its log reports cloud disabled. Install a supported local model separately. The client restricts the destination to `127.0.0.1`, but cannot independently verify the Ollama server's cloud configuration.

```powershell
python -m jarvis.finance advice --db data/finance-demo.db --model gemma3:1b --ack-local-only
```

This is optional. The trading scheduler continues to use deterministic tested rules even if the model fails, is unavailable, or returns misleading output.

## Verification

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -p 'test_finance*.py' -v
```

The main JARVIS project's existing regression suite requires its additional dependencies (`pip install -e '.[dev]'` and `pytest tests/ -v`). Do not run the general JARVIS Docker/LLM setup with real exchange credentials. The finance service does not need those dependencies to function.

## Real-money activation: deliberately unavailable

No credentials or real financial transactions are involved in this release. The next phase requires explicit exchange selection and jurisdiction/KYC verification, supervised sandbox/testnet trials, independent security review, per-order and cumulative risk budgets, account reconciliation, a safe unknown-order/timeout recovery policy, static-IP allowlisting, OS-vault secret loading in an isolated signing process, and explicit operator authorization. Never grant withdrawal permission to an AI agent; keep deposits/withdrawals under independent human control. Full automation does not ensure profits.

References: [CoinDCX Public API](https://docs.coindcx.com/), [CoinDCX API security update](https://coindcx.com/blog/announcements/mandatory-security-update-for-coindcx-api-traders), [Kraken permissions guidance](https://support.kraken.com/gb/articles/withdrawal-addresses-api-permission), [India Income Tax Department VDA taxation](https://www.incometaxindia.gov.in/documents/20117/42998/Taxation-of-Virtual-Digital-Asset-VDA_2026-01-06_06-43-57_cfe04a_en.pdf/153706c8-7b5c-77d4-fc56-624c50ece1b0?t=1774007412959&version=1.0).
