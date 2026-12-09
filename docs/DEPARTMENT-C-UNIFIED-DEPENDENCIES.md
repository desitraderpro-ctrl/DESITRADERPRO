# Department C unified-signal dependency map

| Boundary | Existing implementation | Role in the upgrade |
| --- | --- | --- |
| Department A | `terminal_scalping.py` and its upstream terminal data | Independent strategy events and original trading levels |
| Department B | `orderflow/` and its existing market providers | Independent order-flow events and original trading levels |
| Signal intake | `department_c/adapters.py` | Read-only copy of the source events |
| Market synchronization | `department_c/mt5_reader.py`, `features.py`, `engine.py` | Account-isolated MT5 quotes and existing Binance–MT5 alignment evidence |
| Final publication | `department_c/service.py` and signal streams | Department C validation, publication and query interfaces |
| Basket orchestration | `basket/live.py`, `service.py`, `store.py`, `recovery.py` | Durable per-account fan-out, sizing and reconciliation |
| Broker execution | `worker.py`, `mt5_execution.py`, `execution_store.py` | Account-specific MT5 sessions, submissions and broker outcomes |
| Position management | `basket/live.py`, `capture.py`, `profit.py`, `exit.py` | Existing profit taking, trailing and position lifecycle |
| Desktop UI | `web/src/main.tsx`, `DepartmentCLive.tsx`, `LiveBasketDashboard.tsx` | Signal visibility, account configuration and execution monitoring |

The pre-upgrade tradeable stream published individual A and B events and projected their protective levels around the MT5 quote. The basket also recomputed levels from the current execution price. The unified route must carry inherited levels through both of those boundaries. Binance synchronization evidence, MT5 Bid/Ask and source signal levels represent distinct values.
