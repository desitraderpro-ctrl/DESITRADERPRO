Current repair: [16 November native Gold/market-data guide](CURRENT-REPAIR-GUIDE.md). The weekend stale/paper-only observations and validation counts below describe the previous release. They are retained as dated history and do not describe the final current runtime.

# DESITRADERPRO EA — XM Gold market data update

This extends the existing FastAPI, React, SQLite, MT5-worker and PySide6 application. It does not create a second trading application or connect a second MT5 session per account.

## Final continuation and repairs

The continuation found and repaired two runtime problems missed by the earlier checks. Connector STREAMING heartbeats now retain the separate account connection state. Dashboard settings/account/history reads use read-only WAL connections, and repeated unchanged candle polls no longer rewrite the cache. A profiler had shown the broker-event drain waiting behind database work. Regression tests verify committed read isolation, write rollback, refreshed candle corrections, connection-state preservation and paper-order eligibility.

The estimated absorption panel, quote-price series and profile headings now identify quote activity; provider timestamp provenance is displayed when present.

Final validation: **281 Python tests passed**, **1 browser acceptance test passed**, lint and the frontend build passed. The Windows self-check passed, and PACKAGE-SOURCE-VERIFICATION.json compares every embedded application module against the final source. PACKAGE-WEB-VERIFICATION.json verifies the final UI assets.

The repaired packaged app was sampled through **2026-11-15T04:37:23.823854+00:00**. Both broker BTCUSD streams gained records and were fresh at the last sample: 8c6e08fc-518f-4ac9-a33a-feb8498bbe99 = 667 new records, 1265 ms old, ac74bfeb-cc30-4abf-b5db-1d7b76b67ee8 = 245 new records, 1559 ms old. No execution commands were created during this read-only check. Gold remained stale. This is a measured observation, not long-duration certification.

**Activation complete:** the approved restart launched this build with the original account-data directory. The desktop shortcut points to the supplied launcher. Both demo accounts connected, and authorization and Auto Bot remained off throughout all 19 samples. The native Gold dashboard showed XM CONNECTED_READ_ONLY / STALE, BiQuote CONNECTED / STALE, paper-only controls and unavailable DOM/heatmap.

**Known display limitation:** the Command Center labels the retained WORKER_RECONNECT_DISARM / CONNECTION_STATE_DISARM reasons as EXECUTION ERROR. These reasons reflect the deliberate disarm during reconnect; broker feeds were verified independently and remain connected. The execution display label has not been changed in this package. Trading remains unauthorized until explicitly enabled by the user.

Use Start-DESITRADERPRO-Live.cmd next to this guide to launch this build with the existing account-data directory after stopping the older host. Extract the entire Windows archive if moving the program.

## Earlier real market data verification on 15 November 2026

The two existing XM and Vantage **demo accounts** connected successfully. During the source-runtime 25-second read-only check the new market-data store received **18 new XM BTCUSD records and 101 Vantage BTCUSD records**. There were no new execution commands during that check.

XM GOLD's actual last quote was **3882.55 bid / 3883.08 ask**, timestamp **2026-11-13 21:57:59.747 UTC** (14 November 03:27:59.747 IST). Vantage XAUUSD and BiQuote XAUUSD also returned Friday quotes. These are real received quotes but **not fresh live Gold quotes at the time of this check**. No fresh Gold acceptance claim is made while the market is closed. Re-check the advancing tick timestamp when the broker reopens.

BiQuote REST and SignalR Subscribe/ReceiveTick succeeded. Its actual last snapshot was 3882.979 / 3883.147 at 2026-11-13 21:57:54 UTC. Its historical endpoint returned actual records. Authentication is currently public/no API key; the current documentation states a 15,000 REST requests/minute limit. The application uses a single optional stream and reconnect backoff, not that full quota.

No broker Gold DOM levels were received. DOM and liquidity heatmap must show unavailable until real depth is supplied. Quote activity does not replace an order book.

Evidence: XM-LIVE-DATA-CHECK.json and BIQUOTE-LIVE-CHECK.json. These snapshots are dated observations, not a promise about the feed's future status.

The previous packaged desktop was also observed for 25 seconds, ending at **2026-11-15T04:04:43.924879+00:00**. Both connected broker BTCUSD streams recorded new ticks and were fresh at the final sample; the individual counts and timestamps are in XM-PACKAGED-LIVE-DATA-CHECK.json. Gold remained stale. There were **0 new execution commands**, and both live authorization and Auto Bot remained disabled.

