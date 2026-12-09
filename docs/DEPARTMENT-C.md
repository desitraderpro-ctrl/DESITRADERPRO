# Department C — Independent XAUUSD signals and authorized MT5 execution

The November 24 upgrade supersedes Department C's previous signals-only policy. Existing Department A/B algorithms, MT5 inputs, broker profiles, credentials and history are retained. Department C keeps its existing 12 deterministic agents and 18 processors. Their findings remain available as diagnostics; they are not a mandatory approval chain for the independent A/B signal feed.

## Independent signal paths

The Department A adapter reads the original nine-agent Terminal scalping service. The Department B adapter reads the original News Hunter Terminal order-flow signal. Their source IDs, timestamps, M1 timeframe, validity, expiration, entry, SL and TP are preserved in the audit. A BUY and B SELL can appear simultaneously. Neither score thresholds nor A/B agreement is required. Missing external XAUUSDT prices and M5/M15 confirmation do not veto an independently valid source signal.

The adapter caches immutable signal versions and reads current signals on its fast path. Full original history remains in the source services and Department C audit inputs. Original signals are never rewritten or turned into fake BUY/SELL rows.

## Actual broker price path

Each broker has a shared authenticated native capture thread. It validates the current account/login/server/session, the native ACK, broker/GMT clock and original frame timestamps. Current Bid/Ask updates reach Department C's separate latest-price cache before its observation queue, diagnostics or database writes. XM uses the verified GOLD alias and Vantage uses XAUUSD. Prices from different accounts or sessions cannot mix.

Captured ticks retain the original broker timestamp, normalized UTC timestamp and a local monotonic arrival timestamp. Native capture is recent-frame sampling from the existing MQL collector, not a complete historical tick-tape claim. Available terminal OHLC is imported independently. An unavailable last-trade price, volume or symbol field stays unavailable.

For each upstream signal, BUY entry uses the selected broker Ask and SELL entry uses its Bid. SL/TP preserve the upstream relative risk distances projected onto that actual MT5 anchor. This is labelled reference geometry, not a learned or fixed-dollar conversion. Broker digits/tick size normalize levels when available; the execution adapter rechecks the actual broker rules. Signal expiration, invalid source conditions, crossed protective references, excessive entry drift, abnormal actual quote jumps and stale Bid/Ask are enforced without consulting a master score.

## Processing and persistence

The independent signal mapper is separate from the existing diagnostic loop. Accepted quote observations, original signals, decisions and actual forward outcomes go to a bounded, independent durable audit writer. It batches SQLite operations and preserves retry batches; a capacity or write failure is explicit and blocks execution. A failed database during shutdown preserves accepted operations in a local pending-audit spool. Such a backlog is not called committed and is never an execution source.

The responsive writer prioritizes original signal events, then quote observations, outcomes/imported bars, and finally diagnostics. It commits batches of up to 32 operations with a 64 MiB SQLite cache and retains durable database settings. The fast mapper checks current source events every 50 ms; existing 12/18 diagnostics use a separate configurable interval, initially 1000 ms. Execution writes the complete original signal snapshot into the existing durable execution journal before broker submission, so slow diagnostic archiving cannot hold up the execution lane.

Native clock verification uses an authenticated CLOCK record or its previously verified current-session offset for at most 60 seconds. Historical tick time is never used to infer a new offset or relabel a stale tick as fresh. Missing/stale CLOCK evidence, old ticks, crossed quotes and account/session mismatches remain explicit rejection conditions.

The per-broker event receiver discounts intervals when its consumer was not polling, preventing an unobserved receiver pause from being treated as a stalled sender. Small frames fail after three seconds without progress during continued polling. Frames of at least 256 KiB use a separate 30-second idle deadline so a full catalog/history transfer cannot repeatedly disconnect a healthy quote channel. The 32 MiB frame limit, immediate EOF/corruption rejection and quote-age safeguards remain enforced. Reconnect diagnostics record the channel, failure type and partial-frame size; raw frame content and credentials are not logged.

No 512-event drain cap remains. Source history import, performance scans and execution-readiness queries run outside the latest-price path. Market input queue depth and audit backlog are separate measurements. New signals need no artificial score confirmation window. Duplicate source IDs cannot submit repeated orders, including after a capture-session change.

## Execution boundary and authorization

Market capture remains read-only. Authorized execution uses the existing official MetaTrader5 broker adapter and durable execution journal, not the capture reader. Department C can submit guarded market orders, and its embedded account controls expose existing pending-order entry, position SL/TP modification, ticket closure, cancellation, broker history and emergency protection. Pending LIMIT/STOP order price/SL/TP modification is added when supported by the broker.

