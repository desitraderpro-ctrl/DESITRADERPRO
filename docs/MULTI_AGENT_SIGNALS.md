# Internal multi-agent signal intelligence

The subsequent user-authorized visual-observation extension adds an independent eleven-agent visible-evidence pipeline alongside this numerical ten-agent engine. See LIVE_VISUAL_IMPLEMENTATION_PLAN.md for the inspected capture/IPC boundaries and integration. Numerical approvals and data-quality requirements described here are preserved; unavailable numerical APIs do not disable separately permitted visible DOM or local screenshot/OCR observation.

Implementation plan and contract guide prepared 17 November 2026 for the existing DESITRADERPRO EA architecture. The inspected implementation extends the current application and its existing institutional engine. Verification milestones below remain acceptance work until the delivery reports their actual results.

## Inspected application boundaries

| Area | Existing implementation | Integration decision |
| --- | --- | --- |
| Entry point | launch_desktop.py → desitraderpro.desktop.main | Retain the current executable and desktop entry. |
| Desktop | PySide6 QApplication/QMainWindow with QWebEngineView, local Uvicorn/FastAPI host | Run analysis in the existing background service; no GUI-thread calculations or new browser sessions. |
| API startup | desitraderpro.app.create_app lifespan | InstitutionalSignalService already starts and closes here. Extend it in place. |
| Market/broker services | AnalyticsService, OrderFlowService, MarketDataService and Supervisor | Preserve their interfaces, stored configuration and execution permission boundaries. |
| Vendor workspaces | vendor_browser.OriginalWebsiteView / InstitutionalWebsiteWorkspaces | Keep original website documents and persistent authenticated profiles. |
| Vendor session storage | vendor_sessions.SecureSessionManager | Keep protected session storage separate from analytics; do not expose cookies or credentials to internal agents. |
| Desktop communication | QWebChannel bound only to the owned local dashboard | The current bridge reports workspace geometry and visibility. It is not a market-data bridge on vendor pages. |
| Numerical input | institutional.adapters and authenticated local institutional event API | Reuse approval and normalization boundaries. A vendor-approved numerical producer is still required. |
| Analysis state | institutional.engine, calculations, models | Preserve bounded source-specific execution, profile, CVD, depth and signal state; distribute one context to agents. |
| Publication | institutional.routes/service WebSocket snapshots and HTTP fallback | Extend the existing snapshot with agent status, evidence, rejection and audit data. |
| Dashboard | web/src/InstitutionalSignals.tsx inside existing Signals navigation | Add section filters, clickable decisions, rejected records and agent monitor within this component. |
| Persistence/logging | Existing SQLite institutional signal store; Python logging; protected vendor event logs | Persist durable lifecycle and rejection/audit records separately from broker execution state. Log stable error codes without secrets. |

## Event path

1. The Capture agent receives each normalized event once through the existing service input. It records acceptance, duplicate/gap/stale status and distributes only eligible context.
2. The master controller produces a source-specific context containing the event identity, original source timestamp, receive time, exact approved instrument and existing bounded calculation snapshots.
3. Footprint, Delta/CVD, Absorption/Exhaustion, DOM, Volume Profile/Auction and Market Structure/Sweep agents analyze the same event context independently. They do not fetch vendor data themselves.
4. The independent Data Validation agent checks instrument identity, per-field freshness, clock/source alignment and conflicting references.
5. The Filtering agent evaluates a candidate against tier-specific evidence requirements, activity, scores, duplicates, contradictions and entry/invalidation validity. A rejected candidate is retained with reasons.
6. The Final Decision agent independently checks mandatory tier conditions and data quality before allowing confirmation. A high score cannot override missing required evidence.
7. The existing publisher updates Signals with developing/confirmed observations, rejected records, audit stages and measured timings. The existing GUI remains responsive.

## Internal agent contract

