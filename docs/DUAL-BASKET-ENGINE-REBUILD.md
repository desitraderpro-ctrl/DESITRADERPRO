# Dual Basket Engine rebuild

## Architecture assessment

The existing Windows EA is a PySide6 WebEngine shell with a React/TypeScript client, a loopback FastAPI host, and a SQLite WAL workspace. The audited source is a Windows export without Git metadata. Account-level MT5 connectors use isolated terminal workers, encrypted passwords, broker identity checks and durable execution commands. The native bridge reports `OnTradeTransaction`; its current native submission uses `OrderSend` and a 100 ms timer. The Department C service and `basket/live.py` already support XAUUSD fan-out, per-account sizing, durable broker commands, and ticket reconciliation. The retired A/B tab left a separate backend path that could still create MT5 intents.

The existing Terminal A/B readers use `basket/pairs.py` to identify and normalize their current publications. The USDⓈ-M basket path can consume those publications without modifying the departments. Binance account storage and synchronization already separate demo and production origins, encrypt HMAC credentials with Windows DPAPI, and use bounded REST polling. Binance Spot has a separate historical order ledger. Binance USDⓈ-M positions can be netted by symbol and position side, so orders and fills must eventually provide the independent entry ledger.

From the Windows host, the official USDⓈ-M exchange metadata reported `BTCUSDT` as `PERPETUAL` and `XAUUSDT` as `TRADIFI_PERPETUAL`. Both had trading status and USDT margin. Contract status and session availability are checked at runtime. [Binance exchange information](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)

## Dependency assessment

The existing Verify skill provides the verification workflow. The installed agent catalog and connected tools were reviewed for relevant code review and documentation capabilities. The existing local source and official API contracts are the primary references.

- MetaQuotes documents `OrderSendAsync` and `OnTradeTransaction`. The existing MetaTrader5 Python binding and native MQL5 bridge preserve broker-specific integration and avoid another execution abstraction. Async MQL5 submission needs broker and compiled-bridge acceptance before activation. [MetaQuotes OrderSendAsync](https://www.mql5.com/en/docs/trading/ordersendasync) · [MetaQuotes OnTradeTransaction](https://www.mql5.com/en/docs/event_handlers/ontradetransaction)
- Binance's maintained modular Python connectors include a MIT-licensed USDⓈ-M SDK. The existing HMAC client already handles origin isolation, timing, redaction and IP-weight accounting. A second REST signing stack would duplicate these controls. [Official Binance Python connectors](https://github.com/binance/binance-connector-python)
- Python's existing bounded workers, SQLite and the installed `websockets` library provide orchestration and transport building blocks. Position sizing and account risk require exchange and broker-specific contracts. [Python websockets repository](https://github.com/python-websockets/websockets)
- Binance documents independent per-order responses for batches of up to five orders. Submission acceptance, fills and position reconciliation are separate facts. [Binance USDⓈ-M trading endpoints](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/trade)

## Implementation plan

1. Isolate the dashboard and the MT5 entry boundary. Preserve Department C and historical A/B reconciliation. Restrict new MT5 basket entry to XAUUSD with 2–5 entries and stop the retired MT5 A/B publisher.
2. Create durable Futures account settings and preflight history. Require exact BTCUSDT/XAUUSDT provenance and agreement between two fresh, validated source publications. Keep account settings separate and use official product data for market checks and quantity calculation.
3. Add authenticated Futures order dispatch and persisted entries. Submit with per-entry client IDs, reconcile mixed responses individually, and use authenticated user streams with bounded REST recovery. Validate reduce-only protection and netted/hedged position ownership before release.
4. Complete exits, trailing, emergency controls, P/L and funding attribution. Test duplicate and ambiguous responses in isolated environments. Verify 2, 5, 10, 25, 50 and 100 account workloads and record observed broker acceptance before any controlled live activation.
