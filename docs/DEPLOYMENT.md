# Windows, Android and VPS deployment

## Current release boundary

The application implements independent account authorization, Auto Bot, manual MT5 execution and broker reconciliation. Startup and reconnect remain disarmed. See CURRENT-REPAIR-GUIDE.md and the final delivery evidence; synthetic checks do not certify broker acceptance or profitability.

## Windows PC

Use the portable executable or reproducible Python setup in README. MT5 must come from the broker's official installer. The app creates a separate `terminal64.exe` copy per account in its runtime directory and asks MT5 to run portable. It verifies the actual data directory and refuses an isolation mismatch. Dated demo-broker acceptance exists; each changed execution path still requires its own measured acceptance. Broker-specific configuration and terminal licensing/distribution are not bundled.

First use: create operator password → add demo account → connect read-only → check actual login/server/mode → subscribe discovered symbols → inspect quotes/history/positions. No credentials belong in source or support emails.

The host provisions the compiled native collector, protected account/session token and chart/EA configuration automatically. File-sandbox transport is the default and requires no socket allowlisting or DLL imports. Version 1.006 recovers its handshake after timeout. Native transport does not itself authorize broker execution; the official MT5 worker enforces the account-specific execution gates.

## Android companion

Use a **separate process and port** so a proxy can never grant operator privileges by spoofing a browser origin.

1. In Windows Settings & Audit, set a separate companion password.
2. Install a private VPN overlay on Windows and Android and configure an HTTPS reverse proxy on the private Windows address. Certificates must be trusted by Android. No public port forwarding.
3. Point the proxy only to the restricted listener `127.0.0.1:8766`, never to operator port 8765. Preserve the configured hostname. Set `DTP_REMOTE_ORIGIN` to the exact HTTPS origin.
4. Use a source installation for the companion process and set `DTP_DATA_DIR` to the same runtime used by the desktop. For a packaged desktop, this is `%LOCALAPPDATA%/DESITRADERPRO-EA`.
5. Start `scripts/Start-Companion.ps1`. It binds loopback. Restrict reverse proxy access to your VPN addresses.
6. Open the private HTTPS URL in Android Chrome and install the PWA. Sign in using the companion password.

Companion privileges: view data, run a research sizing calculation, pause entries, activate kill switch. It cannot add broker credentials, connect terminals, arm execution, change risk, export the database, reset the kill switch, or configure passwords. Cookies are Secure/HttpOnly/SameSite Strict on this listener. The service worker caches only the public offline explanation/icon, never API responses or queued commands.

An Android APK is not supplied. Physical installation, notifications and private-network device testing are pending.

## Windows VPS

Use a supported 64-bit Windows VPS. A Linux VPS cannot natively host this MT5 desktop architecture. Size CPU/RAM/disk only after testing real terminal counts. No capacity claims for 5/10/25 accounts are made.

- Use a dedicated Windows user, keep MT5 and the app under the same user context, and keep the interactive desktop session available where the terminal requires it.
- Install broker MT5 terminals locally on the VPS. Re-enter passwords through the app; DPAPI blobs from another Windows user or host are not portable credentials.
- Use Task Scheduler **At log on** under that same user for app startup. Do not assume a Windows service running in Session 0 can safely operate a desktop MT5 terminal.
- Disable automatic sleep and verify operation after disconnecting RDP and after reboot. These are acceptance tests, not assumptions.
- Permit management only over private VPN. Keep app and native IPC loopback-bound.
- After restart, accounts are disconnected and entries paused. Verify and reconcile accounts before any future arming workflow.

This build supplies architecture and reproducible startup instructions; no actual VPS instance, firewall change, VPN or scheduled task has been created.

## Backup and restore

Settings & Audit exports a consistent SQLite online backup and checks database integrity. The file contains private account metadata, positions and audit history but no plaintext broker password or vault secret. The export itself is not encrypted in this build: protect it with encrypted storage. Automatic encrypted backup archives remain in the backlog.

To restore, shut down all operator/companion processes, preserve the current runtime, place a verified backup at the configured database path, and start only one operator host. On a different Windows user/host, broker credentials must be re-entered through the app; use Update broker password and Save & reconnect data on restored profiles. Never delete history merely to bypass a reconciliation problem.

## Troubleshooting

| Symptom | Check |
|---|---|
| Port 8765 in use | Close the prior DESITRADERPRO host; the desktop will not trust an unknown existing listener |
| MT5 authentication failed | Exact broker server, actual demo login/password, broker terminal installation, account permissions |
| DEPENDENCY_UNAVAILABLE | Keep the complete repaired portable folder together; run the packaged self-check documented in README |
| HEARTBEAT_TIMEOUT | Worker stopped publishing for 90 seconds; the host requests stop and terminates a stuck worker after 10 more seconds. Review terminal connectivity before reconnecting |
| Isolation not verified | Portable data path must match the account-specific directory; do not reuse a running account terminal |
| No symbols/quotes | Connect successfully, then subscribe a symbol discovered from that broker |
| No chart | Wait for history retrieval; market/history availability depends on broker |
| Auto Bot does not arm | Verify identity/permissions, broker demo acceptance, account authorization, risk limits and pause/kill state |
| Phone cannot install | Use trusted HTTPS, supported Android Chrome, correct private VPN route and manifest |
| Companion cannot make changes | Intentional role restrictions; use Windows operator console |
| DPAPI fails after moving machines | Re-enter credentials on the new host; do not copy plaintext passwords |

Support: desitraderpro@gmail.com. Include version and redacted error codes only.
