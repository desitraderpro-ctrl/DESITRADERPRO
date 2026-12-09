# DESITRADERPRO EA architecture audit and repair

## Scope and release status

The audit compared the existing Windows desktop application with Parts 1–18 of the supplied master architecture. This pass changed broker status persistence, host shutdown and responsiveness, order reconciliation efficiency, Department C diagnostics, and Command Center signal accuracy. Production acceptance is open. In particular, same-account Market and Limit sends still use the official MT5 adapter's synchronous call, and the unified workflow has no broker-confirmed fill from this audit.

## Architecture and acceptance

| Parts | Existing path and finding |
| --- | --- |
| 1–2 | The PySide6 desktop serves the existing React UI from the local FastAPI host. The existing terminal scalping and order-flow services produce A and B signals independently. Both published actual source events during observation. |
| 3–4 | Department C records source IDs, versions, validity, expiry and arrival. It takes the earliest eligible same-direction XAUUSD counterpart within the configured 60-second window and consumes each source once. Pairing uses signal identity, direction, time and validity. Confidence stays in source metadata. |
| 5 | Department C applies the configured field-level authority and compatibility rules, checks direction and broker price precision, and uses the existing Binance–MT5 alignment. Values come from the upstream signals. This pass added visible alignment diagnostics and the source TP values that explain a TP conflict. |
| 6–7 | The main Signals view shows approved Department C pairs. The Department C page also includes A and B diagnostics. Stable pairing and final IDs persist in the unified signal journal. Fixture tests cover replay and duplicate prevention. |
| 8 | The existing Basket A distributor and account workers coordinate approved signals, apply saved account settings, allocate slots, and reconcile order and position evidence. Distribution runs independently of broker sends. Full asynchronous per-account dispatch is incomplete. |
| 9–10 | Basket A has independent Market and Limit switches, per-leg slots and volumes, an aggregate cap and Limit expiry. The MT5 adapter retains separate order and deal tracking. The two legs still enter via sequential `order_send()` calls on one account worker. Real acknowledgements, pending Limit fills and simultaneous sends require acceptance evidence. |
| 11 | Existing Basket A paths cover individual profit-taking, basket profit, partial reduction and trailing stops. MT5 adapter fixtures cover position ownership, partial fills, net profit, trailing and lost responses. These exits had no broker-confirmed example during the audit. |
| 12 | Each broker has its own MT5 account worker, terminal binding, symbol mapping and verification. The broker journals confirmed connections for Vantage demo and XM live. |
| 13 | Worker state and disarm audit now commit together. Account event receivers can retain a journal update through extended contention while quotes have a separate receiver. Health can read worker state during reconnect. Periodic reconciliation skips idle accounts without unresolved orders. Unchanged partial-fill evidence avoids rewriting the journal. The desktop waits for the host lifespan to finish during shutdown. Sustained heavy-load verification remains open. |
| 14 | Existing Department C and Signals pages retain source and approved-result views. Department C adds Binance XAUUSDT reference, synchronization status and timestamp difference. The Command Center final accuracy now measures approved Department C signals, with a separate legacy source and forecast breakdown. |
| 15 | This pass added no database migration or third-party dependency. It used the saved account settings, compatibility policy and symbol mappings. The application's existing restart behavior clears runtime authorization. |
| 16–18 | The automated and broker observations below cover the behavior verified in this pass. Live-broker entry/exit acceptance and concurrent same-account dispatch remain open. |

## Files modified in this audit

| File | Change |
| --- | --- |
| `desitraderpro/app.py` | Atomically handle broker connection events and symbol-map updates, defer replaceable diagnostics, and publish price-alignment evidence on the existing stream. |
| `desitraderpro/db.py`, `desitraderpro/market_cache.py` | Have cache writes yield during contention and separate replaceable cache durability from execution-journal writes. |
| `desitraderpro/execution_store.py` | Commit account status, disarm and audit in one transaction. Use a read connection for command lookup and expose whether a worker has commands to reconcile. |
| `desitraderpro/worker.py` | Keep retryable account-event persistence on the account receiver, decouple health from the reconnect lock, and skip idle execution reconciliation. |
| `desitraderpro/mt5_execution.py` | Handle transient verification journal busy and avoid re-recording unchanged pending partial fills. |
| `desitraderpro/desktop.py` | Let the Windows host run through its shutdown cleanup after the Qt window closes. |
| `desitraderpro/department_c/service.py`, `desitraderpro/department_c/unified.py` | Expose observed synchronization freshness and the source TP on conflict. |
| `web/src/DepartmentCLive.tsx` | Display the Binance–MT5 reference and alignment independently of MT5 quote freshness and final-signal availability. |
| `desitraderpro/performance.py`, `web/src/PerformanceCommandCenter.tsx` | Count only approved Department C pairs in final-signal accuracy and display the evaluated sample size. |
| `tests/test_performance.py`, `web/tests/performance.spec.ts` | Regression coverage for source, approved pair, rejected pair and accuracy display. |
| `tests/test_worker.py` | Cover short and extended journal contention on connection events. |
| `web/dist` | Rebuilt the generated frontend assets. |

Existing Department A and B strategies, Binance transport and order routes, the market synchronization algorithm, the MQL5 collector, and the basket sizing and exit modules were outside the edits. Shared host repairs were exercised by automated tests. The audit did not include a Binance order test.

## Verification

- Full Python regression run started before the final edits and finished with **1,168 passed and 1 skipped**. After the final code edits, **59 targeted Python tests passed** across the focused host, MT5 and performance suites. The latter covered journal contention, host responsiveness, pairing, pending orders and broker-result reconciliation in isolated fixtures.
- **Three targeted Playwright checks passed** for Department C source diagnostics, the unified Signals page and Command Center accuracy. The production frontend build and full repository Ruff check passed.
- On 4 December, Department C observed MT5 XAUUSD and Binance XAUUSDT prices. One captured comparison reported 3767.68 and 3775.16, with a 1,500 ms timestamp difference and a warming alignment buffer. A fresh MT5 quote alone did not establish a synchronized, tradable pair.
- On 5 December around 11:55 IST, both saved MT5 accounts recorded fresh operational permission checks. Vantage demo had 1.31 USD of free margin. XM live on XMGlobal-MT5 12 had 0.00 USD of free margin. Both latest broker snapshots showed zero positions and pending orders. Entries were off.
- The signal journal contained **396 A and 125 B source events** and **28 formed pairs** at the 11:55 IST observation. The conflicts were 9 Entry, 12 SL, 5 TP and 2 additional targets. No final was published. The configured compatibility policy rejected these candidates.
- The Windows host returned HTTP 200 to three local status requests in 125, 156 and 610 ms during the reported check. An earlier startup and reconnect interval reproduced SQLite contention. This does not establish that the 15-second timeout is eliminated under sustained live load.
- The final market-data sample was taken on Saturday with no advancing MT5 XAUUSD quote. Continuous alignment and approved-signal publication on the final revision remain unverified. The audit produced no real or demo order confirmations, pending tickets or fills.

The desktop is open on the earlier running revision. Windows reported user input when attempting to restore the window for the last restart. The final journal retry and accuracy fixes are saved and built. The existing desktop shortcut loads them on the next launch.

## Outstanding acceptance

1. Implement same-account Market and Limit submission that starts both legs before either broker acknowledgement while preserving durable intent, shared allocation and account isolation.
2. Verify an actual approved Department C signal against an execution-enabled demo account with sufficient margin, including the returned broker order or deal IDs and eventual settlement.
3. Verify the native collector reconnect and Windows host responsiveness during an open MT5 session. SQLite contention was observed on the earlier running revision.

