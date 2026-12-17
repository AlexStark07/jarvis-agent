"""Run the local finance dashboard or backtest a historical CSV."""
import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="JARVIS Finance — paper trading only")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Start the authenticated loopback dashboard")
    serve.add_argument("--source", choices=("demo", "coindcx"), default="demo")
    serve.add_argument("--db", default=None, help="Separate SQLite path (default data/finance-<source>.db)")
    serve.add_argument("--symbol", choices=("BTCINR", "ETHINR", "SOLINR"), default=None, help="New book symbol (default BTCINR)")
    serve.add_argument("--initial-cash", default=None, help="New book virtual INR capital (default 10000)")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--poll-seconds", type=int, default=15)
    back = sub.add_parser("backtest", help="Backtest UTC timestamp,close CSV without live orders")
    back.add_argument("csv", type=Path)
    advice = sub.add_parser("advice", help="Ask a local-only Ollama model to explain paper metrics (read-only)")
    advice.add_argument("--db", type=Path, required=True)
    advice.add_argument("--model", default="gemma3:1b")
    advice.add_argument("--ack-local-only", action="store_true", help="Confirm that Ollama cloud features have been disabled")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn
        from .service import build_service, create_app
        token = os.environ.get("FINANCE_API_TOKEN", "")
        if len(token) < 24:
            parser.error("Set FINANCE_API_TOKEN to a unique random string of at least 24 characters.")
        if not 1024 <= args.port <= 65535:
            parser.error("Choose an unprivileged local port (1024–65535).")
        from .engine import FinanceSettings
        settings = FinanceSettings(symbol=args.symbol or "BTCINR", initial_cash=args.initial_cash or "10000") if args.symbol or args.initial_cash else None
        service = build_service(args.db or f"data/finance-{args.source}.db", args.source, args.poll_seconds, settings=settings)
        # No public binding, proxy headers, reload, multiple workers, or Docker socket.
        uvicorn.run(create_app(service, token), host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)
    elif args.command == "backtest":
        from .backtest import run_backtest
        if args.csv.stat().st_size > 10 * 1024 * 1024:
            parser.error("CSV exceeds 10 MiB limit.")
        print(json.dumps(run_backtest(args.csv.read_text(encoding="utf-8")), indent=2))
    else:
        from .advisor import OllamaAdvisor
        from .engine import FinanceEngine
        if not args.ack_local_only:
            parser.error("First disable Ollama cloud features in the Ollama server, then use --ack-local-only.")
        if not args.db.is_file():
            parser.error("Paper ledger does not exist.")
        engine = FinanceEngine(args.db)
        try:
            result = OllamaAdvisor(model=args.model).advise(engine.status(), engine.history(limit=10), local_only_acknowledged=True)
        except (ValueError, RuntimeError) as exc:
            parser.error(f"Local advisory unavailable ({type(exc).__name__}); no trading state changed.")
        print("LOCAL AI COMMENTARY — UNVERIFIED / NON-EXECUTING\n" + result)


if __name__ == "__main__":
    main()
