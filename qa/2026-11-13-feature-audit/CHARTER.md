# Feature audit charter — 13 November 2026

Target: DESITRADERPRO EA 0.1.0 desktop, shared React frontend, authenticated FastAPI, risk/research modules, account workers and packaged runtime. Full feature review requested by the owner. No Git repository is initialized here; base branch and commit workflow are not applicable.

## Boundaries and evidence

- Actual desktop launched against the owner's existing data directory. Owner created the new workspace password themselves. Inspect existing data and retry the configured demo account read-only. Do not export private snapshots into public report artifacts.
- Python/API/browser mutations use fresh owned runtimes under this task's `work/` directory, synthetic passwords and clearly labelled fixtures. No synthetic record enters the owner's database.
- No order submission, broker-position closing, live arming, external support email, VPS provisioning or credential disclosure. Arming endpoints must reject in this version.
- Retain a screen-by-screen matrix and distinguish implemented behavior, failing behavior, missing functionality and external evidence requirements.
- Source commands: task Python `-m pytest -q`, `-m ruff check desitraderpro tests`, `-m mypy desitraderpro`; frontend `npm run build` and existing `npm test` on an isolated host. Each command has a bounded wait/termination policy; browser exploration is bounded to 15 minutes, explicit required feature rechecks continue as needed.

## Contracts

1. Startup/password recovery/authentication: fresh setup, repeat setup rejection, password validation, login/logout, session and companion boundaries. Exit when authenticated actions and unauthenticated rejection are observed.
2. Accounts: encrypted storage, duplicate registration, terminal selection, read-only connection, error/status meaning, symbol subscription, risk persistence and credential revoke in fixtures. Exit when durable effects match responses or blockers are recorded.
3. Markets/intelligence: exact broker symbol selection, all supported bar timeframes, derived feature presentation, provenance, stale feeds and unavailable sources. Use broker data only when verified; test fixture datasets remain labelled.
4. Signals/orders/positions/profit exits: empty and populated presentation; identity, cost, state and idempotency contracts; locked unimplemented orchestration recorded as incomplete.
5. Compounding/risk: Decimal sizing, caps, invalid fields, pause/kill/reset, persisted audit. Never treat a calculator result as execution authority.
6. Strategy Lab: valid imported synthetic history, invalid JSON and timestamps, replay results/history; no invented trading-performance claims.
7. Settings/health/support: backup integrity, audit refresh, companion restrictions, workers/heartbeat, brand assets and exact mailto target without sending email.
8. Android/VPS: responsive layouts, manifest/offline behavior and companion API scope. Physical Android, VPN/HTTPS and VPS are explicitly unverified without those environments.

Tooling: installed gstack QA structure, existing pytest/Playwright tests and Windows Computer Use for the native shell. Optional tooling upgrades/onboarding are outside this app-audit scope. Preserve tooling failures as limitations; never substitute a unit test for a claimed browser observation.
