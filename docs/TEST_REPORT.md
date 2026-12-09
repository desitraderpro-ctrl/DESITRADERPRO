# DESITRADERPRO EA — verification report

Date: 13 November 2026. Version: 0.1.0 development build. Platform: this Windows x64 development PC, Python 3.12, installed Chrome and MetaEditor 5.

**This report records a development milestone. Autonomous trading, broker acceptance, Android device installation and VPS operation have not passed release acceptance.** The requirement matrix is the authoritative list of unfinished work.

## Automated source checks

| Check | Observed result | Scope |
|---|---|---|
| Python pytest | 44 passed; one upstream TestClient deprecation warning | Risk sizing/caps, execution contracts, replay/features, tick/protocol validation, real loopback bridge exchange, API roles/origin/auth, Windows DPAPI, backup, worker dependency failure and liveness |
| Ruff | Passed | Backend and Python tests |
| Mypy | Passed, 14 source modules | Backend, desktop and distribution diagnostic |
| TypeScript and Vite build | Passed | Shared production React UI; Vite 7.3.8 |
| Playwright | Operator workflow passed in installed Chrome | Initial password setup, every named screen, account-dialog field protection, kill/reset, sizing calculation, responsive layout and JavaScript page errors |
| Responsive widths | No page-level horizontal overflow at 375, 768, 1024 and 1440 pixels, and 667×375 landscape | Browser viewport emulation; not Android hardware |
| Native MQL5 compile | 0 errors, 0 warnings | MetaEditor compilation of DESITRADERPROEA.mq5; does not prove EA installation, broker authorization or any order fill |
| npm audit | 0 reported vulnerabilities after dependency update | Audit result observed during this build; not a guarantee of security |
| Python dependency consistency | `pip check`: no broken requirements | 24 pinned Windows runtime dependencies |
| Python vulnerability audit | Incomplete | `pip-audit` installation was blocked by PyPI DNS/network failures. No passing audit is claimed |

The browser journey used isolated test data. Test passwords and fixture accounts were not added to the operator's real runtime. The desktop and Android preview PNGs show a fresh workspace, not fabricated trading performance.

## Distribution reliability

The initial portable executable exposed two defects that source-only testing did not catch:

1. An unrelated Poppler `icuuc.dll` from the developer PATH shadowed Windows' ICU implementation and prevented QtCore from loading. The spec now excludes that DLL.
2. NumPy, imported by the compiled MetaTrader5 extension, was missing; Uvicorn's dynamically selected WebSocket library was also missing. The spec explicitly includes both runtime dependencies. The worker now reports a sanitized `DEPENDENCY_UNAVAILABLE` error instead of an unhandled import exception.
3. The build interpreter's SSL implementation requires an accompanying certificate-policy PEM file. It is now included verbatim when present, and Python's matching OpenSSL DLLs are selected explicitly. The distribution probe caught this missing-file defect; the final authenticated WebSocket probe passed after correction.

The supervisor previously emitted heartbeat-timeout events repeatedly after a process had already died. Regression tests now cover one-time death reporting, one-time timeout reporting for a live stalled worker, a 10-second termination grace period and healthy worker behavior. Existing audit records are retained.

`--self-check <report.json>` checks Qt imports, imports NumPy/MetaTrader5/websockets in a **spawned process**, exercises worker startup failure without a broker, and receives a real authenticated health message through a loopback Uvicorn WebSocket. It uses temporary databases and does not access saved accounts. **The repaired executable passed all of these checks.** The observed result is saved beside this report as `PACKAGE_CHECK.json`. The corrected data/DLL files were added to the staged distribution and recorded in the build spec.

## Manual and reference observations

- Supplied logo is retained as the original JPEG and used in sign-in, navigation, mobile header, PWA assets and Windows icon.
- Support email is desitraderpro@gmail.com.
- The 58.967-second supplied video was inspected through sampled frames and detailed views. It guided the charcoal/gold palette, balance card, Auto Bot section, lists and mobile navigation. Its visible simulation reference does not establish real brokerage integration.
- The Windows shell opened successfully after correcting the ICU conflict. A real local account was subsequently added by the owner. Its earlier worker stopped before a usable broker feed was established; saved operator data was preserved during repair.
- The repaired application replaced the previous portable folder, with the previous build retained under the development scratch directory. Database integrity was `ok`; account configuration, operator credential hashes and encrypted vault contents matched their pre-update checksums.
- No trade was submitted by this agent. Automated demo and live arming remain locked.

## Required release evidence still outstanding

1. Successful owner-controlled demo login, exact server/mode/identity, contract discovery, quote/history provenance and positions/deals reconciliation.
2. Protected native-agent deployment and worker bridge lifecycle; native OnTick flow on every selected symbol.
3. Strategy → portfolio risk → durable intent → native check/send → broker fill → protective orders → profit exit → confirmed close, including rejection, partial fill and ambiguous timeout paths.
4. Two different demo brokers simultaneously, terminal ownership/shutdown, reconnect/backoff, restart/reboot and network-failure behavior.
5. Complete multi-timeframe strategy and institutional/quant catalogue, real provider feeds where necessary, realistic tick replay, cost/currency integration, chronological out-of-sample and forward tests.
6. Physical Android PWA install over private HTTPS/VPN; Windows VPS startup and RDP-disconnect tests; measured account capacity and latency.
7. Independent security and dependency review, encrypted backups/restore experience, clean-host installation, signing and distribution compliance review.

See `REQUIREMENTS.md` for the full requirement-by-requirement status. A UI screen, source module, compiled EA or fixture test alone is not proof of a completed trading capability.
