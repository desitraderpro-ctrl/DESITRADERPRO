# Institutional AI order-flow signals

**Current application status — 19 November 2026:** HeatCharting and Tradfye connections have been removed. The application rejects new website events with `EXTERNAL_WEBSITES_REMOVED` and disables browser capture even after saved visual settings are enabled. MT5 data and archived signal provenance remain available. The vendor producer details below describe the earlier integration.

The 17 November visual-observation extension is described in LIVE_VISUAL_IMPLEMENTATION_PLAN.md. Authorized visible DOM and local screenshot/OCR observations now have a separate eleven-agent pipeline and are not gated by the numerical approval file. The numerical requirements below still apply to verified execution/order-book analysis. Visual consensus retains its own provenance, and screenshots do not establish exchange-level quantities, source clocks or outcome fills.

The existing Signals page now hosts an analysis-only XAUUSD M1 research engine. It accepts authoritative, documented numerical events through a local authenticated API, calculates source-specific evidence, publishes signal lifecycle updates, and stores observation history. This module never places, modifies, or closes orders and never imports a broker execution interface.

## Current source capability matrix

The two embedded websites remain original browser documents with isolated authenticated sessions. A loaded website or visible live chart does not establish a numerical interface to Python, event provenance, instrument identity, aggressor-side semantics, or a valid order book. No vendor numerical producer is configured in the delivered package.

| Measurement | HeatCharting public display information | Tradfye public/embedded information | Verified numerical input to this engine |
| --- | --- | --- | --- |
| Live prices / bid and ask | Charting and live markets advertised; exact quote schema unverified | Embedded website exists; exact quote schema unverified | Unavailable for both sources |
| Footprint / bid × ask execution volume | Footprint and per-price bid/ask volume advertised | Numerical capabilities unverified | Unavailable for both sources |
| Aggressive buying / selling | Trade bubbles and aggressive prints advertised | Classification semantics unverified | Unavailable for both sources |
| Bar delta / CVD | Per-bar delta advertised; exact CVD export/reset semantics unverified | Numerical capabilities unverified | Unavailable for both sources |
| Volume profile / POC / VAH / VAL / HVN / LVN | POC advertised; complete profile export unverified | Numerical capabilities unverified | Unavailable for both sources |
| DOM / liquidity / depth | Resting-order heatmap advertised; exact book schema unverified | Numerical capabilities unverified | Unavailable for both sources |
| Imbalance / absorption / icebergs | Stacked imbalances, absorption, icebergs and pulled-wall alerts advertised | Numerical capabilities unverified | Unavailable for both sources |
| Event timestamps / frequency / sequence | Authorized schema and frequency unverified | Authorized schema and frequency unverified | Unavailable for both sources |

