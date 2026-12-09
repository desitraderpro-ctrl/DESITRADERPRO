-- Schema migration v1. Generated from the running application.
CREATE INDEX audit_time ON audit_logs(created);

CREATE INDEX ix_account_signal_decisions_account ON account_signal_decisions(account_id,created);

CREATE INDEX ix_account_signal_decisions_state ON account_signal_decisions(state,created);

CREATE INDEX ix_broker_responses_account ON broker_responses(account_id,created);

CREATE INDEX ix_broker_responses_state ON broker_responses(state,created);

CREATE INDEX ix_close_requests_account ON close_requests(account_id,created);

CREATE INDEX ix_close_requests_state ON close_requests(state,created);

CREATE INDEX ix_compounding_snapshots_account ON compounding_snapshots(account_id,created);

CREATE INDEX ix_compounding_snapshots_state ON compounding_snapshots(state,created);

CREATE INDEX ix_deals_account ON deals(account_id,created);

CREATE INDEX ix_deals_state ON deals(state,created);

CREATE INDEX ix_feature_snapshots_account ON feature_snapshots(account_id,created);

CREATE INDEX ix_feature_snapshots_state ON feature_snapshots(state,created);

CREATE INDEX ix_lot_calculations_account ON lot_calculations(account_id,created);

CREATE INDEX ix_lot_calculations_state ON lot_calculations(state,created);

CREATE INDEX ix_market_bars_account ON market_bars(account_id,created);

CREATE INDEX ix_market_bars_state ON market_bars(state,created);

CREATE INDEX ix_market_ticks_account ON market_ticks(account_id,created);

CREATE INDEX ix_market_ticks_state ON market_ticks(state,created);

CREATE INDEX ix_orders_account ON orders(account_id,created);

CREATE INDEX ix_orders_state ON orders(state,created);

CREATE INDEX ix_positions_account ON positions(account_id,created);

CREATE INDEX ix_positions_state ON positions(state,created);

CREATE INDEX ix_replays_account ON replays(account_id,created);

CREATE INDEX ix_replays_state ON replays(state,created);

CREATE INDEX ix_risk_locks_account ON risk_locks(account_id,created);

CREATE INDEX ix_risk_locks_state ON risk_locks(state,created);

CREATE INDEX ix_risk_snapshots_account ON risk_snapshots(account_id,created);

CREATE INDEX ix_risk_snapshots_state ON risk_snapshots(state,created);

CREATE INDEX ix_signals_account ON signals(account_id,created);

CREATE INDEX ix_signals_state ON signals(state,created);

CREATE INDEX ix_symbol_mappings_account ON symbol_mappings(account_id,created);

CREATE INDEX ix_symbol_mappings_state ON symbol_mappings(state,created);

CREATE INDEX ix_system_events_account ON system_events(account_id,created);

CREATE INDEX ix_system_events_state ON system_events(state,created);

CREATE INDEX ix_terminal_sessions_account ON terminal_sessions(account_id,created);

CREATE INDEX ix_terminal_sessions_state ON terminal_sessions(state,created);

CREATE TABLE account_signal_decisions(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE accounts(
                    id TEXT PRIMARY KEY, broker_id TEXT NOT NULL REFERENCES brokers(id),
                    nickname TEXT NOT NULL, login INTEGER NOT NULL, server TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK(mode IN ('DEMO','LIVE')), status TEXT NOT NULL,
                    credential_ref TEXT NOT NULL REFERENCES credential_refs(id),
                    terminal_path TEXT NOT NULL, symbols TEXT NOT NULL, risk TEXT NOT NULL,
                    snapshot TEXT NOT NULL DEFAULT '{}', created TEXT NOT NULL,
                    UNIQUE(login,server));

CREATE TABLE audit_logs(
                    id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
                    object_id TEXT, payload TEXT NOT NULL, created TEXT NOT NULL);

CREATE TABLE broker_responses(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE brokers(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);

CREATE TABLE close_requests(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE compounding_snapshots(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE credential_refs(id TEXT PRIMARY KEY, provider TEXT NOT NULL, created TEXT NOT NULL);

CREATE TABLE deals(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE feature_snapshots(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE lot_calculations(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE market_bars(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE market_ticks(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE orders(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE positions(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE replays(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE risk_locks(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE risk_snapshots(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied TEXT);

CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE signals(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE symbol_mappings(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE system_events(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);

CREATE TABLE terminal_sessions(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE);