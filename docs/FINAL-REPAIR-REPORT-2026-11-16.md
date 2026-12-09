# DESITRADERPRO EA final repair report

Trace: 2a439822720c4f91afca15b3f335ab6b. Generated 2026-11-16T18:27:49.206880+00:00.

The existing application was repaired, built and restarted using its preserved runtime directory. This delivery contains the verified Windows package, source, launcher, current guide and measured evidence. No real-money order was sent by this continuation.

## Final validation

| Check | Result |
|---|---|
| Complete final Python suite | 354 passed; one existing Starlette/httpx deprecation warning |
| Complete browser suite | 26 passed, including real public BTCUSDT and PAXGUSDT feeds |
| Type check | No issues in 50 Python source files |
| Ruff | Affected source and regression tests passed |
| Frontend | TypeScript and Vite production build passed |
| Native collector | 1.006; 0 compiler errors, 0 warnings |
| Packaged self-check | Passed isolated Qt, spawned worker failure handling, authenticated WebSocket and Parquet checks |
| Embedded package | 48 application modules, 13 UI files and 2 native artifacts match final source/build |

The public exchange browser acceptance uses genuine exchange events. Synthetic account/authorization/recovery fixtures remain explicitly labelled SIMULATED. Their counts overlap the complete suites and are not added as extra coverage.

## Actual packaged Gold observation

The read-only observation lasted 184.7 seconds and ended at 2026-11-16T18:23:49.859624+00:00.

| Broker | Exact symbol | New Gold records | Latest stored quote age | Freshness |
|---|---|---:|---:|---|
| XM | GOLD | 807 | 0.325 s | FRESH |
| Vantage | XAUUSD | 1087 | 0.776 s | FRESH |

| Broker | Median stored age | Maximum stored age | Fresh samples | Delayed samples | Stale samples | Clock-lead samples |
|---|---:|---:|---:|---:|---:|---:|
| XM | 0.325 s | 1.217 s | 19 | 0 | 0 | 0 |
| Vantage | 0.312 s | 1.002 s | 19 | 0 | 0 | 0 |

Age is measured immediately after each latest-record database read. Negative ages retain the provider's timestamp and are counted separately as CLOCK_LEAD, not as stale quotes. PACKAGED-LIVE-CHECK-FIRST-PROBE.json preserves the first observation, whose sampler measured time before its reads and counted negative ages as stale. The repeated final probe above uses the corrected measurement.

The probe submitted zero broker orders. It observed 0 new execution commands during the interval. Each stream retains original provider timestamps and source identity. Native runtime/control evidence is supplied separately; native transport health and processing freshness are distinct. During simultaneous build/test load, honest STALE states occurred when processing lag exceeded five seconds.

Signed-in desktop evidence at 2026-11-16T18:20:04.814Z displayed storage OK, 25,983 recorded submissions, 0 combined storage/processing drops and 12.97 ms processing p95. These are cumulative runtime-wide counters since package startup, not per-broker Gold totals. System Health showed two workers, API ONLINE and BRIDGE HEALTHY. The transcripts and PACKAGED-UI-HEALTH.json preserve those observations. The first observation recorded real delays up to 7.04 seconds for XM and 8.19 seconds for Vantage, in addition to its negative-age sampling artifact. Every sample in the final repeated observation was fresh. This short observation does not certify sustained lossless capacity.

Neither observed broker supplied usable two-sided Gold DOM. Depth/heatmap and depth-derived imbalance remain unavailable. Quote activity is labelled as an estimate; the OTC Gold feeds did not provide genuine classified aggressor volume. PAXG is an explicitly selected tokenized-gold exchange reference and never replaces XM execution prices. BiQuote remains a separately identified optional quote comparison.

## Repairs included