The previous native packaged Gold page was verified with XM `GOLD` selected, the original provider timestamp, STALE status, estimated-order-flow labels, paper-only controls, and unavailable DOM/heatmap. BiQuote comparison is implemented and was directly connection-tested; its optional dashboard feed defaults to disabled; the saved setting is preserved.

## Architecture

| Component | Responsibility and boundary |
|---|---|
| Existing account worker / MT5Connector | Official MetaTrader5 quote, contract and depth access; existing reconnect and authorization; bounded historical tick job |
| marketdata/providers.py | Common provider interface, XM worker facade, optional BiQuote SignalR/REST adapter; no broker orders |
| marketdata/normalization.py | UTC and original timestamps, price validation, duplicates, regressions, stale data, silence gaps, latency and source identity |
| marketdata/storage.py | Bounded queue and WAL SQLite writer, raw/derived separation, indexes, retention, backups and failure counters |
| marketdata/analytics.py | Explicit midpoint tick-direction footprint, delta and quote profile; separate broker-volume profile; uncalibrated potential-pattern evidence |
| marketdata/service.py | Feed controls, source comparison, diagnostics, replay and idempotent paper decision ledger |
| Existing orderflow service | Preserves genuine trade/depth analytics; uses clearly labelled quote estimates only where genuine aggressor data is unavailable |
| MarketDataPanel / OrderFlowWorkspace | Existing React UI, live WebSocket charts, controls, source/time labels, CSV exports, history and paper ticket |

## Launch on this computer

Use **Start-DESITRADERPRO-Live.cmd** next to this guide. It points to the existing physical account-data directory so the original account registry and encrypted vault remain in place. Sign in with your existing application password. Close an older DESITRADERPRO host before starting another on port 8765.

The packaged executable is under `windows/DESITRADERPRO-EA/DESITRADERPRO-EA.exe`. Copy the entire folder if moving the application; the executable requires `_internal`. The machine-specific launcher should not be used unchanged on another computer.

The updated packaged desktop is running on this computer. The existing **DESITRADERPRO EA - Order Flow** desktop shortcut now points to the new launcher. Its previous shortcut was backed up during the update.

Source run after installing dependencies on Windows:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[windows,dev]"
cd web
npm ci
npm run build
cd ..
.\.venv\Scripts\python.exe -m desitraderpro --port 8765
```

Set `DTP_DATA_DIR` to your existing application data directory before starting if continuing an existing installation. Without it, a source run uses the source project's `runtime` directory. Never put credentials in source files or command arguments.

## XM setup and live operation

1. In MT5 Connection, select the existing XM terminal/account and connect. The existing official worker discovers the broker's actual symbols; XM here uses `GOLD`, not literal `XAUUSD`.
2. Open Order Flow → Gold / XAUUSD. It selects a discovered XM Gold symbol and preserves the account's other subscriptions.
3. In Market data & feed health, verify connection status, bid/ask, original UTC tick timestamp and current age. A running connection alone does not establish a fresh quote.
4. Feed controls → Edit source, storage and paper limits selects the primary XM account and exact Gold alias. Only a discovered Gold symbol from an XM account is accepted as primary.
5. Enable BiQuote comparison if wanted. It is optional and has no execution authority. A comparison value appears only while both independent quotes pass quality/freshness checks.
6. Use chart settings for price aggregation, session time/timezone and thresholds. One-second aggregation is supported, alongside 1m/3m/5m/15m/30m/1h. Charts support zoom/pan and recorded replay.

An enabled XM analytics-feed switch controls this new module's processing; the existing shared broker worker remains available to the rest of the application.

## External provider

Verified documentation: https://biquote.io/docs/ . Current hub: `wss://biquote.io/hubs/tick`. SignalR JSON handshake uses the record-separator protocol, `Subscribe` with the symbol list, and `ReceiveTick` callbacks. Read endpoints: `/api/XAUUSD` and `/api/XAUUSD/history?count=...`.

BiQuote supplies OTC quotes, not genuine transaction-level aggressor volume or DOM. The adapter exposes those capabilities as unavailable. It retains source identity and timestamps; its prices never substitute for XM execution prices. If access or the message contract changes, the adapter reports unavailable and retries with backoff.

## Historical data and storage

