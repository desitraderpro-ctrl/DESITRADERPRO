# News Hunter FX integration

The local terminal adapts the publicly delivered HTML from https://newshunterfx.com/terminal.html, fetched 2026-11-19 (original SHA256 01f3da553d339843a3894a32ad2892a52a8d815962ca043a383eb47f38b3bffd). News Hunter FX retains ownership of its terminal. No license to redistribute or private account backend was established; this is a local user-requested integration. Original account-gated views retain their restrictions.

The automated analysis uses public Binance futures execution trades, synchronized L2 depth, candles and contract metadata, following the terminal's source mappings. BTCUSD maps to BTCUSDT; XAUUSD maps to XAUUSDT. Results retain this provenance. Other terminal public datasets are served through exact read-only proxies or its original direct public connections.

Node.js is bundled to run the public feed service without a separate installation. Its complete third-party license is in vendor/node/LICENSE. Recovered terminal scripts run on a separate localhost origin. EA session or broker credentials are never sent to the service.