Public sources checked on 17 November 2026: [HeatCharting homepage](https://heatcharting.com/), [HeatCharting welcome page](https://heatcharting.com/welcome?next=%2Fchart), [HeatCharting terms](https://heatcharting.com/terms), and the configured [Tradfye entry](https://tradfye.com/). Searches did not identify official market-data API/export documentation for these exact providers. Results for similarly named products on other domains are not evidence about Tradfye.

HeatCharting's welcome page describes commodity markets as perpetuals. A chart labelled Gold therefore does not prove a spot XAUUSD market or broker liquidity. The current approved instrument schema permits explicitly documented `SPOT_GOLD` or `GOLD_CFD` mappings to XAUUSD. Gold tokens, futures and BTC are rejected. Perpetual/futures basis translation is not implemented, so those instruments must not be relabelled to pass validation. Provider quantities remain separate and are never added as a shared order book.

## Approved producer setup

A vendor-specific transport cannot be completed until an official or vendor-approved interface, access entitlement, instrument identity and event semantics are known. The local adapters are validation boundaries for such a producer; they are not implementations of private website APIs.

1. Verify the provider's documented interface and account permission. Establish that executions carry authoritative aggressor sides, that depth is a complete snapshot, and that the source instrument is the permitted gold spot/CFD instrument.
2. Have the operator create `<DTP_DATA_DIR>/analytics/institutional-source-approvals.json` as a JSON array containing at most one approval per source. It contains public metadata only; credentials stay in the authorized producer's existing credential store.
3. Restart the application so the analysis service loads the manifest. A missing, malformed, oversized or duplicate manifest fails closed. The dashboard initially shows `WAITING_FOR_EVENTS` for approved sources.
4. Connect the authorized producer to the local event endpoint using an authenticated Windows operator session. Keep browser cookies and vendor credentials isolated from this module. Preserve the existing local same-origin command boundary.
5. Verify actual event samples and run replay/entitlement tests before enabling use of any live signal. A metadata approval record alone is not proof of a genuine feed or a calibrated strategy.

Each approval has these fields:

| Field | Requirement |
| --- | --- |
| `source` | `heatcharting` or `tradfye` |
| `approved` | `true`, recorded by the operator after verifying permission |
| `documentation_url` | Public credential-free HTTPS documentation URL; no user info, query or fragment |
| `approved_interface` | Name of the documented or approved interface |
| `instrument` | Provider symbol, canonical XAUUSD mapping, provider identity, `SPOT_GOLD`/`GOLD_CFD`, tick size, precision, quantity unit |
| `fields` | Actual supported kinds from `quote`, `trade`, `book`, `reference` |
| `aggressor_method` | `VENDOR_EXECUTION_SIDE`; ordinary tick direction is unsupported |
| `contiguous_sequence` | `true`; the producer must supply a complete ordered normalized stream |
| `clock_offset_ms` | Verified provider-to-application clock correction, applied to source timestamps |

## Local API and event protocol

| Endpoint | Purpose / access |
| --- | --- |
| `GET /api/v1/institutional/snapshot` | Current sources, signals, configuration, latency and simulated observations; authenticated session |
| `PUT /api/v1/institutional/config` | Validated research configuration; Windows operator only |
| `POST /api/v1/institutional/events` | One normalized numerical event; Windows operator only |
| `WS /api/v1/institutional/stream` | Initial snapshot, changes and heartbeat; authenticated session and permitted origin |

Every event supplies `source`, `session_id`, stable `event_id`, contiguous `sequence`, exact approved `instrument`, timezone-aware source `timestamp`, `kind`, and matching `quality`. A fresh stream begins at sequence 1. All event types share the producer's sequence; do not send independently numbered quote, trade and book streams.

| Kind | Quality | Payload |
| --- | --- | --- |
| `quote` | `VERIFIED_QUOTE` | `bid`, `ask`; non-crossed prices on the approved tick grid |
| `trade` | `VERIFIED_EXECUTION` | `price`, positive `quantity`, authoritative aggressor `side` (`BUY`/`SELL`), verified `execution_count` |
| `book` | `VERIFIED_BOOK` | Complete two-sided `levels` snapshot; each level has `BID`/`ASK`, price and nonnegative quantity; unique non-crossed prices, maximum 100 levels |
| `reference` | `VERIFIED_REFERENCE` | Positive verified named prices: previous session/day high/low, support/resistance, POC, VAH, VAL, HVN, LVN or VWAP |

Payload kinds cannot borrow each other's fields. Unknown fields, nonfinite values, bad price grids, wrong identities, unsupported capabilities, stale/future timestamps, conflicting identities, missing sequences and out-of-order timestamps are rejected. Following a coverage gap, the producer must establish a new verified stream with a new session identity and sequence 1; it must not silently skip missing executions. Retrying after timeout or queue saturation requires the exact original event identity and payload, including the original timestamp. Successful duplicate retries acknowledge the event without adding its quantities again.

The input queue is bounded; processing is serialized in a background worker, and dashboard subscribers retain the latest revision. A timeout does not cancel an already accepted event. There is no browser stream interception, undocumented endpoint discovery, or quote-volume reconstruction.

## Evidence and observation limits

The engine computes adjacent diagonal footprint comparisons, stacked imbalances, bar delta, rolling delta, session CVD, divergence/weakening, absorption/exhaustion, execution-backed displayed replenishment, observed volume profiles and M1 structure. It combines five weighted evidence groups for tier A reversal, tier B continuation and tier C profile interaction. Insufficient activity or unavailable required fields cannot produce a confirmed signal. Developing candidates have no confirmed BUY/SELL direction.

CVD and profiles cover executions received since the first observed event, not an assumed complete exchange session. Baselines require 20 comparable completed bars in the configured time-of-day bucket. Cancellations cannot be identified from aggregate snapshots without order-ID events; they are unavailable. Potential iceberg output is an inference from execution-backed replenishment, not verified hidden order quantity.

Provider event age uses the source timestamp plus the configured offset. It is measured age under that clock assumption, not independently measured network latency. Normalization, queue, strategy and publication timings are measured locally; their sample counts and last/p50/p95 values appear in the dashboard. Publication timing measures enqueueing to subscribers and does not include network transfer or browser rendering.

Signals carry event identity, source provenance, evidence, verified quote entry reference, structural invalidation, available targets, research confidence and lifecycle history. Observation coverage gaps invalidate active signals rather than inventing unobserved target/stop outcomes.

Performance statistics describe a one-unit quote-based simulation: BUY enters observed ask and SELL enters observed bid; exits use the opposite quote on first target, stop-reference breach or expiry. Spread is observed; commission per unit and slippage ticks per side are operator-configured, default to zero, and require calibration before interpreting results. Excursions and outcomes use received observations only. PnL units are source price units per simulated unit, not account currency. No statistic is actual account profit or a validated win probability.

Configuration changes reset analysis coverage and invalidate active observations. The separate institutional SQLite store persists signal history and research configuration. Existing broker connection and trading permission settings are not changed by these endpoints.
