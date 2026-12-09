Current repair and release evidence (16 November 2026): [native Gold feeds, account execution, storage recovery and launch guide](docs/CURRENT-REPAIR-GUIDE.md). Read this guide before the dated milestones below.

Current live order-flow integration: [eight charts, real-data sources, verification and limitations](docs/ORDERFLOW.md). Binance BTCUSDT live chart acceptance passed. Broker BTCUSD ticks were received; gold fresh data, broker DOM and genuine CFD aggressor volume remain source-dependent.

Current acceptance workflow correction: [readiness checks and demo test workflow](docs/BASKET-ACCEPTANCE-FIX.md). Start engine now waits for verified acceptance and the dashboard exposes broker blockers directly.

# AI Basket Trading Engine V1.0 integration — 14 November 2026

**Broker basket acceptance is pending.** The basket engine is integrated and locally tested, with the new engines OFF until broker-confirmed demo acceptance passes. No live account is enabled by this delivery. See [current integration report](docs/BASKET-INTEGRATION-REPORT.md), [configuration/API/recovery guide](docs/BASKET-ENGINE-GUIDE.md), and [integration audit](docs/BASKET-CODEBASE-AUDIT.md).

The existing XM and Vantage ordinary demo execution acceptances do not satisfy basket acceptance. Current demo profiles permit only one position per symbol, Saturday Forex quotes are stale, and BTCUSD spreads exceed the existing caps. The user approved the temporary two-layer demo profile; it has not been applied because fresh eligible market conditions are still required.

The sections below describe earlier application milestones. Their historical runtime states and broker coverage should be read with the current basket report and runtime evidence.

# DESITRADERPRO EA

Execution integration revision, 13 November 2026.

The official MT5 execution adapter is connected to account-specific authorization, independent Auto Bot switches, market/pending order management, risk validation, immutable execution audit, and broker reconciliation. Actual XM demo acceptance passed: EURUSD 0.01-lot entry, protective-level modification, and broker-confirmed close. Execution starts disarmed; authorize each account inside Live Execution. Live accounts additionally require a risk disclosure and broker demo acceptance.

See [Execution integration and demo evidence](docs/EXECUTION-INTEGRATION.md) for the current workflow, tests, and limits. Earlier bridge/research documentation below describes previous milestones and may show the old execution lock.

# DESITRADERPRO EA

Updated Windows broker-data and research application with the DESITRADERPRO brand.

## Start

Run **Start-DESITRADERPRO.cmd** or **../app/DESITRADERPRO-EA/DESITRADERPRO-EA.exe**. Sign in with your existing workspace password. Runtime account data stays in `%LOCALAPPDATA%/DESITRADERPRO-EA`.

In **Brokers & Accounts**, add an account using its exact broker terminal, login and server. Use **Connect read-only** to start market monitoring. If MT5 returns authentication error -6, use **Update broker password** and **Save & reconnect data**.

The host creates one portable broker terminal per account, provisions the compiled native collector, and reports real worker/native connection state in **System Health**. After a successful login, **Markets** discovers the broker catalog and displays selected-instrument quotes and historical charts.

The native collector uses the local MQL5 file sandbox by default. Its protocol authenticates each account and session. It does not require network-address allowlisting or DLL imports. The optional loopback socket transport is independently tested.

## What this update fixes

Broker-terminal mapping, isolated terminal startup, native collector provisioning and wiring, full symbol discovery, initial subscriptions, incremental history retrieval, Markets refresh/account-switch handling, connection diagnostics, secure broker-password replacement, and export/subscription error handling.

The broker catalog is available for selection. Up to 30 instruments are subscribed at once. History supports M1, M5, M15, M30, H1, H4, and D1. Tick collection is bounded and cannot guarantee lossless data through broker retention limits or outages.

## Execution status

Account execution is available after broker acceptance, current MT5 permission checks, and identity-specific authorization. Auto Bot has an independent switch for each account. Startup and reconnection disarm accounts; authorize and enable the selected account again after a restart. System Health and Markets show the current execution state. Live Execution also shows the latest closed M5 strategy evaluation for each symbol.

The DELLI XM demo account authenticated after the owner updated the password in the app. The real trial verified the native MQL5 heartbeat and live ticks, 1,641 symbols, and 16,800 historical bars. XM reports tick timestamps in broker server time (UTC+2 during this trial); the collector reports its clock separately so the host converts ticks to UTC while retaining the original broker timestamp. Historical OHLC timestamps now use UTC and retain the original broker time. The forming candle is available to charts while strategies continue to use closed candles.

## Source installation and checks

Install Python 3.12, Node.js 22.12 or later, and a broker-provided Windows MT5 terminal. From the repository root, build the desktop frontend before opening the EA.

```powershell
.\scripts\Install.ps1
Push-Location web
npm ci
npm run build
Pop-Location
.\Start-DESITRADERPRO.cmd
```

After installing development dependencies:

```powershell
./.venv/Scripts/python.exe -m pytest -q
./.venv/Scripts/python.exe -m ruff check desitraderpro tests
./.venv/Scripts/python.exe -m mypy desitraderpro
cd web
npm ci
npm run build
npm test
```

Browser tests require a fresh isolated test host on port 8877. Never point them at your account runtime.

The compiled executable provides an isolated packaging check:

```powershell
Start-Process -Wait ../app/DESITRADERPRO-EA/DESITRADERPRO-EA.exe -ArgumentList '--self-check','package-check.json'
```

Android remains a restricted PWA companion. MT5 runs on Windows; private HTTPS/VPN setup and Windows VPS deployment are separate work. See docs/DEPLOYMENT.md. Legacy requirement/audit documents describe the original development snapshot; BRIDGE-REPAIR.md describes this repair.

Support: desitraderpro@gmail.com.

## Official MT5 live data integration

The existing app now includes a dedicated official Python connector and a **Use logged-in MT5** connection flow without broker credentials. See [MT5 installation and configuration](docs/MT5-INSTALLATION.md) and [connection/live verification report](docs/MT5-CONNECTION-REPORT.md).
