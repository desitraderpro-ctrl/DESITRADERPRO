# Original vendor website workspaces

**Current application status — 19 November 2026:** HeatCharting and Tradfye workspaces and their native browser/capture connections have been removed. Institutional AI now offers Analysis and Signals. New website observations and website numerical events are rejected; broker data and stored signal history remain available. The instructions below document the earlier integration for historical reference.

HeatCharting and Tradfye are hosted as original top-level browser documents inside the existing DesiTraderPro Institutional AI page. Select Institutional AI in the sidebar, then choose Analysis, HeatCharting or Tradfye at the top of that page. They are presentation integrations: no vendor data, chart DOM, cookies or credentials are supplied to the EA, MT5 workers or Institutional AI analysis.

## Open and authenticate

1. Launch the updated DESITRADERPRO-EA desktop and sign in to your existing local workspace.
2. Select Institutional AI in the sidebar, then HeatCharting or Tradfye in its workspace selector. Analysis returns to the existing Institutional AI analysis. The native browser opens the original vendor website. Complete authentication directly on that page, including any legitimate vendor sign-in popup.
3. For Tradfye, enter your own authorized access code in its original masked field. Alternatively, focus that website field, select Private code entry, type into the masked native dialog, and choose Send to website field. This inserts text without submitting or saving the code. Complete authentication directly on the website. Passing the beta gate may still require an account sign-in or account creation.
4. Use Reload for a failed document load. Open in browser launches the original entry URL in your default browser. Authenticate there independently; desktop cookies are not exported.
5. Fullscreen or F11 expands the original browser. Exit fullscreen, Esc or F11 returns it to the workspace. Switching sidebar modules retains the website pages and profiles. The sidebar stays accessible in normal workspace mode.

Never put a website password or access code in Python source, settings, logs or chat. The application does not provide a password vault for these websites.

## Browser/session protection

Each vendor has a separate storage and cache directory under `vendor-browser/<vendor>` in the application data directory. `DTP_DATA_DIR`, when set, selects the application data location. The directory ACL allows the current Windows user and Windows SYSTEM. A process lock prevents concurrent use of the same vendor profile. Persistent cookies retain their vendor expiry; session cookies are not forced to survive a clean shutdown. Permissions are requested for each browser session.

Active Chromium storage exists in that protected local directory while the application runs. After pages and profiles close and Chromium finishes pending storage writes, storage is archived and protected using Windows DPAPI. A clean shutdown removes the active copy only after committing the protected archive. A crash or failed sealing operation retains private recovery storage, and reopening prioritizes that newer state. DPAPI archives belong to the current Windows account; do not copy them to another account or machine expecting authentication to transfer. These browser-state archives are not portable deliverables.

Browser event logs rotate at 256 KB with two backups. They contain UTC, vendor name, fixed event identifiers and numeric error codes. Vendor console output, raw URLs, chart content, cookies, authentication tokens and account information are excluded from application logging. The original website itself still controls its own storage, privacy and telemetry policies.

## Network and navigation behavior

JavaScript, WebSockets, WebGL, Canvas, local storage, vendor cookies, PDF viewing and fullscreen use standard QtWebEngine behavior. The application does not change the vendor HTML, CSS or scripts, spoof a browser identity, remove security headers or intercept private requests. TLS certificate errors are rejected. Unsafe schemes, direct IP addresses, local addresses and crossing into the other vendor's profile are blocked. Vendor subdomains and HeatCharting's documented Google authentication host are allowed. Unfamiliar public HTTPS destinations require a choice. Popups remain in the initiating vendor's profile. Up to four are retained. Files require native selection/save dialogs; downloads never open automatically.

Each site has a 45-second document-load timeout and up to two automatic renderer recoveries before requiring manual recovery. A separate unauthenticated public-origin HEAD check runs every 60 seconds, with a 15-second timeout. That check uses no account cookies and reports public HTTPS reachability. Neither a successful HEAD nor a loaded page proves account authentication, live feed health, subscription entitlement or an EA data connection.

## Gold and official data access

HeatCharting publicly advertises gold perpetuals. That does not verify broker XAUUSD compatibility. Exact vendor symbol, instrument type, exchange/provider, price precision, timestamp, timezone and feed status must be checked on the authenticated original site. Tradfye instrument coverage must likewise be checked in its actual account workspace. Do not combine or map feeds without explicit validated symbol mapping.

No official vendor market-data adapter is included. Future adapters require documented APIs or approved interfaces plus verified access and data permissions. Vendor terms and account entitlements govern features and data use; website embedding does not authorize redistribution or private-endpoint access. If a provider rejects embedded authentication or operation, use the provided external browser option and retain the restriction rather than attempting a bypass.

## Dependencies and files

The tested existing Windows environment provides PySide6 6.12.0, including QtWebEngineWidgets, QtWebEngineCore, QtWebChannel and QtNetwork. No new Python or JavaScript package is required. Runtime additions are `vendor_policy.py`, `vendor_sessions.py`, `vendor_browser.py` and `web/src/VendorWorkspace.tsx`. Integration changes are confined to the desktop host, frontend page/navigation declarations, scoped workspace styling and packaging this guide. All original trading components remain separate.
