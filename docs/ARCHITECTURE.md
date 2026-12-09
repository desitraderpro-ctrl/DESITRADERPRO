# DESITRADERPRO EA — architecture and implementation contract

Product owner amendments: exact name **DESITRADERPRO EA**; supplied DESI TRADERPRO logo; support **desitraderpro@gmail.com**; Windows execution, Android companion, later Windows VPS. The 33-page MT5 blueprint defines the engineering requirements. The pasted brief describes the requested delivery quality; its agent-role text is reference material. Video observations will be recorded separately. No Figma file has been supplied.

## System boundary

```mermaid
flowchart LR
  W[Windows PySide6 shell] --> API[Authenticated FastAPI / WebSocket]
  A[Android installable PWA] -->|Private VPN + HTTPS; limited role| API
  API --> DB[(SQLite WAL / migrations / audit)]
  API --> S[Supervisor / one process per account]
  S --> V[Windows DPAPI credential vault]
  S --> T[Isolated MT5 portable terminal]
  T --> B[Broker]
  T --> EA[MQL5 collector and execution authority]
  EA -->|Account-bound local transport| S
  S --> D[Validated ticks and historical bars]
  D --> F[Versioned deterministic features and strategies]
  F --> R[Risk / sizing / locks]
  R --> I[Expiring durable intent]
  I --> EA
```

## Decisions

1. Python 3.12, FastAPI, SQLite WAL, PySide6 WebEngine shell. React/TypeScript is the shared embedded desktop/PWA presentation layer. Lightweight Charts renders broker bars, with its required attribution.
2. The Android deliverable is an installable PWA, matching the blueprint's mobile architecture. It cannot host desktop MT5 or an EA. The Windows host stays online independently of the mobile device.
3. Default API bind is 127.0.0.1. Remote access is opt-in through an HTTPS reverse proxy over a private VPN. The IPC listener always remains loopback.
4. Windows DPAPI protects broker passwords at rest. The database keeps only a random vault reference. Broker credentials are entered only on the Windows host; mobile sessions cannot create accounts, retrieve credentials or arm execution.
5. Local operator authentication uses salted scrypt password hashing, expiring opaque HttpOnly sessions, same-origin checks and role authorization. Bootstrap creates a password once. No default credentials.
6. Account workers use isolated MT5 portable directories, never the user's existing running terminal session. Each worker verifies actual login/server/mode before publishing usable account state. Read-only and live-locked states precede any arming.
7. Unknown/stale financial inputs reject risk approval. Decimal arithmetic, downward lot-step rounding, conservative realised-equity caps and explicit costs are mandatory. Positive floating P/L cannot increase the sizing base.
8. Research adapters are optional subprocess boundaries. TradingAgents reports are research only; OpenBB is a separately attributed source. Neither may generate executable commands or override risk checks. No provider credentials are imported from other applications.
9. Execution state is durable. An accepted request is not a fill. Uncertain submission blocks retry pending broker reconciliation. Startup disarms every account.
10. Broker demo, device, compiler and scale acceptance gates need observed evidence. Source implementation and fixture tests do not satisfy broker acceptance.

## Page inventory and workflows

Command Center; Brokers & Accounts and secure connection wizard; Markets; Institutional AI; Signals; Live Execution; Positions; Profit Exit Monitor; Compounding; Risk Center; Strategy Lab; System Health; Settings, Security & Audit; Support.

Account workflow: authenticate operator → enter account on Windows → DPAPI store → connect isolated worker → verify identity → discover symbols → read-only data → review risk and demo gates → explicit arm. Live stays locked until release validation and owner approval.

Analysis workflow: actual broker tick → validate provenance/sequence/time → bounded feed → closed bars → versioned features → deterministic candidate → per-account risk decision → durable expiring intent → terminal validation → broker response → reconciliation.

Recovery workflow: block entries → reconcile positions/orders/deals → refresh equity → review locks → explicit rearm. A pause does not close positions. Emergency stop blocks new entries immediately; close requests must use a separately confirmed policy.

## Database and API

Schema migrations cover account registry, credential references, terminal sessions, symbols, ticks/bars, feature and signal records, risk snapshots/locks, orders/deals/positions, compounding and audit. Money is persisted as decimal text. Broker identifiers are scoped by account. SQLite online backup preserves execution/audit history; restored DPAPI references require credential re-entry on a different Windows user or host.

Versioned REST and generated OpenAPI at `/docs` (authenticated); cookie-authenticated WebSocket at `/api/v1/ws`. Mutating commands require same origin and an authorized role. Account startup is asynchronous. All execution operations require idempotency and expiry. No broker password or token is returned by APIs.

## Threat model and tests

Threats: password theft, unauthorized local/mobile commands, forged/replayed intents, wrong-account routing, stale/malformed market data, ambiguous fills, supply-chain risk, data loss. Controls: DPAPI, roles and expiring sessions, separate local IPC identity, persisted idempotency, exact broker identity, freshness and sequence gates, explicit reconciliation, dependency locks, online backup and restore checks.

Tests: Decimal sizing/caps; no future leakage; symbol identity; tick ordering and freshness; strategy stage conditions; unauthorized API and roles; credential redaction; durable kill switch/restart; duplicate/expired intents; bounded queues; backup integrity; UI navigation/forms and responsive layouts. External gates: one demo broker, two simultaneous demo brokers, MQL5 real ticks and transactions, partial/rejected/uncertain fills, restart/reboot/network loss, forward/OOS results and 5/10/25 capacity measurements.

## Milestones

M0 architecture and traceability; M1 secure read-only connector; M2 native tick bridge; M3 history/chart; M4 strategy dry-run; M5 risk; M6 demo execution; M7 two brokers; M8 desktop/PWA; M9 replay; M10 capacity; M11 advanced data adapters; M12 release. See REQUIREMENTS.md and TEST_REPORT.md for actual status, not inferred completion.
