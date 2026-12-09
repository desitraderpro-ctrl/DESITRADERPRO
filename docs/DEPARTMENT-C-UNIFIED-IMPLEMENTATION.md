# Department C unified XAUUSD signal implementation

The existing topology and the integration boundaries are mapped in [the dependency map](DEPARTMENT-C-UNIFIED-DEPENDENCIES.md). Department A's scalping service and Department B's order-flow service continue generating their own events. Department C takes read-only snapshots of those events, records their first observed arrival times, and matches the oldest eligible opposite-department event with the same instrument and side.

## Final signal contract

The default arrival window is 60 seconds. Pairing uses source identity, age, direction, instrument, validity and consumption. Confidence remains attached to the source lineage. A SQLite transaction assigns each source version to at most one pair and stores one stable final ID for a successful pair. Department C honors the earlier source expiry and the configured final-signal lifetime. The existing Basket A journal separately deduplicates distribution and each account's execution requests.

Entry, SL, TP and optional targets use independently configurable A priority, B priority or compatible-level policies. Compatibility defaults to a 0.50 price-unit tolerance and A as the authoritative source when the values agree within tolerance. Mandatory levels must be complete, directionally consistent and compatible with the selected MT5 instrument's price grid. The Basket Engine checks the receiving account's price grid again before submission. Market orders use executable MT5 Bid/Ask while SL and TP retain their inherited values. The Department C diagnostic model and its historical outcomes remain available.

Department C reads the existing Binance–MT5 alignment result, checks its freshness alongside the current MT5 quote and attaches the synchronized reference to the final signal. The WebSocket, the MT5 reader, symbol mapping, tick pipeline and existing reference calculation are unchanged.

## Basket execution and monitoring

The existing Basket A distributor accepts approved Department C pairs. Each account can switch Market and pending Limit orders independently. The legs share the configured basket entry count. Each leg has a per-entry lot setting, and the account can set a ceiling on total intended lots. Limit orders use the inherited entry and a broker-supported expiry. Rejected or expired limits keep their own journal result. Market fills and limit acknowledgements use the existing broker reconciliation path.

The Signals page shows approved Department C pairs, source details, account basket states and the synchronization monitor. The existing basket dashboard shows each leg, broker order or deal ID, reported fills and protective levels. The position manager continues using the existing profit-taking, partial reduction, trailing and trade-history logic. A broker-acknowledged pending Limit can coexist with individual profit monitoring where the existing hedging-account ownership checks pass.

## Files

| Area | Files |
| --- | --- |
| New pairing module | `desitraderpro/department_c/unified.py` |
| Source contract and service | `desitraderpro/department_c/adapters.py`, `config.py`, `service.py`, `desitraderpro/app.py` |
| Basket and broker adapter | `desitraderpro/basket/live.py`, `desitraderpro/mt5_execution.py` |
| Desktop UI | `web/src/UnifiedSignalFeed.tsx`, `main.tsx`, `DepartmentCLive.tsx`, `DepartmentC.tsx`, `LiveBasketDashboard.tsx` |
| Tests | `tests/test_department_c_unified.py`, `test_department_c_streams.py`, `test_mt5_execution.py`, `web/tests/product.spec.ts` |

The upstream strategy engines, Binance feed implementation, Department C market synchronization algorithms, MT5 worker and native transport, and existing basket exit and profit-calculation modules were intentionally left untouched by this update.

## Verification and outstanding acceptance

- The frontend production build and the browser test for one approved signal with expandable source lineage passed. The Department C, Basket and MT5 Python regression run passed all 290 tests. Coverage includes both arrival orders, the 60-second boundary, source replay, policy conflicts, incompatible broker tick grids and all four Market/Limit switch combinations.
- Synthetic MT5 contract tests exercise unchanged inherited SL/TP, use of actual adapter Bid/Ask for the Market request, Limit acceptance or rejection, expiry reconciliation and duplicate distribution prevention. Broker fixtures cannot establish actual execution acceptance.
- In the running desktop host, the existing Binance–MT5 synchronization reported `NORMAL`. A live BUY pair arrived 22.688 seconds apart. Its A entry was 3735.14 and its B entry was 3732.60, so Department C recorded `LEVEL_CONFLICT_ENTRY` under the default 0.50 tolerance.
- Each account uses its existing single MT5 worker. Both legs have independent order state and durable slots, while actual sends within an account are serialized. Simultaneous MT5 API calls that start before the other leg acknowledges remain outside this implementation.
- Actual broker order acknowledgements, fills and multi-broker execution under the new signal contract remain to be verified. The live pairing observation was a rejected candidate. No real order was submitted for this acceptance check.
