# AI Basket Trading Engine V1.0: configuration, API and recovery

This feature is integrated into DESITRADERPRO EA. Broker basket acceptance is pending. The new engine remains OFF on both demo accounts. Live execution requires its own identity-specific authorization and risk disclosure; this delivery does not enable live trading.

## Windows operation

Extract the entire Windows ZIP and run `DESITRADERPRO-EA/DESITRADERPRO-EA.exe`. Keep `_internal` beside the executable. Use the existing workspace password. Runtime data remains under `%LOCALAPPDATA%/DESITRADERPRO-EA`; archives do not include runtime data or broker credentials.

Open **AI Basket Engine**, choose an account, subscribe to exact broker symbols through Markets, and save the account's basket settings. Review the account risk profile separately. Engine ON requires fresh MT5 identity/permission checks, account authorization, ordinary broker demo acceptance, Auto Bot ON, global run permission, an inactive kill switch and successful basket demo acceptance for the broker.

Startup and account reconnection disarm execution. Reauthorize the selected identity and enable its Auto Bot again when trading is intended. Basket controls are tied to the execution generation and must be explicitly enabled again. Existing open baskets continue to be monitored and reconciled when their worker is connected; OFF blocks new entries and layers without promising immediate liquidation. Use the confirmed close actions to request liquidation.

## Configuration reference

All cash amounts use the account currency. Distances use ATR multiples; spread and slippage use broker points. Lots, tick size, tick value, contract size, stop distance and filling permissions are taken from the selected broker symbol.

| Strategy field | Default | Meaning |
|---|---:|---|
| `strategy` | `TREND` | `TREND`, `PULLBACK`, `BREAKOUT`, `MEAN_REVERSION`, `HEDGE` |
| `sizing` | `FIXED` | Fixed lots, risk budget sizing or equity sizing |
| `lot` | 0.01 | Fixed entry size, rounded down to broker volume step |
| `equity_lots_per_1000` | 0.001 | Lots per 1,000 of the conservative equity base |
| `max_layers` | 2 | Filled entry limit, validated from 1 to 10 |
| `max_lots` | 0.03 | Basket volume cap, including pending exposure in validation |
| `risk_percent` | 0.25 | Basket stop-risk percentage, also bounded by account risk and cash maximum loss |
| `min_distance_atr`, `max_distance_atr` | 0.5, 3 | Favorable layer distance range |
| `stop_atr` | 2 | Initial protective distance, enlarged for broker stop, spread and tick constraints |
| `target_cash`, `max_loss_cash` | 5, 10 | Combined cycle net P&L exit thresholds |
| `trailing_activation`, `trailing_distance` | 3, 1 | Peak cycle profit activation and retracement exit |
| `break_even_activation` | 2 | After reaching this gain, a return to nonpositive net P&L triggers exit |
| `max_duration_seconds` | 14,400 | Time exit, validated from 60 to 604,800 seconds |
| `reversal_exit`, `volatility_exit` | true, true | Strong opposing trend and high volatility exits |
| `max_spread_points` | 30 | Additional strategy spread ceiling; account ceiling still applies |

| Account basket field | Default | Meaning |
|---|---|---|
| `symbols` | `[]` | Exact subscribed broker names; maximum 30 |
| `strategies` | One default TREND config | At most five unique independently configured strategies |
| `max_open_baskets` | 2 | Nonclosed cycle limit per account |
| `max_correlated_risk_percent` | 0.5 | Shared-currency/configured-group stop-risk budget |
| `correlation_groups` | `[]` | Optional lists of correlated exact broker symbols |
| `emergency_policy` | `CANCEL_PENDING` | Cancel owned pending exposure; `LIQUIDATE` additionally requests owned basket liquidation |

`BASKET-CONFIG-EXAMPLE.json` contains a complete TREND configuration for EURUSD. It is an example, not an applied account setting. Other strategies receive their own configuration object. HEDGE requires a hedging account and existing opposing exposure from the application's strategy magic number.

The existing `RiskProfile` remains authoritative: default maximum positions 2, positions per symbol 1, entry risk 0.25%, daily loss 1%, drawdown 5%, quote age 500 ms, spread 30 points, slippage 10 points, free margin reserve 20%, per-entry/symbol lots 0.10 and aggregate lots 0.20. Existing configured profiles may differ. A basket's layer limit cannot override `max_per_symbol=1`; two-layer acceptance therefore needs explicit approval of a two-position demo profile.

## Authenticated API

Use the existing local operator session and origin. Paths below are relative to `/api/v1`; `{aid}` is the registered account ID and `{bid}` the basket ID. Accepted requests report intent, not completed broker execution.

