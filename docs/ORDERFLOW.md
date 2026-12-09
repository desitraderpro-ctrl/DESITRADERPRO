# DESITRADERPRO EA: live order-flow integration

Release date: 14 November 2026. Status: built and tested inside the existing application. Binance live charts passed acceptance. Broker BTCUSD tick collection passed read-only probes; gold fresh-feed acceptance remains unavailable in the measured session. This release does not claim genuine OTC executed-volume footprint or broker Level 2 where the broker did not supply them.

## Launch and use

Open the desktop shortcut **DESITRADERPRO EA - Order Flow**, or run `orderflow-app/DESITRADERPRO-EA/DESITRADERPRO-EA.exe` from this delivery's outputs folder. The packaged application was launched and its actual native window was inspected. It reuses existing local account data and the existing dashboard, EA, account management and execution controls.

In the existing left navigation choose **Order Flow**, then **BTCUSD / BTCUSDT** and **BINANCE BTCUSDT - LIVE EXCHANGE DATA**. This source provides actual executed trades and synchronized depth without an API key. Select XM or Vantage separately for their CFD instruments. The **XAUUSD** tab discovers the broker gold symbol; XM uses `GOLD`, and Vantage uses `XAUUSD`. Use **Data Sources** for feed health, **Settings** for aggregation and thresholds, and the timeframe, depth, profile session and pause controls above the charts. Pausing viewing does not stop recording. Recording coverage starts when a feed connects; it is not a complete exchange session by default.

Automatic execution from the order-flow workspace is OFF. The existing EA remains the execution authority. Account auto-trading can be independently changed by the owner through the existing execution controls; that status must not be inferred from chart readiness. No trading transaction was performed for the order-flow acceptance tests. Existing broker basket acceptance still requires its own broker-confirmed evidence.

## Inspection and checkpoint

The existing application uses a local authenticated FastAPI backend, independent official MetaTrader5 workers, an authenticated native MQL5 collector, React/TypeScript, Lightweight Charts, Canvas and SQLite WAL history. Existing risk, strategy, authorization and basket modules were inspected and reused. The source is an unpacked project without a Git repository. A source backup was made before significant changes at `D:/Codex-Task-Backups/trace-id-40cb635d83419d5a90f79cd1d476ee90/orderflow-baseline/source`.

The integration extends the existing analytics and MT5 path, adds a source-isolated Binance connector, extends authenticated routes and WebSocket patches, and inserts the workspace into the existing navigation. There is no separate replacement trading application. Dedicated test databases were used for acceptance and never feed execution.

## Connected sources and instrument availability

| Source | Symbols discovered/tested | Actual received data | Limitation |
|---|---|---|---|
| XM / MT5 demo | GOLD, GOLD24-7, BTCUSD | BTCUSD advancing quote/ticks; historical ticks; account connection | Gold quotes stale in probe; DOM unavailable; classified executed volume unavailable |
| Vantage / MT5 demo | XAUUSD, BTCUSD | BTCUSD advancing quote/ticks; historical ticks; account connection | Gold quotes stale in probe; DOM unavailable; classified executed volume unavailable |
| Binance Spot | BTCUSDT | aggTrade, bookTicker, depth@100ms with REST snapshot synchronization | Different source/instrument from broker BTCUSD; finite book snapshot coverage |

XM BTCUSD probe received 10 advancing ticks and retrieved 26 historical ticks. Vantage BTCUSD received 48 advancing ticks and retrieved 247 historical ticks. Both measured DOM as unavailable. Broker timestamps retain their original server time and are normalized using the calibrated broker offset; freshness checks remain active. The actual launched application showed both brokers connected for monitoring and Binance trade/depth live. Gold source switching cleared the exchange values and showed the missing-data explanation.

## Eight chart modules

| Module | Implementation and tested data | Broker behavior |
|---|---|---|
| Advanced Footprint | Actual Binance executed price levels, buy/sell quantities, delta, POC, value area and potential-pattern overlays | Separate quote/tick analysis when available; genuine footprint remains unavailable without classified trades |
| Bid × Ask Footprint | Seller-taker bid volume × buyer-taker ask volume, diagonal and stacked imbalance | Missing executions stay unavailable |
| Volume Profile | Actual Binance volume by price, developing POC, VAH/VAL, session/daily/weekly/visible window | Separate tick-activity profile labelled ESTIMATED for quote-count weighting |
| Cumulative Delta | Actual classified buy minus sell volume, candle/session delta and divergence hypotheses | Genuine CVD unavailable without known execution side and quantity |
| DOM Ladder | Synchronized actual Binance bids/asks, quantities, spread and depth controls | Actual broker DOM only; LEVEL 2 UNAVAILABLE FROM THIS BROKER / LEVEL 1 ONLY when applicable |
| Liquidity Heatmap | Timestamped actual known depth levels and historical snapshots | No synthetic levels; history preserved through disconnection |
| Order Book Imbalance | Actual resting-liquidity imbalance and observed additions/removals | Requires actual synchronized/source-validated depth |
| Absorption & Exhaustion | Potential evidence-bearing trade/price patterns and overlays | Unavailable without suitable executions; confidence remains absent without statistical calibration |

