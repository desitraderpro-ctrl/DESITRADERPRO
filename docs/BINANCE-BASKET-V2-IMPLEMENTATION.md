# Binance Basket Engine V2 implementation report

This report covers changes in the existing DESITRADERPRO EA source and frontend build. The running desktop process and its account data were left alone during verification.

## Architecture map

| Area | Existing component | V2 changes |
| --- | --- | --- |
| Department A and B publications | Terminal Scalping and NewsHunterFX read through `basket/pairs.py` | Binance uses the existing source snapshots and provenance. The department algorithms and Department C routing stay independent. |
| Binance signal selection | `basket/futures.py` | Only immutable same-symbol and same-direction A+B pairs can become executable. Individual publications still appear as diagnostics. |
| Signal journal | `db.py` | Migration 9 adds persistent Binance source and final signal tables with unique source consumption. The account and signal key prevents repeat entries. |
| Concurrent execution | `basket/futures_execution.py` | Separate workers per account and contract. An immediate SQLite transaction rechecks account and risk revisions, session state, expiry, duplicate signal IDs, account exposure and available shared budget before any order submission. Signed calls run outside the admission transaction. |
| Account credentials and configuration | `binance_accounts.py` and existing Binance client | Windows DPAPI remains the credential store. The application enrolls production accounts and keeps explicit live activation. Rotation, disconnection and removal check for tracked Futures exposure. |
| Dashboard | Existing Binance Basket Engine | Separate BTCUSDT and XAUUSDT history and execution panels, account-specific contract selection, editable account and contract risk, and account-scoped close requests. |
| Profit and risk data | Existing Binance balance and income snapshots | Displays floating P/L and average entry from exchange position data. Account and symbol daily realized figures use reconciled USDT income. Separately denominated costs are flagged. |
| MT5 reference | `basket/live.py`, `basket/pairs.py` and the existing MT5 execution modules | MT5 position and execution code was preserved. Binance uses exchange-confirmed fills, one-way positions, and basket-level rather than per-ticket protection. |

## Execution details

- The default synchronization interval is 60 seconds between UTC issuance timestamps. The newest source supplies the complete Entry, SL and TP level set, with Department A taking priority for an equal timestamp. The final expires at the earliest source expiry or the configured final TTL. A/B confidence scores do not affect confirmation, ordering or sizing.
- One tracked basket can be active for each account and contract. Exchange snapshot margin may already reflect an active basket, so counting its full reservation until closure can reduce entry capacity. A basket from an earlier build without reservation data must be reconciled before an additional basket is admitted.
- Open **AI Basket Engine → Binance Basket Engine → Binance Futures settings** and select an account. Market and Pending Limit have independent switches for each contract. The first change to either switch replaces that contract's previous execution style. Untouched settings preserve Limit IOC or Market behavior. Turning both switches off disables new entries for the contract.
- With both switches on, the worker sends Market and GTD Limit instructions in the same Binance batch. Exchange results are tracked per order. Pending Limit pricing uses the saved basis-point offset, contract tick size, and fresh bid/ask. The batch shares one combined risk and margin reservation. Actual Market fills can move beyond the quote observed during validation.
- The optional Agentic execution switch applies a deterministic order-book-depth policy. The saved split is attempted first. If visible liquidity cannot cover it, the policy can shift entries to Pending Limit while keeping at least one of each enabled type. It works within the saved entry counts and risk limits. The A+B signal continues to determine direction. The selected allocation is recorded on the basket.
- The worker requests pending-order cancellation at the local expiry or signal expiry, after entry authorization stops, when protection changes, or on a **Cancel Pending Limits** request. Confirmed fills remain under separate position management. The venue requires GTD timestamps more than 600 seconds away, so the exchange backup expiry is approximately 10 minutes after submission. An unavailable host or exchange connection can delay the earlier local cancellation. Fixed stop and take-profit coverage remain in place while limits rest. Exchange trailing starts after the pending entries settle.
- Required margin mode is verified against Binance. The application does not change leverage or margin at the exchange.
- Fixed stop confirmation precedes entry submission. Entry batches, protective orders and reduction requests retain stable client IDs for reconciliation. Unknown outcomes are queried before making any follow-on decision. Restart restores monitoring of tracked exposure while new entries require an explicit start. A basket close request remains pending until position and order recovery confirms closure.
- Daily loss limits rely on a complete, recent USDT income snapshot. Drawdown uses the highest sampled USDT equity. These figures can lag exchange activity.

## Validation and remaining scope

Automated verification uses isolated databases and simulated exchange responses. Public exchange catalogs reported both exact contracts as trading on Binance USDⓈ-M Demo and production. Authenticated demo submission, fills, and closure remain to be verified at Binance. No live trading was activated.

- 105 automated tests passed for Binance Futures, Binance accounts, the database, performance, and basket regression coverage. Fixtures include simultaneous exchange submission, shared-margin contention, and ambiguous submission recovery.
- 251 tests passed for MT5, Department C, and terminal regression coverage.
- Two Playwright tests passed in isolated hosts. TypeScript and Vite built successfully. The targeted Ruff checks passed.

Remaining implementation scope includes staged partial profit booking, break-even and EMA parity, complete basket-level reconciliation of realized P/L, commission and funding, and Binance Futures WebSocket subscriptions for market and private account/order events. The worker uses REST snapshots and reconciliation in this build.

## Modified source files

- `desitraderpro/app.py`
- `desitraderpro/db.py`
- `desitraderpro/binance_accounts.py`
- `desitraderpro/basket/futures.py`
- `desitraderpro/basket/futures_execution.py`
- `desitraderpro/basket/futures_order_agent.py`
- `desitraderpro/basket/futures_signals.py`
- `web/src/BinanceAccounts.tsx`
- `web/src/FuturesAccountControls.tsx`
- `web/src/FuturesBasketDashboard.tsx`
- `web/src/futures-basket.css`
- `tests/test_binance_accounts.py`
- `tests/test_futures_baskets.py`
- `tests/test_futures_execution.py`
- `web/tests/futures-account-controls.spec.ts`
- `docs/BINANCE-BASKET-V2-IMPLEMENTATION.md`

Vite also regenerated the static bundle under `web/dist`.