| Method and path | Body / result |
|---|---|
| `GET /accounts/{aid}/baskets` | Overview, settings, controls, cycles, analysis, acceptance |
| `PUT /accounts/{aid}/baskets/settings` | Full `BasketSettings` object |
| `POST /accounts/{aid}/baskets/switch` | `{"enabled":true}` or false; ON checks basket acceptance |
| `POST /accounts/{aid}/baskets/layering` | `{"enabled":false}` pauses additional layers |
| `POST /accounts/{aid}/baskets/create` | `{"symbol":"EURUSD","strategy":"TREND","idempotency_key":"unique-request-001"}` |
| `POST /accounts/{aid}/baskets/demo-test` | Creation body plus `"confirmed":true`; demo only, at least two configured layers |
| `POST /accounts/{aid}/baskets/{bid}/close` | `{"confirmed":true}`; sets exit intent |
| `POST /accounts/{aid}/baskets/close-all` | `{"confirmed":true}`; stops this account's engine and requests cycle closes |
| `POST /accounts/{aid}/baskets/{bid}/reconcile` | Requests broker reconciliation after reviewing a recovery hold |
| `POST /accounts/{aid}/baskets/reset` | `{"confirmed":true}`; stops engine and restores default empty-symbol settings |
| `POST /replay/baskets` | `BasketReplayRequest`; research comparison only |

Execution APIs already present expose journal commands, account verification, authorization, ordinary acceptance and audit. Account and basket IDs are checked together. A replay body needs 221–20,000 ascending closed OHLC bars, `tick_size`, `tick_value`, spread in price units, optional slippage, commission per lot per side, swap per lot per day and indexed synthetic fault events.

## Persistent state and recovery

Migration 3 adds `baskets`, indexed by account and state with a unique `(account_id, request_key)`, and `basket_commands`, mapping each journal command to one cycle. Cycle payloads persist the strategy snapshot, side, layers, order/deal/position identifiers, entry reference, metrics, excursions, decisions and exit reason. No manual destructive migration is required.

States are `CREATED`, `ANALYZING`, `ENTRY_PENDING`, `ACTIVE`, `LAYER_PENDING`, `MANAGING`, `EXIT_PENDING`, `PARTIALLY_CLOSED`, `CLOSED`, `ERROR` and `RECOVERY_REQUIRED`. Exit intent is an entry barrier, including API/worker races. Maximum favorable/adverse excursion uses observed cycle net P&L; duration is measured from cycle creation.

After restart or reconnect, the worker resolves command evidence and queries position-specific broker history. Missing positions alone cannot establish closure. Filled cycles close only after remaining positions and orders disappear, entry/exit deal volume balances and no command is queued or uncertain. Cycle net P&L combines floating profit and swap with realized deal profit, swap, commission and fees; deals are deduplicated by broker ticket.

Partial fills and closes retain remaining exposure. UNKNOWN or ambiguous submissions are held for reconciliation and are never automatically resent. Three consecutive rejected close attempts place the cycle on a recovery hold. Review broker identity, permissions, account history and the remaining ticket before requesting reconciliation; clearing a hold does not establish that a prior request failed.

The kill switch blocks new entries and layers across accounts. The default basket policy cancels owned pending orders; configured LIQUIDATE requests owned-position closure as well. Broker confirmation and identity checks still apply. Account OFF, global pause and a kill request do not guarantee that an already submitted order can be recalled.

## Demo acceptance procedure and remaining gate

1. Choose one exact demo identity at a time. Verify fresh broker quotes, hedging mode, terminal permissions, subscribed symbol, margin and all risk limits. Confirm no unrelated exposure can consume the test's two-position allowance.
2. Obtain approval before changing the existing one-position-per-symbol account setting. The user approved this temporary change in this chat; apply it only during an eligible test. Approved test profile: temporarily allow two positions per symbol; keep maximum account positions at two, use EURUSD fixed 0.01 lots, maximum two layers, at most 0.02 basket lots, and retain the existing spread, slippage, daily loss and drawdown limits. All remaining defaults still apply and may reject the test if its stop-risk budget is insufficient.
3. Temporarily stop the selected account's ordinary Auto Bot to prevent competing entries. Retain valid demo authorization. Save the exact approved strategy settings, then call the confirmed demo-test endpoint. This narrow demo path can run while the new engine remains OFF.
4. Let the closed-bar decision engine select the initial entry and require a favorable confirmed second layer. Do not force trades around spread, quote, volume, margin or risk filters.
5. The service requests liquidation after two confirmed layers. Verify both filled entries, mapped position identifiers, every closing deal, zero remaining test positions/orders and realized net P&L against MT5 records.
6. Record `basket_acceptance_v1:<broker-company>` only from broker evidence. Verify the acceptance audit event, restore approved account settings and the user's ordinary Auto Bot preference. Do not turn on live execution.

Saturday Forex quotes were stale at preflight. BTCUSD quotes were fresh but spreads exceeded both accounts' 30-point limit. Both demo profiles allow only one position per symbol. These conditions prevent the required test today; no basket broker orders or basket acceptance reports have been fabricated.

Unit/integration tests cover exit, partial closure, restart, unknown submissions, account isolation and kill-switch behavior using fixtures. Their results do not replace actual broker fault/restart testing. Replay uses a stop-first OHLC approximation and reports open positions separately from realized results. It is not an out-of-sample profitability certificate.

## Acceptance workflow correction

The dashboard now displays read-only broker readiness checks beside Start engine, which remains disabled until basket acceptance is verified. Use Refresh broker checks to request current evidence and Review demo test setup to jump to configuration. The new operator endpoint `POST /api/v1/accounts/{aid}/baskets/preflight` requests a read-only account-worker check and reports `orders_submitted: false`. GET basket status includes `readiness`, with checks and timestamped MT5 quote/spread evidence. The demo-test endpoint rejects insufficient position limits or ineligible broker quotes before creating a cycle. Per-order strategy and risk validation still applies.