Each result carries agent identity, source/event identity, timestamp, availability, decision, reasons, details and measured duration. Missing data is an unavailable result, not a neutral confirmation. The master keeps processed/error counts and last successful updates separately from source connectivity.

| Agent | Inputs and genuine-data requirement | Result |
| --- | --- | --- |
| Capture | Approved normalized quote/trade/book/reference event | Acceptance, duplicate/gap/stale/disconnection status and provenance. |
| Footprint | Authoritative executed quantity/aggressor side and adjacent price bins | Diagonal/stacked imbalance, aggression and directional evidence. |
| Delta & CVD | Authoritative execution stream with session identity | Bar/rolling/session delta, divergence, weakening and acceleration; observed coverage. |
| Absorption & Exhaustion | Aggressive extreme volume, baseline, displacement and structural response | Candidate/strong/high-confluence evidence and confirmation conditions. |
| DOM Intelligence | Genuine complete depth snapshots plus execution matching | Persistence, net pulling/removal, replenishment and labeled potential iceberg inference. Cancellations remain unavailable without order-ID events. |
| Volume Profile | Observed executions and permitted profile references | POC/VAH/VAL/HVN/LVN/VWAP interactions, profile migration and labeled auction acceptance/rejection evidence. |
| Market Structure | Contiguous observed M1 bars and current permitted reference context | Swing breaks, sweeps, displacement, reclaim/rejection and stateful structural change evidence. |
| Data Validation | Exact approved mappings, timestamps and independent source quotes | Source eligibility and explicit missing/conflicting/desynchronized fields. |
| Signal Filtering | Candidate, evidence groups, quality, score, references and identity | Eligible/rejected/developing decision with machine-readable reasons. |
| Final Decision | Analytical results and filtering result | Confirmed BUY/SELL, developing direction, NO TRADE, invalidated or expired classification. |

These agents are deterministic Python analytical components. An agent count does not imply ten LLM calls or ten website fetches. The current user requirement makes market facts and mandatory quality checks authoritative; an optional explanation model must not override them.

## Implemented module and interface mapping

`institutional.agents.MasterSignalController` owns all ten analytical roles. Its ordered fan-out runs Footprint, Delta/CVD, Absorption, DOM, Profile, Structure and Validation once per accepted event context. Filtering and Final Decision then receive the candidate and those analytical results. Calculations are independent of website fetching; the fan-out is deterministic and ordered rather than ten independent data-fetch tasks.

`AgentResult` contains `agent`, `status`, `available`, `approved`, `source`, `event_id`, `timestamp_ms`, `duration_ms`, `bias`, `reasons` and `details`. The timestamp is the analysis time; the Capture details also preserve the original source timestamp. Each role records processed counts, error counts, last successful update, last event and measured duration per source.

`InstitutionalSignalService` owns the bounded asynchronous command queue. Its default capacity is 2,048 commands; one worker passes calculation work to `asyncio.to_thread`, preserving event order without blocking the GUI or HTTP event loop. A full queue or processing timeout produces a retryable failure: the producer must retry the same event identity. Accepted work drains even when the original HTTP caller times out, and exact retries are acknowledged without generating duplicate candidates. Revision subscribers use a bounded latest-revision notification; they do not receive every intermediate rendering snapshot.

| Existing local interface | Access and behavior |
| --- | --- |
| `GET /api/v1/institutional/snapshot` | Authenticated snapshot of sources, signals, latency, agents, agent results, pipeline counters, rejected records, audit and configuration. |
| `GET /api/v1/institutional/history` | Authenticated, bounded pagination for stored signals, rejected candidates and audit; audit supports a signal-ID filter. |
| `PUT /api/v1/institutional/config` | Operator permission; validated analysis configuration through the existing service queue. |
| `POST /api/v1/institutional/events` | Operator permission; strict approved normalized market event input. This is a local input contract, not an invented vendor API. |
| `WS /api/v1/institutional/stream` | Existing session authentication and origin checks; event revision publication with heartbeat refresh for health and session revocation. |