All eight modules rendered from real Binance data in the live browser acceptance test. The pattern module need not emit an alert when its evidence thresholds are not met; no signal is invented to populate it. Chart controls tested zoom, keyboard scrolling, crosshair, timeframe, depth, weekly profile, pause/resume, source health and mobile layout. Source-switch guards prevent the previous source's chart data and quote comparison from appearing under the next source label.

## Data and API integration

The Binance connector maps `m=true` to seller taker and `m=false` to buyer taker. It buffers depth, obtains a public snapshot, validates update IDs, rejects duplicate/gapped updates, marks depth invalid while recovering, and resynchronizes before publication. Trades, quotes and depth carry source, instrument, original/normalized/receive timestamps, quality, validation and sequence metadata. Binance bookTicker has no source event timestamp; its timestamp is explicitly local receipt. Broker quote counts never become exchange volume, DOM never becomes executed volume, and price changes never establish execution side.

Authenticated `/api/orderflow` routes include status, sources, symbols, workspace, dom, footprint, bid-ask, volume-profile, cvd, heatmap, imbalance, absorption, exhaustion, visible-profile, comparison, config, confirmation, history, replay, historical-trades and export. `/ws/orderflow`, `/ws/footprint`, `/ws/dom`, `/ws/heatmap` and `/ws/analytics` require source-scoped subscriptions, a valid session and same-origin validation. Publication uses bounded incremental footprint/heatmap patches and a send timeout. Client revision gaps trigger reconnect.

History uses the existing bounded SQLite writer. Replay retains recorded source identity and timestamps and cannot feed execution. Parquet exports use pandas/Arrow. The accessible public historical trade import stored 200 actual aggregate trade events; the requested interval was only partially covered because the 200-event acceptance cap was reached. Historical depth is available only where locally recorded. The current replay endpoint caps one request at 5,000 actual events, visible-range calculation uses a 20,000-event ring, and history retention defaults to 200,000 records. Heatmap publication samples actual snapshots at 250 ms and shows up to 50 known levels per side; it is not lossless every-update exchange history.

Optional broker confirmation uses the existing expiring veto layer. It defaults off, requires actual broker evidence, and cannot authorize an account or treat Binance reference data as broker liquidity. Strategy, risk, sizing and authorization remain subject to the existing EA. Core execution/strategy file integrity against the checkpoint: `{"desitraderpro/basket/planning.py": true, "desitraderpro/basket/risk.py": true, "desitraderpro/execution_store.py": true, "desitraderpro/mt5_execution.py": true, "desitraderpro/risk.py": true, "desitraderpro/strategy.py": true}`.

## Verification evidence

- Full Python suite: **252 passed**, one existing Starlette/httpx deprecation warning.
- Ruff: **passed**. Mypy: **passed**, 42 source files.
- Production TypeScript/Vite build: **passed**. Vite reports the existing main bundle exceeds its 500 kB advisory threshold; the order-flow page itself is loaded separately.
- Live browser acceptance: **2 passed**; eight charts and mobile layout; zero browser errors. Actual trade counter increased from **50,413** to **51,683** during the test.
- Isolated live data verification: **12** live snapshots, **2564** source-attributed records, **180** retained actual aggregate trade events. Replay buy/sell arithmetic matched the recorded trades.
- Disconnect/reconnect: passed; disconnected depth was not labelled live, historical heatmap retained, and reconnect synchronized.
- Native MQL5 collector compile: **0 errors, 0 warnings**.
- Packaged self-check: passed Qt imports, spawned worker and failure handling, authenticated WebSockets, order-flow imports and Parquet roundtrip.
- Final packaged source verification: **40 included Python modules and 15 frontend/native assets matched** the source; no mismatch. Omitted nonreachable original Python modules are documented in the verification JSON.
- Actual Windows application: launched from the final output folder, inspected with saved brokers connected and real Binance charts advancing; controls were left with the user after human input was detected.

Synthetic fixtures occur only in isolated unit/self-check tests and never enter the production chart feeds. The gstack Git-based check ledger cannot run in an unpacked project without `.git`; verification used the project's declared test/build tools plus package integrity checks.

## Measured latency