Account authorization verifies the actual login/server/mode/isolated terminal, terminal Algo Trading and external API permission, account expert/trading permission and broker demo acceptance. LIVE authorization still requires the existing explicit identity confirmation and live disclosure. Read access never becomes trade permission merely by changing a label.

Department C automatic submission is off at every startup. Enabling it requires explicit confirmation of the selected account identity, existing account authorization and the account's Auto Bot switch. It submits only actual independently valid source signals. Global emergency stop and account revocation clear Department C automatic submission. The final broker send revalidates permission, quote age, expiry, slippage, protective levels, lot sizing, margin and exposure. Existing daily loss, drawdown and loss-streak limits remain active. Uncertain submissions are not retried.

Emergency stop blocks new entries. The owner can choose to retain positions or explicitly queue cancellation/closure for the selected account. A queued command is not called a fill or closure until actual broker history confirms it. Shadow prediction outcomes stay separate from actual trade results.

## Dashboard and API

Existing broker acceptance may be rerun explicitly for Department C's selected broker symbol. The confirmation displays the instrument and verifies the selected account number before queuing one minimum-volume demo BUY, protective-level modification, and closure of that test position. Broker stop/tick/spread geometry and existing account risk limits still apply. The runner requires an empty selected demo account and keeps automatic submission off; it cannot close positions on another account. A previous broker acceptance is retained as history and does not masquerade as today's execution test.

Account confirmation refreshes read-only broker verification when opened and again before authorization or a demo test. It checks fresh permissions, actual login/server/mode and the account identity hash before submitting consent. An expired review no longer disables the confirmation indefinitely; the backend's ten-second verification gate and all order-time safeguards remain intact. Canceling the verification prevents a later authorization request. A demo symbol selector makes the test instrument explicit.

A successful command acknowledgment is separate from a later dashboard refresh. Slow monitoring cannot turn an accepted request into a false submission failure or invite duplicate orders. A timeout while reading a response body is correctly reported as a timeout rather than malformed JSON with HTTP 200.

The primary dashboard shows actual broker connection, Bid/Ask, freshness, account/permission status, independent A/B streams, a source-labelled final feed, original expiration, mapped protective references and actual execution status. A cookie-authenticated same-origin WebSocket updates the small live view; the short-poll fallback reads only the lightweight live endpoint. Full diagnostics load when requested. Master evidence score panels and thresholds are removed from the primary interface and signal approval.

Finite decimal strings returned by the broker, including point size, balance and equity, are formatted as actual values. Missing, empty and invalid data remain unavailable.

The Department C WebSocket builds snapshots outside the HTTP event loop, so waiting for the signal-state lock cannot stall Workspace authentication or account-control endpoints. The live view selects the 30 inactive display rows before copying them, while preserving all stored source rows and the separate 100-row recent-history view.

| Interface | Behavior |
|---|---|
| GET /api/v1/department-c | Existing diagnostics, settings and lightweight live view |
| GET /api/v1/department-c/live | Current quote and independent signal rows |
| WS /api/v1/department-c/stream | Authenticated same-origin live updates |
| GET /api/v1/department-c/signals/history | Persisted source-labelled signal history |
| POST /api/v1/department-c/signals/{id}/execute | Explicit confirmation, current quote and existing account authorization required |
| POST /api/v1/department-c/execution/auto | Separate confirmed account-scoped automatic switch |
| POST /api/v1/accounts/{aid}/execution/modify-order | Guarded pending-order modification |
| Existing account execution endpoints | Verify, authorize, reconcile, submit, modify, cancel and close |

Logistic Regression and LightGBM remain controlled chronological training options. MODEL NOT TRAINED and absent calibrated probabilities remain until real MT5 outcomes meet the validation contract. Unset commission/slippage estimates do not suppress independent A/B display; actual execution uses the account's explicit broker risk/cost controls. Unknown-cost shadow outcomes are not invented training labels.

## Verification scope

Synthetic contract tests cover opposing A/B signals, score-free publication, missing external/HTF context, source expiry, stale actual quotes, entry drift, 12/18 registry retention, blocked audit commits, owner authorization, duplicate orders across sessions, broker-side expiry/drift checks and pending-order modification/kill protection. Browser replay tests cover simultaneous signals, stale-price execution blocking, explicit order review, diagnostics and mobile overflow. Synthetic tests do not constitute broker acceptance. Actual broker permission and order confirmations must be reported separately after an explicitly authorized demo test.
