# MT5 connection and live data verification

Verified with the official MetaTrader5 Python package on **XM Global Limited**, server **XMGlobal-MT5 5**, account currency **USD**, mode **DEMO**. The existing application and account-worker architecture were used. No orders were submitted.

## Live broker results

- Currently logged-in terminal account detected without supplying credentials: **passed**.
- Official Python live tick retrieval and advancing timestamps on all four instruments: **passed**.
- Broker-specific symbol mapping: **passed**.
- Requested candle timeframes, historical OHLC, UTC conversion and forming candles: **passed**.
- Existing event handler and database ingestion: **passed**; SQLite integrity: **ok**.
- Vendor/worker errors in the successful 25-second acceptance trial: **0**.

| Requested instrument | Broker symbol | Accepted official-worker tick events | Requested candles verified |
|---|---|---:|---|
| XAUUSD | GOLD | 52 | M1, M5, M15, H1, H4 |
| EURUSD | EURUSD | 24 | M1, M5, M15, H1, H4 |
| GBPUSD | GBPUSD | 26 | M1, M5, M15, H1, H4 |
| BTCUSD | BTCUSD | 29 | M1, M5, M15, H1, H4 |

Both official CopyTicks and explicitly labelled latest-quote snapshots were observed. Each requested instrument had advancing tick timestamps. The connector fetched 300 candles for each of seven supported timeframes on all four instruments: **28 sets / 8,400 candles**, including all five requested timeframes. The trial verifies bounded live updates; it does not promise lossless capture through broker outages or buffering limits.

Tick volume was present in candles. This XM feed did **not** provide usable real volume for these instruments; the app reports it as unavailable. Original broker timestamps and applied UTC offsets are preserved. Broker OHLC boundaries remain intact after conversion.

## Automated connection and dashboard checks

- **115 Python tests passed**, covering existing application features and the new connector/API behavior.
- **6 browser tests passed**, including credential-free MT5 detection/attachment, account details, mapped prices/spread, live chart rendering and failure-to-recovery status updates. Existing account-switch, symbol-recovery, credential replacement and responsive product tests remain covered.
- Python lint/type checks and frontend production build: passed.
- Reconnection behavior was tested with simulated terminal/API failures and recovery. The live broker trial did not intentionally interrupt the broker network or change the logged-in account.
- Trade calls were asserted absent in connector/worker tests. Actual broker acceptance remained read-only.

Quote-cache and update-timestamp persistence is limited to at most once per second while accepted ticks remain in the live buffer. Regression tests verify that a burst of accepted ticks is retained without a database write for every tick.

## Architecture preserved

The existing SQLite schema and application architecture remain in place. Attachment configuration, mappings and broker clock offsets use existing settings storage. Native MQL5 data collection, saved encrypted accounts, risk/strategy/replay screens and authentication remain available. Current-terminal mode uses official Python APIs and leaves the user's terminal running. Forming candles are filtered out of existing closed-candle strategy analysis.

See `docs/MT5-INSTALLATION.md` for configuration and API usage. `MT5-LIVE-VERIFICATION.json` records the observed measurements. Packaged executable checks are recorded separately in `PACKAGE_CHECK.json` and `BUILD_INFO.json`.
