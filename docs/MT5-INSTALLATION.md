# MT5 live market data setup

This integration extends the existing DESITRADERPRO EA application. The existing FastAPI, SQLite, account workers, native MQL5 collector, strategy screens and security controls remain in place.

## Windows installation

1. Install the Windows x64 MetaTrader 5 terminal supplied by your broker.
2. Open MT5, sign in to the broker account, and wait for the terminal to show its server connection. The broker/server shown in MT5 must be the account you intend to monitor.
3. Run the updated portable `DESITRADERPRO-EA.exe`. Python, the official MetaTrader5 package, NumPy, Qt and the dashboard are bundled.
4. Sign in with your existing application workspace password.
5. Open **Brokers & Accounts → Use logged-in MT5 → Scan running terminals**. Select the running terminal, choose **Detect logged-in account**, and verify broker, login, server, currency and mode.
6. Choose **Connect detected account read-only**. Open **Markets** to see prices, spread, UTC update timestamps, live candles and streaming status. **System Health** retains connection errors and the event log.

The detected-account flow does not request or save a broker password, change the terminal login, enable Algo Trading, install an EA in the user's terminal, or submit orders. It leaves the user's terminal open when data monitoring disconnects.

The existing saved-account flow remains available. It uses the application's encrypted credential vault and isolated terminal, retains the native MQL5 collector, and now uses the dedicated official Python connector for UTC candles and data fallback.

## Source installation

Use Windows x64 and Python 3.12:

```powershell
py -3.12 -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
```

`requirements.txt` includes the tested Windows dependency lock. The official `MetaTrader5` package is already included there. No API keys or account credentials belong in these files.

To run source against the existing portable application's database:

```powershell
$env:DTP_DATA_DIR = "$env:LOCALAPPDATA/DESITRADERPRO-EA"
./.venv/Scripts/pythonw.exe launch_desktop.py
```

Close an already-running DESITRADERPRO host first so two application instances do not manage the same accounts. The source's original default runtime location remains available when `DTP_DATA_DIR` is not set.

## Mapping and data

- Requested instruments: XAUUSD, EURUSD, GBPUSD and BTCUSD. The connector publishes exact broker names and alternatives; unavailable instruments are shown explicitly. On the verified XM account, XAUUSD maps to `GOLD`.
- Bid, ask, current spread, real ticks and update timestamps use the official MT5 Python API in current-terminal mode. Recent accepted ticks remain available in a bounded live buffer.
- Candles include M1, M5, M15, M30, H1, H4 and D1. The five requested timeframes are supported. Default history is 300 candles; the history API can request up to 20,000, subject to the broker and terminal's retained history.
- Tick volume comes from broker candles. Real volume is `null` / unavailable when the broker provides no usable value. It is not synthesized.
- UTC conversion retains each original broker timestamp and the applied broker offset. Native server/GMT clock samples take precedence for the existing MQL5 path. The official Python path calibrates only from observed advancing broker quotes; it waits instead of treating an old snapshot as a current clock.
- The chart refreshes broker OHLC and updates its forming candle from live bid ticks. Candle boundaries stay aligned with the broker's OHLC after UTC conversion. Existing strategy calculations continue to use closed candles only.

## Failure and recovery

Current-terminal mode monitors account identity and connection continuously. If MT5 closes or loses its broker connection, the worker retries with bounded backoff up to 30 seconds. Reopen/sign in to the same terminal and monitoring resumes without entering a password in this app. If the terminal is switched to a different account, the worker stops on identity mismatch; detect and attach that account explicitly.

Saved isolated accounts retain their own startup and reconciliation checks. Transient IPC startup failures are retried by the existing supervisor. Authentication failures and wrong-account failures are shown as distinct errors.

History/tick calls and detection run in worker processes. The UI receives snapshots and WebSocket updates; strategy calculations do not run inside the collector. Quote persistence is coalesced to at most once per second while accepted ticks remain in memory.

## Data API reference

- `GET /api/v1/system/mt5/running-terminals`
- `POST /api/v1/system/mt5/detect` with `terminal_path`
- `POST /api/v1/accounts/attach-mt5` with the returned `detection_id`
- `GET /api/v1/accounts/{id}/market-data`
- `GET /api/v1/market/quotes`
- `GET /api/v1/market/{symbol}/ticks?account_id={id}&count=200`
- `GET /api/v1/market/{symbol}/bars?account_id={id}&timeframe=M5`
- `POST /api/v1/accounts/{id}/history?symbol={symbol}&timeframe=M5&count=5000`

All routes require the application's authenticated session; connection changes require the local operator role. Live execution remains disabled throughout this integration.

Official reference: https://www.mql5.com/en/docs/python_metatrader5
