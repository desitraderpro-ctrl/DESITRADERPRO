
# DESITRADERPRO EA production recovery

## Scope and source checkpoint

Recovery used the build behind the existing desktop shortcut and the saved Windows workspace. The checkpoint contains 379 source and build files and passed archive integrity verification. It is stored in the Codex workspace work directory as `DESITRADERPRO-EA-source-checkpoint-20261205-122411.zip`. The active account and credential stores were outside the checkpoint.

## Dependency map and acceptance

| Stage | Actual path | Status |
| --- | --- | --- |
| Desktop and Windows host | `launch_desktop.py` → PySide6 `desktop.py` → local FastAPI host in `app.py` → React production bundle | Implemented and tested. The startup window shows host progress or a startup failure. The updated host served the rebuilt bundle and authenticated status endpoint. |
| MT5 connections and permissions | `worker.py` → official MT5 binding → `mt5_execution.py` → execution journal | Implemented and tested for startup, account identity and permission verification. A missing terminal-info response now follows the retryable disconnect path. Broker account mode is checked explicitly. |
| Live MT5 data path | Authenticated native collector when active → otherwise verified account-worker events → `department_c/service.py` | Implemented and tested for source selection and isolation. Removed the production fallback's second attachment to the same terminal. New quotes with an obsolete account or session are discarded. The selected native collector was observed on the relaunched build. Fresh XAUUSD quote validation was blocked by the closed broker quote sessions. |
| Department A | `terminal_scalping.py` through `department_c/adapters.py` | Historical independent generation demonstrated by 419 actual A records. The observed current view reported stale terminal executions. Current M1 candles and official terminal executions are required by the existing strategy. |
| Department B | News Hunter and terminal-native order-flow services through `department_c/adapters.py` | Historical independent generation demonstrated by 140 actual B records. Execution timestamp, M1 history, footprint access and warm-up are upstream requirements. Directional score, factor-group agreement and conflict rules belong to the existing B strategy. |
| 60-second synchronization | `department_c/unified.py` and persisted source/pair IDs | Implemented and tested in fixtures for both arrival orders, expiry, replay, instrument and direction. No confidence, DOM or options-gamma requirement was added to pairing. |
| Final signal and inheritance | Department C unified validation → approved output → existing Signals UI | Implemented and tested in isolated data. It applies saved compatibility rules and retains inherited levels. The active signal journal had 28 rejected pairs and zero approved finals. There were 9 Entry, 12 SL, 5 TP and 2 additional target conflicts. |
| Binance XAUUSDT to MT5 XAUUSD alignment | Existing exchange adapter → `department_c/features.py` → final signal freshness checks | Implemented but this revision was not live-verified with advancing quotes. Binding, price calculation and Binance WebSockets were preserved. Executable Bid/Ask remains MT5 data. |
| Account orchestration and execution | `basket/live.py` → persistent distributor → per-account worker → official MT5 `order_send` → result and position reconciliation | Partially implemented. Distribution, per-account settings and journal-backed entry slots are exercised by fixtures. Same-account simultaneous Market and Limit submission is **not implemented**. Existing sends are sequential within a terminal worker. A synchronous SDK response is distinct from a native async submission. |
| Market, Limit and exposure | Existing account switches and saved allocations → broker headroom and price validation → actual order APIs | Implemented but not live-verified in this pass. Both legs use the shared entry count. The official MT5 adapter validates pending order fields. |
| Pending Limit management | Broker active orders and order history → existing Basket A pending table → ticket-scoped cancel endpoint → journal → existing MT5 worker | Implemented and tested in fixtures. The control is restricted to the owning account and basket, with an operator confirmation and a deduplicated command. Opening deal evidence resolves a Limit that fills before its first active-order read. Terminal order history resolves a lost cancellation response. |
| Profit and reductions | `basket/capture.py`, `basket/live.py`, `basket/recovery.py`, `basket/profit.py` | Implemented but not live-verified in this pass. Regression fixtures exercise per-position profit, partial reduction, trailing SL and realized versus estimated P/L. |
| Persistence and permissions | Existing SQLite WAL databases, Basket settings and command/signal journals | Implemented and tested for this change. No schema migration, replacement engine or new provider was needed. The audit did not enable execution account switches, enroll accounts, or change credentials. |

DOM and gold-options gamma indicators are market capability diagnostics. Missing access remains visible and the A+B pairing path does not consult those indicators. The observed stale feed was reported as unavailable, with its last actual observation retained.

## Modified files

- `desitraderpro/desktop.py` adds the startup and failed-start display.
- `desitraderpro/app.py`, `desitraderpro/worker.py`, `desitraderpro/department_c/service.py` and `desitraderpro/department_c/mt5_reader.py` bind Department C fallback feeds to the existing account worker and handle transient terminal responses.
- `desitraderpro/basket/live.py`, `desitraderpro/mt5_execution.py` and `web/src/LiveBasketDashboard.tsx` expose and manage a single pending Limit and reconcile fast fills and lost cancel responses.
- `tests/test_department_c.py`, `tests/test_mt5_execution.py`, `tests/test_live_basket.py` and `web/tests/live-basket-dashboard.spec.ts` cover source isolation, fill/cancel recovery, API ownership and the dashboard action.
- `web/dist` contains the rebuilt bundle. No new runtime module or dependency was added. Department A and B strategy code, Department C compatibility and price synchronization, Binance and native collector implementation were preserved.

## Acceptance evidence

- `pip check`, Ruff and the frontend build passed. **253 targeted Python tests passed**, plus a standalone API test for Limit cancellation scope. **Four Playwright checks passed** using isolated test hosts.
- The full Python regression finished with **1,174 passed and 1 skipped**. The browser-observation Qt fixture emitted a Windows COM diagnostic (0x8001010D) in both the full and isolated runs. The seven cases in the isolated run completed successfully.
- On 5 December 2026 at approximately 12:39 IST the updated local host returned HTTP 200 in 109–516 ms and served the new frontend bundle. The native collector binding was active. Both collectors reported CLOSED from MT5 quote-session data for their mapped gold symbols. No advancing MT5 gold quote was available in that window.
- Both saved MT5 accounts reported fresh operational permission checks. Vantage demo reported 1.31 USD free margin, XM live reported 0.00 USD, and both accounts reported zero open positions and pending orders. The basket engine switches were off.
- No test order was placed on either saved account. Broker-confirmed dual submission, cancellation, partial reduction and trailing with actual filled positions remain to be accepted on a suitable funded demo account with an eligible signal during its trading session.
- Mypy reported the same 16 typing findings on both the source checkpoint and the updated source. These are distinct from the exercised runtime and broker status tests.

