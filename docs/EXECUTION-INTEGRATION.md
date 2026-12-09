Current workflow and repair: [16 November guide](CURRENT-REPAIR-GUIDE.md). Acceptance records below are dated broker evidence.

# DESITRADERPRO EA execution integration

The existing Python/React application now uses the official MetaTrader5 execution extension inside each isolated account worker. The native MQL5 collector continues to provide market data. Broker permissions, account authorization, and risk checks remain mandatory.

## Actual XM demo acceptance

- Broker: XM Global Limited, server XMGlobal-MT5 5, DEMO account [redacted].
- EURUSD volume: 0.01 lots.
- Entry deal: [redacted]; broker order: [redacted]; price: 1.10323.
- SL/TP modification: broker position re-read confirmed the requested levels.
- Close deal: [redacted]; broker order: [redacted]; price: 1.10304.
- Realized demo P/L: -0.19 in account currency, before any separately reported fees.
- Reconciliation: no remaining acceptance position.
- Invalid-volume order_check: broker rejected with retcode 10014. The invalid order was never submitted.
- Acceptance completed: 2026-11-13T16:14:02.045873+00:00 (21:44 IST, 13 November 2026).
- Execution audit hash chain: valid.
- Final state: emergency kill switch restored, global pause ON, Auto Bot OFF, account authorization revoked.
- No live account was authorized and no live orders were submitted.

Full command requests, broker response evidence, and deal history are in DEMO-ACCEPTANCE.json. That report contains private account identifiers; keep it local.

## Blockers fixed

The old activation endpoints always rejected requests, the worker had no order transport, and authorization/pause were global. The new path provides per-account identity-bound authorization and Auto Bot state, durable idempotent commands, official MT5 order_check/order_send, market and pending orders, SL/TP modification, close/cancel operations, broker deal confirmation, and recovery without automatic retries.

The app-managed XM terminal had also been running without /portable and using a roaming data directory. It was restarted with the application's existing portable configuration. The terminal, account, and broker permission checks then passed. Other running terminals were not changed.

## Use the controls

1. Launch DESITRADERPRO-EA.exe and sign in with your existing workspace password.
2. Open Live Execution. Every account shows its own identity, bridge permission, demo acceptance, authorization, risk, and broker results.
3. Reset the emergency lock in Risk Center when you intend to permit new entries. Reset alone never authorizes an account.
4. Verify execution. MT5 Algo Trading and external Python trading must be permitted by the terminal and broker. If the connected account, server, company, mode, or terminal directory changes, the account is disarmed.
5. For another broker, connect a demo account in its isolated worker and run that broker's minimum-volume demo acceptance. The API accepts an exact broker symbol, and the UI uses the discovered EURUSD alias. A broker without that symbol needs an explicit test symbol supplied to the API.
6. Authorize the selected account by reviewing its broker/server/login/mode and typing its account number. Live authorization also requires accepting the displayed disclosure and prior successful demo acceptance for the broker.
7. Switch Auto Bot ON for that account to enable the existing closed-bar liquidity-sweep/MSS/FVG strategy. Manual order requests have a separate explicit submit button. Account authorization alone does not turn Auto Bot ON.
8. OFF blocks new automatic submissions and invalidates queued entries. An order already sent to the broker may still complete. Kill/pause do not close broker positions. Emergency close-all is a separate confirmed action and reports each broker result.
9. If an order is UNKNOWN, reconcile the broker. No matching history is not proof of non-execution; uncertain entries remain blocked and are never blindly resent.

Account authorizations and Auto Bot switches are cleared at application restart, worker reconnect, identity mismatch, credential change, and account risk-profile change. Broker demo acceptance persists, scoped to the actual broker company and execution adapter version. Account credentials continue to use Windows DPAPI; operator/companion API boundaries remain enforced.

## Risk validation

Default risk is 0.25% of the lower of confirmed balance and current equity. Checks cover daily loss, confirmed-balance peak drawdown, loss streak, open positions plus pending orders, symbol/account exposure, lot caps and volume steps, fresh UTC-calibrated quotes, spread, slippage allowance, symbol order/filling permissions, protective levels, broker profit/margin calculation, and free-margin reserve. Results include broker fill slippage; exceeding the limit disarms the account. No setting guarantees a maximum fill price or maximum realized loss.

## Validation and practical limits

The automated suite includes account isolation/authorization, live disclosure, credential/API boundaries, invalid volume/levels, stale prices, margin/loss rejection, pending/cancel operations, broker fill evidence, unknown-order recovery, expiry/idempotency, OFF synchronization, immutable logs, and a synthetic acceptance round trip. Browser coverage includes independent switches, typed live-account confirmation, and a 390px mobile viewport. Automated fixtures do not establish broker connectivity.

Only XM demo market entry, SL/TP modification, close, invalid-volume check, and resulting history were tested with a real broker in this session. Generic MT5 support is implemented; a second real broker, simultaneous real accounts, pending-order execution on a real broker, and live-account execution have not been verified here. Run acceptance independently for each broker. Strategy profitability, forward performance, and execution latency are not certified by this integration.

Current-terminal attachments start as monitoring connections. The repaired adapter permits execution only after unique saved/configured/actual terminal binding, exact account identity, fresh trading permissions, independent authorization and all risk gates pass. Binding or identity changes disarm the account. The optional automatic profit-exit policy on the separate Profit Exit Monitor page is not part of this execution integration; manual closes and emergency close-all are supported.
