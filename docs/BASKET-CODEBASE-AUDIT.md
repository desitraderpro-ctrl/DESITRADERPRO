# AI Basket Trading Engine V1.0: integration audit

Date: 14 November 2026. Product: DESITRADERPRO EA. Status: implementation and local validation finished; broker basket acceptance pending.

## Existing components and integration points

| Concern | Existing component | Integration |
|---|---|---|
| Desktop host | `desktop.py`, `launch_desktop.py`, PySide6 WebEngine | Existing host retained; basket UI is served through the same frontend |
| API and role controls | `app.py`, `security.py` | Account-scoped basket routes use the existing authenticated/operator dependencies and same-origin protection |
| MT5 connection | `mt5_connector.py`, isolated account terminals | Actual login/server/mode and terminal identity remain authoritative |
| Market feed | `bridge.py`, `market.py`, native MQL5 collector | Basket service consumes UTC closed M5 bars; existing tick freshness and broker symbol handling remain in force |
| Strategy | `strategy.py`, `mt5_execution.py` | Ordinary strategy remains available; an enabled basket service takes over the automatic strategy path for its account |
| Risk and sizing | `risk.py`, `models.RiskProfile`, `mt5_execution.py` | Additional basket budgets use the same account profile and broker profit/margin calculations; no alternative order bridge |
| Order journal | `execution_store.py` | Basket entry/close/modify/cancel operations are journaled through the existing adapter; basket ownership mapping is attached atomically |
| Database | `db.py`, SQLite WAL | Additive migration 3 adds basket cycles and command ownership without replacing account, market or execution records |
| Authorization | `execution_store.py` | Fresh verification, identity-bound authorization, demo acceptance, Auto Bot, global pause and kill switch remain execution gates |
| Recovery | `mt5_execution.py`, `worker.py` | Account worker monitors baskets and reconstructs cycle state from broker positions, orders and deal history |
| UI | `web/src/main.tsx`, `style.css` | Account selector, basket controls, overview, cycle cards and position details added through `BasketDashboard.tsx` |
| Audit and monitoring | Immutable `execution_events`, `system_events`, worker health | Basket events use the existing hash chain; structured warnings include account, basket and reason |

## New independently testable modules

- `basket/config.py`: validated account settings, individual strategy configurations and replay/API models.
- `basket/analysis.py`: EMA 9/21/50/200, RSI, MACD, stochastic, volume, confirmed structure, ATR, regimes and deterministic decisions.
- `basket/store.py`: persistent cycles, deduplication, account controls and broker acceptance gate.
- `basket/profit.py`: floating and realized P&L, swap, deal commission/fees, volume, entry averages and duration.
- `basket/risk.py`: cycle risk budget, aggregate stop risk, correlated exposure and per-currency units.
- `basket/exit.py`: favorable-distance layering and dynamic cycle exit decisions.
- `basket/recovery.py`: persistent identifier reconstruction, partial closure and broker-history closure verification.
- `basket/service.py`: orchestration and ownership checks over the original MT5 execution adapter.
- `basket/backtest.py`: closed-bar research replay, transaction-cost assumptions, synthetic faults and single-position baseline.

## Decisions and practical limits

Layering is favorable-direction pyramiding with trend, structure, momentum, volume and volatility confirmation. A losing position alone cannot trigger another layer. Each cycle snapshots one strategy configuration; later account configuration changes apply to new cycles.

Position ownership requires stored basket mappings plus the strategy magic number and broker symbol. Manual and other strategy positions cannot be liquidated through a basket close. Netting accounts are rejected because independent position ownership cannot be maintained safely. Both current demos reported hedging mode through the broker API, regardless of their native window titles.

The deterministic decision engine has no trained ML component. Correlation protection uses shared broker currencies and optional configured groups; it is not a fitted covariance model. Currency units are reported by currency and are not added across incompatible currencies.

Cash exit thresholds are monitored triggers, not guaranteed fill outcomes. Broker protective levels, software exits, costs, gaps and outages can affect realized loss. Pending order execution and stop modification reuse the existing adapter; automated basket entries currently use market orders.

Fixtures verify the implemented recovery and risk contracts. Actual multi-layer basket execution, broker-side partial fills, network interruption and restart recovery still require demo evidence. No profitability or live readiness conclusion follows from local tests.
