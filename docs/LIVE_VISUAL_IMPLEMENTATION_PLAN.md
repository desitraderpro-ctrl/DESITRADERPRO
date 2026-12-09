# Live visual intelligence: inspected architecture and implementation plan

Prepared 17 November 2026 in response to the user's expanded visual-observation request. This plan extends the delivered numerical ten-agent engine; it does not relax numerical source approvals.

## Inspected boundaries and error causes

The existing entry is launch_desktop.py → desktop.main. PySide6 hosts one owned local React dashboard and lazily created original HeatCharting/Tradfye QWebEngine views. PersistentBrowserProfile and SecureSessionManager retain protected sessions with a profile lock. Existing navigation, authentication and TLS policies remain in force. The QWebChannel is installed only on the owned dashboard and reports workspace geometry. It previously had no read-only vendor observation producer.

InstitutionalSignalService starts in FastAPI lifespan and owns the bounded async command queue. SignalEngine and MasterSignalController calculate approved numerical events and persist institutional signals, rejected candidates and lifecycle audit. The existing authenticated HTTP/WebSocket publisher supplies InstitutionalSignals.tsx. The separate Strategy candidates view reads the existing broker strategy records; such records are not independent institutional confirmations.

| Message | Actual cause / required handling |
| --- | --- |
| NO_APPROVED_INTERFACE_CONFIGURED | institutional-source-approvals.json absent; numerical AdapterRegistry remains unavailable. Add an independent visual capability rather than forge numerical approval. |
| Original Instrument / Provider Unverified | No approved exact numerical SourceApproval.instrument. Visible labels can establish observed identity, separately from verified numerical-provider metadata. |
| Quote / Trade / Book / Reference Unavailable | No corresponding approved numerical events. DOM document text and screenshots may provide visible observations, not exchange executions or order-book provenance. |
| No numerical source clock verified | No permitted source timestamp/offset supplied. Local observation time is measurable; source-clock verification must remain unavailable unless genuinely present. |
| Windows host did not return a valid response | main.tsx API fallback for an unsuccessful HTTP response whose body cannot be parsed as JSON. It does not prove a Qt crash. Replace with status/content-type/network diagnostics; never expose raw response HTML. |
| No verified institutional signals | Mandatory numerical evidence missing. Visual consensus can publish separately labeled observations only after its own freshness, identity, independent-evidence and risk gates. |
| Historical signal accuracy unavailable | No completed verified subsequent-price outcomes; empty or censored samples must remain unavailable. Visual chart proximity does not establish a target hit. |

## Implementation sequence and file ownership

1. Add BrowserObservationEngine to the current browser manager. Read only actual visible DOM/accessibility labels in Qt ApplicationWorld; fall back to a fresh grab of the existing visible QWebEngineView and local OCR where supported. Bound capture concurrency, OCR, timeouts, retries and shutdown. Do not reload a site because observation fails or create duplicate profiles.
2. Add strict visual observation/configuration models, eleven deterministic specialist roles and VisualSignalEngine. Preserve provenance for every displayed value. Structure/momentum/range/trap inferences over sampled prices are interpretations with coverage limits. Suggested trade levels are marked as suggestions; absent balance/contracts cannot produce position size.
3. Extend the current InstitutionalSignalService queue with a trusted Qt-only coalescing mailbox. No vendor-facing ingestion bridge is added. Merge visual snapshots into the existing authenticated publisher and expose operator-only visual configuration and paginated history. Feed admitted verified subsequent quotes to outcome evaluation; never use screenshots as proof of fills.
4. Extend the existing Signals UI and filters with separately labeled visual signals, source capabilities, eleven real health states, WAIT reasons, evidence breakdown, settings and deduplicated notifications. Preserve existing numerical sections and broker strategy records.
5. Run isolated software unit/integration/browser tests. Separately observe the actual vendor sessions and record live acceptance results without injecting fixtures. Build the existing Windows executable, verify source/assets, preserve launch data path and install the update.

## Source and timing contract

Visual observation, visible DOM/accessibility, numerical quotes, verified trades, verified order book and verified provider clocks are independent capabilities. DOM document access is not market depth. Hidden Qt views cannot provide a live screenshot; changing visible DOM text can be tracked while hidden, with this limitation exposed. Capture timestamps do not renew unchanged numerical evidence. Missing values remain unavailable. Repeated unchanged screens cannot create repeated signals.

The target is browser observation at 1000 ms and analysis at 1500 ms, configurable within supported limits. Actual timings must be measured. OCR cold-start latency and browser throttling may exceed those targets. Freshness, bounded work and truthful status take precedence over an unmeasured latency claim.

## Acceptance boundary

Software fixtures are permitted only for isolated unit/contract tests and never count as live vendor acceptance. Completion requires reporting what the actual vendor pages exposed, each agent's real health, and whether a qualifying live setup actually occurred. A live WAIT with missing evidence must not be replaced with a fake BUY/SELL to satisfy a counter.
