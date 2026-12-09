# DESITRADERPRO EA bridge repair

The native bridge and broker-worker integration have been rewritten. The saved DELLI/XM account is now mapped to the installed XM Global MT5 terminal. A backup of the account database was created in the application's local backups directory before that correction.

## Current connection result

The real broker trial reached the XM login stage and returned MT5 error **-6: authentication failed**. No symbol catalog, broker history, or native heartbeat could be verified on that account because XM rejected the saved credentials. The connection is **not yet established**.

Open the updated application, sign in with your existing workspace password, open **Brokers & Accounts**, choose **Update broker password** for DELLI, enter the correct password for the displayed MT5 login and XM server, and choose **Save & reconnect data**. This saves the password using Windows DPAPI and starts the data connection.

If the displayed login/server is not your account, correct the account details by adding the correct account. Broker credentials must be entered in the application, not in chat.

## Changes

- Each account worker starts its own portable broker terminal and verifies the broker login, server, mode, and isolated data directory.
- The worker provisions and attaches the compiled native collector using the documented MQL5 preset directory.
- The default collector uses an authenticated, account/session-bound local MQL5 file-sandbox transport. It needs no network socket allowlist or DLL import. The separately tested loopback socket transport remains available in source.
- The native collector uses bounded broker CopyTicks reads across selected instruments. Full broker symbol discovery and historical bars remain in the Python MT5 worker.
- The full broker catalog is discovered; initially empty subscriptions are populated with actual broker instrument names. Up to 30 instruments can be subscribed simultaneously.
- Markets refreshes the symbol catalog after connection, cancels obsolete account requests, and preserves the chosen chart.
- System Health reports actual worker state, native heartbeats, errors, and data source. Broker IPC errors are distinguished from password errors.
- Data connections restore on application startup after a user requests a connection. Trading remains paused on every startup.
- Broker passwords can be replaced securely without recreating the account.
- Database exports receive unique names, and failed subscription queue submissions leave the stored selection unchanged.

## Validation

- 100 Python tests passed before the credential-update addition; the additional encrypted credential-update test passed. The final full-suite result is recorded in BUILD_INFO.json.
- Python lint and type checks passed.
- Four existing browser tests passed: the product workflow, symbol-discovery recovery, account-switch isolation, and worker-error/reconnect display.
- The additional broker-password update browser test passed.
- The current MQL5 collector compiled with **0 errors and 0 warnings**.
- The real XM connection attempt failed authentication as described above. Passing fixture tests is not evidence of a broker connection.

## Data and execution limits

The application can retrieve the broker's available symbol catalog, selected-instrument ticks/quotes, closed OHLC bars for M1/M5/M15/M30/H1/H4/D1, account snapshots, positions, and recent deal history after a successful login. Broker retention, unsupported instruments, outages, and bounded buffering mean complete lossless tick history is not guaranteed. DOM, trade-side volume, economic news/calendar, and other feeds still depend on broker support and separate implementation.

**Live trading remains locked.** The original order-dispatch, portfolio-risk, recovery, and broker acceptance work is not complete. This repair connects data and does not establish live execution readiness.

