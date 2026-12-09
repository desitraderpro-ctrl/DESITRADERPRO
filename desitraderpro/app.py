import asyncio
import json
import os
import queue
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import uuid4

import psutil
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .basket import live as live_baskets
from .basket import pairs as pair_baskets
from .basket.backtest import basket_replay
from .basket.config import (
    BasketConfirmation,
    BasketCreate,
    BasketDemoTest,
    BasketReplayRequest,
    BasketSettings,
    BasketSwitch,
)
from .basket.store import BasketManager
from .db import Database, DatabaseWriteBusy, utc_now
from .department_c.mt5_reader import WORKER_MARKET_INTERFACE, NativeCaptureManager
from .department_c.service import DepartmentCService, register_department_c
from .execution_store import ExecutionBlocked, ExecutionStore
from .institutional.routes import register_institutional
from .institutional.service import InstitutionalSignalService
from .market import TIMEFRAMES, TickPipeline
from .market_cache import MarketCacheWriter
from .microstructure.config import AnalyticsConfig
from .microstructure.runtime import AnalyticsService
from .models import (
    AccountCreate,
    AutoTrading,
    Bar,
    ExecutionAuthorization,
    Login,
    OrderRequest,
    PendingOrderModification,
    PositionModification,
    ReplayRequest,
    RiskProfile,
    SizeRequest,
    Tick,
    TicketAction,
)
from .mt5_connector import probe_terminal, utc_iso
from .newshunter import NewsHunterService, register_newshunter
from .orderflow.routes import register_orderflow
from .orderflow.service import OrderFlowService
from .performance import BinancePerformanceHistory, DashboardSnapshots
from .performance import report as performance_report
from .risk import size_position
from .security import Sessions, Vault, password_hash, verify_password
from .strategy import features, replay
from .worker import Supervisor

ROOT = Path(__file__).resolve().parents[1]


class Confirmation(BaseModel):
    confirmed: bool = False


class SymbolSelection(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=30)


class CompanionPassword(BaseModel):
    password: SecretStr


class CredentialUpdate(BaseModel):
    password: SecretStr = Field(min_length=1, max_length=256)


class DepartmentCOrder(BaseModel):
    model_config = {'extra':'forbid'}
    confirmed: bool = False
    volume: float | None = Field(default=None,gt=0,le=100)
    target_index: int = Field(default=0,ge=0,le=2)


class DepartmentCAuto(BaseModel):
    model_config = {'extra':'forbid'}
    enabled: bool
    confirmed: bool = False
    identity_hash: str | None = None


class TerminalDetection(BaseModel):
    terminal_path: str = Field(min_length=1, max_length=500)


class TerminalAttachment(BaseModel):
    detection_id: str = Field(min_length=1, max_length=64)


