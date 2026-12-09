# DESITRADERPRO EA — market microstructure release

Prepared 14 November 2026 (Asia/Calcutta). This release implements the analytics in the existing Python/MT5 application. Its default methodology is MID price weighted by observed quote count. Those results are estimates. Actual DOM, executed tape and aggressor delta require broker evidence; the current XM and Vantage demo feeds have not supplied it.

## Deliverables and release state

- `microstructure-app/DESITRADERPRO-EA/DESITRADERPRO-EA.exe`: complete staged Windows application.
- `DESITRADERPRO-EA-MICROSTRUCTURE-WINDOWS.zip`: portable Windows distribution.
- `DESITRADERPRO-EA-MICROSTRUCTURE-SOURCE.zip`: source, native collector, dashboard and tests.
- `MICROSTRUCTURE-RELEASE-MANIFEST.json`: archive hashes and source/package verification.
- `MICROSTRUCTURE-RECORDED-PREVIEW.png`: dashboard using retained broker observations, labelled historical/disconnected.

The previously running app has not been replaced. A separate desktop shortcut points to the staged release. The app's existing single-host rule requires closing the old desktop before opening the new executable. Its existing startup disarm rule applies: launch does not authorize new trades. Broker basket acceptance remains pending and has not been bypassed.

## Audit and root causes

The audit reused independent account workers, portable terminals, authenticated native transport, UTC clock calibration, the official MT5 connector, FastAPI authentication/WebSocket infrastructure, and the existing authorization/risk/submission barriers. There was no streaming institutional analytics layer behind the earlier static capability rows. Native ticks lacked trade flags; DOM subscription/event collection was absent. VWAP was a scalar full-list bar calculation. Worker IPC could wait for one second on overflow; the supervisor drained at 100 ms intervals. No measured analytics latency thresholds existed.

The baseline source was preserved before edits. No production broker credential stores, account risk limits, authorization controls or existing strategy parameters were written during analytics development. The added optional filter operates as an additional entry veto when explicitly enabled.

## Implementation and evidence

| Requested module | Implemented behavior | Current feed/acceptance limit |
|---|---|---|
| VWAP/deviations | O(1) weighted Welford updates; session, daily, weekly, composite and custom UTC anchors; IANA timezone/session resets; population variance; ±1/2/3σ, slope, distance and crosses | Quote-count estimates by default. Observation coverage begins at connection/configuration; complete historical sessions are not assumed. |
| Heatmap and tape | MQL5 MarketBookAdd/Get/Release and OnBookEvent; authenticated bounded BOOK frames; Python depth polling fallback; stacking/pulling, concentration, large orders, imbalance and replenishment observations; flags-aware genuine trade tape | Broker audit reports no usable DOM or executed trade volume. Heatmap/tape remain unavailable until actually supplied. |
| Footprint/delta | Tick-size bins; 1/3/5/15-minute and custom periods; known buy/sell/unknown volume; delta/CVD; same-level and stacked imbalance; trade clusters; concentration; divergence, absorption and exhaustion hypotheses | Quote changes never become trades. Unknown side keeps complete delta/CVD unavailable. Optional quote-rule inference is explicitly estimated. Hypotheses are not treated as validated exchange evidence. |
| Volume/TPO profiles | Session/day/week/month/composite profiles; developing POC/value area (70% default), HVN/LVN, observed IB, single prints, poor extremes and excess; fixed range and actual visible VWAP chart range; historical profile records with configuration provenance; macro-to-micro value location | Profiles reflect retained observations. Fixed ranges use up to 20,000 retained observations and report incomplete coverage. No full broker-history session bootstrap is claimed. |
| Infrastructure | Independent broker processes; bounded nonblocking IPC; explicit shared worker drop count and fail-closed overflow; 10 ms supervisor polling; separate bounded analytics queue and writer thread; SQLite WAL/batching; cached 250 ms stream; ring buffers; latency percentiles, thresholds, queue/drop/CPU/RSS monitoring | Measured quote replay and unit/integration coverage. Sustained fresh-feed and exchange-depth load acceptance remain unverified. |
| Micro-execution filter | Separate fixed-denominator score; BUY/SELL CONFIRMATION, WAIT, NO TRADE, DATA UNAVAILABLE; freshness/spread/required evidence checks; configuration weights/confidence; advisory default; opt-in additional entry veto checked before candidates/basket creation and again before submission | Default estimated evidence cannot confirm required factors. Missing optional factors cannot inflate confidence. Fresh configuration-matching veto evidence expires within 750 ms and also respects quote age. Reductions retain existing execution protections. |
| Broker isolation | Account/symbol/session caches; source transitions reset DOM history; independent methods and capabilities; preferred exact-symbol broker source saved in this dashboard | Preferences select a single broker; books are never merged. Cross-broker symbol aliases may differ and must be selected appropriately. |
| Dashboard | Four panels in Institutional AI; existing structure view/navigation retained; methods/settings, sources, quality, timestamps, price/bands/POC/value zones, liquidity/delta displays, performance and threshold alerts; responsive/mobile layout | LIVE is reserved for actual eligible observations. Estimated VWAP/profile results use ESTIMATED; stale/disconnected/unavailable states override operational presentation. |
| Acceptance | Mathematical reference tests; protocol, freshness, reconnection, isolation, overflow, configuration/auth tests; browser/mobile tests; native compile; frozen app self-check and compiled-source/asset hashes | Real-money accounts and exchange DOM/trade-side feed acceptance were not tested. No orders were sent for this analytics task. |