| Measurement | P95 from the isolated actual-data acceptance run |
|---|---:|
| Exchange trade/depth arrival, clock-adjusted estimate | 292.98 ms |
| Analytics queue | 6.30 ms |
| Trade/tick calculation | 0.15 ms |
| DOM calculation | 1.52 ms |
| Analytics snapshot processing | 4.09 ms |

The exchange clock estimate uses midpoint REST sampling and had ±365.67 ms RTT/2 uncertainty in that run. It is not an exact network-latency measurement. After a tested disconnect/reconnect the combined arrival P95 was 1111.03 ms. No browser paint/end-to-end latency or sustained-load performance claim is made; the dashboard latency samples were unavailable in this measurement.

## Fourteen GitHub projects used

The 14 established repositories are used as the application's existing/new dependencies and the official exchange protocol reference. They are not 14 cloned trading applications. The checked reference commits, repository URLs, licenses and roles appear in ORDERFLOW-GITHUB-REPOSITORIES.json and ORDERFLOW-THIRD-PARTY-NOTICES.md. Installed runtime versions are separate from those repository reference commits. Binance documentation was used as a protocol reference; no repository implementation code was copied from it.

- [binance/binance-spot-api-docs](https://github.com/binance/binance-spot-api-docs): Official public trade, aggressor and depth synchronization protocol.
- [fastapi/fastapi](https://github.com/fastapi/fastapi): Existing authenticated REST and WebSocket application.
- [encode/uvicorn](https://github.com/Kludex/uvicorn): Existing ASGI server.
- [python-websockets/websockets](https://github.com/python-websockets/websockets): Public Binance asyncio client and local WebSocket transport.
- [pydantic/pydantic](https://github.com/pydantic/pydantic): Strict typed configuration and validation.
- [numpy/numpy](https://github.com/numpy/numpy): Existing numeric runtime and calculation verification.
- [pandas-dev/pandas](https://github.com/pandas-dev/pandas): Source-scoped historical exports and integrity checks.
- [apache/arrow](https://github.com/apache/arrow): Parquet history exports without artificial records.
- [tradingview/lightweight-charts](https://github.com/tradingview/lightweight-charts): Interactive price, CVD and imbalance charts.
- [facebook/react](https://github.com/react/react): Existing dashboard and eight chart component lifecycle.
- [vitejs/vite](https://github.com/vitejs/vite): Existing frontend production build.
- [microsoft/TypeScript](https://github.com/microsoft/TypeScript): Existing chart data contracts and static checks.
- [lucide-icons/lucide](https://github.com/lucide-icons/lucide): Existing accessible dashboard icons.
- [microsoft/playwright](https://github.com/microsoft/playwright): Chart interaction, source isolation and WebSocket browser tests.

## Files created and modified

The lists below compare this integration with the source checkpoint and omit generated build assets. Release documentation is included in the final archive and manifest.

Created:

- `desitraderpro/orderflow/__init__.py`
- `desitraderpro/orderflow/binance.py`
- `desitraderpro/orderflow/provenance.py`
- `desitraderpro/orderflow/routes.py`
- `desitraderpro/orderflow/service.py`
- `tests/test_orderflow.py`
- `THIRD_PARTY_ORDERFLOW.md`
- `web/src/orderflow.css`
- `web/src/OrderFlowWorkspace.tsx`
- `web/tests/orderflow-live.spec.ts`

Modified:

- `desitraderpro/app.py`
- `desitraderpro/bridge.py`
- `desitraderpro/diagnostics.py`
- `desitraderpro/microstructure/config.py`
- `desitraderpro/microstructure/flow.py`
- `desitraderpro/microstructure/runtime.py`
- `desitraderpro/microstructure/storage.py`
- `DESITRADERPRO-EA.spec`
- `native/DESITRADERPROEA.ex5`
- `native/DESITRADERPROEA.mq5`
- `pyproject.toml`
- `requirements-windows.lock`
- `web/src/main.tsx`

## Remaining limitations

Fresh live gold quotes were not available in the broker acceptance session; retained gold history is not presented as live. XM and Vantage supplied neither multi-level DOM nor known-side executed volume for the tested CFDs. Genuine exchange gold footprint requires an appropriate actual-trade provider connected and labelled separately. This release does not substitute Binance BTCUSDT for XM BTCUSD, COMEX futures for XAUUSD, or estimates for executions.

Binance public connectivity can interrupt and chart/source statuses can become STALE or RECOVERING during normal operation. Actual recorded chart history stays visible with that status. Book snapshot depth, bounded processing/history windows, aggregate trade granularity and REST historical limits constrain coverage. Absorption/exhaustion remain potential patterns with supporting evidence and no uncalibrated confidence. Broker basket trading acceptance remains independent and pending; this order-flow delivery does not bypass it.