- Native/Python canonical tick ordinals preserve multiple same-millisecond observations and deduplicate reconciliation; native event provenance remains primary.
- Authenticated native file-bridge timeout recovery resets acknowledgement and performs a fresh HELLO before subscriptions resume; invalid authentication still stops the bridge.
- Empty, one-sided, crossed or stale broker depth cannot advertise a usable DOM or generate depth analytics.
- Gold links the selected broker account to independent execution controls; delayed account/source/UI responses cannot overwrite newer selections or replay.
- Current-terminal execution validates saved, configured and actual path/account bindings, uniqueness and permissions again at the final broker submission boundary.
- UNKNOWN/PENDING/PARTIALLY_FILLED reconciliation spans the entire command journal rather than inheriting the UI's latest-100 limit.
- SQLite online backups support long Windows paths and sidecars. WAL selection occurs once, local connection lifecycles are serialized, and transient write conflicts retain and retry the rolled-back batch.
- Compact covering ID indexes make retention cutoffs independent of large JSON payload pages in both history stores. A guard connection keeps the market WAL open across short reads/writes, avoiding repeated last-connection checkpoint work. The indexes preserve the newest configured count even with sparse row IDs.
- Quote processing bypasses the SQLite paper-marker query when no paper position is open for that source/symbol. The set restores persisted opens on restart and follows order creation/closure under the service lock. Open positions still mark stops/targets on their next qualifying quote. The SQLite path is resolved once rather than on every short transaction.
- Ingestion persists the current and preceding footprint-bar revisions rather than rebuilding 120 chart bars for every symbol/second. Raw tick history, the 120-bar chart view, cumulative totals and profiles remain intact. Profiles compute only the selected time window.
- Optional public PAXG starts on a valid authenticated source subscription. Three clock samples choose the smallest uncertainty for genuine exchange depth freshness.
- Minimal type corrections restore the declared type check. Historical documentation now links the authoritative current workflow.

## Storage evidence and limits

The old running source process recorded 140 dropped storage submissions with OperationalError before its restart. Logs identify SQLite's locking-protocol failure. These lost observations are not retroactively recovered by this repair, and no overall zero-loss claim is made.

The patched source runtime's storage observation is in SOURCE-STORAGE-HEALTH.json. Regression tests verify online long-path backup integrity, 600 records under concurrent read/write access, and retry of a rolled-back protocol failure without duplicate or lost rows. Queues and retries remain bounded; exhausted writes and queue saturation still report degradation.

During the latest simultaneous source/build/test run, storage queue saturation recorded 15985 dropped submissions. SOURCE-LOAD-INCIDENT.json preserves this incident. This is a separate later incident from the 140 historical SQLite failures. The bounded-revision change reduces derived payload costs but does not establish lossless performance under competing heavy workloads. The final committed-record observation measures the actual package. Its displayed storage counters were inspected independently in the signed-in desktop, as recorded above.

PRE-RETENTION-FIX-LIVE-CHECK.json retains the failed packaged probe, including roughly 70-second peak ages. Runtime sampling then identified retention table scans as a major writer bottleneck. RETENTION-INDEX-EVIDENCE.json shows the actual preserved database query plans and one-query timings before/after additive indexes: the footprint cutoff fell from about 491 ms to 0.54 ms and microstructure history from 661 ms to 3.57 ms. These diagnostic timings are not a sustained throughput claim. The final package also retains the WAL across short transactions, with a lifecycle/data-integrity regression.

PRE-PAPER-HOTPATH-FIX-LIVE-CHECK.json retains the next probe's roughly five-second median stored ages. A second runtime profile found the paper-marker connection lock dominating quote processing despite no open paper positions. The final source avoids that synchronous query for empty paper state; regressions confirm persisted opens are restored and close on the next qualifying quote, and that empty-state marking does not touch SQLite.

## Broker execution acceptance

Account-specific verify/authorize/manual/Auto Bot and recovery paths are implemented. Restart clears authorization and Auto Bot and pauses new entries. Live trading still requires the operator's independent account authorization, disclosure, valid broker demo acceptance and risk checks inside the app.

Fresh broker execution evidence or its exact remaining blocker is in EXECUTION-ACCEPTANCE-STATUS.json. Dated XM and Vantage ordinary demo acceptance from 13 November is retained in the existing database/docs. It does not certify a fresh round trip through every changed path. Synthetic tests do not establish broker fills. AI Basket acceptance remains separate from ordinary demo acceptance.

## Files and operation

Run Start-DESITRADERPRO-Live.cmd on this computer with the existing workspace password. Keep the complete Windows folder and _internal together. The launcher uses the original data directory and is specific to this installation. The source archive excludes runtime databases, vaults, caches, node_modules and old portable builds.

The 14 requested repositories are development references, not 14 active trading services. Three child agents completed coordinated native, market-data and risk/QA repairs in the preceding continuation; the primary agent integrated and verified their work. Reference hashes and reports are included.

Physical Android/VPS deployment, sustained account capacity, real-money fills and strategy profitability have not been certified by this work. See REPAIR-GUIDE.md for operation and the dated historical guides for earlier milestones.