def create_app(data_dir=None, scope="operator", start_workers=True):
    default_data = (
        Path(os.environ.get("LOCALAPPDATA", ROOT)) / "DESITRADERPRO-EA"
        if getattr(sys, "frozen", False)
        else ROOT / "runtime"
    )
    data = Path(data_dir or os.environ.get("DTP_DATA_DIR", default_data))
    db, sessions, vault = (
        Database(data / "desitraderpro.sqlite3"),
        Sessions(),
        Vault(data / "vault"),
    )
    pipeline = TickPipeline()
    execution = ExecutionStore(db)
    baskets = BasketManager(db)
    market_cache = MarketCacheWriter(db) if start_workers else None

    def persist_cache(key, statements):
        if market_cache is not None:
            market_cache.submit(key, statements)
        else:
            with db.connection() as connection:
                for sql, args, many in statements:
                    (connection.executemany if many else connection.execute)(sql, args)

    def persist_market_setting(key, value):
        persist_cache('setting:'+key, [('INSERT OR REPLACE INTO settings VALUES(?,?)',
                                        (key, json.dumps(value)), False)])
    auth_reader = ThreadPoolExecutor(max_workers=2, thread_name_prefix='workspace-auth')
    auth_audit_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix='workspace-auth-audit')
    auth_audit_jobs: set[Any] = set()
    auth_audit_lock = threading.Lock()
    operator_configured = bool(db.setting('operator_hash'))
    auth_audit_error = None

    def sign_in_audit():
        for attempt in range(3):
            try:
                db.audit(scope, 'SIGN_IN')
                return
            except sqlite3.OperationalError as error:
                if getattr(error, 'sqlite_errorcode', 0) & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 2:
                    raise
                time.sleep(.2*(attempt+1))

    def audit_finished(job):
        nonlocal auth_audit_error
        with auth_audit_lock:
            auth_audit_jobs.discard(job)
            if job.exception() is not None:
                auth_audit_error = 'SIGN_IN_AUDIT_WRITE_FAILED'

    def queue_sign_in_audit():
        with auth_audit_lock:
            if len(auth_audit_jobs) >= 16:
                raise HTTPException(503, 'Sign-in audit is busy. Retry shortly.')
            job = auth_audit_writer.submit(sign_in_audit)
            auth_audit_jobs.add(job)
        job.add_done_callback(audit_finished)
    analytics = None
    orderflow = None
    marketdata = None
    institutional = None
    newshunter = NewsHunterService(ROOT, data / 'analytics' / 'newshunter')
    state: dict[str, Any] = {
        "quotes": {},
        "account_snapshots": {},
        "bars": {},
        "bar_observations": {},
        "symbols": {},
        "bridges": {},
        "detections": {},
        "market_data": {},
        "subscriptions": {},
        "quotes_persisted_at": 0.0,
        "update_persisted_at": 0.0,
        "last_update": None,
        "transaction_reconcile_at": {},
        "native_setup": {},
        "visual_quote_accounts": {},
        "visual_quote_mappings": {},
        "clock_offsets": db.setting("mt5_clock_offsets", {}),
    }
    remote_origin = os.environ.get("DTP_REMOTE_ORIGIN", "")
    # Remote companion is a separate listener/process with no operator capability.
    if scope not in ("operator", "companion"):
        raise ValueError("Invalid API scope")

    def department_c_catalog():
        mappings = db.setting("mt5_symbol_aliases", {})
        preferred = db.setting("xauusd_feed_configuration", {}).get("primary_source")
        sources = []
        for account in db.accounts():
            mapping = mappings.get(account["id"], {}).get("XAUUSD", {})
            if not mapping.get("available") and "XAUUSD" in account["symbols"]:
                mapping = {"available": True, "symbol": "XAUUSD"}
            if mapping.get("available"):
                sources.append({"id": account["id"], "broker": account["broker"],
                    "name": account["nickname"], "status": account["status"],
                    "mapping": {k: mapping.get(k) for k in ("available", "symbol")},
                    "preferred": account["id"] == preferred})
        return sources

    def department_c_history(account_id, symbol):
        with db.read_connection() as connection:
            rows = connection.execute(
                "SELECT payload FROM market_bars WHERE account_id=? AND symbol=? "
                "AND state IN ('M1','M5','M15')", (account_id, symbol)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def department_c_binding(account_id):
        # Persisted CONNECTED status is not evidence that this startup finished.
        # Department C consumes this worker's existing quotes when its native
        # collector is unavailable. It must not attach a second MT5 client.
        worker = supervisor.workers.get(account_id) if supervisor else None
        if not worker or not worker['process'].is_alive() or worker['stop'].is_set() or worker.get('status') not in (
                'CONNECTED_READ_ONLY', 'LIVE_LOCKED'):
            return None
        account = worker.get('market_identity')
        mapping = state['visual_quote_mappings'].get(account_id, {}).get('XAUUSD', {})
        if not account or not mapping.get("available"):
            return None
        terminal = worker['terminal_path']
        terminal_data = worker['terminal_data_path']
        native = state['bridges'].get(account_id, {})
        from .department_c.mt5_reader import native_market_source_ready
        session_id = worker.get("session_id")
        if not session_id:
            return None
        if native.get("session_id") != session_id or not native_market_source_ready(native):
            return {"account_id": account_id, "symbol": mapping["symbol"], "worker_session_id": session_id,
                    "market_interface": WORKER_MARKET_INTERFACE}
        return {"account_id": account_id, "terminal_path": terminal, "data_path": terminal_data, "login": account["login"],
            "server": account["server"], "mode": account["mode"], "symbol": mapping["symbol"],
            "native_session_id": native.get('session_id'), "worker_session_id": session_id,
            "broker_utc_offset_seconds":native.get('broker_utc_offset_seconds') if native.get('broker_clock_age_seconds') is not None and native['broker_clock_age_seconds']<=60 else None,
            "broker_clock_verified":bool(native.get('broker_clock_age_seconds') is not None and native['broker_clock_age_seconds']<=60),
            "market_interface": "NATIVE_MQL5_READ_ONLY"}

    def department_c_quote_observer(event):
        # Current authenticated observations update display caches only. The
        # execution/tick-history pipeline keeps its original ordered event tape.
        tick = Tick.model_validate(event['payload'])
        if state['bridges'].get(event['account_id'], {}).get('session_id') != tick.session_id:
            return
        key = f"{event['account_id']}:{tick.symbol}"
        prior = state['quotes'].get(key, {})
        if prior.get('session_id') != tick.session_id or (tick.time_msc,tick.tick_ordinal or 0) >= (
                prior.get('time_msc',0),prior.get('tick_ordinal') or 0):
            state['quotes'][key] = tick.model_dump(mode='json')
            state['last_update'] = utc_now()
        if time.monotonic()-state['quotes_persisted_at']>=1:
            persist_market_setting('quote_cache',dict(state['quotes']))
            state['quotes_persisted_at'] = time.monotonic()

    def department_c_metadata(account_id):
        symbol = state['visual_quote_mappings'].get(account_id,{}).get('XAUUSD',{}).get('symbol')
        return next((dict(row) for row in state['symbols'].get(account_id,[]) if row['name']==symbol),{})

    def department_c_readiness(account_id):
        if not account_id:
            return {'status':'EXECUTION_BLOCKED','reasons':['SELECT_BROKER_ACCOUNT']}
        result = execution.status(account_id)
        try:
            execution.gate(account_id)
            reasons: list[str] = []
        except ExecutionBlocked as error:
            reasons = error.reasons
        account_snapshot = state['account_snapshots'].get(account_id,{})
        profile = result.get('risk',{})
        active = [*account_snapshot.get('positions',[]),*account_snapshot.get('orders',[])]
        symbol = state['visual_quote_mappings'].get(account_id,{}).get('XAUUSD',{}).get('symbol')
        if profile and len(active)>=profile.get('max_positions',1):
            reasons = [*reasons,'POSITION_LIMIT']
        if profile and sum(row.get('symbol')==symbol for row in active)>=profile.get('max_per_symbol',1):
            reasons = [*reasons,'SYMBOL_LIMIT']
        verification = result.get('verification',{})
        return {'status':'EXECUTION_BLOCKED' if reasons else 'EXECUTION_READY','reasons':reasons,
            'account_id':account_id,'mode':result.get('mode'),
            'trade_permission_verified':bool(result.get('verification_fresh') and verification.get('operational')),
            'terminal_permission':verification.get('terminal_permission'),
            'broker_permission':verification.get('broker_permission'),
            'account_authorized':result.get('authorized',False),'identity_hash':result.get('identity_hash'),
            'auto_enabled':result.get('auto_enabled',False),
            'department_c_auto_enabled':db.setting('department_c_auto_account','')==account_id,
            'broker_acceptance':result.get('broker_acceptance'),'risk':result.get('risk'),
            'snapshot':account_snapshot,
            'commands':execution.commands(account_id)[:20],
            'basket_signal_outcomes':live_baskets.signal_execution_outcomes(db),
            'checked_at_ms':int(time.time()*1000), 'full_access_claimed':False}

    department_c_directory = data / "analytics" / "department-c"
    if data_dir is None and os.environ.get("DTP_DEPARTMENT_C_DATA_DIR"):
        department_c_directory = Path(os.environ["DTP_DEPARTMENT_C_DATA_DIR"])
    department_c = DepartmentCService(department_c_directory, newshunter,
                                      department_c_catalog, department_c_history,
                                      department_c_binding if start_workers and scope == "operator" else None,
                                      department_c_quote_observer,
                                      async_persistence=start_workers and scope=='operator',
                                      market_metadata=department_c_metadata,execution_readiness=department_c_readiness)

    def native_capture_bindings():
        return {aid: department_c_binding(aid) for aid in list(supervisor.workers)} if supervisor else {}

    basket_distribution = live_baskets.SignalDistributor(
        db, department_c, lambda aid, message: send_worker(aid, message)
    )
    pair_distribution = pair_baskets.PairDistributor(
        db, newshunter, lambda aid, message: send_worker(aid, message)
    )
    native_capture = NativeCaptureManager(native_capture_bindings, department_c.submit,
                                         department_c_quote_observer)

    def on_event(event):
        aid, payload, kind = event["account_id"], event["payload"], event["kind"]
        if kind == 'department_c_quote':
            worker = supervisor.workers.get(aid) if supervisor else None
            if (worker and not worker['stop'].is_set() and worker.get('session_id') == event.get('session_id')
                    and worker.get('status') in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED')):
                department_c.submit({**event, 'kind': 'tick', 'department_c_quote_only': True})
            return
        if kind == 'native_data_batch':
            for observation in payload['events']:
                on_event({**event, 'kind': observation['kind'], 'payload': observation['payload']})
            return
        if kind == "state":
            execution.record_connection_event(aid, payload["status"], payload)
        elif kind == "error":
            execution.record_connection_event(aid, "DEGRADED", payload, error=True)
        elif kind == "symbol_mapping":
            with db.connection(timeout=.75) as connection:
                connection.execute("BEGIN IMMEDIATE")
                mappings = live_baskets.setting(connection, "mt5_symbol_aliases", {})
                mappings[aid] = payload["mapping"]
                live_baskets.put_setting(connection, "mt5_symbol_aliases", mappings)
            state['visual_quote_mappings'][aid] = payload['mapping']
        elif kind == "subscription":
            with db.connection(timeout=.75) as connection:
                connection.execute("UPDATE accounts SET symbols=? WHERE id=?",
                                   (json.dumps(payload["symbols"]), aid))
            state["subscriptions"][aid] = payload["symbols"]
        accepted_department_c_tick = False
        if kind == 'bars':
            key = f"{aid}:{payload['symbol']}:{payload['timeframe']}"
            observation = (event.get('session_id'), {k: v for k, v in payload.items() if k != 'updated_at_utc'})
            if state['bar_observations'].get(key) == observation:
                return  # An unchanged history poll must not hold up newly received quotes.
        if marketdata:
            marketdata.submit(event)
        if analytics and aid not in analytics.identities:
            account = next((a for a in db.accounts() if a['id'] == aid), None)
            if account:
                analytics.identities[aid] = {'broker': account['broker']}
        if analytics and kind in ('symbols', 'state', 'bars', 'book', 'bridge', 'feed_overflow'):
            analytics.submit(event)
        if kind in ("snapshot", "symbols", "tick", "bars", "deals"):
            state["last_update"] = utc_now()
        if kind == "bridge":
            state["bridges"][aid] = {**payload, "session_id": event.get('session_id'), "updated_at": utc_now()}
            if payload.get("broker_utc_offset_seconds") is not None:
                clocks = state["clock_offsets"]
                if clocks.get(aid) != payload["broker_utc_offset_seconds"]:
                    clocks[aid] = payload["broker_utc_offset_seconds"]
                    persist_market_setting("mt5_clock_offsets", dict(clocks))
        elif kind == "native_setup":
            state["native_setup"][aid] = {k: payload[k] for k in (
                "status", "detail", "preset_path", "expert_path", "chart_symbol", "transport"
            ) if k in payload}
        elif kind == "market_data":
            state["market_data"][aid] = {**payload, "updated_at_utc": utc_now()}
        elif kind == "trade_transaction":
            # Native notifications trigger the existing broker-history reconciler.
            # A notification alone never confirms an order or submits a new one.
            db.add("broker_responses", payload, account_id=aid, state="NATIVE_TRANSACTION")
            now = time.monotonic()
            worker = supervisor.workers.get(aid) if supervisor else None
            if worker and now - state["transaction_reconcile_at"].get(aid, 0) >= 1:
                try:
                    worker["commands"].put_nowait({"kind": "reconcile_execution"})
                    state["transaction_reconcile_at"][aid] = now
                except queue.Full:
                    db.add("system_events", {"code": "TRANSACTION_RECONCILE_QUEUE_FULL"},
                           account_id=aid, state="DATA_WARNING")
        elif kind == "data_warning":
            detail = (str(uuid4()), aid, None, "DATA_WARNING", json.dumps(payload), utc_now(), None)
            warning_key = (aid, payload.get("code"), payload.get("symbol"), payload.get("timeframe"))
            persist_cache("warning:" + str(warning_key), [
                ("INSERT INTO system_events VALUES(?,?,?,?,?,?,?)", detail, False)])
        elif kind == "snapshot":
            state['account_snapshots'][aid] = payload
            position_rows = [(f"{aid}:{p['ticket']}",aid,p['symbol'],'OPEN',json.dumps(p),utc_now(),None)
                             for p in payload['positions']]
            persist_cache('snapshot:'+aid, [
                ('UPDATE accounts SET snapshot=? WHERE id=?',(json.dumps(payload),aid),False),
                ('DELETE FROM positions WHERE account_id=?',(aid,),False),
                ('INSERT INTO positions VALUES(?,?,?,?,?,?,?)',position_rows,True)])
        elif kind == "symbols":
            state["symbols"][aid] = payload["specs"]
            # Serialize the full broker catalog before taking SQLite's writer.
            # Reconnect-time catalogs must not starve verification in another worker.
            catalog_rows = [(str(uuid4()), aid, s["name"], "DISCOVERED",
                             json.dumps(s), utc_now(), None) for s in payload["specs"]]
            persist_cache('catalog:'+aid, [
                ('DELETE FROM symbol_mappings WHERE account_id=?',(aid,),False),
                ('INSERT INTO symbol_mappings VALUES(?,?,?,?,?,?,?)',catalog_rows,True)])
        elif kind == "tick":
            tick = Tick.model_validate(payload)
            if aid not in state["subscriptions"]:
                state["subscriptions"].update({a["id"]: a["symbols"] for a in db.accounts()})
            if aid in state["subscriptions"] and pipeline.ingest(
                tick, aid, event["session_id"], state["subscriptions"][aid], int(time.time() * 1000)
            ):
                prior_quote = state['quotes'].get(f'{aid}:{tick.symbol}', {})
                if prior_quote.get('session_id') != tick.session_id or (tick.time_msc,tick.tick_ordinal or 0) >= (
                        prior_quote.get('time_msc',0),prior_quote.get('tick_ordinal') or 0):
                    state["quotes"][f"{aid}:{tick.symbol}"] = tick.model_dump(mode="json")
                accepted_department_c_tick = True
                if institutional and tick.source != 'HISTORICAL_REPLAY':
                    if aid not in state['visual_quote_accounts']:
                        state['visual_quote_accounts'][aid] = next(
                            ({'broker': row['broker']} for row in db.accounts() if row['id'] == aid), {})
                    if aid not in state['visual_quote_mappings']:
                        state['visual_quote_mappings'][aid] = db.setting('mt5_symbol_aliases', {}).get(aid, {})
                    mapping = state['visual_quote_mappings'][aid].get('XAUUSD', {})
                    gold = mapping.get('symbol') if mapping.get('available') else 'XAUUSD'
                    broker = state['visual_quote_accounts'][aid].get('broker')
                    if broker and tick.symbol == gold:
                        institutional.offer_broker_quote({'instrument': 'XAUUSD', 'account_id': aid,
                            'session_id': tick.session_id, 'symbol': tick.symbol, 'broker': broker,
                            'bid': float(tick.bid), 'ask': float(tick.ask),
                            'timestamp_ms': tick.time_msc, 'sequence': tick.sequence,
                            'symbol_spec': {key: value for spec in state['symbols'].get(aid, []) if spec.get('name') == tick.symbol
                                for key, value in spec.items() if key in ('point', 'digits', 'trade_tick_size', 'trade_tick_value',
                                    'trade_stops_level', 'volume_min', 'volume_max', 'volume_step', 'tick_size', 'tick_value', 'stops_level')}})
                if analytics:
                    analytics.submit(event)
                if time.monotonic()-state["quotes_persisted_at"] >= 1:
                    persist_market_setting("quote_cache", state["quotes"])
                    state["quotes_persisted_at"] = time.monotonic()
        elif kind == "bars":
            key = f"{aid}:{payload['symbol']}:{payload['timeframe']}"
            previous = state["bars"].get(key, {})
            if previous.get("time_basis") == payload.get("time_basis") == "UTC":
                # Retain requested deep history while refreshing only the recent
                # 300 candles. New broker values replace the forming candle.
                retain = min(20000, max(len(previous.get("bars", [])), len(payload["bars"])))
                merged = {b["time"]: b for b in previous.get("bars", [])}
                merged.update({b["time"]: b for b in payload["bars"]})
                payload = {**payload, "bars": [merged[t] for t in sorted(merged)[-retain:]]}
            if institutional and payload.get('timeframe') == 'M1' and payload.get('time_basis') == 'UTC':
                institutional.offer_broker_bars({**payload, 'account_id': aid, 'session_id': event['session_id'],
                                                 'bars': payload.get('bars', [])[-4320:]})
            state["bars"][key] = payload
            persist_cache('bars:'+key, [
                ('DELETE FROM market_bars WHERE account_id=? AND symbol=? AND state=?',
                 (aid,payload['symbol'],payload['timeframe']),False),
                ('INSERT INTO market_bars VALUES(?,?,?,?,?,?,?)',
                 (str(uuid4()),aid,payload['symbol'],payload['timeframe'],json.dumps(payload,default=str),utc_now(),None),False)])
            state['bar_observations'][key] = observation
        elif kind == "deals":
            rows = [(f"{aid}:{deal['ticket']}",aid,deal['symbol'],'BROKER_CONFIRMED',
                     json.dumps(deal),utc_now(),None) for deal in payload['deals']]
            # Deals are append-only observations. Unique ticket IDs preserve duplicate handling.
            bucket = str(payload.get("bucket", "execution"))
            changes = [('INSERT OR IGNORE INTO deals VALUES(?,?,?,?,?,?,?)', rows, True)]
            if "since_ms" in payload:
                coverage = {"since": payload["since_ms"], "until": payload["until_ms"]}
                changes.append(('INSERT OR REPLACE INTO settings VALUES(?,?)',
                                (f"performance_mt5_history:{aid}:{bucket}", json.dumps(coverage)), False))
            persist_cache(f"deals:{aid}:{bucket}", changes)

        if time.monotonic()-state["update_persisted_at"] >= 1:
            persist_market_setting("last_broker_update", state["last_update"])
            state["update_persisted_at"] = time.monotonic()
        # A bounded read-only event copy. Department C exposes no broker commands.
        if kind in ("bars", "state", "symbol_mapping", "feed_overflow") or accepted_department_c_tick:
            department_c.submit(event)

    from .basket.futures import FuturesBaskets, register_futures
    from .basket.futures_execution import FuturesExecution
    from .binance_accounts import BinanceAccounts, register_binance
    from .binance_spot_orders import BinanceSpotOrders, register_spot_orders

    binance_accounts = BinanceAccounts(db)
    binance_performance = BinancePerformanceHistory(db, binance_accounts, start_workers and scope == "operator")
    performance_snapshots = DashboardSnapshots("performance-report", fresh_seconds=25)
    basket_snapshots = DashboardSnapshots("mt5-basket-report", fresh_seconds=1.5)
    basket_status_revision = uuid4()
    futures_baskets = FuturesBaskets(binance_accounts, newshunter)
    futures_execution = FuturesExecution(
        futures_baskets, start_workers and scope == "operator", binance_performance.refresh
    )
    binance_orders = BinanceSpotOrders(binance_accounts)
    binance_accounts.reconcile_orders = binance_orders.reconcile_after_sync
    supervisor = None

    @asynccontextmanager
    async def lifespan(app):
        nonlocal supervisor, analytics, orderflow, marketdata, institutional
        analytics = AnalyticsService(data / 'analytics' / 'microstructure.sqlite3')
        app.state.analytics = analytics
        orderflow = OrderFlowService(analytics, db)
        from .marketdata.service import MarketDataService
        marketdata = MarketDataService(data / 'analytics' / 'marketdata.sqlite3', db, analytics)
        orderflow.marketdata = marketdata
        app.state.marketdata = marketdata
        app.state.orderflow = orderflow
        institutional = InstitutionalSignalService(data / 'analytics', website_observations=False)
        app.state.institutional = institutional
        institutional.start()
        if start_workers and scope == 'operator':
            newshunter.start()
            department_c.start()
            native_capture.start()
        if start_workers and scope == 'operator':
            orderflow.start()
            await marketdata.start()
        if scope == "operator":
            live_baskets.disarm(db)
            pair_baskets.disarm(db)
            db.set_setting('department_c_auto_account','')
            db.set_setting("paused", True)
            execution.disarm_all()
            with db.connection() as c:
                c.execute(
                    "UPDATE accounts SET status='DISCONNECTED' WHERE status!='CREDENTIALS_REVOKED'"
                )
            db.audit("system", "STARTUP_DISARM")
            if start_workers:
                # Direct native capture owns no MT5 API attachment. Managed
                # workers must clean up their own terminal on recovery so the
                # next collector starts with its new authenticated session.
                # CURRENT_TERMINAL bindings retain their existing detach-only path.
                supervisor = Supervisor(db, data, on_event)
                app.state.supervisor = supervisor
                # Restore only monitoring connections; startup remains disarmed.
                enabled = set(db.setting("data_auto_connect_accounts", [])) | live_baskets.managed_accounts(db)
                for account in db.accounts():
                    if account["id"] in enabled and account["status"] != "CREDENTIALS_REVOKED":
                        try:
                            supervisor.connect(account["id"])
                        except (ValueError, OSError):
                            db.add(
                                "system_events",
                                {"code": "AUTO_CONNECT_FAILED"},
                                account_id=account["id"],
                                state="ERROR",
                            )
        if start_workers and scope == "operator":
            basket_distribution.thread.start()
            binance_accounts.start()
            futures_execution.thread.start()
        try:
            yield
        finally:
            await asyncio.gather(performance_snapshots.close(), basket_snapshots.close())
            await asyncio.to_thread(futures_execution.close)
            await asyncio.to_thread(binance_accounts.close)
            await asyncio.to_thread(binance_performance.close)
            await asyncio.to_thread(basket_distribution.close)
            await asyncio.to_thread(pair_distribution.close)
            await asyncio.to_thread(native_capture.close)
            await asyncio.to_thread(department_c.close)
            await newshunter.close()
            if institutional:
                await institutional.close()
            if supervisor:
                supervisor.close()
            if orderflow:
                await orderflow.close()
            if marketdata:
                await marketdata.close()
            if analytics:
                analytics.close()
            await asyncio.to_thread(execution.close)
            await asyncio.to_thread(auth_reader.shutdown, wait=True)
            await asyncio.to_thread(auth_audit_writer.shutdown, wait=True)
            if market_cache is not None:
                await asyncio.to_thread(market_cache.close)
            db.close()

    app = FastAPI(
        title="DESITRADERPRO EA API",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.db, app.state.sessions, app.state.on_event = db, sessions, on_event
    app.state.market_cache = market_cache
    app.state.execution = execution
    app.state.newshunter = newshunter
    app.state.department_c = department_c
    app.state.native_capture = native_capture
    @app.exception_handler(ExecutionBlocked)
    async def execution_blocked(request, exc):
        detail = " · ".join(exc.reasons)
        if exc.code == "BASKET_DEMO_ACCEPTANCE_REQUIRED":
            detail = "Complete the broker demo basket test before starting the engine. Review the readiness checks in AI Basket Engine."
        return JSONResponse(status_code=409, content={"detail": detail, "code": exc.code})

    @app.exception_handler(DatabaseWriteBusy)
    async def database_write_busy(request, exc):
        return JSONResponse(status_code=503, content={
            "detail": "The execution journal is busy. This account change was not saved. Retry shortly.",
            "code": "EXECUTION_JOURNAL_BUSY",
        })
    hosts = ["localhost", "127.0.0.1", "testserver"]
    if scope == "companion" and remote_origin:
        hostname = urlparse(remote_origin).hostname
        if hostname:
            hosts.append(hostname)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def boundary(request, call_next):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("origin")
            permitted = {
                f"http://{request.headers.get('host')}",
                f"https://{request.headers.get('host')}",
            }
            if origin and origin not in permitted:
                return JSONResponse(
                    {"detail": "Cross-origin commands are blocked"}, status_code=403
                )
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "Cross-site commands are blocked"}, status_code=403)
            length = request.headers.get("content-length")
            if length and (not length.isdigit() or int(length) > 8_000_000):
                return JSONResponse({"detail": "Request is too large"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; "
            + ("frame-src http://localhost:*" if start_workers and scope == 'operator'
               else "frame-src 'none'")
        )
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # Pydantic error `input` can contain submitted passwords: never serialize it.
        return JSONResponse(
            {
                "detail": [
                    {"field": ".".join(map(str, e["loc"][1:])), "message": e["msg"]}
                    for e in exc.errors()
                ]
            },
            status_code=422,
        )

    def authenticated(request: Request):
        session = sessions.get(request.cookies.get("dtp_session"))
        if not session:
            raise HTTPException(401, "Sign in to DESITRADERPRO EA")
        return session

    def operator(session=Depends(authenticated)):
        if scope != "operator" or session["role"] != "operator":
            raise HTTPException(403, "This action requires the Windows operator console")
        return session

    def account_by_id(aid):
        item = next((a for a in db.accounts() if a["id"] == aid), None)
        if item is None:
            raise HTTPException(404, "Account not found")
        return item

    def issue_session(response, role):
        token = sessions.create(role)
        response.set_cookie(
            "dtp_session",
            token,
            httponly=True,
            samesite="strict",
            secure=scope == "companion",
            max_age=3600,
        )
        return {"role": role, "expires_in": 3600}

    @app.get("/api/v1/auth/status")
    async def auth_status(request: Request):
        session = sessions.get(request.cookies.get("dtp_session"))
        return {
            "setup_required": not operator_configured,
            "authenticated": bool(session),
            "role": session["role"] if session else None,
            "scope": scope,
            "product": "DESITRADERPRO EA",
        }

    @app.post("/api/v1/auth/setup")
    def setup(body: Login, response: Response):
        nonlocal operator_configured
        if scope != "operator":
            raise HTTPException(403, "Set up the application on Windows")
        with db.lock:
            if db.setting("operator_hash"):
                raise HTTPException(409, "Operator is already configured")
            try:
                encoded = password_hash(body.password.get_secret_value())
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
            db.set_setting("operator_hash", encoded)
            operator_configured = True
        db.audit("operator", "INITIAL_SETUP")
        return issue_session(response, "operator")

    @app.post("/api/v1/auth/login")
    async def login(body: Login, request: Request, response: Response):
        if not sessions.attempt(request.client.host if request.client else "unknown"):
            raise HTTPException(429, "Too many attempts. Wait one minute.")
        def check_password():
            expected = db.setting("operator_hash" if scope == "operator" else "companion_hash")
            return verify_password(body.password.get_secret_value(), expected)
        if not await asyncio.get_running_loop().run_in_executor(auth_reader, check_password):
            raise HTTPException(401, "Incorrect password or companion access is not configured")
        queue_sign_in_audit()
        return issue_session(response, scope)

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, response: Response, _=Depends(authenticated)):
        sessions.revoke(request.cookies.get("dtp_session"))
        response.delete_cookie("dtp_session")
        return {"signed_out": True}

    @app.post("/api/v1/settings/companion")
    def companion(body: CompanionPassword, _=Depends(operator)):
        try:
            db.set_setting("companion_hash", password_hash(body.password.get_secret_value()))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        db.audit("operator", "COMPANION_PASSWORD_SET")
        return {"configured": True, "network_enabled": False}

    @app.get("/api/v1/accounts")
    def accounts(_=Depends(authenticated)):
        rows = db.accounts()
        attachments = db.setting("mt5_terminal_connections", {})
        mappings = db.setting("mt5_symbol_aliases", {})
        for row in rows:
            row["execution"] = execution.status(row["id"], account=row)
            row["connection_mode"] = "CURRENT_TERMINAL" if row["id"] in attachments else "ISOLATED"
            row["symbol_mapping"] = mappings.get(row["id"], {})
            worker = supervisor.workers.get(row["id"]) if supervisor else None
            if worker and (worker.get("last_error") or {}).get("code") == "BROKER_CREDENTIALS_MISSING":
                row["connection_issue"] = "BROKER_CREDENTIALS_MISSING"
        if scope == "companion":
            for a in rows:
                a.pop("terminal_path", None)
        return rows

    @app.post("/api/v1/accounts", status_code=201)
    def create_account(body: AccountCreate, _=Depends(operator)):
        path = Path(body.terminal_path)
        if path.name.lower() != "terminal64.exe" or not path.is_file():
            raise HTTPException(422, "Select an installed terminal64.exe")
        if not body.password.get_secret_value():
            raise HTTPException(422, "A broker trading password is required")
        ref = vault.put(body.password.get_secret_value())
        aid, bid = str(uuid4()), str(uuid4())
        restored = False
        obsolete_ref = None
        try:
            with db.connection() as c:
                c.execute("BEGIN IMMEDIATE")
                matches = c.execute(
                    "SELECT id,status,mode,credential_ref FROM accounts WHERE login=? AND server=? COLLATE NOCASE",
                    (body.login, body.server),
                ).fetchall()
                if len(matches) > 1 or (matches and matches[0]["status"] != "CREDENTIALS_REVOKED"):
                    raise HTTPException(409, "This login and broker server are already registered")
                existing = matches[0] if matches else None
                if existing and existing["mode"] != body.mode:
                    mode = "Demo" if existing["mode"] == "DEMO" else "Live (real money)"
                    raise HTTPException(409, f"This login and server were saved as {mode}. Select {mode} to restore this account.")

                c.execute(
                    "INSERT INTO credential_refs VALUES(?,?,?)",
                    (ref, "WINDOWS_DPAPI_CURRENT_USER", utc_now()),
                )
                if existing:
                    aid = existing["id"]
                    restored = True
                    c.execute(
                        "UPDATE accounts SET nickname=?,server=?,terminal_path=?,credential_ref=?,"
                        "status='CREDENTIALS_STORED',snapshot='{}' WHERE id=?",
                        (body.nickname, body.server, str(path), ref, aid),
                    )
                    c.execute(
                        "UPDATE settings SET value=json_remove(value,?) WHERE key='mt5_terminal_connections'",
                        (f'$."{aid}"',),
                    )
                    old = existing["credential_ref"]
                    if c.execute(
                        "DELETE FROM credential_refs WHERE id=? AND NOT EXISTS "
                        "(SELECT 1 FROM accounts WHERE credential_ref=?)",
                        (old, old),
                    ).rowcount:
                        obsolete_ref = old
                else:
                    broker = c.execute("SELECT id FROM brokers WHERE name=?", (body.broker,)).fetchone()
                    if broker:
                        bid = broker[0]
                    else:
                        c.execute("INSERT INTO brokers VALUES(?,?)", (bid, body.broker))
                    c.execute(
                        "INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            aid, bid, body.nickname, body.login, body.server, body.mode,
                            "CREDENTIALS_STORED", ref, str(path), json.dumps(body.symbols),
                            RiskProfile().model_dump_json(), utc_now(),
                        ),
                    )
        except sqlite3.IntegrityError:
            vault.delete(ref)
            raise HTTPException(
                409, "This login and broker server are already registered"
            ) from None
        except Exception:
            vault.delete(ref)
            raise
        if obsolete_ref:
            vault.delete(obsolete_ref)
        db.audit(
            "operator", "ACCOUNT_RESTORED" if restored else "ACCOUNT_CREATED", aid, {"mode": body.mode}
        )
        return account_by_id(aid)

    @app.get("/api/v1/accounts/{aid}/status")
    def account_status(aid: str, _=Depends(authenticated)):
        return account_by_id(aid)

    @app.post("/api/v1/accounts/{aid}/connect", status_code=202)
    def connect(aid: str, _=Depends(operator)):
        if account_by_id(aid)["status"] == "CREDENTIALS_REVOKED":
            raise HTTPException(409, "Restore the account through Add account before connecting")
        if not supervisor:
            raise HTTPException(503, "MT5 workers are unavailable in this runtime")
        try:
            job = supervisor.connect(aid)
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        db.audit("operator", "CONNECT_REQUESTED", aid)
        enabled = set(db.setting("data_auto_connect_accounts", []))
        db.set_setting("data_auto_connect_accounts", sorted(enabled | {aid}))
        return {"job_id": job, "status": "STARTING_TERMINAL"}

    @app.post("/api/v1/accounts/{aid}/disconnect")
    def disconnect(aid: str, body: Confirmation, _=Depends(operator)):
        account_by_id(aid)
        if not body.confirmed:
            raise HTTPException(422, "Confirm disconnect; existing broker positions remain open")
        if any(b["strategy"] in (live_baskets.STRATEGY, pair_baskets.STRATEGY) for b in baskets.list_active(aid)):
            raise ExecutionBlocked("RECONCILE_OR_CLOSE_MANAGED_BASKETS_BEFORE_DISCONNECT")
        execution.disarm(aid, "ACCOUNT_DISCONNECTED", revoke=True)
        if supervisor:
            supervisor.disconnect(aid)
        enabled = set(db.setting("data_auto_connect_accounts", []))
        db.set_setting("data_auto_connect_accounts", sorted(enabled - {aid}))
        db.audit("operator", "DISCONNECT_REQUESTED", aid)
        return {"status": "DISCONNECT_REQUESTED", "positions_closed": False}

    @app.put("/api/v1/accounts/{aid}/credentials")
    def replace_credentials(aid: str, body: CredentialUpdate, _=Depends(operator)):
        account_by_id(aid)
        execution.disarm(aid, "CREDENTIAL_CHANGE", revoke=True)
        if (
            supervisor
            and aid in supervisor.workers
            and supervisor.workers[aid]["process"].is_alive()
        ):
            raise HTTPException(409, "Disconnect the account before updating its broker password")
        ref = vault.put(body.password.get_secret_value())
        try:
            with db.connection() as c:
                old = c.execute(
                    "SELECT credential_ref FROM accounts WHERE id=?", (aid,)
                ).fetchone()[0]
                c.execute(
                    "INSERT INTO credential_refs VALUES(?,?,?)",
                    (ref, "WINDOWS_DPAPI_CURRENT_USER", utc_now()),
                )
                c.execute(
                    "UPDATE accounts SET credential_ref=?,status='CREDENTIALS_STORED' WHERE id=?",
                    (ref, aid),
                )
                c.execute(
                    "DELETE FROM credential_refs WHERE id=? AND NOT EXISTS (SELECT 1 FROM accounts WHERE credential_ref=?)",
                    (old, old),
                )
        except Exception:
            vault.delete(ref)
            raise
        vault.delete(old)
        db.audit("operator", "BROKER_PASSWORD_UPDATED", aid)
        return {"updated": True, "status": "CREDENTIALS_STORED", "execution_enabled": False}

    @app.delete("/api/v1/accounts/{aid}/credentials")
    def revoke(aid: str, _=Depends(operator)):
        account = account_by_id(aid)
        if account["status"] == "CREDENTIALS_REVOKED":
            return {"revoked": True}
        worker = supervisor.workers.get(aid) if supervisor else None
        if account["status"] not in ("DISCONNECTED", "CREDENTIALS_STORED") or (
            worker and worker["process"].is_alive()
        ):
            raise HTTPException(409, "Disconnect this account before deleting it from the EA")
        if baskets.list_active(aid):
            raise HTTPException(409, "Resolve the active EA baskets before deleting this account")
        with db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT status,credential_ref FROM accounts WHERE id=?", (aid,)).fetchone()
            if row["status"] == "CREDENTIALS_REVOKED":
                return {"revoked": True}
            if row["status"] not in ("DISCONNECTED", "CREDENTIALS_STORED"):
                raise HTTPException(409, "Disconnect this account before deleting it from the EA")
            if c.execute(
                "SELECT 1 FROM execution_commands WHERE account_id=? "
                "AND state IN ('QUEUED','VALIDATING','SUBMITTING','UNKNOWN','PENDING')", (aid,)
            ).fetchone():
                raise HTTPException(409, "Reconcile unresolved execution requests before deleting this account")
            enabled = live_baskets.setting(c, "data_auto_connect_accounts", [])
            if aid in enabled:
                live_baskets.put_setting(c, "data_auto_connect_accounts", [item for item in enabled if item != aid])
            attachments = live_baskets.setting(c, "mt5_terminal_connections", {})
            if aid in attachments:
                del attachments[aid]
                live_baskets.put_setting(c, "mt5_terminal_connections", attachments)
            if live_baskets.setting(c, "department_c_auto_account", "") == aid:
                live_baskets.put_setting(c, "department_c_auto_account", "")
            for key in (live_baskets.account_key(aid, account["mode"]), f"basket_control:{aid}"):
                settings = live_baskets.setting(c, key, {})
                if settings.get("enabled"):
                    live_baskets.put_setting(c, key, {**settings, "enabled": False})
            c.execute("UPDATE accounts SET status='CREDENTIALS_REVOKED' WHERE id=?", (aid,))
            vault.delete(row["credential_ref"])
        execution.disarm(aid, "CREDENTIALS_REVOKED", revoke=True)
        db.audit("operator", "CREDENTIALS_REVOKED", aid)
        return {"revoked": True}

    @app.get("/api/v1/accounts/{aid}/symbols")
    def symbols(aid: str, _=Depends(authenticated)):
        account_by_id(aid)
        return JSONResponse([r["payload"] for r in db.records("symbol_mappings", aid, 20000)])

    @app.post("/api/v1/accounts/{aid}/symbols")
    def select_symbols(aid: str, body: SymbolSelection, _=Depends(operator)):
        account_by_id(aid)
        known = {r["symbol"] for r in db.records("symbol_mappings", aid, 20000)}
        if not set(body.symbols) <= known:
            raise HTTPException(422, "Choose only symbols discovered from this broker")
        if supervisor and aid in supervisor.workers:
            try:
                supervisor.workers[aid]["commands"].put(
                    {"kind": "symbols", "symbols": body.symbols}, timeout=1
                )
            except queue.Full:
                raise HTTPException(
                    409, "Worker is busy; retry the symbol selection shortly"
                ) from None
        with db.connection() as c:
            c.execute("UPDATE accounts SET symbols=? WHERE id=?", (json.dumps(body.symbols), aid))
        db.audit("operator", "SYMBOLS_SELECTED", aid, {"symbols": body.symbols})
        state["subscriptions"][aid] = body.symbols
        return {"symbols": body.symbols}

    @app.put("/api/v1/accounts/{aid}/risk")
    def update_risk(aid: str, body: RiskProfile, _=Depends(operator)):
        account_by_id(aid)
        with db.connection() as c:
            c.execute("UPDATE accounts SET risk=? WHERE id=?", (body.model_dump_json(), aid))
        db.set_setting("paused", True)
        execution.disarm(aid, "RISK_PROFILE_CHANGED", revoke=True)
        db.audit("operator", "RISK_CHANGED_AND_PAUSED", aid, body.model_dump(mode="json"))
        return body

    @app.post("/api/v1/accounts/{aid}/arm-demo")
    def arm_demo(aid: str, body: ExecutionAuthorization, _=Depends(operator)):
        account = account_by_id(aid)
        if not body.confirmed or account["mode"] != "DEMO":
            raise HTTPException(422, "Explicit demo account confirmation is required")
        execution.authorize(aid, **body.model_dump())
        return execution.status(aid)

    @app.post("/api/v1/accounts/{aid}/arm-live")
    def arm_live(aid: str, body: ExecutionAuthorization | None = None, _=Depends(operator)):
        account = account_by_id(aid)
        if account["mode"] != "LIVE" or body is None:
            raise HTTPException(403, "Select a live account and explicitly confirm its identity and live risk disclosure")
        execution.authorize(aid, **body.model_dump())
        return execution.status(aid)

    def send_worker(aid, message):
        account_by_id(aid)
        worker = supervisor.workers.get(aid) if supervisor else None
        if (not worker or not worker["process"].is_alive()
                or (worker.get("stop") is not None and worker["stop"].is_set())):
            raise ExecutionBlocked("EXECUTION_WORKER_DISCONNECTED")
        if message["kind"] == "verify_execution" and worker.get("verification_requested") is not None:
            worker["verification_requested"].set()
            return
        # Both worker modes use the same execution adapter. A bound current
        # terminal revalidates its saved paths and account identity at dispatch.
        try:
            worker["commands"].put_nowait(message)
        except queue.Full:
            raise ExecutionBlocked("EXECUTION_WORKER_BUSY") from None

    def queue_execution(aid, action, payload, key, lifetime=5000, kind="execute"):
        rid, created = execution.submit(aid, action, payload, key, lifetime)
        if created:
            try:
                send_worker(aid, {"kind": kind, "command_id": rid})
            except ExecutionBlocked:
                execution.finish(rid, "REJECTED", {"reason": "WORKER_UNAVAILABLE", "broker_confirmed": False})
                raise
        return execution.command(rid)

    def execute_department_c(identity, volume=None, target_index=0, automatic=False):
        try:
            signal = department_c.order_candidate(identity)
        except ValueError as error:
            raise ExecutionBlocked(str(error)) from None
        if signal.get("pair_id"):
            raise ExecutionBlocked("UNIFIED_SIGNALS_ROUTE_THROUGH_MT5_BASKET_ENGINE")
        aid = signal['account_id']
        if aid!=department_c.active_account:
            raise ExecutionBlocked('SIGNAL_ACCOUNT_MISMATCH')
        if automatic and db.setting('department_c_auto_account','')!=aid:
            raise ExecutionBlocked('DEPARTMENT_C_AUTO_OFF')
        execution.gate(aid,automatic=automatic)
        refs = signal['references']
        if target_index>=len(refs['targets']):
            raise ExecutionBlocked('SIGNAL_TARGET_UNAVAILABLE')
        remaining = signal['expires_at_ms']-int(time.time()*1000)
        if remaining<=0:
            raise ExecutionBlocked('SIGNAL_EXPIRED')
        import hashlib
        key = 'department-c-'+hashlib.sha256(f"{aid}:{signal['department']}:{signal['source_id']}".encode()).hexdigest()
        with db.read_connection() as connection:
            prior = connection.execute('SELECT id FROM execution_commands WHERE idempotency_key=?',(aid+':'+key,)).fetchone()
        if prior:
            return execution.command(prior[0])
        payload = {'symbol':signal['broker_symbol'],'side':signal['action'],'order_type':'MARKET',
            'volume':str(volume) if volume is not None else None,
            'stop_loss':refs['stop'],'take_profit':refs['targets'][target_index],
            'automatic':automatic,'department_c_signal_id':identity,
            'source_department':signal['department'],'source_signal_id':signal['source_id'],
            'source_signal_snapshot':signal,
            'signal_reference_price':refs['anchor'],'max_signal_deviation_price':department_c.config.max_entry_deviation_price,
            'signal_expires_at_ms':signal['expires_at_ms']}
        command = queue_execution(aid,'ENTRY',payload,key,min(remaining,5000))
        with department_c.live_lock:
            row = department_c.streams.rows.get(identity)
            if row:
                row.update(execution_command_id=command['id'],execution_status=command['state'])
        return command

    department_c.signal_executor = execute_department_c

    @app.post('/api/v1/department-c/signals/{identity}/execute',status_code=202)
    def department_c_execute(identity:str,body:DepartmentCOrder,_=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked('EXPLICIT_SIGNAL_EXECUTION_CONFIRMATION_REQUIRED')
        return execute_department_c(identity,body.volume,body.target_index)

    @app.post('/api/v1/department-c/execution/auto')
    def department_c_auto(body:DepartmentCAuto,_=Depends(operator)):
        aid = department_c.active_account
        if body.enabled:
            if not body.confirmed:
                raise ExecutionBlocked('EXPLICIT_DEPARTMENT_C_AUTO_CONFIRMATION_REQUIRED')
            if department_c.config.ab_pairing_enabled:
                raise ExecutionBlocked("UNIFIED_SIGNALS_ROUTE_THROUGH_MT5_BASKET_ENGINE")
            control = execution.gate(aid,automatic=True)
            if body.identity_hash!=control['identity_hash']:
                raise ExecutionBlocked('ACCOUNT_IDENTITY_CONFIRMATION_REQUIRED')
        db.set_setting('department_c_auto_account',aid if body.enabled else '')
        execution.event(aid,'DEPARTMENT_C_AUTO_ON' if body.enabled else 'DEPARTMENT_C_AUTO_OFF')
        return {'enabled':body.enabled,'account_id':aid}

    @app.get("/api/v1/accounts/{aid}/execution")
    def execution_status(aid: str, summary: bool = False, _=Depends(authenticated)):
        result = execution.status(aid)
        if result["auto_enabled"] or not summary:
            result["strategy_evaluations"] = db.setting(f"strategy_evaluations:{aid}", {})
        if summary:
            return JSONResponse(result)
        result.update(commands=execution.commands(aid), audit=execution.audit_events(aid),
                      risk_status=db.setting(f"execution_risk:{aid}", {}))
        result.update(execution.audit_verification())
        return JSONResponse(result)

    @app.post("/api/v1/accounts/{aid}/execution/verify", status_code=202)
    def verify_execution(aid: str, _=Depends(operator)):
        account = account_by_id(aid)
        if account["status"] == "CREDENTIALS_REVOKED":
            raise ExecutionBlocked("BROKER_CREDENTIALS_MISSING")
        try:
            send_worker(aid, {"kind": "verify_execution"})
        except ExecutionBlocked as error:
            if error.code != "EXECUTION_WORKER_DISCONNECTED" or supervisor is None:
                raise
            connection = connect(aid)
            return {"verification_requested": True, "connection_requested": True, **connection}
        return {"verification_requested": True}

    @app.post("/api/v1/accounts/{aid}/execution/reconcile", status_code=202)
    def reconcile_execution(aid: str, _=Depends(operator)):
        send_worker(aid, {"kind": "reconcile_execution"})
        return {"reconciliation_requested": True}

    @app.post("/api/v1/accounts/{aid}/execution/authorize")
    def authorize_execution(aid: str, body: ExecutionAuthorization, _=Depends(operator)):
        save_execution_control(lambda: execution.authorize(aid, **body.model_dump()))
        return execution.status(aid)

    def save_execution_control(save):
        try:
            save()
        except DatabaseWriteBusy:
            # This exception follows rollback or failure to reserve the writer.
            # Re-run account and broker-identity checks before the second attempt.
            time.sleep(.15)
            save()

    @app.post("/api/v1/accounts/{aid}/execution/auto")
    def auto_execution(aid: str, body: AutoTrading, _=Depends(operator)):
        execution.account(aid)
        save_execution_control(lambda: execution.toggle(aid, body.enabled, resume=True))
        return execution.status(aid)

    @app.post("/api/v1/accounts/{aid}/execution/revoke")
    def revoke_execution(aid: str, _=Depends(operator)):
        execution.account(aid)
        if db.setting('department_c_auto_account','')==aid:
            db.set_setting('department_c_auto_account','')
        execution.disarm(aid, "EXECUTION_DISABLED", revoke=True)
        return execution.status(aid)

    @app.post("/api/v1/accounts/{aid}/execution/demo-acceptance", status_code=202)
    def demo_acceptance(aid: str, body: ExecutionAuthorization, symbol: str | None = None, _=Depends(operator)):
        if account_by_id(aid)["mode"] != "DEMO":
            raise ExecutionBlocked("DEMO_ACCOUNT_REQUIRED")
        if symbol is None:
            symbol = db.setting("mt5_symbol_aliases", {}).get(aid, {}).get("EURUSD", {}).get("symbol")
            if symbol is None:
                raise ExecutionBlocked("SELECT_BROKER_DEMO_TEST_SYMBOL")
        execution.authorize(aid, **body.model_dump(), acceptance=True)
        return queue_execution(aid, "ACCEPTANCE", {"symbol": symbol}, str(uuid4()), 30000, "demo_acceptance")

    @app.post("/api/v1/accounts/{aid}/execution/orders", status_code=202)
    def submit_order(aid: str, body: OrderRequest, _=Depends(operator)):
        execution.gate(aid)
        payload = body.model_dump(mode="json")
        key = payload.pop("idempotency_key")
        return queue_execution(aid, "ENTRY", payload, key)

    @app.post("/api/v1/accounts/{aid}/execution/modify", status_code=202)
    def modify_position(aid: str, body: PositionModification, _=Depends(operator)):
        payload = body.model_dump(mode="json")
        key = payload.pop("idempotency_key")
        return queue_execution(aid, "MODIFY", payload, key)

    @app.post("/api/v1/accounts/{aid}/execution/close", status_code=202)
    def close_position(aid: str, body: TicketAction, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_CLOSE_CONFIRMATION_REQUIRED")
        return queue_execution(aid, "CLOSE", {"ticket": body.ticket}, body.idempotency_key)

    @app.post('/api/v1/accounts/{aid}/execution/modify-order',status_code=202)
    def modify_pending_order(aid:str,body:PendingOrderModification,_=Depends(operator)):
        execution.gate(aid)
        payload = body.model_dump(mode='json')
        key = payload.pop('idempotency_key')
        return queue_execution(aid,'MODIFY_ORDER',payload,key)

    @app.post("/api/v1/accounts/{aid}/execution/cancel", status_code=202)
    def cancel_order(aid: str, body: TicketAction, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_CANCEL_CONFIRMATION_REQUIRED")
        return queue_execution(aid, "CANCEL", {"ticket": body.ticket}, body.idempotency_key)

    @app.post("/api/v1/accounts/{aid}/execution/close-all", status_code=202)
    def close_all(aid: str, body: Confirmation, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_CLOSE_ALL_CONFIRMATION_REQUIRED")
        execution.disarm(aid, "EMERGENCY_CLOSE_ALL", revoke=True)
        snapshot = account_by_id(aid)["snapshot"]
        results = [queue_execution(aid, "CANCEL", {"ticket": o["ticket"]}, str(uuid4())) for o in snapshot.get("orders", [])]
        results += [queue_execution(aid, "CLOSE", {"ticket": p["ticket"]}, str(uuid4())) for p in snapshot.get("positions", [])]
        return {"commands": results, "positions_closed": False, "confirmation": "WAIT_FOR_BROKER_RESULTS"}

    @app.get("/api/v1/execution/commands/{rid}")
    def execution_command(rid: str, _=Depends(authenticated)):
        return execution.command(rid)

    @app.get("/api/v1/basket-engine/pairs")
    def basket_pairs(_=Depends(authenticated)):
        return pair_baskets.report(db, pair_distribution)

    @app.put("/api/v1/basket-engine/pairs")
    def set_basket_pairs(body: pair_baskets.PairSelection, _=Depends(operator)):
        if body.enabled:
            raise ExecutionBlocked("MT5_AB_BASKET_ROUTING_RETIRED")
        saved = pair_baskets.configure(db, body)
        db.audit("operator", "BASKET_PAIR_ROUTING_SETTINGS",
                 payload={"mode": saved["mode"], "pairs": saved["pairs"], "accounts": saved["accounts"],
                          "enabled": saved["enabled"], "revision": saved["revision"]})
        return pair_baskets.report(db, pair_distribution)

    @app.post("/api/v1/basket-engine/pairs/close")
    def close_pair_baskets(body: pair_baskets.PairClose, _=Depends(operator)):
        result = pair_baskets.close_baskets(db, baskets, body)
        db.audit("operator", "PAIR_BASKETS_CLOSE_REQUESTED", payload=result)
        return result

    @app.post("/api/v1/basket-engine/pairs/stop")
    def stop_pair_baskets(_=Depends(operator)):
        pair_baskets.disarm(db)
        db.audit("operator", "PAIR_BASKET_STOP")
        return pair_baskets.report(db, pair_distribution)

    @app.post("/api/v1/basket-engine/pairs/position")
    def manage_pair_position(body: pair_baskets.PairPositionAction, _=Depends(operator)):
        result = pair_baskets.position_action(db, baskets, body, queue_execution)
        db.audit("operator", "PAIR_POSITION_ACTION", object_id=body.basket_id,
                 payload={"ticket": body.ticket, "action": body.action})
        return result

    @app.get("/api/v1/basket-engine")
    async def live_basket_status(_=Depends(authenticated)):
        # The feed publishes a replacement quote. This display read can sample it
        # without waiting for signal processing under Department C's live lock.
        feed = department_c.basket_feed_summary()
        config = department_c.config
        feed_status = (
            "AVAILABLE" if config.enabled and feed["status"] == "LIVE"
            and not department_c.store.observation_error
            else "UNAVAILABLE"
        )
        distributor_error = basket_distribution.last_error

        def load_report():
            return live_baskets.report(db, feed_status, distributor_error)

        snapshot = await basket_snapshots.read(
            (basket_status_revision, feed_status, distributor_error),
            load_report,
        )
        if snapshot is None:
            return JSONResponse({"refreshing": True}, status_code=202)
        return {**snapshot, "department_feed": feed,
                "distribution_attempt": basket_distribution.last_attempt}

    @app.put("/api/v1/basket-engine/settings")
    def live_basket_global(body: live_baskets.LiveGlobalSettings, mode: live_baskets.BasketMode = "LIVE", _=Depends(operator)):
        nonlocal basket_status_revision
        if body.enabled and db.setting("kill_switch", False):
            raise ExecutionBlocked("KILL_SWITCH_ACTIVE")
        result = live_baskets.configure(db, live_baskets.global_key(mode), body)
        basket_status_revision = uuid4()
        db.audit("operator", f"{mode}_BASKET_GLOBAL_SETTINGS", payload=result)
        return result

    @app.put("/api/v1/basket-engine/accounts/{aid}")
    def live_basket_account(aid: str, body: live_baskets.LiveAccountSettings, mode: live_baskets.BasketMode = "LIVE", _=Depends(operator)):
        nonlocal basket_status_revision
        account = account_by_id(aid)
        if account["mode"] != mode or account["status"] == "CREDENTIALS_REVOKED":
            raise ExecutionBlocked(f"{mode}_ACCOUNT_REQUIRED")
        if body.enabled and not body.execution_mode:
            control = execution.gate(aid)
            if control["verification"]["identity"].get("mode") != mode:
                raise ExecutionBlocked("BASKET_ACCOUNT_MODE_MISMATCH")
        result = live_baskets.configure(db, live_baskets.account_key(aid, mode), body)
        basket_status_revision = uuid4()
        db.audit("operator", f"{mode}_BASKET_ACCOUNT_SETTINGS", object_id=aid, payload=result)
        return result

    @app.post("/api/v1/basket-engine/accounts/{aid}/close")
    def live_basket_close(aid: str, body: BasketConfirmation, mode: live_baskets.BasketMode = "LIVE", _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_CLOSE_CONFIRMATION_REQUIRED")
        if account_by_id(aid)["mode"] != mode:
            raise ExecutionBlocked(f"{mode}_ACCOUNT_REQUIRED")
        key = live_baskets.account_key(aid, mode)
        prior = db.setting(key, {})
        config = live_baskets.LiveAccountSettings.model_validate({
            k: v for k, v in prior.items() if k not in ("revision", "changed_ms", "route_revision", "enrolled_ms")
        })
        live_baskets.configure(db, key, config.model_copy(update={"enabled": False}))
        for basket in baskets.list_active(aid):
            if basket["strategy"] == live_baskets.STRATEGY and basket["payload"].get("account_mode", "LIVE") == mode:
                baskets.request_close(aid, basket["id"])
        return {"close_requested": True}

    @app.post("/api/v1/basket-engine/accounts/{aid}/baskets/{bid}/close")
    def close_department_c_basket(aid: str, bid: str, body: BasketConfirmation, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_CLOSE_CONFIRMATION_REQUIRED")
        basket = baskets.get(aid, bid)
        if basket["strategy"] != live_baskets.STRATEGY:
            raise ExecutionBlocked("BASKET_NOT_FOUND")
        baskets.request_close(aid, bid)
        return {"close_requested": True}

    @app.post("/api/v1/basket-engine/accounts/{aid}/baskets/{bid}/positions/{ticket}/close")
    def close_department_c_position(aid: str, bid: str, ticket: int, body: BasketConfirmation, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_CLOSE_CONFIRMATION_REQUIRED")
        basket = baskets.get(aid, bid)
        if basket["strategy"] != live_baskets.STRATEGY or not any(
            pos["ticket"] == ticket for pos in basket["payload"].get("positions", [])
        ):
            raise ExecutionBlocked("BASKET_POSITION_NOT_FOUND")
        return queue_execution(aid, "CLOSE", {"basket_id": bid, "basket_live": True, "ticket": ticket}, str(uuid4()))

    @app.post("/api/v1/basket-engine/accounts/{aid}/baskets/{bid}/limits/{ticket}/cancel", status_code=202)
    def cancel_department_c_limit(aid: str, bid: str, ticket: int, body: BasketConfirmation, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_LIMIT_CANCEL_CONFIRMATION_REQUIRED")
        basket = baskets.get(aid, bid)
        if basket["strategy"] != live_baskets.STRATEGY or not any(
            order["ticket"] == ticket and order.get("type") in (2, 3)
            for order in basket["payload"].get("pending_orders", [])
        ):
            raise ExecutionBlocked("BASKET_PENDING_LIMIT_NOT_FOUND")
        prior = [command for command in baskets.commands(bid)
                 if command["action"] == "CANCEL" and command["payload"].get("ticket") == ticket]
        if prior and prior[-1]["state"] not in ("REJECTED", "EXPIRED"):
            return prior[-1]
        return queue_execution(aid, "CANCEL", {"basket_id": bid, "basket_live": True, "ticket": ticket},
                               f"basket:{bid}:CANCEL:{ticket}:{len(prior)}")

    @app.post("/api/v1/basket-engine/close-all")
    def close_department_c_positions(body: BasketConfirmation, mode: live_baskets.BasketMode, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_CLOSE_CONFIRMATION_REQUIRED")
        requested = 0
        for account in db.accounts():
            if account["mode"] != mode:
                continue
            for basket in baskets.list_active(account["id"]):
                if basket["strategy"] == live_baskets.STRATEGY and basket["payload"].get("account_mode", "LIVE") == mode:
                    baskets.request_close(account["id"], basket["id"])
                    requested += 1
        return {"close_requested": requested}

    @app.get("/api/v1/accounts/{aid}/baskets")
    def basket_status(aid: str, _=Depends(authenticated)):
        account_by_id(aid)
        return baskets.summary(aid)

    @app.put("/api/v1/accounts/{aid}/baskets/settings")
    def basket_settings(aid: str, body: BasketSettings, _=Depends(operator)):
        baskets.configure(aid, body)
        return baskets.summary(aid)

    @app.post("/api/v1/accounts/{aid}/baskets/switch")
    def basket_switch(aid: str, body: BasketSwitch, _=Depends(operator)):
        if body.enabled and account_by_id(aid)["mode"] == "LIVE":
            raise ExecutionBlocked("MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY")
        baskets.switch(aid, body.enabled)
        if not body.enabled:
            for b in baskets.list(aid):
                if b["state"] != "CLOSED" and b["payload"].get("acceptance"):
                    baskets.request_close(aid, b["id"], "DEMO_TEST_STOPPED")
        return baskets.summary(aid)

    @app.post("/api/v1/accounts/{aid}/baskets/layering")
    def basket_layering(aid: str, body: BasketSwitch, _=Depends(operator)):
        account_by_id(aid)
        c = baskets.control(aid)
        c["layering_paused"] = not body.enabled
        db.set_setting(f"basket_control:{aid}", c)
        execution.event(aid, "BASKET_LAYERING_RESUMED" if body.enabled else "BASKET_LAYERING_PAUSED")
        return baskets.summary(aid)

    @app.post("/api/v1/accounts/{aid}/baskets/create", status_code=202)
    def create_basket(aid: str, body: BasketCreate, _=Depends(operator)):
        if account_by_id(aid)["mode"] == "LIVE":
            raise ExecutionBlocked("MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY")
        execution.gate(aid, automatic=True)
        if not baskets.enabled(aid):
            raise ExecutionBlocked("BASKET_ENGINE_OFF")
        return baskets.create(aid, body.symbol, body.strategy, body.idempotency_key)

    @app.post("/api/v1/accounts/{aid}/baskets/demo-test", status_code=202)
    def demo_basket_test(aid: str, body: BasketDemoTest, _=Depends(operator)):
        if account_by_id(aid)["mode"] != "DEMO" or not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_DEMO_BASKET_TEST_CONFIRMATION_REQUIRED")
        execution.gate(aid)
        if any(b["state"] != "CLOSED" and b["payload"].get("acceptance") for b in baskets.list(aid)):
            raise ExecutionBlocked("DEMO_BASKET_TEST_ALREADY_RUNNING")
        config = next((s for s in baskets.settings(aid).strategies if s.strategy == body.strategy), None)
        if config is None or config.max_layers < 2:
            raise ExecutionBlocked("DEMO_TEST_REQUIRES_TWO_CONFIGURED_LAYERS")
        profile = RiskProfile.model_validate(account_by_id(aid)["risk"])
        if profile.max_positions < 2 or profile.max_per_symbol < 2:
            raise ExecutionBlocked("DEMO_TEST_REQUIRES_TWO_POSITION_ACCOUNT_LIMIT")
        ready = baskets.readiness(aid, body.symbol, body.strategy)
        quote = ready["broker_preflight"].get("symbols", {}).get(body.symbol, {})
        if not ready["preflight_fresh"]:
            raise ExecutionBlocked("BASKET_BROKER_CHECKS_REQUIRED")
        if not quote.get("eligible"):
            raise ExecutionBlocked(quote.get("reasons", ["BROKER_QUOTE_UNAVAILABLE"])[0])
        if quote.get("spread_points", float("inf")) > config.max_spread_points + 1e-6:
            raise ExecutionBlocked("BASKET_SPREAD_LIMIT")
        if not ready["can_test"]:
            codes = {"market_history": "BASKET_DEMO_MARKET_HISTORY_REQUIRED",
                     "strategy_signal": "BASKET_DEMO_SIGNAL_REQUIRED",
                     "test_volume": "BASKET_DEMO_VOLUME_REQUIRED",
                     "test_risk": "BASKET_DEMO_TWO_LAYER_RISK",
                     "test_margin": "BASKET_DEMO_MARGIN_REQUIRED",
                     "test_capacity": "BASKET_DEMO_POSITION_CAPACITY"}
            for check in ready["checks"]:
                if not check["passed"] and check["id"] in codes:
                    raise ExecutionBlocked(codes[check["id"]])
            raise ExecutionBlocked("BASKET_DEMO_PREREQUISITES_REQUIRED")
        return baskets.create(aid, body.symbol, body.strategy, body.idempotency_key, acceptance=True)

    @app.post("/api/v1/accounts/{aid}/baskets/preflight", status_code=202)
    def basket_preflight(aid: str, _=Depends(operator)):
        account_by_id(aid)
        send_worker(aid, {"kind": "basket_preflight"})
        return {"requested": True, "orders_submitted": False}

    @app.post("/api/v1/accounts/{aid}/baskets/close-all", status_code=202)
    def close_account_baskets(aid: str, body: BasketConfirmation, _=Depends(operator)):
        account_by_id(aid)
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_CLOSE_CONFIRMATION_REQUIRED")
        baskets.switch(aid, False)
        for b in baskets.list(aid):
            baskets.request_close(aid, b["id"])
        return {"requested": True, "positions_closed": False}

    @app.post("/api/v1/accounts/{aid}/baskets/{bid}/close", status_code=202)
    def close_basket(aid: str, bid: str, body: BasketConfirmation, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_CLOSE_CONFIRMATION_REQUIRED")
        baskets.request_close(aid, bid)
        return baskets.get(aid, bid)

    @app.post("/api/v1/accounts/{aid}/baskets/{bid}/reconcile", status_code=202)
    def reconcile_basket(aid: str, bid: str, _=Depends(operator)):
        b = baskets.get(aid, bid)
        b["payload"]["recovery_hold"] = False
        baskets.save(b)
        send_worker(aid, {"kind": "reconcile_execution"})
        return {"requested": True, "state": b["state"]}

    @app.post("/api/v1/accounts/{aid}/baskets/reset")
    def reset_basket_settings(aid: str, body: BasketConfirmation, _=Depends(operator)):
        if not body.confirmed:
            raise ExecutionBlocked("EXPLICIT_BASKET_RESET_CONFIRMATION_REQUIRED")
        baskets.switch(aid, False)
        baskets.configure(aid, BasketSettings())
        return baskets.summary(aid)

    @app.post("/api/v1/replay/baskets")
    def replay_baskets(body: BasketReplayRequest, _=Depends(operator)):
        return basket_replay(body)

    @app.post("/api/v1/trading/pause")
    def pause(session=Depends(authenticated)):
        db.set_setting("paused", True)
        live_baskets.disarm(db)
        pair_baskets.disarm(db)
        execution.disarm_all("GLOBAL_PAUSE", revoke=False)
        db.audit(session["role"], "GLOBAL_PAUSE")
        return {"paused": True, "positions_closed": False}

    @app.post("/api/v1/trading/kill-switch")
    def kill(session=Depends(authenticated)):
        db.set_setting('department_c_auto_account','')
        db.set_setting("kill_switch", True)
        futures_execution.stop_all("The workspace emergency stop is active.")
        live_baskets.disarm(db)
        pair_baskets.disarm(db)
        db.set_setting("paused", True)
        execution.disarm_all("KILL_SWITCH_ACTIVE", revoke=True)
        db.audit(session["role"], "KILL_SWITCH", payload={"policy": "BLOCK_NEW_ENTRIES"})
        return {"kill_switch": True, "policy": "BLOCK_NEW_ENTRIES", "positions_closed": False}

    @app.post("/api/v1/trading/reset-kill")
    def reset_kill(body: Confirmation, _=Depends(operator)):
        if not body.confirmed:
            raise HTTPException(422, "Confirm reset; entries will remain paused")
        db.set_setting("kill_switch", False)
        db.audit("operator", "KILL_RESET_REMAINS_PAUSED")
        return {"kill_switch": False, "paused": True}

    @app.get("/api/v1/market/quotes")
    def quotes(_=Depends(authenticated)):
        now = time.time() * 1000
        values = db.setting("quote_cache", {}) if scope == "companion" else state["quotes"]
        catalog = db.setting("mt5_symbol_aliases", {})
        result = []
        for q in values.values():
            point = next((s.get("point") for s in state["symbols"].get(q["account_id"], []) if s["name"] == q["symbol"]), None)
            spread = float(q["ask"])-float(q["bid"])
            result.append({**q, "age_ms": int(now-q["time_msc"]), "spread": spread,
                           "spread_points": spread/float(point) if point and float(point)>0 else None,
                           "updated_at_utc": utc_iso(q["time_msc"]),
                           "instrument": next((base for base, mapping in catalog.get(q["account_id"], {}).items() if mapping["symbol"] == q["symbol"]), q["symbol"])})
        return result

    @app.get("/api/v1/market/{symbol}/ticks")
    def recent_ticks(symbol: str, account_id: str, count: int = 200, _=Depends(authenticated)):
        account_by_id(account_id)
        if not 1 <= count <= 1000:
            raise HTTPException(422, "Choose 1–1,000 recent ticks")
        rows = [t.model_dump(mode="json") for t in list(pipeline.buffer)
                if t.account_id == account_id and t.symbol == symbol]
        return {"ticks": rows[-count:], "time_basis": "UTC", "retention": "BOUNDED_LIVE_BUFFER"}

    def bar_payload(symbol: str, account_id: str, timeframe: str = "M5"):
        account_by_id(account_id)
        if timeframe not in TIMEFRAMES:
            raise HTTPException(422, "Unsupported timeframe")
        with db.read_connection() as connection:
            row = connection.execute(
                "SELECT payload FROM market_bars WHERE account_id=? AND symbol=? AND state=? "
                "ORDER BY created DESC LIMIT 1", (account_id, symbol, timeframe)
            ).fetchone()
        payload: dict[str, Any] = json.loads(row[0]) if row else {
                "bars": [],
                "source": "UNAVAILABLE",
                "reason": "Connect an account and select a discovered symbol",
            }
        if payload.get("source") == "MT5_BROKER_OHLC" and payload.get("time_basis") != "UTC":
            offset = db.setting("mt5_clock_offsets", {}).get(account_id)
            if offset is None:
                return {"bars": [], "source": "UNAVAILABLE", "reason": "Waiting for broker UTC clock calibration"}
            payload = {**payload, "time_basis": "UTC", "broker_utc_offset_seconds": offset,
                       "bars": [{**b, "broker_time": b["time"], "time": b["time"]-offset} for b in payload["bars"]]}
        return payload

    @app.get("/api/v1/market/{symbol}/bars")
    def bars(symbol: str, account_id: str, timeframe: str = "M5", _=Depends(authenticated)):
        # Build the full broker history response in this endpoint's worker.
        # FastAPI's recursive encoding of untyped lists otherwise runs on the
        # API event loop and holds up unrelated health/auth requests.
        return JSONResponse(bar_payload(symbol, account_id, timeframe))

    @app.get("/api/v1/market/{symbol}/features")
    def feature_values(symbol: str, account_id: str, _=Depends(authenticated)):
        payload = bar_payload(symbol, account_id, "M5")
        values = [
            Bar.model_validate(
                {k: b[k] for k in ("time", "open", "high", "low", "close", "tick_volume")}
            )
            for b in payload["bars"] if b.get("closed", True)
        ]
        return {
            **features(values),
            "account_id": account_id,
            "symbol": symbol,
            "source": payload["source"],
        }

    @app.get("/api/v1/risk/summary")
    def risk_summary(_=Depends(authenticated)):
        accounts = db.accounts()
        executing = [execution.status(a["id"], account=a) for a in accounts
                     if a["status"] in ("CONNECTED_READ_ONLY", "LIVE_LOCKED")]
        return {
            "paused": db.setting("paused", True),
            "kill_switch": db.setting("kill_switch", False),
            "live_enabled": any(s["mode"] == "LIVE" and s["auto_operational"] for s in executing),
            "execution_enabled": any(s["auto_operational"] for s in executing),
            "default_profile": RiskProfile(),
            "accounts": [
                {"id": a["id"], "risk": a["risk"], "status": a["status"]} for a in accounts
            ],
        }

    @app.post("/api/v1/risk/calculate")
    def calculate(body: SizeRequest, session=Depends(authenticated)):
        try:
            result = size_position(body)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        db.add("lot_calculations", result, state="RESEARCH_CALCULATION")
        db.audit(session["role"], "RISK_CALCULATED")
        return result

    @app.get("/api/v1/records/{collection}")
    def records(collection: str, limit: int | None = None, _=Depends(authenticated)):
        allowed = {
            "signals",
            "orders",
            "deals",
            "positions",
            "compounding_snapshots",
            "audit_logs",
            "system_events",
            "lot_calculations",
            "replays",
            "account_signal_decisions",
        }
        if collection not in allowed:
            raise HTTPException(404, "Unknown collection")
        if limit is not None and not 1 <= limit <= 500:
            raise HTTPException(422, "Record limit must be between 1 and 500")
        if collection == "orders":
            return orders() if limit is None else recent_orders(limit)
        return JSONResponse(db.records(collection, limit=limit or 500))

    def recent_orders(limit):
        with db.read_connection() as connection:
            legacy = connection.execute("SELECT * FROM orders ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
            commands = connection.execute(
                "SELECT * FROM execution_commands ORDER BY created DESC LIMIT ?", (limit,)
            ).fetchall()
        rows = [{**dict(row), "payload": json.loads(row["payload"])} for row in legacy]
        for row in commands:
            command = {**dict(row), "payload": json.loads(row["payload"]), "result": json.loads(row["result"])}
            rows.append({"id": row["id"], "account_id": row["account_id"], "state": row["state"],
                         "created": row["created"], "payload": command})
        return sorted(rows, key=lambda row: row["created"], reverse=True)[:limit]

    @app.get("/api/v1/performance")
    async def performance(since: int = 0, until: int = 0, horizon: int = 30,
                    criterion: Literal["direction", "target_first"] = "direction", _=Depends(operator)):
        if since < 0 or until < 0 or until and since >= until:
            raise HTTPException(422, "Select a valid performance date range")
        if horizon not in (15, 30, 60):
            raise HTTPException(422, "Choose a 15, 30 or 60 second evaluation horizon")
        binance_performance.refresh()
        end = until or 253402300799000
        tolerance = department_c.config.outcome_tolerance_ms
        snapshot = await performance_snapshots.read(
            (since, end, horizon, criterion, tolerance),
            lambda: performance_report(db, department_c.store, since, end, horizon, criterion, tolerance),
        )
        if snapshot is None:
            return JSONResponse({"refreshing": True}, status_code=202)
        return snapshot

    @app.get("/api/v1/positions")
    def positions(_=Depends(authenticated)):
        return db.records("positions")

    @app.get("/api/v1/orders")
    def orders(_=Depends(authenticated)):
        return db.records("orders") + [{"id": c["id"], "account_id": a["id"], "state": c["state"],
                 "created": c["created"], "payload": c} for a in db.accounts() for c in execution.commands(a["id"])]

    @app.post("/api/v1/replay/sessions")
    def run_replay(body: ReplayRequest, _=Depends(operator)):
        try:
            result = replay(body)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        rid = db.add("replays", result, symbol=body.symbol, state="RESEARCH_COMPLETE")
        db.audit("operator", "REPLAY_COMPLETED", rid)
        return {"id": rid, **result}

    @app.get("/api/v1/system/health")
    def health(_=Depends(authenticated)):
        workers = supervisor.health() if supervisor else []
        execution_accounts = [execution.status(a["id"], account=a) for a in db.accounts()]
        workers = [{**w, "native_setup": state["native_setup"].get(w.get("account_id"), {})} for w in workers]
        bridge_states = [
            w.get("native_bridge", "NOT_CONNECTED") if w.get("alive") else "NOT_CONNECTED"
            for w in workers
        ]
        connected = sum(
            (b.get("status") if isinstance(b, dict) else b) == "CONNECTED" for b in bridge_states
        )
        native_status = (
            "CONNECTED"
            if connected and connected == len(workers)
            else "PARTIAL"
            if connected
            else "LISTENING"
            if any(
                (b.get("status") if isinstance(b, dict) else b) in ("LISTENING", "WAITING_FOR_EA")
                for b in bridge_states
            )
            else "NOT_CONNECTED"
        )
        # Listening, initialization and validated data flow are distinct facts.
        native_evidence = [b for b in bridge_states if isinstance(b, dict)]
        if native_evidence:
            healthy = sum("BRIDGE_HEALTHY" in b.get("evidence_states", []) for b in native_evidence)
            if healthy and healthy == len(workers):
                native_status = "BRIDGE_HEALTHY"
            elif healthy:
                native_status = "PARTIAL"
            else:
                stages = ("BRIDGE_ERROR", "TICK_STREAM_ACTIVE", "SYMBOL_SUBSCRIBED",
                          "EA_INITIALIZED", "TERMINAL_CONNECTED", "PROCESS_STARTED")
                native_status = next((stage for stage in stages if any(
                    stage in b.get("evidence_states", []) for b in native_evidence)), native_status)
        return {
            "product": "DESITRADERPRO EA",
            "version": __version__,
            "api": "ONLINE",
            "database": "SQLITE_WAL",
            "scope": scope,
            "host": "WINDOWS" if os.name == "nt" else "UNSUPPORTED_EXECUTION_HOST",
            "cpu_percent": psutil.cpu_percent(),
            "ram_mb": round(psutil.Process().memory_info().rss / 1024**2),
            "workers": workers,
            "tick_counters": dict(pipeline.counters),
            "last_broker_update": db.setting("last_broker_update"),
            "native_bridge": native_status,
            "sign_in_audit": {"pending": len(auth_audit_jobs), "error": auth_audit_error},
            "market_cache_writer": market_cache.health() if market_cache is not None else {'mode':'SYNCHRONOUS_TEST_RUNTIME'},
            "native_evidence": native_evidence,
            "live_trading": "ACTIVE" if any(s["mode"] == "LIVE" and s["auto_operational"]
                                            for s in execution_accounts) else "AUTHORIZATION_REQUIRED",
            "execution_accounts": execution_accounts,
            "support": "desitraderpro@gmail.com",
        }

    @app.get("/api/v1/system/health/binance")
    def binance_health(_=Depends(operator)):
        accounts = binance_accounts.list()["accounts"]
        futures = {row["id"]: row for row in futures_baskets.account_status(accounts)}
        entries = futures_execution.entry_status()
        execution_running = futures_execution.thread.is_alive()
        fields = ("id", "name", "product", "environment", "enabled", "status", "stale",
                  "synced_at", "last_attempt", "next_sync_at", "permissions", "error")
        report = []
        for account in accounts:
            row = {key: account[key] for key in fields}
            futures_account = futures.get(account["id"])
            if futures_account is not None:
                row["auto_bot_on"] = account["id"] in entries["enabled_accounts"]
                row["entry_blocker"] = (
                    "The workspace emergency stop is active." if entries["global_stop"] else
                    "The Binance Futures execution worker is stopped." if not execution_running else
                    "Refresh the Binance connection." if account["stale"] else
                    futures_account["funding_issue"] or entries["messages"].get(account["id"])
                )
            report.append(row)
        return {"sync_worker_running": binance_accounts.thread.is_alive(),
                "futures_worker_running": execution_running, "accounts": report}

    @app.get("/api/v1/system/terminals")
    def terminals(_=Depends(operator)):
        candidates: list[str] = []
        for base in (
            Path(os.environ.get("ProgramFiles", "C:/Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
        ):
            if base.is_dir():
                candidates.extend(str(p) for p in base.glob("*/terminal64.exe"))
        return candidates

    @app.get("/api/v1/system/mt5/running-terminals")
    def running_terminals(_=Depends(operator)):
        result = set()
        for process in psutil.process_iter(["exe"]):
            try:
                executable = process.info.get("exe")
                if executable and Path(executable).name.lower() == "terminal64.exe":
                    result.add(str(Path(executable).resolve()))
            except (psutil.Error, OSError):
                continue
        return sorted(result)

    @app.post("/api/v1/system/mt5/detect")
    def detect_mt5(body: TerminalDetection, _=Depends(operator)):
        path = Path(body.terminal_path)
        if str(path.resolve()) not in running_terminals(_):
            raise HTTPException(422, "Open MT5 and sign in to your broker, then scan again")
        result = probe_terminal(path)
        if not result["ok"]:
            db.add("system_events", {"code": result["code"], "retcode": result.get("retcode")}, state="MT5_DETECTION_FAILED")
            raise HTTPException(503, result["code"])
        detection_id = str(uuid4())
        state["detections"][detection_id] = (time.monotonic(), result["account"])
        # Expire previous scan results; no credentials are ever requested or stored.
        state["detections"] = {k:v for k,v in state["detections"].items() if time.monotonic()-v[0] < 120}
        return {"detection_id": detection_id, **result["account"], "execution_enabled": False}

    @app.post("/api/v1/accounts/attach-mt5", status_code=202)
    def attach_mt5(body: TerminalAttachment, _=Depends(operator)):
        detected = state["detections"].get(body.detection_id)
        if not detected or time.monotonic()-detected[0] > 120:
            raise HTTPException(422, "Scan the logged-in terminal again")
        account = detected[1]
        with db.connection() as c:
            existing = c.execute("SELECT id FROM accounts WHERE login=? AND server=?", (account["login"], account["server"])).fetchone()
            aid = existing["id"] if existing else str(uuid4())
            worker = supervisor.workers.get(aid) if supervisor else None
            if worker and worker["process"].is_alive():
                return {"account_id": aid, "status": worker["status"], "already_connected": True}
            if not existing:
                bid, ref = str(uuid4()), str(uuid4())
                broker = c.execute("SELECT id FROM brokers WHERE name=?", (account["broker"],)).fetchone()
                if broker:
                    bid = broker[0]
                else:
                    c.execute("INSERT INTO brokers VALUES(?,?)", (bid, account["broker"]))
                c.execute("INSERT INTO credential_refs VALUES(?,?,?)", (ref, "MT5_TERMINAL_SESSION_NO_PASSWORD", utc_now()))
                c.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                          (aid,bid,f"{account['broker']} MT5",account["login"],account["server"],account["mode"],"DISCONNECTED",ref,account["terminal_path"],"[]",RiskProfile().model_dump_json(),utc_now()))
        attachments = db.setting("mt5_terminal_connections", {})
        attachments[aid] = {"terminal_path": account["terminal_path"], "data_path": account["data_path"]}
        db.set_setting("mt5_terminal_connections", attachments)
        enabled = set(db.setting("data_auto_connect_accounts", []))
        db.set_setting("data_auto_connect_accounts", sorted(enabled|{aid}))
        db.audit("operator", "MT5_CURRENT_TERMINAL_ATTACHED_READ_ONLY", aid)
        if supervisor:
            supervisor.connect(aid)
        return {"account_id": aid, "status": "CONNECTING_READ_ONLY", "execution_enabled": False}

    @app.get("/api/v1/accounts/{aid}/market-data")
    def market_data_health(aid: str, _=Depends(authenticated)):
        account = account_by_id(aid)
        selected_quotes = [q for q in quotes(_) if q["account_id"] == aid]
        fresh = [q for q in selected_quotes if -1000 <= q["age_ms"] <= 5000]
        info = account.get("snapshot", {}).get("account", {})
        execution_state = execution.status(aid)
        return {**state["market_data"].get(aid, {}),
                "provider": "MetaTrader5", "connection_status": account["status"],
                "execution_status": execution_state["state"],
                "auto_enabled": execution_state["auto_enabled"],
                "streaming_status": "STREAMING" if fresh else "WAITING_FOR_TICKS" if account["status"] in ("CONNECTED_READ_ONLY", "LIVE_LOCKED") else "DISCONNECTED",
                "last_update_utc": max((q["updated_at_utc"] for q in selected_quotes), default=None),
                "fresh_symbols": [q["symbol"] for q in fresh],
                "broker": info.get("company", account["broker"]), "login": account["login"],
                "server": account["server"], "currency": info.get("currency"),
                "symbol_mapping": db.setting("mt5_symbol_aliases", {}).get(aid, {}),
                "execution_enabled": execution_state["auto_operational"]}

    @app.post("/api/v1/accounts/{aid}/history", status_code=202)
    def request_history(aid: str, symbol: str, timeframe: str = "M5", count: int = 300, _=Depends(operator)):
        account = account_by_id(aid)
        if symbol not in account["symbols"] or timeframe not in TIMEFRAMES or not 1 <= count <= 20000:
            raise HTTPException(422, "Choose a subscribed symbol, supported timeframe and 1–20,000 candles")
        worker = supervisor.workers.get(aid) if supervisor else None
        if not worker or not worker["process"].is_alive():
            raise HTTPException(409, "Connect the MT5 data worker first")
        try:
            worker["commands"].put_nowait({"kind": "history", "symbol": symbol, "timeframe": timeframe, "count": count})
        except queue.Full:
            raise HTTPException(503, "History queue is busy; try again") from None
        return {"requested": True, "symbol": symbol, "timeframe": timeframe, "count": count}

    @app.post("/api/v1/system/backup")
    def backup(_=Depends(operator)):
        backup_dir = data / "backups"
        backup_dir.mkdir(exist_ok=True)
        destination = backup_dir / f"desitraderpro-{int(time.time())}-{uuid4().hex[:8]}.sqlite3"
        db.backup(destination)
        db.audit("operator", "DATABASE_BACKUP_CREATED")
        return FileResponse(
            destination, filename=destination.name, media_type="application/octet-stream"
        )

    @app.get("/api/v1/openapi.json")
    def openapi(_=Depends(authenticated)):
        return app.openapi()

    @app.websocket("/api/v1/ws")
    async def websocket(ws: WebSocket):
        origin = ws.headers.get("origin")
        host = ws.headers.get("host")
        if not sessions.get(ws.cookies.get("dtp_session")) or (
            origin and origin not in (f"http://{host}", f"https://{host}")
        ):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            last_health = 0.0
            while sessions.get(ws.cookies.get("dtp_session")):
                if time.monotonic()-last_health >= 5:
                    await ws.send_json(
                    {
                        "event_type": "system.health",
                        "schema_version": "1.0",
                        "occurred_at_utc": utc_now(),
                        "payload": {"refresh": True, "paused": await asyncio.to_thread(db.setting, "paused", True)},
                    }
                    )
                    last_health = time.monotonic()
                await ws.send_json({"event_type": "market.quotes", "schema_version": "1.0",
                                    "occurred_at_utc": utc_now(), "payload": await asyncio.to_thread(quotes)})
                await asyncio.sleep(1)
            await ws.close(code=1008)
        except WebSocketDisconnect:
            pass

    @app.websocket('/api/v1/department-c/stream')
    async def department_c_stream(ws:WebSocket):
        origin,host = ws.headers.get('origin'),ws.headers.get('host')
        if not sessions.get(ws.cookies.get('dtp_session')) or (origin and origin not in (f'http://{host}',f'https://{host}')):
            await ws.close(code=1008)
            return
        await ws.accept()
        signature = None
        try:
            while sessions.get(ws.cookies.get('dtp_session')):
                value = await asyncio.to_thread(department_c.live_snapshot)
                quote = value['quote']
                current = (quote.get('session_id'),quote.get('sequence'),quote.get('timestamp_ms'),value['status'],value['error'],
                    value['consensus'], value['mt5_feed'], value['execution'].get('checked_at_ms'),
                    value['execution'].get('basket_signal_outcomes'),
                    tuple((s['id'],s['status'],s.get('mt5_status'),s.get('mt5_execution_reason'),
                           s.get('mt5_execution_detail')) for s in value['history']),
                    tuple(s['id'] for s in value['signals']),value['audit']['error'],
                    tuple((s['id'],s['status'],s.get('mt5_preview_status'),s.get('pair_id'))
                          for s in value['department_a'] + value['department_b']),
                    tuple((s['id'], s['expires_at_ms'], s['status'], s.get('mt5_status'),
                           s.get('mt5_execution_reason'),s.get('mt5_execution_detail'),tuple(s['reasons']),
                           (s.get('mt5_price_preview') or {}).get('quote_timestamp_ms'))
                          for s in value['confirmed_signals']),
                    tuple((p['id'], p['state'], p['expired']) for p in value['synchronization_monitor']['pairs']),
                    value['price_synchronization'].get('observed_at_ms'),
                    value['price_synchronization'].get('fresh'))
                if current!=signature:
                    await ws.send_json({'event_type':'department_c.live','payload':value})
                    signature = current
                await asyncio.sleep(.05)
            await ws.close(code=1008)
        except WebSocketDisconnect:
            pass

    @app.get('/api/v1/accounts/{aid}/analytics/{symbol}')
    def analytics_snapshot(aid: str, symbol: str, _=Depends(authenticated)):
        account_by_id(aid)
        if analytics is None:
            raise HTTPException(503, 'Analytics service has not started')
        return analytics.snapshot(aid, symbol)

    @app.put('/api/v1/accounts/{aid}/analytics/{symbol}/config')
    def analytics_config(aid: str, symbol: str, body: AnalyticsConfig, _=Depends(operator)):
        account_by_id(aid)
        if analytics is None:
            raise HTTPException(503, 'Analytics service has not started')
        try:
            result = analytics.configure(aid, symbol, body.model_dump())
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        from .microstructure.gate import config_hash
        db.set_setting('micro_veto:' + aid + ':' + symbol, {'enabled': body.execution_veto, 'config_hash': config_hash(body)})
        db.audit('operator', 'ANALYTICS_CONFIGURED', payload={'account_id': aid, 'symbol': symbol})
        return {'configuration': result, 'coverage_reset': True, 'execution_controls_changed': False}

    @app.get('/api/v1/accounts/{aid}/analytics/{symbol}/range')
    def analytics_range(aid: str, symbol: str, start_ms: int, end_ms: int, _=Depends(authenticated)):
        account_by_id(aid)
        if analytics is None:
            raise HTTPException(503, 'Analytics service has not started')
        try:
            return analytics.range_profile(aid, symbol, start_ms, end_ms)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @app.get('/api/v1/accounts/{aid}/analytics/{symbol}/history')
    def analytics_history(aid: str, symbol: str, kind: str = 'profile', count: int = 100, _=Depends(authenticated)):
        account_by_id(aid)
        if analytics is None:
            raise HTTPException(503, 'Analytics service has not started')
        if kind not in ('tick', 'book', 'profile') or not 1 <= count <= 1000:
            raise HTTPException(422, 'Choose tick, book or profile history and 1–1000 records')
        return {'account_id': aid, 'symbol': symbol, 'records': analytics.history.read(aid, symbol, kind, count),
                'coverage': 'BOUNDED_RECORDED_OBSERVATIONS', 'retention_limit': analytics.history.retention}

    @app.websocket('/api/v1/analytics/stream')
    async def analytics_stream(ws: WebSocket, account_id: str, symbol: str):
        origin, host = ws.headers.get('origin'), ws.headers.get('host')
        if not sessions.get(ws.cookies.get('dtp_session')) or (origin and origin not in (f'http://{host}', f'https://{host}')):
            await ws.close(code=1008)
            return
        if analytics is None or not any(a['id'] == account_id for a in db.accounts()):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while sessions.get(ws.cookies.get('dtp_session')):
                snapshot = await asyncio.to_thread(analytics.snapshot, account_id, symbol)
                snapshot['sent_at_ms'] = int(time.time() * 1000)
                await asyncio.wait_for(ws.send_json(snapshot), timeout=2)
                await asyncio.sleep(.25)
        except (WebSocketDisconnect, TimeoutError):
            pass

    @app.post('/api/v1/analytics/dashboard-timing')
    def analytics_dashboard_timing(body: dict, _=Depends(authenticated)):
        try:
            delay = float(body['elapsed_ms'])
            if not 0 <= delay <= 60000:
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            raise HTTPException(422, 'Invalid elapsed milliseconds') from None
        if analytics:
            with analytics.lock:
                analytics.metrics['dashboard_ms'].append(delay)
        return {'recorded': analytics is not None}

    register_binance(app, binance_accounts, operator)
    register_futures(app, futures_baskets, futures_execution, operator)
    register_spot_orders(app, binance_orders, operator)
    register_orderflow(app, lambda: orderflow, authenticated, operator, sessions)
    register_institutional(app, lambda: institutional, authenticated, operator, sessions)
    register_newshunter(app, newshunter, authenticated, operator)
    register_department_c(app, department_c, authenticated, operator)
    from .marketdata.routes import register_marketdata
    register_marketdata(app, lambda: marketdata, lambda: supervisor, authenticated, operator)

    static = ROOT / "web" / "dist"
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True), name="ui")
    else:

        @app.get("/")
        def build_required():
            return {
                "product": "DESITRADERPRO EA",
                "status": "Build the web frontend: npm ci && npm run build",
            }

    return app
