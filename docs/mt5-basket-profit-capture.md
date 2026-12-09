# XAUUSD basket profit capture

Open **AI Basket Engine → MT5 Basket Engine → Edit settings** for the selected account. The Medium and Aggressive presets default to five logical entries, paced at 750 ms and 250 ms respectively. Existing saved entry counts remain in effect until changed. The new management path applies to paced Department C XAUUSD baskets.

- **Minimum net profit** is the default for each logical entry. Override it per entry when needed. All monetary settings use the account's deposit currency.
- **Whole-basket profit capture** checks confirmed realized net plus estimated net liquidation value for the remaining volume. When the target is reached, the engine records the exit intent, cancels queued entries, and closes the remaining positions. That intent persists if the broker requires more than one attempt.
- **Close independently eligible entries** allows qualifying entries to exit while other entries remain open. With this setting off, individual capture starts only when every open entry currently qualifies. Whole-basket capture remains independent.
- New baskets receive a settings snapshot. **Use saved profit settings for active baskets** applies the account's current capture settings to baskets already using the new path. It does not change the number of entries or resize positions. Existing pre-upgrade baskets retain their previous management path.
- **Adaptive M1 protective stop** uses the true ranges of the 14 most recent closed M1 bars and the last five bars' swing extremes. If that data is unavailable, it uses the existing stop distance or signal stop within the configured and broker limits. **Tight stop** uses a smaller volatility multiplier. Entries that cannot carry a broker-valid protective stop report the broker or configuration reason.
- **Trailing stops** can activate on price movement or an estimated net-profit amount. They can adjust distance with ATR and wait for a stop that can lock the configured minimum. Updates preserve the take-profit and tighten the broker's current stop. **Apply to existing positions** opts an active basket into changed trailing parameters.

## Netting and ownership

A hedging basket manages independent broker positions. A netting basket manages logical entry volumes inside one aggregate position at a time and has one shared broker SL and TP. The engine checks the full position deal history against its own entry commands before reducing aggregate volume. If the symbol already has a position from another basket or another trader, or has working orders, new netting entries are deferred or rejected. A mixed or reversed position requires reconciliation before basket commands can reduce or modify it.

For netting, each entry's mark uses its own fill price. A reduction also needs to meet the threshold at the broker's aggregate basis for the allocated volume. Broker closing P/L is attributed to the entry selected by the close command. An external reduction of previously owned volume is allocated in opening order. Logical entry P/L and broker-basis P/L may differ. The parent basket uses the broker basis, proportional opening costs and swap, and a reserve for expected closing charges.

## Confirmation and latency

The execution journal records intents before submission. The ledger releases volume only when reported position volume and broker deals agree. It applies each closing deal once and resumes position management from broker evidence on restart. An uncertain request remains pending reconciliation when the broker provides no evidence that it filled or failed. A later request can reduce only the confirmed remaining volume.

The monitor shows estimated floating net and confirmed realized net separately. Estimates reflect the executable bid or ask and known charges at evaluation time. Slippage, currency conversion, and fees posted after execution can change the realized result. Charges that MT5 publishes only at the account level cannot be assigned to a basket without a position or deal link.

Timing fields describe observations made by the account worker. Evaluation time measures the broker reads and calculation for the threshold check. Dispatch time counts from threshold detection to submission. Broker response time measures the trade API call. Detection-to-confirmation ends when the worker sees the closing deal in broker history, which may lag the broker's fill. Native tick and trade transaction events can wake the worker early, and the existing timer covers missing events.

## Verification

| Check | Result |
| --- | --- |
| Basket, MT5 execution, native bridge, and worker pytest suites | 213 passed |
| Existing MT5 Basket Engine Playwright suite | 5 passed |
| Ruff on the edited Python files | Passed |
| TypeScript and Vite production build | Passed |

The isolated tests exercised five-entry creation, one through five profitable entries, whole-basket priority with and without earlier realized profit, partial hedging and netting fills, mixed-volume protection, rejected closes, lost responses, duplicate prevention, restart recovery, net accounting, and stop tightening in both directions. This change was verified using synthetic MT5 and isolated application hosts. Demo and live broker acceptance remain pending.
