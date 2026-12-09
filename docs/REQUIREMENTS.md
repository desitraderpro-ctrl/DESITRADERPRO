# DESITRADERPRO EA — requirement traceability

**Status: development build; not a complete or production-approved trading system.** Every blueprint requirement remains in scope. This matrix separates runnable features, source implementations, and unfinished work. A compiled agent or fixture test is not evidence of a broker fill.

Legend: **Implemented/tested** = verified locally in the stated scope. **Source/partial** = source exists, but end-to-end requirements remain. **Blocked** = requires external input or evidence. **Pending** = implementation work remains.

| ID / blueprint section | Requirement | Implementation / UI | Status and remaining evidence |
|---|---|---|---|
| BRAND | Exact DESITRADERPRO EA name, original logo, support email | Desktop title/icon, manifest, sign-in, sidebar, support; original asset retained | Implemented; desktop/mobile visual inspection |
| PLATFORM | Windows application, Android access, future VPS | PySide6 shell, FastAPI, responsive installable PWA, restricted companion listener | Windows build and browser responsive checks; physical Android install/VPN/VPS pending |
| VISUAL | Original reference fidelity | `docs/VIDEO_REFERENCE.md`, charcoal/gold theme, balance/Auto Bot/cards/bottom nav | Video inspected; Figma/source HTML/other hidden screens absent; exact fidelity unverified |
| 1–3 | Local-first standalone application with MT5 dependency | `desktop.py`, `app.py`, architecture | Implemented local service/UI; no public binding |
| 2/4 | Secure account wizard and vault | `models.py`, `security.py`, account API, wizard | DPAPI roundtrip, database and API redaction tested |
| 4 | Broker login, exact server/mode/identity, account metadata | `worker.py` official MetaTrader5 initialize/account_info | Source implemented; actual demo credentials must be entered locally |
| 4/10 | One terminal/data directory/OS worker per concurrent account | `worker.py`, account directory, path verification | Source implemented; one and two broker execution tests blocked |
| 4 | Credentials revoke, disconnect, terminal discovery | API revoke/disconnect/discovery; account buttons | API tests cover registry; full UI credential revoke control pending |
| 5 | Native OnTick collection, sequence, provenance | `native/DESITRADERPROEA.mq5`; `bridge.py`; `market.py` | Agent compiles; real loopback parser test passes; automatic credential/agent provisioning and worker wiring pending |
| 5 | Bounded queues, overflow, stale/duplicate/out-of-order rejection | `TickPipeline`, `NativeProtocol`, supervisor queues | Tested with deterministic fixtures and local socket |
| 5 | Polling fallback explicitly labelled | Worker snapshot feed and Markets/System Health | Implemented; cannot claim complete tick capture |
| 6 | Exact broker symbols and full contract properties | `symbols_get`, persisted symbol registry, subscription UI | Source/API implemented; broker validation pending |
| 6 | M1/M5/M15/M30/H1/H4/D1 historical bars and chart | Worker copy_rates_from_pos; Lightweight Charts | Source + UI; broker history evidence pending |
| 6 | Historical tick backfill / export / retention | Bounded in-memory tick retention; DB schema | Tick-range retrieval, disk rotation and archival policy pending |
| 6 | Canonical symbols, broker suffix mappings | Exact broker subscriptions supported | Canonical alias editor, verified cross-broker mapping pending |
| 7 | Primary sweep → displacement → MSS → FVG retracement | `strategy.py`; Strategy Lab; Institutional AI | Deterministic positive/negative fixtures; H1 bar aggregation; M15 context enforcement and live background signal audit pending |
| 7 | Swings, range, FVG, mitigation, invalidation, regime | `features()` and provenance UI | Core subset implemented; ATR uses range proxy; full HH/HL/BOS/CHoCH catalogue pending |
| 7 | BSL/SSL/equal levels, pools, inducement, OB/breakers/OTE/kill zones | Catalogue preserved here | Pending explicit definitions and tests |
| 7 | VWAP, profile, POC/VAH/VAL/HVN/LVN/TPO | Tick-volume VWAP proxy with explicit label; missing real volume unavailable | VWAP helper tested; profile/TPO and UI integration pending |
| 7 | Secondary mean-reversion/trend/breakout/relative-value strategies | No unverified executable strategies enabled | Pending implementation after primary acceptance |
| 7 | DOM/footprint/delta/CVD/absorption/icebergs/heatmap | Institutional AI shows UNAVAILABLE with source requirements | Blocked on genuine broker depth/trade-side source; adapters pending |
| 7 | Quant regression/correlation/Kalman/z-score/EV | Replay expectancy metrics | Advanced quant and cointegration validation pending |
| 7 | Macro calendar, news locks, OpenBB | Separate provider boundary documented; unavailable in UI | Provider selection/credentials and licensed feed integration pending |
| 7 | ML ranking/calibration/drift/governance | Live locked; no fake AI outputs | Research/model pipeline and out-of-sample evidence pending |
| 8 | Default 0.25% risk, 1% daily loss, 5% drawdown, 2/1 positions, 3 losses | `RiskProfile`, `risk_rejections`, Risk Center | Defaults and boundary tests implemented; active broker state integration pending |
| 8 | Decimal stop/cost/tick sizing, downward steps, lot/margin caps | `risk.py`, calculator, audit | Tested; actual currency conversion and broker order_calc_margin wiring pending |
| 8 | Portfolio/broker/symbol/strategy/correlation/news constraints | Missing inputs reject in risk policy | Policy function present; live exposure aggregation pending |
| 8 | Capped compounding only from confirmed balance, no martingale | min(equity, confirmed balance), fixed risk, calculator | Arithmetic tested; post-close automatic snapshots/integration pending |
| 9 | Durable intents, expiry, idempotency, state transitions | `execution.py`, order tables | Fixture tested; orchestration not connected to automatic execution |
| 9 | Final native OrderCheck/OrderSend and identity/spec checks | Compiled MQL5 source, demo-only default-off control | Compilation passes; demo order/reject/partial/ambiguous tests blocked |
| 9 | Fill/close confirmation and reconciliation | Broker position/deal polling; ledger requires evidence | Read-only snapshots exist; transaction linking and pending order reconciliation partial |
| 9 | Profit-trigger exits, net costs, partial-close retry policy | Net-profit helper; Profit Exit Monitor | Cost arithmetic tested; native close command/orchestration pending |
| 9 | Broker-side SL/TP and no timer-forced loss close | Native request validates protective levels | Broker confirmation pending |
| 10 | Heartbeats, disconnect handling, bounded queues | Supervisor | Source implemented; reconnect/backoff automatic recovery and terminal shutdown ownership pending |
| 10 | 1 → 2 → 5 → 10 → 25 scale policy | Gates retained, no scale claims | All broker capacity measurements pending |
| 11 | SQLite WAL, migrations, money text, indexes, audit | `db.py`, migration version 1, schema SQL export | Local DB and online backup/restore integrity tested |
| 11 | Tick retention, encrypted backups, PostgreSQL migration | Bounded tick memory, SQLite online export | Encrypted backup archives, restore UX, retention configuration and PostgreSQL pending |
| 12 | Authenticated typed REST, WebSocket, asynchronous connect | `app.py`, generated OpenAPI | API/security tests; WebSocket health invalidation implemented; full topic stream pending |
| 13 | All named screens and navigation | Shared React app | Navigation exercised in browser; blocked modules clearly labelled |
| 13 | Blue positive / red negative / amber uncertain | CSS semantic tokens | Implemented |
| 13 | Android private companion | PWA manifest, icons, offline page, no API caching; separate scope | Responsive browser tests; Android hardware install and private HTTPS required |
| 14 | Auth, roles, secret protection, same origin, session expiry | `security.py`, middleware, separate companion listener | Local tests pass; OS user binding, multi-device revoke UX, independent security review pending |
| 14 | Live disabled and reauthentication gates | `/arm-live` hard-locked; `/arm-demo` locked pending acceptance | Implemented locks; deliberate live-release workflow not yet implemented |
| 15 | Unit/API/integration/UI/security/replay tests | `tests/`, `web/tests/`, TEST_REPORT | Local evidence recorded; MT5 Strategy Tester / broker / reboot / network / forward tests pending |
| 15 | Latency quantiles, fill metrics, slippage, throughput | System measurements CPU/RAM/heartbeat | Broker latency and throughput benchmarks pending |
| 15 | Realistic replay, chronological/OOS/walk-forward | Conservative closed-bar replay in price units | Determinism/no future slice tested; gaps/slippage distributions/latency/swap/tick fill/OOS pending |
| 16/12 | Windows distribution, install scripts, docs, VPS | Portable EXE, reproducible scripts, deployment/runbook | Local launch evidence; signing/clean-host/VPS acceptance pending |

## Next release-blocking sequence

1. Owner reviews this build and enters one demo account locally; verify broker identity, symbol history and read-only quotes.
2. Complete protected native-agent provisioning, account-worker bridge wiring, multi-symbol chart agents and monitoring. Prove actual OnTick flow.
3. Connect primary multi-timeframe candidate audit to central portfolio risk and ledger; implement native close/transaction reconciliation; test one owner-approved demo order through confirmed close.
4. Prove two different demo brokers simultaneously, restarts, partial/rejected/unknown responses, credential review and private companion hardware access.
5. Complete remaining institutional/quant modules and full realistic replay, run forward/OOS/capacity tests, sign and clean-host validate distribution. Live release remains locked.

No omitted item in this matrix should be interpreted as an accepted scope reduction. The source build is a reviewable milestone, not the final acceptance gate.
