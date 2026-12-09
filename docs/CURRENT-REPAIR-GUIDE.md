# DESITRADERPRO EA repair guide — 16 November 2026

This is the current guide for trace 2a439822720c4f91afca15b3f335ab6b. The existing application, account registry, encrypted credential vault, risk controls and architecture are preserved. The delivery's FINAL-REPAIR-REPORT.md and FINAL-VERIFICATION.json contain the measured release results. Older dated reports remain historical evidence.

## Launch and reconnect

Run Start-DESITRADERPRO-Live.cmd from the delivery folder on this computer. It selects the original runtime data directory. The complete windows/DESITRADERPRO-EA folder is required, including _internal. Close the previous host before launch. Sign in with the existing workspace password.

Saved monitoring connections reconnect automatically. Startup clears every account's authorization and Auto Bot, and pauses new entries. Reconnect is read-only until the operator completes the separate execution workflow. The machine-specific launcher must be adjusted when moving to another computer; DPAPI credentials remain bound to their Windows user/host.

## Native Gold data

The native MQL5 collector uses authenticated account/session-bound file IPC by default. It captures COPY_TICKS_ALL history, tick ordinals, original timestamps, book updates and trade transactions. Version 1.006 includes authenticated fresh-handshake recovery after heartbeat timeout. The Python fallback shares canonical tick identity with native events so the same observation is not counted twice.

XM's discovered Gold symbol is GOLD; Vantage's is XAUUSD. Open Order Flow → Gold / XAUUSD and select the intended broker account. Gold defaults to XM. Inspect the actual quote timestamp and age, the worker/native counters, and the source identity. A heartbeat and a connected terminal never make an old quote fresh. Quotes over two seconds are delayed and over five seconds are stale with the default thresholds.

Broker DOM subscription attempts are implemented. Neither observed broker supplied usable two-sided Gold depth. DOM, heatmap and depth-derived imbalance therefore remain unavailable until real validated depth arrives. Quote-activity footprint/profile/directional estimates use real quote observations and remain labelled estimates. Genuine executed-volume delta requires trade price, size and defensible aggressor classification; it is unavailable for the observed OTC Gold feeds.

PAXGUSDT is a separately selected Binance tokenized-gold reference. It has its own executed trades and depth and never supplies XM execution prices. An authenticated subscription starts this optional public feed. Exchange time is calibrated from three samples, choosing the smallest uncertainty. BiQuote is a separately identified optional quote comparison with no trading authority.

## Account-specific execution

Open Live Execution, select the intended account, and run Verify execution. Review actual login/server/company/mode, terminal binding, broker permissions and risk blockers. Current-terminal attachments may execute only after saved/configured/actual executable and data-directory agreement, unique account binding, exact account identity and fresh permission checks. These are checked again immediately before the broker order call.

Run the built-in minimum-volume demo acceptance independently for a broker when required. This is a broker order round trip, distinct from synthetic regression tests. Live authorization also requires the displayed risk disclosure and valid broker demo acceptance. Authorize the selected account by confirming its displayed identity. Auto Bot remains a separate per-account switch; manual requests have an explicit submit action.

OFF/pause/kill block new entries and never imply existing positions are closed. Reduction and close-all are separate actions. UNKNOWN results require broker reconciliation and are never blindly retried. Unresolved recovery queries cover the entire command journal, independently of the latest-100 UI history. Historic ordinary demo acceptance does not satisfy the separate AI Basket Engine acceptance.

The latest-100 displayed command list reads one committed database snapshot. It does not queue 100 individual reads behind broker-event writes. A concurrent-writer regression verifies that the display can return committed commands while a writer is active; it cannot show that writer's uncommitted command. Submission gates retain their transaction locking.

## Storage and verification

SQLite backups support long Windows database and journal paths. Market-data WAL mode is initialized once, local connections are serialized, and transient BUSY/LOCKED/PROTOCOL write failures retry the same rolled-back batch with unique event keys. Compact covering ID indexes keep retention queries away from large JSON payload pages in both history stores. A guard connection keeps the market WAL open between short transactions. Exhausted retries and queue saturation remain visible as drops; no lossless-capacity guarantee is made. The pre-repair runtime recorded lost batches, which this change cannot retroactively restore.

Ingestion stores the forming and preceding closed footprint bars once per source second. Raw tick history, the full 120-bar chart view and cumulative totals remain available. Quotes skip the SQLite paper-marker query when there are no open paper positions for that source/symbol. Persisted opens are restored at restart, and their stops/targets still mark on the next qualifying quote. The SQLite path is resolved once. These changes reduce repeated work but do not guarantee lossless storage under heavy competing workloads. See the final report for measured drops and freshness.

Use the delivery's packaged self-check for isolated Qt imports, worker failure handling, authenticated WebSocket and Parquet round trip. PACKAGE-SOURCE-VERIFICATION.json compares the executable's embedded Python with final source, and verifies native files. PACKAGE-WEB-VERIFICATION.json compares shipped UI assets by SHA-256. These checks do not prove broker fills or strategy profitability.

## Development references and retained limits

The 14 requested repositories are development references; they are not 14 live price/execution services. Three child agents completed coordinated native, market-data and risk/QA work in the preceding continuation. This continuation integrates, verifies, documents and packages those changes.

Generic MT5 support, Android companion and Windows VPS architecture remain present. Physical Android/VPS deployment, live-money execution, sustained capacity and strategy performance are outside the measured release evidence. See the final report for fresh broker acceptance and runtime observations.