The separate institutional SQLite store retains `signals`, `rejected_candidates` and `signal_audit`. Snapshots expose bounded recent views while the history API queries the durable records. Source observations and calculations remain separate per approved instrument; unsupported quantities are never summed across providers as if they describe one exchange.

Current `Instrument` validation accepts approved spot Gold/Gold CFD mappings to XAUUSD and rejects GC/MGC futures and Gold tokens. Futures/perpetual basis translation is explicitly unsupported in this implementation. It therefore does not use futures DOM as executable spot liquidity or present a fabricated live basis.

## Status and audit semantics

The monitor exposes received/processed events, candidates, rejected/confirmed signals, last update, error counts and measured duration. Agents with missing inputs report Waiting/Unavailable; stale/disconnected feeds cannot appear as Running. The Capture agent may have an active service while both numerical providers are unavailable, so service lifecycle and feed connectivity must be reported separately.

Lifecycle stages are explicit guarded transitions: CAPTURED → ANALYZING → FILTERED → VALIDATED → CONFIRMED → PUBLISHED → ACTIVE, followed by target hit, invalidation or expiry where observed. Rejected/developing paths retain their evidence and reasons and never become confirmed alerts through presentation code. Audit records preserve event identity and source; exact duplicate retries do not create additional candidates or alerts.

## Verification milestones

- Test all ten agent calculations/decisions independently, including missing fields and deterministic errors.
- Test controller distribution, dependency ordering, independent validation and final-decision rejection of invalid evidence.
- Replay both directions and all signal tiers with explicit synthetic/recorded provenance; never load fixtures into the user's live store.
- Exercise stale/future events, duplicates, conflicting identities, gaps, reconnect stream resets, contradictions and high-frequency bursts.
- Verify persistent rejection/lifecycle audit and no confirmed publication from rejected candidates.
- Verify monitor states and click-through evidence/rejection sections in the existing frontend; retain original vendor workspaces and navigation.
- Run regression tests, TypeScript/Vite build, lint/type checks and frozen package integrity/runtime checks before installing the updated desktop shortcut.

## Current capture limitation

Inspection confirms both vendor websites are original QWebEngine documents with their own authenticated sessions. No authorized numerical API, export/stream schema or existing vendor-to-Python producer is configured. The local adapters receive approved normalized events but cannot obtain data from the website merely because its charts are visible.

Therefore the Capture agent can automatically process every genuine event delivered through a configured permitted interface, but automatic HeatCharting/Tradfye numerical collection remains unavailable until that interface and instrument identity are verified. The system must show this condition without inventing endpoints, intercepting private streams, recreating profiles or treating OCR/visual estimates as authoritative executions.

The existing public source findings are in INSTITUTIONAL_SIGNALS.md. HeatCharting advertises order-flow display tools, while its commodity welcome page describes perpetual markets. A displayed Gold chart is not sufficient proof of a spot XAUUSD instrument. Futures/perpetual quantities must not be merged into broker spot liquidity; unsupported instrument mappings stay unavailable.

Provider event age, normalization, queue, processing and publication measurements have separate meanings. An observed source timestamp-to-receive interval also includes provider-clock assumptions; network latency is unavailable unless measured independently. Publication timing measures the application notification operation, not guaranteed arrival or rendering time on a remote client.

## Fourteen-repository use

All fourteen installed repositories/snapshots were consulted as implementation references. Their concrete contributions and source files are documented in the delivery's REPOSITORY-USAGE.md. No fourteen-framework runtime stack is introduced into the event path: provider credentials, model services, additional databases, replacement browsers and external organization servers are not prerequisites for deterministic agent processing.

Threshold calibration and out-of-sample market validation require genuine dated data. Replay/unit success verifies implementation behavior; it does not establish a calibrated probability of profit or production market performance.
