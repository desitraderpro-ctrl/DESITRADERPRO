# AI Basket Trading Engine V1.0: integration and validation report

Date: 14 November 2026. Release status: **BROKER BASKET ACCEPTANCE PENDING**.

The feature has been integrated into the existing DESITRADERPRO EA source, account workers, execution journal, risk controls, SQLite database and React dashboard. It is available for local review and demo acceptance preparation. It must not be represented as fully accepted before the required broker-confirmed basket tests pass.

## Implemented behavior

Persistent independent basket cycles group owned positions by account, exact broker symbol and strategy. Fixed, risk and equity sizing use broker contract calculations. Additional positions require favorable movement plus closed-bar confirmations and remain bounded by basket and account limits. The analyzer exposes deterministic indicators and decision reasons for all requested market regimes.

Combined P&L includes floating/realized profit, swap and reported commission/fees. Basket exits cover target, loss, trailing, break-even, duration, reversal, volatility and account loss/drawdown limits. Exits freeze new layers, journal owned close requests, reconcile residual volume and require broker history before CLOSED. Account settings, controls, decisions and history persist through the existing database and audit system.

The dashboard supplies account selection, overview metrics, cycle cards, position details, engine and layering controls, confirmed individual/account basket closes, configuration and reset. Closed-bar research replay includes costs, synthetic rejection/partial fill/disconnection/spread events and a single-position comparison.

## Local validation

| Check | Result | Scope |
|---|---|---|
| Python suite | 185 passed, including 34 basket cases | Existing functionality, security/authorization, basket states, risk, execution and fixture recovery |
| Ruff | Passed | Declared source/test lint rules |
| Mypy | Passed, 27 source files | Declared type-checking configuration |
| Frontend production build | Passed | React/TypeScript production assets |
| Playwright | 11 passed | Browser workflows, independent accounts, confirmations and responsive basket layout |
| Packaged Windows self-check | Passed | Frozen imports, spawned worker and authenticated WebSocket; see `PACKAGE-CHECK.json` |
| Source/package match | See `PACKAGE-SOURCE-VERIFICATION.json` | Recursive compiled-code comparison for reachable modules, mandatory basket/runtime modules and frontend hashes |
| Archive integrity/hashes | See `BUILD-MANIFEST.json` and `SHA256SUMS.txt` | ZIP CRC checks, payload inventories and download hashes |

An initial executable comparison exposed stale compiled code in four updated modules. A clean-cache build replaces that package; the final verification report is the authority for the delivered executable. `execution.py` is an unused original module absent from PyInstaller's reachable runtime imports. `__main__.py` is the alternative source server entry point. Neither absence excuses a missing required basket/runtime module.

`BASKET-DASHBOARD.png` is a synthetic browser-test preview. Its sample baskets and P&L are not broker trading evidence.

## Broker/runtime evidence and blockers

| Demo identity | Connectivity/permissions | Basket gate |
|---|---|---|
| XM, login [redacted], XMGlobal-MT5 5 | Connected; broker API confirms DEMO and hedging mode | Pending |
| Vantage, login [redacted], VantageMarkets-Demo | Connected; broker API confirms DEMO and hedging mode | Pending |

Both existing ordinary execution demo acceptances predate this feature and remain separate from basket acceptance. Their ordinary Auto Bots were restored to the user's previously requested ON preference after startup disarming. Basket engines remain OFF. Live accounts remain unauthorized. `RUNTIME-STATE.json` records the final observed state and verification time.

Read-only broker preflight found zero positions and pending orders on the two demos. Forex quotes were stale on Saturday. BTCUSD was fresh but spread was approximately 4,000 XM points and 1,697 Vantage points, against an existing maximum of 30. Both account profiles have `max_per_symbol=1`, preventing a second position. Risk caps have not been widened. Basket acceptance has not been recorded and no new basket broker orders were sent in this continuation.

The current accounts initialize successfully using their isolated terminal package-cache paths. The packaged application also connects through its normal configured initialization; no production terminal-path workaround was added.

## Acceptance coverage

| Requirement | Local evidence | Actual basket broker evidence |
|---|---|---|
| Initial entry and confirmed second layer | Journal/mapping fixtures | Pending |
| Combined P&L and costs | Profit/calculation fixtures | Pending |
| Target, loss, trailing and other exits | Parameterized exit fixtures | Pending |
| Liquidation and residual position handling | Broker-shaped execution fixtures | Pending |
| Partial fills/closing and rejected requests | Fault fixtures | Pending |
| Disconnect/restart and duplicate prevention | Durable journal/recovery fixtures | Pending |
| Account isolation and kill switch | API/worker/UI fixtures | Pending with actual basket exposure |
| Final matching MT5 records | Closure-evidence contract fixtures | Pending |

The minimal pending trial is two broker-confirmed EURUSD layers of 0.01 lots followed by broker-confirmed liquidation on each demo, under the two-position profile now explicitly approved by the user. The profile remains unapplied pending fresh market conditions. Market freshness, spread, signal, stop-risk and margin must remain eligible. Additional controlled demo fault/restart scenarios remain part of the final acceptance requirement. Do not manufacture favorable signals or bypass filters to produce a pass.

## Deliverables and operation

`DESITRADERPRO-EA-BASKET-V1.0.1-WINDOWS.zip` contains the clean Windows app and operating documentation. Extract the full archive and run its executable. `DESITRADERPRO-EA-BASKET-V1.0.1-SOURCE.zip` contains updated source, tests, production frontend assets, native resources, dependency lock files and current basket documentation. Development instructions remain in its README.

Archives exclude node_modules, caches, old portable builds, QA/runtime data, broker credentials and obsolete build metadata. Runtime data is retained in the user's existing LocalAppData directory. On a different Windows user or machine, enter credentials through the application's existing account flow.

See `BASKET-CODEBASE-AUDIT.md` for component reuse and implementation limits, `BASKET-ENGINE-GUIDE.md` for configuration/API/recovery/acceptance instructions, and the JSON evidence files for observed facts. No claim of profitability, live execution validation or completed broker basket acceptance is made.

## Acceptance workflow revision V1.0.1

The clickable premature Start action and raw acceptance error were corrected. The running app now exposes broker readiness checks and directs the operator to demo setup. Demo requests reject insufficient limits and stale/excessive-spread quotes before creating a cycle. See BASKET-ACCEPTANCE-FIX.md. The actual running XM demo dashboard was inspected; BASKET-ACTUAL-APP.png shows real broker readiness, not synthetic basket trades.
