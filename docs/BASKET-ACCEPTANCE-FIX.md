# Basket acceptance workflow correction

Date: 14 November 2026. Status: UI/API workflow fixed; real broker basket acceptance remains pending.

## Issue and correction

Clicking Start engine before basket demo acceptance produced the raw `BASKET_DEMO_ACCEPTANCE_REQUIRED` error. The entry gate was working, but the page did not make the next step easy to find.

Start is now disabled until acceptance is verified. A readiness panel beside the switch explains the required two confirmed entry layers and verified liquidation. It displays account authorization, ordinary broker acceptance, terminal permission, hedging mode, position limits, configured symbols, quote age and spread. Refresh broker checks performs a read-only worker check. Review demo test setup moves directly to the test controls and gives them keyboard focus.

The account worker updates broker preflight evidence periodically. The API rejects a demo test before creating a basket if the account cannot hold two symbol positions, broker checks are missing, quotes are stale, or spread exceeds account/strategy limits. The engine's acceptance, account authorization and risk gates remain enforced. Machine-readable error codes are retained, with an actionable message for the acceptance error.

## Real broker checks

The selected account is XM DEMO login [redacted], not a real-money account. Its actual broker identity, trading permission and hedging mode were verified. Vantage DEMO login [redacted] was independently checked as well. `the local broker verification export` contains direct MT5 evidence; these checks submitted no orders.

Forex quotes are stale on Saturday. Current XM BTCUSD spread is around 4,000 points and Vantage BTCUSD around 1,700 points, above the existing 30-point caps. A separate read-only BTC analysis also reported HIGH_VOLATILITY. Estimated protective loss for two broker-minimum 0.01-lot layers exceeded the current $10 basket budget before additional costs. Risk controls were not widened to produce a pass.

The user's approval for the temporary two-position EURUSD demo profile is retained. It applies only during an eligible acceptance test, with settings restored afterward. Basket engines remain OFF; both ordinary demo Auto Bots retain the authorized ON preference. No real-money account is authorized and no basket broker acceptance is manufactured.

## Verification

- 185 Python tests passed, including 34 basket cases and new broker-readiness/API rejection coverage.
- Ruff passed; Mypy passed for 27 source files.
- Frontend production build passed.
- 11 browser tests passed, including pending acceptance, readable blockers, focused setup navigation, disabled premature execution, independent accounts and responsive layouts.
- The updated Windows executable is checked separately against compiled source and frontend hashes, and through its isolated packaging self-check.

Unit and browser fixtures are not broker execution evidence. The acceptance gate remains pending until actual entries, layers and liquidation are matched against MT5 records, together with the required recovery/fault acceptance scenarios.