The new database is `analytics/marketdata.sqlite3` under the application data directory. Its ten tables are market_ticks, market_depth_snapshots, footprint_bars, volume_profiles, cumulative_delta, market_signals, provider_status, data_quality_events, feed_configuration and historical_replay_sessions.

Raw ticks are never overwritten by derived analytics. Tick identity is a bounded observation fingerprint plus same-millisecond ordinal when supplied, not a fabricated exchange trade ID. Silence gaps do not establish the number of missing trades.

Request at most one past hour and 20,000 records per broker history job. The exact symbol must be discovered/subscribed on its existing worker. Replay reads up to 5,000 stored observations by default and does not send execution ticks. BiQuote history is limited to its latest 1,000 records; a requested date range may be absent. Broker history uses the existing calibrated clock offset and records that assumption; historical changes to broker offset are not independently reconstructed.

Retention is configurable for data tables. Paper decision records are retained separately from automatic data eviction. A backup creates a uniquely named SQLite snapshot in `analytics/backups`. CSV exports contain normalized ticks; diagnostic JSON contains whitelisted market/status fields, never broker passwords or login numbers.

The queue is bounded. Storage failures or overflow are visible in diagnostics and block new paper decisions; this is not a zero-loss tick archive under unlimited load. Capacity for 25–100 accounts has not been demonstrated on this PC.

## Classification and execution

Real quotes and estimated order flow are different facts. XM quotes are real provider observations. When genuine aggressor transactions are unavailable, one midpoint uptick is one buy-activity proxy, a downtick is one sell proxy, and an unchanged midpoint carries the last direction. Initial neutral observations do not contribute to delta. These counts are not traded lots, ounces or exchange volume.

The paper ticket requires fresh primary XM data, account/symbol permissions, valid volume and stops, acceptable spread and configured risk limits. It records an idempotent open/rejected decision and closes paper positions on observed SL/TP crossings. Fills use observed ask for buys and bid for sells; commission, slippage and profitability are not modelled. Automatic paper execution is disabled on restart and requires the separate signal-generation switch.

Existing real-account execution authorization remains in the existing execution module. This new analytics engine does not call a broker order sender and cannot turn on real-money trading.

## Validation

Previous build: `python -m pytest -q`: 277 passed in 205.49 seconds, one existing Starlette/httpx deprecation warning. The 21 added market-data tests use clearly marked SIMULATED fixtures in temporary databases. They do not prove live broker access; the independent real-feed evidence does.

`python -m ruff check desitraderpro tests/test_marketdata.py`: passed.

`npm run build`: passed; existing main bundle remains approximately 502 kB before gzip, with Vite's chunk-size advisory.

`npx playwright test marketdata-controls.spec.ts`: tests Gold unavailable routing, control persistence, settings, backup and 390px layout against an isolated no-worker host. No production credentials or test ticks are used in the real application.

The previous packaged self-check **passed**: frozen executable, Qt imports, spawned worker/imports, authenticated WebSocket, and Parquet roundtrip. See PACKAGE-SELF-CHECK.json. Every packaged frontend file matches the final production build by SHA-256 (PACKAGE-WEB-VERIFICATION.json). Final Windows/source archive integrity is recorded in ARCHIVE-VERIFICATION.json. A historical Gold/PAXG browser test from the prior feature describes the old default and is not evidence for the new XM default.

## Troubleshooting

- **Connected, but Gold stale:** inspect the original tick timestamp and broker trading session. Weekend snapshots remain stale. Do not disable the age check to force a live label.
- **XM unavailable:** reconnect its existing terminal in MT5 Connection and verify the discovered Gold alias is subscribed.
- **No DOM:** this account/symbol did not supply usable depth. No settings switch can create it.
- **BiQuote unavailable:** check network and provider status; XM continues independently. No API key is required under the verified current public contract.
- **History failed:** verify clock calibration, subscription, range/record limit and the job error. A broker may return an empty interval.
- **Paper rejected:** inspect the recorded reason, such as stale data, spread, volume, stops, account permissions or risk limit.
- **Port 8765 busy:** an older host is still running; close it before launching the new desktop.
- **No accounts after launch:** use the supplied launcher on this computer so it uses the original account-data directory.

## Acceptance still requiring an open Gold market

Fresh, advancing XM Gold ticks and fresh simultaneous XM/BiQuote comparison were **not verifiable during this Sunday check**. Genuine Gold DOM/aggressor volume were not provided by the connected brokers. Long-duration stability, high-account-count capacity and profitable execution are not certified by these tests.