Technology choices reused multiprocessing, queues, FastAPI/WebSocket, existing NumPy/MT5 dependencies and SQLite. Numba, ZeroMQ, DuckDB and bulk Parquet were not forced into the application; no measured need for them was established for this quote-only workload.

## Actual broker checks

The read-only feed audit verified XM demo [redacted] (`XMGlobal-MT5 5`) and Vantage demo [redacted] (`VantageMarkets-Demo`). Tested symbols returned zero declared depth, unsuccessful depth subscriptions, and no sampled executed trade updates with positive real volume. Side-related flags on quote updates do not establish executed trades. FX/metals were stale during the Saturday audit.

A later check used separate temporary demo terminals with no trading EA enabled and preserved the original terminals/account controls. Both accounts supplied no advancing BTCUSD quotes to the new processor. Its result remained UNAVAILABLE. `MICROSTRUCTURE-LIVE-DEMO-CHECK.json` records that unsuccessful fresh-data acceptance. Its same-process vendor history calls caused long queue delays; these measurements include a vendor/GIL stall and must not be represented as production isolated-worker latency. `MICROSTRUCTURE-FRESH-DEMO-TICKS.json` consequently contains no accepted fresh dataset.

## Tests and measured performance

- Final Python suite: **235 passed**.
- Ruff: passed. Mypy: passed across **37 source files**.
- Browser suite: **14 passed** during integration; both analytics-specific tests passed again on the final UI, including the recorded-broker preview.
- MQL5 collector: **0 errors, 0 warnings**, compiled using the installed Vantage MetaEditor. The first other MetaEditor failed with a compiler internal error; no failed binary was packaged.
- Frozen Windows self-check: passes Qt imports, spawned worker dependency/error handling and authenticated WebSocket.
- Frozen-source verification: compares compiled code recursively and verifies dashboard/native file hashes. All required microstructure modules are included.

The retained native recordings contain **5,000 BTCUSD quotes per broker**, for 10,000 observations. Replay uses the recorded clock and never treats these observations as current live data.

| Measurement (ms) | XM P50 | XM P95 | XM P99 | Vantage P50 | Vantage P95 | Vantage P99 |
|---|---:|---:|---:|---:|---:|---:|
| Incremental tick processing | 0.132 | 0.218 | 0.363 | 0.132 | 0.224 | 0.373 |
| Full aggregate snapshot | 18.925 | 31.002 | 32.291 | 11.215 | 25.373 | 27.935 |

The first profiling run reached 67 ms at XM snapshot P95. Removing repeated sorting/lookups and temporary neighbor lists reduced it to 31 ms. Snapshots operate on aggregate price bins and are throttled; ticks do not rescan history. Dashboard profiles stream up to 128 levels around POC while full aggregate profiles remain in memory/history, limiting serialization and browser work.

After measurement, this host's provisional replay targets are **tick P95 ≤2 ms** and **per-stream snapshot P95 ≤50 ms**. The UI's aggregate analytics alert default is 100 ms; processing, feed and dashboard thresholds remain separately configurable. These are local targets for the measured workload, not an exchange-feed SLA. A saturated replay used approximately 50 MB RSS and 95% of one CPU core on an 8-logical-CPU host; that is not a steady live-app resource measurement. Fresh feed latency and sustained dashboard P95/P99 acceptance remain unverified.

## Using the release

1. Open the staged executable or the new **DESITRADERPRO EA - Analytics** desktop shortcut after closing the existing app. Keep the whole distribution folder together; the executable needs `_internal`.
2. Connect a broker using the existing account controls, then open **Institutional AI → Market microstructure** and select its exact broker instrument.
3. For current quote-only feeds, use MID + observed quote count. Advancing quotes create ESTIMATED VWAP and profiles. STALE means the quote age exceeds the configured limit; software cannot make an inactive broker quote fresh.
4. Use **Method & settings** for timezone, session start, custom anchor, bin size, profile value area, footprint periods, thresholds and score settings. Applying a new method restarts its observation windows.
5. Leave the micro filter in advisory mode until its available evidence is understood. Enabling the additional entry veto never grants account execution permission or passes basket acceptance. DOM/footprint remain unavailable when the provider does not supply the required data.

The pending “Two broker-confirmed layers and liquidation verified” gate is a separate broker execution acceptance test. This analytics release neither completes it nor enables Start engine through a substitute flag.
