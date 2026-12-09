"""Synthetic MT5 contract tests. These never constitute real broker acceptance."""

import json
import sqlite3
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.basket.live import (
    LiveAccountSettings,
    LiveGlobalSettings,
    account_key,
    configure,
    disarm,
    distribute,
    global_key,
    ms,
    validate_signal,
)
from desitraderpro.db import Database, utc_now
from desitraderpro.execution_store import ExecutionBlocked
from desitraderpro.models import RiskProfile
from desitraderpro.mt5_connector import BrokerClock
from desitraderpro.mt5_execution import MAGIC, MT5ExecutionAdapter


class Record(SimpleNamespace):
    def _asdict(self):
        return vars(self)


class SyntheticMT5:
    ACCOUNT_TRADE_MODE_DEMO = 0
    ACCOUNT_TRADE_MODE_REAL = 2
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_SELL_LIMIT = 2, 3
    ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP = 4, 5
    TRADE_ACTION_DEAL, TRADE_ACTION_PENDING, TRADE_ACTION_SLTP, TRADE_ACTION_REMOVE = 1, 5, 6, 8
    TRADE_ACTION_MODIFY = 7
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    SYMBOL_TRADE_EXECUTION_MARKET = 2
    ORDER_TIME_GTC, ORDER_TIME_SPECIFIED = 0, 2
    ORDER_STATE_CANCELED = 2
    SYMBOL_TRADE_MODE_FULL, SYMBOL_TRADE_MODE_LONGONLY, SYMBOL_TRADE_MODE_SHORTONLY = 4, 1, 2
    TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL, TRADE_RETCODE_PLACED = 10009, 10010, 10008
    TRADE_RETCODE_TIMEOUT, TRADE_RETCODE_CONNECTION = 10012, 10031

    def __init__(self, path):
        self.account = Record(
            login=123,
            server="Fixture-DEMO",
            trade_mode=0,
            company="Synthetic Broker",
            trade_allowed=True,
            trade_expert=True,
            balance=10000,
            equity=10000,
            margin_free=10000,
            currency="USD",
        )
        self.terminal = Record(
            connected=True, trade_allowed=True, tradeapi_disabled=False, data_path=str(path)
        )
        self.spec = Record(
            name="EURUSD",
            point=0.00001,
            digits=5,
            volume_min=0.01,
            volume_max=100,
            volume_step=0.01,
            trade_stops_level=10,
            trade_freeze_level=0,
            trade_tick_size=0.00001,
            trade_mode=4,
            order_mode=127,
            filling_mode=3,
            trade_exemode=2,
        )
        self.open_positions, self.pending, self.deals, self.order_history, self.sends = (
            [],
            [],
            [],
            [],
            [],
        )
        self.next_ticket = 100
        self.quote_age = 0
        self.response_mode = "CONFIRMED"
        self.enter_send = None
        self.release_send = None

    def account_info(self):
        return self.account

    def terminal_info(self):
        return self.terminal

    def symbol_info(self, symbol):
        return self.spec if symbol == "EURUSD" else None

    def symbol_select(self, symbol, visible):
        return symbol == "EURUSD"

    def symbol_info_tick(self, symbol):
        return Record(bid=1.10000, ask=1.10010, time_msc=int(time.time() * 1000) - self.quote_age)

    def positions_get(self, ticket=None):
        return tuple(p for p in self.open_positions if ticket is None or p.ticket == ticket)

    def orders_get(self, ticket=None):
        return tuple(o for o in self.pending if ticket is None or o.ticket == ticket)

    def history_deals_get(self, *args, ticket=None, position=None):
        return tuple(d for d in self.deals if (ticket is None or d.ticket == ticket)
                     and (position is None or d.position_id == position))

    def history_orders_get(self, *args, ticket=None):
        return tuple(o for o in self.order_history if ticket is None or o.ticket == ticket)

    def order_calc_profit(self, side, symbol, volume, entry, stop):
        return (stop - entry) * 100000 * volume * (1 if side == 0 else -1)

    def order_calc_margin(self, side, symbol, volume, entry):
        return 1000 * volume

    def order_check(self, request):
        return Record(retcode=10014 if request.get("volume", 1) > self.spec.volume_max else 0)

    def order_send(self, request):
        self.sends.append(dict(request))
        if self.enter_send:
            self.enter_send.set()
            self.release_send.wait(3)
        if self.response_mode == "NO_RESPONSE":
            return None
        if self.response_mode == "REJECTED":
            return Record(retcode=10018, order=0, deal=0, volume=0, price=0, request_id=1)
        self.next_ticket += 1
        ticket = self.next_ticket
        action = request["action"]
        deal = 0
        if action == self.TRADE_ACTION_DEAL:
            deal = ticket + 1000
            position = request.get("position", ticket)
            if "position" in request:
                self.open_positions = [p for p in self.open_positions if p.ticket != position]
            else:
                self.open_positions.append(
                    Record(
                        ticket=ticket,
                        identifier=position,
                        type=request["type"],
                        symbol=request["symbol"],
                        volume=request["volume"],
                        sl=request["sl"],
                        tp=request["tp"],
                        price_open=request["price"],
                        magic=request["magic"],
                    )
                )
            if self.response_mode != "NO_HISTORY":
                self.deals.append(
                    Record(
                        ticket=deal,
                        order=ticket,
                        position_id=position,
                        symbol=request["symbol"],
                        type=request["type"],
                        entry=1 if "position" in request else 0,
                        volume=request["volume"],
                        price=request["price"],
                        profit=0,
                        swap=0,
                        commission=-0.01,
                        time=int(time.time()),
                        time_msc=int(time.time() * 1000),
                        magic=request["magic"],
                        comment=request["comment"],
                    )
                )
        elif action == self.TRADE_ACTION_PENDING:
            self.pending.append(
                Record(
                    ticket=ticket,
                    symbol=request["symbol"],
                    volume_current=request["volume"],
                    magic=request["magic"],
                    comment=request["comment"],
                    price_open=request["price"],
                    type=request['type'],sl=request['sl'],tp=request['tp'],
                    state=1,
                )
            )
        elif action == self.TRADE_ACTION_MODIFY:
            target = next(o for o in self.pending if o.ticket==request['order'])
            target.price_open,target.sl,target.tp = request['price'],request['sl'],request['tp']
        elif action == self.TRADE_ACTION_SLTP:
            target = next(p for p in self.open_positions if p.ticket == request["position"])
            target.sl, target.tp = request["sl"], request["tp"]
        elif action == self.TRADE_ACTION_REMOVE:
            target = next(o for o in self.pending if o.ticket == request["order"])
            self.pending.remove(target)
            target.state = self.ORDER_STATE_CANCELED
            self.order_history.append(target)
        return Record(
            retcode=10008 if action == 5 else 10009,
            order=ticket,
            deal=deal,
            volume=request.get("volume", 0),
            price=request.get("price", 0),
            request_id=1,
        )


def add_account(db, path, aid="a", mode="DEMO", login=123):
    with db.connection() as c:
        c.execute("INSERT OR IGNORE INTO brokers VALUES(?,?)", ("b", "Synthetic Broker"))
        c.execute(
            "INSERT OR IGNORE INTO credential_refs VALUES(?,?,?)", (aid, "SYNTHETIC", utc_now())
        )
        c.execute(
            "INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                aid,
                "b",
                aid,
                login,
                "Fixture-" + mode,
                mode,
                "CONNECTED_READ_ONLY",
                aid,
                str(path / "terminal64.exe"),
                '["EURUSD"]',
                RiskProfile().model_dump_json(),
                utc_now(),
            ),
        )
    return {"id": aid, "login": login, "server": "Fixture-" + mode, "mode": mode}


@pytest.mark.parametrize("entry,expected,intelligent", [
    (3499.50, "PENDING", False), (3500.30, "REJECTED", False), (3499.50, "PENDING", True),
])
def test_paired_gold_market_and_limit_keep_source_levels(tmp_path, monkeypatch, entry, expected, intelligent):
    from desitraderpro.basket import live

    class GoldVendor(SyntheticMT5):
        def symbol_info(self, symbol):
            return self.spec if symbol == self.spec.name else None

        def symbol_select(self, symbol, visible):
            return symbol == self.spec.name

        def symbol_info_tick(self, symbol):
            return Record(bid=3499.7, ask=3500.3, time_msc=ms())

    db = Database(tmp_path / "host.sqlite3")
    config = add_account(db, tmp_path)
    vendor = GoldVendor(tmp_path)
    vendor.account.margin_mode = 2
    vendor.account.margin = 0
    vendor.spec.name = "GOLD"
    vendor.spec.point = vendor.spec.trade_tick_size = .01
    vendor.spec.digits, vendor.spec.trade_stops_level, vendor.spec.expiration_mode = 2, 4, 4
    vendor.spec.currency_base, vendor.spec.currency_profit = "XAU", "USD"
    clock = BrokerClock()
    clock.native(0)
    adapter = MT5ExecutionAdapter(vendor, config, db, clock, tmp_path)
    now = ms()
    ticker = [now]
    monkeypatch.setattr(live, "ms", lambda: ticker[0])
    configure(db, global_key("DEMO"), LiveGlobalSettings(enabled=True, confirmed=True))
    configure(db, account_key("a", "DEMO"), LiveAccountSettings(
        enabled=True, confirmed=True, execution_mode="MEDIUM", broker_symbol="GOLD", trades_per_signal=2,
        limit_enabled=True, micro_profit_enabled=False, basket_profit_enabled=False,
        stop_distance=.1, target_distance=.2,
    ))
    signal = dict(id="paired-final", source_id="pair", pair_id="pair", department="C",
        action="BUY", status="LIVE_SIGNALS_AVAILABLE", valid=True, symbol="XAUUSD", timeframe="M1",
        issued_at_ms=now, expires_at_ms=now + 30000, references=dict(
            anchor=entry, stop=3490, targets=[3510], source="INHERITED_A_B_LEVELS"))
    if intelligent:
        signal.update(max_entry_deviation_price=1, scalp_constraints={
            "max_stop_distance": 12, "min_net_rr": .75, "non_spread_cost_price": 0,
        })
    final = validate_signal(signal, now)
    [(aid, bid)] = distribute(db, final)
    assert not distribute(db, final)
    adapter.baskets.tick()
    ticker[0] += 750
    adapter.baskets.tick()
    commands = {command["payload"]["order_type"]: command for command in adapter.baskets.manager.commands(bid)}
    assert "MARKET" in commands, adapter.baskets.manager.get(aid, bid)
    assert commands["MARKET"]["state"] == "FILLED", commands
    assert commands["LIMIT"]["state"] == expected, commands
    assert [item["price"] for item in vendor.sends] == ([3500.3, entry] if expected == "PENDING" else [3500.3])
    assert all(item["sl"] == 3490 and item["tp"] == 3510 for item in vendor.sends)
    if expected == "PENDING":
        assert vendor.sends[-1]["type_time"] == vendor.ORDER_TIME_SPECIFIED
        assert vendor.sends[-1]["expiration"] > time.time()
        if intelligent:
            assert vendor.sends[-1]["expiration"] <= final["expires_ms"] // 1000
        assert len(vendor.pending) == 1
        order = vendor.pending.pop()
        order.state = 6  # ORDER_STATE_EXPIRED
        vendor.order_history.append(order)
        adapter.recover()
        assert adapter.store.command(commands["LIMIT"]["id"])["state"] == "EXPIRED"
        assert len(vendor.sends) == 2 and len(vendor.open_positions) == 1


@pytest.fixture
def verified_execution(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    config = add_account(db, tmp_path)
    clock = BrokerClock()
    clock.native(0)
    vendor = SyntheticMT5(tmp_path)
    adapter = MT5ExecutionAdapter(vendor, config, db, clock, tmp_path)
    adapter.verify()
    return adapter, vendor, db


@pytest.fixture
def execution(verified_execution):
    adapter, vendor, db = verified_execution
    adapter.store.record_acceptance(
        "a",
        {
            "passed": True,
            "source": "MT5_BROKER",
            "entry_deal": 1,
            "close_deal": 2,
            "fixture_only": True,
        },
    )
    adapter.store.authorize(
        "a", confirmed=True, identity_hash=adapter.store.control("a")["identity_hash"]
    )
    return adapter, vendor, db


def entry(adapter, **changes):
    payload = {
        "symbol": "EURUSD",
        "side": "BUY",
        "order_type": "MARKET",
        "volume": "0.01",
        "stop_loss": "1.09900",
        "take_profit": "1.10200",
        **changes,
    }
    rid, _ = adapter.store.submit("a", "ENTRY", payload, str(uuid4()))
    return adapter.execute(rid)


@pytest.mark.parametrize("mode,wide_spread", [
    ("LIVE", None), ("DEMO", None), ("DEMO", "recover"), ("DEMO", "expire"), ("DEMO", "stop"),
])
def test_department_c_worker_fills_five_then_closes_after_entry_switch_off(tmp_path, mode, wide_spread, monkeypatch):
    class GoldVendor(SyntheticMT5):
        def symbol_info(self, symbol):
            return self.spec if symbol == "GOLD" else None

        def symbol_select(self, symbol, visible):
            return symbol == "GOLD"

        def symbol_info_tick(self, symbol):
            return Record(bid=3500, ask=self.ask, time_msc=ms())

        def order_calc_profit(self, side, symbol, volume, entry, stop):
            return (stop-entry)*100*volume*(1 if side == 0 else -1)

        def history_deals_get(self, *args, ticket=None, position=None):
            return tuple(d for d in super().history_deals_get(*args, ticket=ticket)
                         if position is None or d.position_id == position)

    db = Database(tmp_path / "host.sqlite3")
    add_account(db, tmp_path, aid="demo", login=124)
    conf = add_account(db, tmp_path, mode=mode)
    profile = RiskProfile(max_positions=10, max_per_symbol=10, cost_buffer_per_lot=0,
                          max_slippage_points=10, account_lot_cap=.2, symbol_lot_cap=.2)
    with db.connection() as c:
        c.execute("UPDATE accounts SET risk=? WHERE id='a'", (profile.model_dump_json(),))
    vendor = GoldVendor(tmp_path)
    vendor.ask = 3501 if wide_spread else 3500.1
    vendor.account.server = "Fixture-" + mode
    vendor.account.trade_mode = vendor.ACCOUNT_TRADE_MODE_REAL if mode == "LIVE" else vendor.ACCOUNT_TRADE_MODE_DEMO
    vendor.account.margin_mode = 2
    vendor.account.margin = 0
    vendor.spec.name = "GOLD"
    vendor.spec.point = vendor.spec.trade_tick_size = .01
    vendor.spec.digits = 2
    vendor.spec.trade_stops_level = 4
    vendor.spec.trade_contract_size = 100
    vendor.spec.currency_base = "USD" if mode == "DEMO" else "XAU"
    vendor.spec.description = "GOLD"
    vendor.spec.path = "Derivatives/Spot Metals/GOLD"
    vendor.spec.custom = False
    vendor.spec.trade_calc_mode = 4
    vendor.spec.currency_profit = "USD"
    clock = BrokerClock()
    clock.native(0)
    adapter = MT5ExecutionAdapter(vendor, conf, db, clock, tmp_path)
    adapter.verify()
    with db.connection() as c:
        verification = adapter.store.control("a")["verification"]
        stored = {**verification, "identity": {**verification["identity"], "mode": "DEMO"}}
        c.execute("INSERT INTO execution_controls VALUES(?,?)", ("demo", json.dumps(
            {**adapter.store.defaults(), "verification": stored})))
    if mode == "LIVE":
        adapter.store.record_acceptance("demo", {"passed": True, "source": "MT5_BROKER",
                                                 "entry_deal": 1, "close_deal": 2})
    adapter.store.authorize("a", confirmed=True, live_disclosure=mode == "LIVE",
                            identity_hash=adapter.store.control("a")["identity_hash"])
    configure(db, global_key(mode), LiveGlobalSettings(enabled=True, confirmed=True))
    settings = LiveAccountSettings(enabled=True, confirmed=True, broker_symbol="GOLD",
                                   max_exposure_units=20, max_loss=50)
    configure(db, account_key("a", mode), settings)
    now = ms()
    event = validate_signal(dict(id="gold-1", source_id="A-1", department="A", action="BUY",
                                 status="LIVE_SIGNALS_AVAILABLE", valid=True, symbol="XAUUSD",
                                 timeframe="M1", issued_at_ms=now, expires_at_ms=now+20000,
                                 references={"anchor": 3500.1, "stop": 3499.1, "targets": []}), now)
    [(_, basket_id)] = distribute(db, event)
    basket = adapter.baskets.manager.get("a", basket_id)
    adapter.baskets.live.manage(basket, adapter.baskets)
    if wide_spread:
        basket = adapter.baskets.manager.get("a", basket_id)
        assert basket["state"] == "ENTRY_PENDING"
        assert basket["payload"]["waiting_reason"] == "WAITING_FOR_SPREAD"
        assert not vendor.sends and not adapter.baskets.manager.commands(basket_id)
        vendor.ask = 3500.1
        if wide_spread == "expire":
            monkeypatch.setattr("desitraderpro.basket.live.ms", lambda: event["expires_ms"])
        if wide_spread == "stop":
            disarm(db)
        adapter.baskets.tick()
        basket = adapter.baskets.manager.get("a", basket_id)
        assert "waiting_reason" not in basket["payload"]
        if wide_spread in ("expire", "stop"):
            assert basket["state"] == "CLOSED" and not vendor.sends
            assert not adapter.baskets.manager.commands(basket_id)
            assert basket["payload"]["last_error"] == (
                "SIGNAL_EXPIRED_WAITING_FOR_SPREAD" if wide_spread == "expire" else "LIVE_BASKET_GLOBAL_OFF_OR_CHANGED")
            return
    assert basket["state"] == "ACTIVE", basket["payload"]
    assert len(vendor.open_positions) == 5
    assert all(send["symbol"] == "GOLD" and send["tp"] == 0 for send in vendor.sends)
    assert len({send["comment"] for send in vendor.sends}) == 5
    for position in vendor.open_positions:
        position.profit = .2
    disarm(db)
    configure(db, account_key("a", mode), settings.model_copy(update={"enabled": False}))
    adapter.reconcile()
    adapter.baskets.tick()
    assert not vendor.open_positions
    assert len(vendor.sends) == 10
    saved = adapter.baskets.manager.get("a", basket_id)
    assert saved["state"] == "CLOSED"
    assert saved["payload"]["exit_reason"] == "BASKET_NET_PROFIT_TARGET"


@pytest.mark.parametrize("execution_mode,count,interval,action,micro_case", [
    ("MEDIUM", 3, 750, "SELL", None),
    ("AGGRESSIVE", 5, 250, "BUY", None),
    ("MEDIUM", 3, 750, "SELL", "rejected"),
    ("AGGRESSIVE", 5, 250, "BUY", "partial"),
])
def test_paced_xauusd_basket_uses_broker_limits_only(tmp_path, monkeypatch, execution_mode, count, interval, action, micro_case):
    from desitraderpro.basket import live

    class GoldVendor(SyntheticMT5):
        def symbol_info(self, symbol):
            return self.spec if symbol == self.spec.name else None

        def symbol_select(self, symbol, visible):
            return symbol == self.spec.name

        def symbol_info_tick(self, symbol):
            return Record(bid=self.mid - .30, ask=self.mid + .30, time_msc=ms())

        def history_deals_get(self, *args, ticket=None, position=None):
            return tuple(d for d in super().history_deals_get(*args, ticket=ticket)
                         if position is None or d.position_id == position)

    db = Database(tmp_path / "host.sqlite3")
    conf = add_account(db, tmp_path)
    vendor = GoldVendor(tmp_path)
    vendor.mid = 3500.0
    vendor.account.margin_mode = 2
    vendor.account.margin = 0
    vendor.spec.name = "XAUUSD.a"
    vendor.spec.point = vendor.spec.trade_tick_size = .01
    vendor.spec.digits = 2
    vendor.spec.trade_stops_level = 4
    vendor.spec.currency_base, vendor.spec.currency_profit = "XAU", "USD"
    clock = BrokerClock()
    clock.native(0)
    adapter = MT5ExecutionAdapter(vendor, conf, db, clock, tmp_path)
    now = ms()
    ticker = [now]
    monkeypatch.setattr(live, "ms", lambda: ticker[0])
    configure(db, global_key("DEMO"), LiveGlobalSettings(enabled=True, confirmed=True))
    cfg = LiveAccountSettings(execution_mode=execution_mode, enabled=True, confirmed=True,
                              trades_per_signal=count, basket_profit_enabled=False,
                              micro_profit_enabled=bool(micro_case), capture_existing=True,
                              individual_lot=.02 if micro_case == "partial" else .01,
                              broker_symbol=vendor.spec.name, trailing_enabled=True)
    assert (cfg.trades_per_signal, cfg.entry_interval_ms) == (count, interval)
    configure(db, account_key("a", "DEMO"), cfg)
    direction = 1 if action == "BUY" else -1
    event = validate_signal(dict(id="gold-paced", source_id="gold-source", department="A", action=action,
                                 status="LIVE_SIGNALS_AVAILABLE", valid=True, symbol="XAUUSD",
                                 timeframe="M1", issued_at_ms=now, expires_at_ms=now+30000,
                                 references={"anchor": 3500, "stop": 3500-direction,
                                             "targets": [3500+5*direction]}), now)
    [(aid, bid)] = distribute(db, event, spread_independent_only=True)
    assert distribute(db, event) == []
    for i in range(count):
        adapter.baskets.tick()
        assert len(vendor.sends) == i+1, adapter.baskets.manager.get(aid, bid)
        ticker[0] += interval-1
        adapter.baskets.tick()
        assert len(vendor.sends) == i+1
        ticker[0] += 1
    assert len({p.ticket for p in vendor.open_positions}) == count
    assert all(p.volume == cfg.individual_lot and p.symbol == vendor.spec.name and p.magic != MAGIC
               for p in vendor.open_positions)
    assert all(send["type"] == (0 if direction == 1 else 1) for send in vendor.sends)
    assert all(c["result"]["broker_confirmed"] for c in adapter.baskets.manager.commands(bid))
    if micro_case:
        for position in vendor.open_positions:
            position.swap = 0
        initial_tickets = {p.ticket for p in vendor.open_positions}
        unrelated = Record(**{**vars(vendor.open_positions[0]), "ticket": 9999, "identifier": 9999, "magic": MAGIC})
        vendor.open_positions.append(unrelated)
        adapter.baskets.on_profit_tick()
        assert len(vendor.sends) == count
        vendor.mid += 2 * direction
        configure(db, account_key("a", "DEMO"), cfg.model_copy(update={"micro_profit_enabled": False}))
        adapter.baskets.on_profit_tick()
        assert len(vendor.sends) == count
        configure(db, account_key("a", "DEMO"), cfg)
        if micro_case == "rejected":
            vendor.response_mode = "REJECTED"
            adapter.baskets.on_profit_tick()
            assert {p.ticket for p in vendor.open_positions} >= initial_tickets
            assert all(c["state"] == "REJECTED" for c in adapter.baskets.manager.commands(bid)
                       if c["action"] == "CLOSE")
            vendor.response_mode = "CONFIRMED"
            time.sleep(.003)
        else:
            original_send = vendor.order_send
            partial = set()

            def send_once_partial(request):
                if request.get("position") not in initial_tickets or partial:
                    return original_send(request)
                position = next(p for p in vendor.open_positions if p.ticket == request["position"])
                partial.add(position.ticket)
                result = original_send({**request, "volume": .01})
                position.volume -= .01
                vendor.open_positions.append(position)
                result.retcode = vendor.TRADE_RETCODE_DONE_PARTIAL
                return result

            monkeypatch.setattr(vendor, "order_send", send_once_partial)
            adapter.baskets.on_profit_tick()
            assert any(p.ticket in partial and p.volume == .01 for p in vendor.open_positions)
        adapter.baskets.on_profit_tick()
        assert [p.ticket for p in vendor.open_positions] == [unrelated.ticket]
        saved = adapter.baskets.manager.get(aid, bid)
        assert saved["state"] == "CLOSED"
        closes = [c for c in adapter.baskets.manager.commands(bid) if c["action"] == "CLOSE"]
        assert all(c["payload"]["exit_reason"] == "MICRO_PROFIT" for c in closes)
        assert {c["payload"]["ticket"] for c in closes} == initial_tickets
        assert sum(c["state"] == "FILLED" and c["result"]["broker_confirmed"] for c in closes) == count
        assert all(c["result"]["detection_to_confirmation_ms"] >= c["result"]["detection_to_send_ms"]
                   for c in closes if c["result"].get("broker_confirmed"))
        assert distribute(db, event) == []
        fresh = {**event, "id": "next-gold-signal", "source_key": "another-signal", "issued_ms": ticker[0]}
        assert distribute(db, fresh)
        return
    initial = {p.ticket: p.sl for p in vendor.open_positions}
    vendor.mid += 2 * direction
    adapter.baskets.tick()
    assert all(direction * (p.sl-initial[p.ticket]) > 0 for p in vendor.open_positions), [
        (command["state"], command["result"]) for command in adapter.baskets.manager.commands(bid)
        if command["action"] == "MODIFY"
    ]
    assert all(p.tp == next(s["tp"] for s in vendor.sends if s.get("symbol") == p.symbol and s["action"] == 1)
               for p in vendor.open_positions)
    disarm(db)
    restarted = MT5ExecutionAdapter(vendor, conf, db, clock, tmp_path)
    restarted.recover()
    restarted.baskets.tick()
    assert len(vendor.open_positions) == count
    assert distribute(db, event) == []
    restarted.baskets.manager.request_close(aid, bid)
    restarted.baskets.tick()
    assert not vendor.open_positions


def test_expired_verification_stays_blocked_until_actual_adapter_refresh(execution):
    adapter, vendor, db = execution
    verification = adapter.store.control("a")["verification"]
    verification["checked_epoch"] = time.time() - 15
    adapter.store.verified("a", verification)
    status = adapter.store.status("a")
    assert status["verification_fresh"] is False
    assert status["verification_age_seconds"] >= 15
    with pytest.raises(ExecutionBlocked, match="FRESH_EXECUTION_VERIFICATION_REQUIRED"):
        adapter.store.authorize("a", confirmed=True, identity_hash=status["identity_hash"])
    adapter.verify()
    refreshed = adapter.store.status("a")
    assert refreshed["verification_fresh"]
    adapter.store.authorize("a", confirmed=True, identity_hash=refreshed["identity_hash"])
    assert adapter.store.status("a")["authorized"]
    assert not vendor.sends


@pytest.mark.parametrize('bad',['expiry','drift'])
def test_department_c_rechecks_signal_expiry_and_price_drift_at_the_broker(execution,bad):
    adapter,vendor,_ = execution
    result = entry(adapter,department_c_signal_id='ISOLATED_C_SIGNAL',
        signal_expires_at_ms=int(time.time()*1000)+(-1 if bad=='expiry' else 10000),
        signal_reference_price=1.2 if bad=='drift' else 1.1001,max_signal_deviation_price=.001)
    assert result['state']=='REJECTED' and not vendor.sends
    assert result['result']['reason']==('DEPARTMENT_C_SIGNAL_EXPIRED' if bad=='expiry' else 'DEPARTMENT_C_PRICE_DEVIATION')


def test_pending_order_modification_requires_confirmed_broker_state_and_deduplicates(execution):
    adapter,vendor,_ = execution
    assert entry(adapter,order_type='LIMIT',price='1.09950')['state']=='PENDING'
    ticket = vendor.pending[0].ticket
    rid,_ = adapter.store.submit('a','MODIFY_ORDER',{'ticket':ticket,'price':'1.09940',
        'stop_loss':'1.09900','take_profit':'1.10200'},'SIMULATED_PENDING_MODIFY')
    result = adapter.execute(rid)
    assert result['state']=='MODIFIED' and result['result']['broker_confirmed']
    assert vendor.pending[0].price_open==pytest.approx(1.09940)
    adapter.execute(rid)
    assert len(vendor.sends)==2


def test_pending_modification_is_blocked_by_emergency_stop(execution):
    adapter,vendor,db = execution
    assert entry(adapter,order_type='LIMIT',price='1.09950')['state']=='PENDING'
    db.set_setting('kill_switch',True)
    rid,_ = adapter.store.submit('a','MODIFY_ORDER',{'ticket':vendor.pending[0].ticket,
        'price':'1.09940','stop_loss':'1.09900','take_profit':'1.10200'},'SIMULATED_BLOCK_MODIFY')
    result = adapter.execute(rid)
    assert result['state']=='REJECTED' and result['result']['reason']=='KILL_SWITCH_ACTIVE'
    assert len(vendor.sends)==1


def test_department_c_off_is_enforced_even_when_account_auto_remains_enabled(execution):
    adapter,vendor,db = execution
    db.set_setting('paused',False)
    adapter.store.toggle('a',True)
    result = entry(adapter,automatic=True,department_c_signal_id='ISOLATED_C_SIGNAL',
        signal_expires_at_ms=int(time.time()*1000)+10000,signal_reference_price=1.1001,max_signal_deviation_price=.001)
    assert result['state']=='REJECTED' and result['result']['reason']=='DEPARTMENT_C_AUTO_OFF'
    assert not vendor.sends


def test_fresh_failed_verification_reports_actual_broker_error(execution):
    adapter, vendor, db = execution
    verification = adapter.store.control("a")["verification"]
    verification.update(checked_epoch=time.time(), operational=False, errors=["BROKER_DISCONNECTED"])
    adapter.store.verified("a", verification)
    with pytest.raises(ExecutionBlocked, match="BROKER_DISCONNECTED"):
        adapter.store.authorize("a", confirmed=True,
                                identity_hash=adapter.store.control("a")["identity_hash"])
    assert not vendor.sends


def test_market_fill_requires_history_then_modify_and_close(execution):
    adapter, vendor, db = execution
    first = entry(adapter)
    assert first["state"] == "FILLED" and first["result"]["broker_confirmed"]
    position = vendor.open_positions[0]
    rid, _ = adapter.store.submit(
        "a",
        "MODIFY",
        {"ticket": position.ticket, "stop_loss": "1.09950", "take_profit": "1.10300"},
        "modify-fixture",
    )
    assert adapter.execute(rid)["state"] == "MODIFIED"
    db.set_setting("kill_switch", True)
    rid, _ = adapter.store.submit("a", "CLOSE", {"ticket": position.ticket}, "close-fixture")
    assert adapter.execute(rid)["state"] == "FILLED"
    assert not vendor.open_positions
    assert adapter.store.verify_chain()
    assert len(db.records("broker_responses")) == 3


@pytest.mark.parametrize("action", ["CLOSE", "MODIFY"])
def test_reduction_waits_for_fresh_quote_and_sends_once(execution, monkeypatch, action):
    adapter, vendor, _ = execution
    assert entry(adapter)["state"] == "FILLED"
    original = vendor.symbol_info_tick
    reads = 0

    def ticks(symbol):
        nonlocal reads
        reads += 1
        vendor.quote_age = 1500 if reads == 1 else 0
        return original(symbol)

    monkeypatch.setattr(vendor, "symbol_info_tick", ticks)
    payload = {"ticket": vendor.open_positions[0].ticket}
    if action == "MODIFY":
        payload.update(stop_loss="1.09950", take_profit="1.10300")
    rid, _ = adapter.store.submit("a", action, payload, "fresh-reduction")
    result = adapter.execute(rid)
    assert result["state"] == ("FILLED" if action == "CLOSE" else "MODIFIED")
    assert result["result"]["broker_confirmed"]
    assert reads >= 3  # stale sample, fresh sample, and final submission check
    assert len(vendor.sends) == 2
    adapter.execute(rid)
    assert len(vendor.sends) == 2


def test_reduction_wait_respects_command_expiry_without_send(execution):
    adapter, vendor, _ = execution
    assert entry(adapter)["state"] == "FILLED"
    vendor.quote_age = 1500
    rid, _ = adapter.store.submit(
        "a", "CLOSE", {"ticket": vendor.open_positions[0].ticket}, "expired-reduction", lifetime=50
    )
    result = adapter.execute(rid)
    assert result["state"] == "REJECTED"
    assert result["result"]["reason"] == "COMMAND_EXPIRED"
    assert len(vendor.sends) == 1 and vendor.open_positions


def test_reduction_persistent_stale_quote_stays_unsent(execution, monkeypatch):
    adapter, vendor, _ = execution
    assert entry(adapter)["state"] == "FILLED"
    vendor.quote_age = 1500
    samples = iter([0, 4])
    monkeypatch.setattr("desitraderpro.mt5_execution.time.monotonic", lambda: next(samples))
    rid, _ = adapter.store.submit(
        "a", "CLOSE", {"ticket": vendor.open_positions[0].ticket}, "stale-reduction"
    )
    result = adapter.execute(rid)
    assert result["state"] == "REJECTED"
    assert result["result"]["reason"] == "STALE_QUOTE"
    assert len(vendor.sends) == 1 and vendor.open_positions


def test_reduction_rechecks_freshness_after_order_check(execution, monkeypatch):
    adapter, vendor, _ = execution
    assert entry(adapter)["state"] == "FILLED"
    original = vendor.order_check

    def delayed_check(request):
        vendor.quote_age = 1500
        return original(request)

    monkeypatch.setattr(vendor, "order_check", delayed_check)
    rid, _ = adapter.store.submit(
        "a", "CLOSE", {"ticket": vendor.open_positions[0].ticket}, "check-stale-reduction"
    )
    result = adapter.execute(rid)
    assert result["state"] == "REJECTED"
    assert result["result"]["reason"] == "STALE_QUOTE"
    assert len(vendor.sends) == 1 and vendor.open_positions


def test_entry_waits_for_fresh_tick_after_broker_check(execution, monkeypatch):
    adapter, vendor, _ = execution
    original_tick, original_check = vendor.symbol_info_tick, vendor.order_check
    stale_reads = 0

    def delayed_check(request):
        vendor.quote_age = 1500
        return original_check(request)

    def ticks(symbol):
        nonlocal stale_reads
        tick = original_tick(symbol)
        if vendor.quote_age:
            stale_reads += 1
            vendor.quote_age = 0
        return tick

    monkeypatch.setattr(vendor, "order_check", delayed_check)
    monkeypatch.setattr(vendor, "symbol_info_tick", ticks)
    result = entry(adapter)
    assert result["state"] == "FILLED" and result["result"]["broker_confirmed"]
    assert stale_reads == 1 and len(vendor.sends) == 1


def test_entry_quote_wait_respects_expiry(execution):
    adapter, vendor, _ = execution
    vendor.quote_age = 1500
    rid, _ = adapter.store.submit(
        "a", "ENTRY", {"symbol": "EURUSD", "side": "BUY"}, "expired-entry-wait", lifetime=50
    )
    result = adapter.execute(rid)
    assert result["state"] == "REJECTED" and result["result"]["reason"] == "COMMAND_EXPIRED"
    assert not vendor.sends


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"volume": "0.015"}, "INVALID_BROKER_VOLUME"),
        ({"volume": "1"}, "RISK_OR_EXPOSURE_LIMIT"),
        ({"stop_loss": "1.2"}, "INVALID_PROTECTIVE_LEVELS"),
        ({"take_profit": "1.09"}, "INVALID_PROTECTIVE_LEVELS"),
        ({"symbol": "UNKNOWN"}, "SYMBOL_UNAVAILABLE"),
    ],
)
def test_pretrade_failures_never_send(execution, changes, reason):
    adapter, vendor, _ = execution
    result = entry(adapter, **changes)
    assert result["state"] == "REJECTED" and result["result"]["reason"] == reason
    assert not vendor.sends


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("stale", "STALE_QUOTE"),
        ("permissions", "MT5_EXTERNAL_PYTHON_TRADING_DISABLED"),
        ("identity", "ACCOUNT_IDENTITY_MISMATCH"),
        ("kill", "KILL_SWITCH_ACTIVE"),
        ("daily_loss", "DAILY_LOSS_LOCK"),
        ("margin", "RISK_OR_EXPOSURE_LIMIT"),
    ],
)
def test_current_quote_permissions_identity_and_risk(execution, change, reason):
    adapter, vendor, db = execution
    if change == "stale":
        vendor.quote_age = 5000
    if change == "permissions":
        vendor.terminal.tradeapi_disabled = True
    if change == "identity":
        vendor.account.login = 456
    if change == "kill":
        db.set_setting("kill_switch", True)
    if change == "daily_loss":
        vendor.account.equity = 9800
    if change == "margin":
        vendor.account.margin_free = 0
    result = entry(adapter)
    assert result["state"] == "REJECTED" and result["result"]["reason"] == reason
    assert not vendor.sends


@pytest.mark.parametrize("response", ["NO_RESPONSE", "NO_HISTORY"])
def test_missing_confirmation_is_unknown_and_never_retried(execution, response):
    adapter, vendor, _ = execution
    vendor.response_mode = response
    first = entry(adapter)
    assert first["state"] == "UNKNOWN" and not first["result"]["broker_confirmed"]
    adapter.execute(first["id"])
    assert len(vendor.sends) == 1
    assert not adapter.store.control("a")["authorized"]


def test_rejected_broker_order_not_a_fill(execution):
    adapter, vendor, _ = execution
    vendor.response_mode = "REJECTED"
    result = entry(adapter)
    assert result["state"] == "REJECTED" and result["result"]["reason"] == "BROKER_RETCODE_10018"
    assert not vendor.open_positions


def test_pending_order_and_broker_confirmed_cancellation(execution):
    adapter, vendor, _ = execution
    result = entry(adapter, order_type="LIMIT", price="1.09900", stop_loss="1.09800")
    assert result["state"] == "PENDING" and not result["result"]["deal"]
    rid, _ = adapter.store.submit(
        "a", "CANCEL", {"ticket": result["result"]["order"]}, "cancel-fixture"
    )
    assert adapter.execute(rid)["state"] == "CANCELLED"
    assert not vendor.pending


def test_account_scoped_idempotency_and_conflict(execution, tmp_path):
    adapter, _, db = execution
    add_account(db, tmp_path, "b", login=456)
    p = {"symbol": "EURUSD"}
    first, created = adapter.store.submit("a", "ENTRY", p, "same-key")
    assert created
    adapter.store.disarm("a")
    again, created = adapter.store.submit("a", "ENTRY", p, "same-key")
    assert again == first and not created
    second, created = adapter.store.submit("b", "ENTRY", p, "same-key")
    assert second != first and created
    with pytest.raises(ExecutionBlocked, match="IDEMPOTENCY_CONFLICT"):
        adapter.store.submit("a", "ENTRY", {"symbol": "DIFFERENT"}, "same-key")


def test_off_invalidates_queued_automatic_entries(execution):
    adapter, vendor, db = execution
    adapter.store.toggle("a", True)
    db.set_setting("paused", False)
    rid, _ = adapter.store.submit(
        "a",
        "ENTRY",
        {
            "symbol": "EURUSD",
            "side": "BUY",
            "stop_loss": "1.099",
            "take_profit": "1.102",
            "automatic": True,
        },
        "queued-auto-fixture",
    )
    adapter.store.toggle("a", False)
    assert adapter.execute(rid)["state"] == "REJECTED"
    assert not vendor.sends


def test_off_barrier_serializes_against_in_flight_submission(execution):
    adapter, vendor, _ = execution
    vendor.enter_send, vendor.release_send = threading.Event(), threading.Event()
    order_thread = threading.Thread(target=lambda: entry(adapter))
    order_thread.start()
    assert vendor.enter_send.wait(2)
    off_complete = threading.Event()
    off = threading.Thread(target=lambda: (adapter.store.toggle("a", False), off_complete.set()))
    off.start()
    assert not off_complete.wait(0.1)
    vendor.release_send.set()
    order_thread.join(4)
    off.join(4)
    assert off_complete.is_set() and len(vendor.sends) == 1


def test_verified_demo_authorizes_and_enables_execution_without_acceptance(verified_execution):
    adapter, vendor, db = verified_execution
    store = adapter.store
    initial = store.status("a")
    assert initial["state"] == "CONNECTED_READ_ONLY"
    assert initial["broker_acceptance"] is None
    with pytest.raises(ExecutionBlocked, match="ACCOUNT_AUTHORIZATION_REQUIRED"):
        store.gate("a")
    with pytest.raises(ExecutionBlocked, match="ACCOUNT_IDENTITY_CONFIRMATION_REQUIRED"):
        store.authorize("a", confirmed=True, identity_hash="other-account")

    store.authorize("a", confirmed=True, identity_hash=initial["identity_hash"])
    ready = store.status("a")
    assert ready["state"] == "DEMO_EXECUTION_READY"
    assert ready["authorized"] and not ready["auto_enabled"]
    assert store.gate("a")["authorized"]
    db.set_setting("paused", False)
    with pytest.raises(ExecutionBlocked, match="AUTO_TRADING_OFF"):
        store.gate("a", automatic=True)
    store.toggle("a", True)
    assert store.gate("a", automatic=True)["auto_enabled"]
    assert store.status("a")["state"] == "DEMO_EXECUTION_ACTIVE"
    assert store.status("a")["broker_acceptance"] is None
    assert not store.commands("a") and not vendor.sends


def test_live_enables_execution_after_own_broker_verification(verified_execution, tmp_path):
    adapter, vendor, db = verified_execution
    config = add_account(db, tmp_path, "live", "LIVE", 456)
    vendor.account.login, vendor.account.trade_mode, vendor.account.server = 456, 2, "Fixture-LIVE"
    live = MT5ExecutionAdapter(vendor, config, db, adapter.clock, tmp_path)
    live.verify()
    store = live.store
    initial = store.status("live")
    token = initial["identity_hash"]
    assert initial["state"] == "LIVE_AUTHORIZATION_REQUIRED"
    assert initial["broker_acceptance"] is None
    with pytest.raises(ExecutionBlocked, match="ACCOUNT_AUTHORIZATION_REQUIRED"):
        store.gate("live")
    with pytest.raises(ExecutionBlocked, match="ACCOUNT_IDENTITY_CONFIRMATION_REQUIRED"):
        store.authorize("live", confirmed=True, identity_hash=adapter.store.control("a")["identity_hash"])
    with pytest.raises(ExecutionBlocked, match="DEMO_ACCOUNT_REQUIRED"):
        store.authorize("live", confirmed=True, identity_hash=token, acceptance=True)
    with pytest.raises(ExecutionBlocked, match="EXPLICIT_ACCOUNT_CONFIRMATION_REQUIRED"):
        store.authorize("live", confirmed=False, identity_hash=token)

    store.verified("live", {**initial["verification"], "checked_epoch": time.time() - 11})
    with pytest.raises(ExecutionBlocked, match="FRESH_EXECUTION_VERIFICATION_REQUIRED"):
        store.authorize("live", confirmed=True, identity_hash=token)
    vendor.account.trade_allowed = False
    live.verify()
    with pytest.raises(ExecutionBlocked, match="BROKER_ACCOUNT_TRADING_DISABLED"):
        store.authorize("live", confirmed=True, identity_hash=token)
    vendor.account.trade_allowed = True
    live.verify()
    db.set_setting("kill_switch", True)
    with pytest.raises(ExecutionBlocked, match="KILL_SWITCH_ACTIVE"):
        store.authorize("live", confirmed=True, identity_hash=token)
    db.set_setting("kill_switch", False)

    store.authorize("live", confirmed=True, identity_hash=token)
    assert store.status("live")["state"] == "LIVE_EXECUTION_READY"
    assert store.gate("live")["authorized"] and not store.control("live")["auto_enabled"]
    db.set_setting("paused", False)
    store.toggle("live", True)
    assert store.gate("live", automatic=True)["auto_enabled"]
    assert store.status("live")["state"] == "LIVE_EXECUTION_ACTIVE"
    db.set_setting("kill_switch", True)
    with pytest.raises(ExecutionBlocked, match="KILL_SWITCH_ACTIVE"):
        store.gate("live", automatic=True)
    assert not vendor.sends
    store.disarm_all()
    assert not store.control("live")["authorized"]


def test_demo_acceptance_uses_entry_modify_close_and_rejection(execution):
    adapter, vendor, _ = execution
    adapter.store.authorize(
        "a",
        confirmed=True,
        identity_hash=adapter.store.control("a")["identity_hash"],
        acceptance=True,
    )
    with pytest.raises(ExecutionBlocked, match="DEMO_ACCEPTANCE_IN_PROGRESS"):
        adapter.store.gate("a")
    with pytest.raises(ExecutionBlocked, match="DEMO_ACCEPTANCE_IN_PROGRESS"):
        adapter.store.toggle("a", True)
    with pytest.raises(ExecutionBlocked, match="DEMO_ACCEPTANCE_IN_PROGRESS"):
        adapter.store.authorize(
            "a", confirmed=True, identity_hash=adapter.store.control("a")["identity_hash"],
        )
    rid, _ = adapter.store.submit(
        "a", "ACCEPTANCE", {"symbol": "EURUSD"}, "acceptance-fixture", 30000
    )
    adapter.demo_acceptance(rid)
    report = adapter.store.command(rid)
    assert report["state"] == "ACCEPTANCE_PASSED", report
    assert report["result"]["entry_deal"] and report["result"]["close_deal"]
    assert len(vendor.sends) == 3 and not vendor.open_positions
    assert not adapter.store.control("a")["authorized"]
    assert adapter.store.status("a")["state"] == "CONNECTED_READ_ONLY"


def test_execution_api_auth_and_no_unauthorized_submission(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.post("/api/v1/auth/setup", json={"password": "Synthetic-local-password-123"})
        add_account(app.state.db, tmp_path)
        assert (
            client.get("/api/v1/accounts/a/execution").json()["state"]
            == "BRIDGE_VERIFICATION_REQUIRED"
        )
        order = {
            "symbol": "EURUSD",
            "side": "BUY",
            "stop_loss": "1.099",
            "take_profit": "1.102",
            "idempotency_key": "api-fixture",
        }
        assert client.post("/api/v1/accounts/a/execution/orders", json=order).status_code == 409
        assert client.get("/api/v1/records/orders?limit=0").status_code == 422
        response = client.get("/api/v1/records/orders?limit=1")
        assert response.status_code == 200 and len(response.json()) <= 1
        assert (
            client.post("/api/v1/accounts/a/execution/auto", json={"enabled": True}).status_code
            == 409
        )
        assert (
            client.post("/api/v1/accounts/a/execution/auto", json={"enabled": False}).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/accounts/a/execution/close-all", json={"confirmed": False}
            ).status_code
            == 409
        )
        client.post("/api/v1/auth/logout")
        assert client.get("/api/v1/accounts/a/execution").status_code == 401
        assert (
            client.post("/api/v1/accounts/a/execution/auto", json={"enabled": False}).status_code
            == 401
        )


def test_immutable_execution_events_detect_corruption(execution):
    adapter, _, db = execution
    adapter.store.event("a", "FIXTURE_EVENT")
    with pytest.raises(Exception, match="Immutable audit record"):
        with db.connection() as c:
            c.execute("UPDATE execution_events SET event='ALTERED'")
    assert adapter.store.verify_chain()
    with db.connection() as c:
        c.execute("DROP TRIGGER immutable_execution_events_update")
        c.execute("UPDATE execution_events SET event='ALTERED' WHERE sequence=1")
    assert not adapter.store.verify_chain()


def test_market_data_reports_active_and_blocked_execution(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.post("/api/v1/auth/setup", json={"password": "Synthetic-local-password-123"})
        config = add_account(app.state.db, tmp_path)
        clock = BrokerClock()
        clock.native(0)
        adapter = MT5ExecutionAdapter(SyntheticMT5(tmp_path), config, app.state.db, clock, tmp_path)
        adapter.verify()
        adapter.store.record_acceptance("a", {"passed": True, "source": "MT5_BROKER", "entry_deal": 1, "close_deal": 2, "fixture_only": True})
        token = adapter.store.control("a")["identity_hash"]
        client.post("/api/v1/accounts/a/execution/authorize", json={"confirmed": True, "identity_hash": token})
        assert client.post("/api/v1/accounts/a/execution/auto", json={"enabled": True}).status_code == 200
        active = client.get("/api/v1/accounts/a/market-data").json()
        assert active["connection_status"] == "CONNECTED_READ_ONLY"
        assert active["execution_status"] == "DEMO_EXECUTION_ACTIVE"
        assert active["auto_enabled"] and active["execution_enabled"]
        client.post("/api/v1/trading/kill-switch")
        blocked = client.get("/api/v1/accounts/a/market-data").json()
        assert blocked["execution_status"] == "KILL_SWITCH_ACTIVE"
        assert not blocked["auto_enabled"] and not blocked["execution_enabled"]


@pytest.mark.parametrize("result", ["NO_SETUP", "EXPIRED_SETUP"])
def test_strategy_monitor_records_closed_candle_evaluation(execution, monkeypatch, result):
    import desitraderpro.mt5_execution as module
    from desitraderpro.models import Bar

    adapter, vendor, db = execution
    adapter.store.toggle("a", True)
    now = int(time.time())
    last = now // 300 * 300 - 300
    payload = {"symbol": "EURUSD", "timeframe": "M5", "time_basis": "UTC", "source": "MT5_BROKER_OHLC",
               "bars": [{"time": last + i * 300, "broker_time": last + i * 300 + 7200, "spread": 19, "closed": i == 0,
                         "open": "1.1", "high": "1.101", "low": "1.099", "close": "1.1", "tick_volume": 1} for i in (0, 1)]}
    seen = []
    def evaluate_fixture(bars, context):
        seen.append([bar.time for bar in bars])
        return None if result == "NO_SETUP" else {"expires_at": now - 1}
    monkeypatch.setattr(module, "evaluate", evaluate_fixture)
    adapter.strategy(payload, Bar)
    adapter.strategy(payload, Bar)
    assert seen == [[last]]
    report = db.setting("strategy_evaluations:a", {})["EURUSD"]
    assert report["result"] == result and report["closed_bar_time"] == last
    assert report["closed_bars"] == 1 and report["source"] == "MT5_BROKER_OHLC"
    adapter.store.toggle("a", False)
    adapter.strategy({**payload, "bars": [{**payload["bars"][0], "time": last + 300}]}, Bar)
    assert len(seen) == 1 and not vendor.sends


@pytest.mark.parametrize("filled_volume,expected",[(.01, "FILLED"), (.005, "PARTIALLY_FILLED")])
def test_limit_leaving_order_book_before_first_read_is_resolved_from_broker_history(
    execution, monkeypatch, filled_volume, expected
):
    adapter, vendor, _ = execution
    send = vendor.order_send

    def send_then_settle(request):
        response = send(request)
        order = vendor.pending.pop()
        order.state = 4 if expected == "FILLED" else 6
        order.position_id = order.ticket + 1
        vendor.order_history.append(order)
        vendor.deals.extend([
            Record(ticket=901, order=order.ticket, position_id=order.position_id,
                   symbol=order.symbol, type=0, entry=0, volume=filled_volume,
                   magic=MAGIC, price=order.price_open, time_msc=ms(), time=int(time.time())),
            Record(ticket=902, order=order.ticket, position_id=order.position_id,
                   symbol=order.symbol, type=0, entry=0, volume=.01,
                   magic=MAGIC+1, price=order.price_open, time_msc=ms(), time=int(time.time())),
        ])
        return response

    monkeypatch.setattr(vendor, "order_send", send_then_settle)
    result = entry(adapter, order_type="LIMIT", price="1.09900", stop_loss="1.09800")
    assert result["state"] == expected
    assert result["result"]["filled_volume"] == filled_volume
    assert result["result"]["deal"] == 901 and result["result"]["broker_confirmed"]
    if expected == "PARTIALLY_FILLED":
        assert result["result"]["pending_remainder_state"] == "EXPIRED"
    assert len(vendor.sends) == 1


def test_cancellation_after_lost_reply_recovers_existing_broker_evidence(execution, monkeypatch):
    adapter, vendor, _ = execution
    result = entry(adapter, order_type="LIMIT", price="1.09900", stop_loss="1.09800")
    ticket = result["result"]["order"]
    send = vendor.order_send

    def send_without_reply(request):
        send(request)
        return None

    monkeypatch.setattr(vendor, "order_send", send_without_reply)
    rid, _ = adapter.store.submit("a", "CANCEL", {"ticket": ticket}, "cancel-lost-reply")
    assert adapter.execute(rid)["state"] == "UNKNOWN"
    adapter.recover()
    result = adapter.store.command(rid)
    assert result["state"] == "CANCELLED" and result["result"]["broker_confirmed"]
    assert len(vendor.sends) == 2


def test_pending_fill_is_reconciled_without_resubmission(execution):
    adapter, vendor, _ = execution
    result = entry(adapter, order_type="LIMIT", price="1.09900", stop_loss="1.09800")
    order = vendor.pending.pop()
    vendor.deals.append(
        Record(
            ticket=999,
            order=order.ticket,
            position_id=order.ticket,
            symbol="EURUSD",
            type=0,
            entry=0,
            volume=0.01,
            profit=0,
            swap=0,
            commission=0,
            time=int(time.time()),
            time_msc=int(time.time() * 1000),
            magic=MAGIC,
            comment=order.comment,
        )
    )
    adapter.recover()
    tracked = adapter.store.command(result["id"])
    assert tracked["state"] == "FILLED" and tracked["result"]["deal"] == 999
    assert len(vendor.sends) == 1


def test_restart_unknown_submission_requires_late_broker_evidence(execution):
    adapter, vendor, _ = execution
    vendor.response_mode = "NO_HISTORY"
    result = entry(adapter)
    adapter.store.disarm_all()
    request = result["result"]["request"]
    vendor.deals.append(
        Record(
            ticket=999,
            order=101,
            position_id=101,
            symbol="EURUSD",
            type=0,
            entry=0,
            volume=0.01,
            profit=0,
            swap=0,
            commission=0,
            time=int(time.time()),
            time_msc=int(time.time() * 1000),
            magic=MAGIC,
            comment=request["comment"],
        )
    )
    adapter.recover()
    tracked = adapter.store.command(result["id"])
    assert tracked["state"] == "RECONCILED" and tracked["result"]["broker_confirmed"]
    assert len(vendor.sends) == 1 and not adapter.store.control("a")["authorized"]


def test_expired_and_duplicate_entry_are_never_submitted(execution):
    adapter, vendor, _ = execution
    rid, _ = adapter.store.submit("a", "ENTRY", {"symbol": "EURUSD"}, "expired-fixture", lifetime=1)
    time.sleep(0.01)
    assert adapter.execute(rid)["result"]["reason"] == "COMMAND_EXPIRED"
    first = entry(adapter)
    assert first["state"] == "FILLED"
    assert entry(adapter)["result"]["reason"] == "SYMBOL_LIMIT"
    assert len(vendor.sends) == 1


@pytest.mark.parametrize("reason", ["WORKER_RECONNECT_DISARM", "CONNECTION_STATE_DISARM"])
def test_recovered_feed_disarm_is_not_an_execution_error(execution, reason):
    adapter, vendor, _ = execution
    adapter.store.disarm("a", reason, revoke=True)
    adapter.verify()
    state = adapter.store.status("a")
    assert state["state"] == "CONNECTED_READ_ONLY"
    assert state["disarm_reason"] == reason
    assert not state["authorized"] and not state["auto_operational"]
    assert not vendor.sends


@pytest.mark.parametrize("reason", ["EXECUTION_EXCEPTION", "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED"])
def test_execution_failure_remains_visible_after_feed_recovery(execution, reason):
    adapter, _, _ = execution
    adapter.store.disarm("a", reason, revoke=True)
    adapter.verify()
    state = adapter.store.status("a")
    assert state["state"] == "EXECUTION_ERROR"
    assert state["disarm_reason"] is None


@pytest.mark.parametrize("invalid_time", [float('nan'), float('inf'), -float('inf')])
def test_nonfinite_quote_timestamp_never_reaches_broker(execution, invalid_time):
    adapter, vendor, _ = execution
    vendor.symbol_info_tick = lambda symbol: Record(bid=1.10000, ask=1.10010, time_msc=invalid_time)
    result = entry(adapter)
    assert result["state"] == "REJECTED"
    assert result["result"]["reason"] == "NON_FINITE_BROKER_INPUT"
    assert not vendor.sends


def test_old_unknown_submission_still_blocks_and_reconciles(execution):
    adapter, vendor, db = execution
    old_id, _ = adapter.store.submit("a", "ENTRY", {"symbol": "EURUSD"}, "old-unknown-fixture")
    adapter.store.finish(old_id, "UNKNOWN", {"request": {"symbol": "EURUSD", "volume": .01}})
    # A dated unresolved command is older than every row exposed by the bounded UI history.
    with db.connection() as c:
        c.execute("UPDATE execution_commands SET created='2000-01-01T00:00:00Z' WHERE id=?", (old_id,))
        for n in range(101):
            c.execute("INSERT INTO execution_commands(id,account_id,action,state,payload,result,created,expires_ms,idempotency_key) "
                      "VALUES(?, 'a', 'ENTRY', 'REJECTED', '{}', '{}', '2020-01-01T00:00:00Z', 1, ?)",
                      (f"rejected-fixture-{n}", f"a:rejected-fixture-{n}"))
    assert old_id not in {row['id'] for row in adapter.store.commands('a')}
    result = entry(adapter)
    assert result["result"]["reason"] == "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED"
    assert not vendor.sends
    vendor.deals.append(Record(ticket=777, order=333, position_id=333, symbol="EURUSD", type=0,
                               entry=0, volume=.01, profit=0, swap=0, commission=0,
                               time=int(time.time()), time_msc=int(time.time()*1000), magic=MAGIC,
                               comment="DTP-" + old_id.replace("-", "")[:20]))
    adapter.recover()
    resolved = adapter.store.command(old_id)
    assert resolved['state'] == 'RECONCILED'
    assert resolved['result']['deal'] == 777 and resolved['result']['broker_confirmed']
    assert not vendor.sends


@pytest.mark.parametrize("retcode,matching_request,clear", [(10016, True, True), (10012, True, False), (10016, False, False)])
def test_unknown_entry_recovers_only_a_recorded_matching_invalid_stop_rejection(execution, retcode, matching_request, clear):
    adapter, vendor, db = execution
    rid, _ = adapter.store.submit("a", "ENTRY", {"symbol": "EURUSD"}, "unconfirmed-entry")
    request = {"comment": "DTP-" + rid.replace("-", "")[:20], "symbol": "EURUSD", "sl": 1.098}
    adapter.store.finish(rid, "UNKNOWN", {"request": request})
    reply = request if matching_request else {**request, "sl": 1.099}
    db.add("broker_responses", {"command_id": rid, "response": {
        "retcode": retcode, "request": reply, "order": 0, "deal": 0, "comment": "Invalid stops",
    }}, account_id="a", state="BROKER_RESPONSE")
    adapter.recover()
    result = adapter.store.command(rid)
    assert not vendor.sends
    if clear:
        assert result["state"] == "REJECTED"
        assert result["result"]["reason"] == "BROKER_RETCODE_10016"
        assert not result["result"]["broker_confirmed"]
        assert entry(adapter)["state"] == "FILLED"
        assert len(vendor.sends) == 1
    else:
        assert result["state"] == "UNKNOWN"
        assert entry(adapter)["result"]["reason"] == "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED"
        assert not vendor.sends


def test_unknown_stop_change_releases_entries_after_broker_confirms_full_close(execution):
    adapter, vendor, _ = execution
    position_ticket = 640
    rid, _ = adapter.store.submit("a", "MODIFY", {"ticket": position_ticket}, "unknown-stop")
    adapter.store.finish(rid, "UNKNOWN", {"request": {
        "action": vendor.TRADE_ACTION_SLTP, "symbol": "EURUSD", "position": position_ticket,
        "sl": 1.0991, "tp": 1.102,
    }})
    now = time.time()
    trade = dict(symbol="EURUSD", position_id=position_ticket, time=int(now),
                 time_msc=int(now * 1000), profit=0, commission=0, swap=0)
    vendor.deals.extend([
        Record(**trade, ticket=1, entry=0, type=0, order=position_ticket, volume=.02),
        Record(**trade, ticket=2, entry=1, type=1, order=641, volume=.01),
    ])
    adapter.recover()
    assert adapter.store.command(rid)["state"] == "UNKNOWN"
    assert entry(adapter)["result"]["reason"] == "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED"
    assert not vendor.sends

    vendor.deals.append(Record(**trade, ticket=3, entry=1, type=1, order=642, volume=.01))
    adapter.recover()
    resolved = adapter.store.command(rid)
    assert resolved["state"] == "CANCELLED"
    assert resolved["result"]["reason"] == "POSITION_CLOSED_BEFORE_MODIFICATION_RECONCILIATION"
    assert not resolved["result"]["broker_confirmed"]
    assert {deal["ticket"] for deal in resolved["result"]["position_close_evidence"]} == {2, 3}
    assert not vendor.sends
    assert entry(adapter)["state"] == "FILLED"
    assert len(vendor.sends) == 1


def test_unknown_stop_change_reconciles_exact_levels_on_open_position(execution):
    adapter, vendor, _ = execution
    assert entry(adapter)["state"] == "FILLED"
    target = vendor.open_positions[0]
    rid, _ = adapter.store.submit("a", "MODIFY", {"ticket": target.ticket}, "unknown-live-stop")
    request = {"action": vendor.TRADE_ACTION_SLTP, "symbol": target.symbol, "position": target.ticket,
               "sl": target.sl + .0001, "tp": target.tp}
    adapter.store.finish(rid, "UNKNOWN", {"request": request})
    adapter.recover()
    assert adapter.store.command(rid)["state"] == "UNKNOWN"
    target.sl = request["sl"]
    adapter.recover()
    resolved = adapter.store.command(rid)
    assert resolved["state"] == "MODIFIED"
    assert resolved["result"]["broker_confirmed"]
    assert len(vendor.sends) == 1


def test_partial_fill_continues_reconciling_until_broker_volume_complete(execution):
    adapter, vendor, _ = execution
    result = entry(adapter, order_type="LIMIT", price="1.09900", stop_loss="1.09800")
    order = vendor.pending[0]
    for ticket in (888, 889):
        vendor.deals.append(Record(ticket=ticket, order=order.ticket, position_id=order.ticket,
                                   symbol="EURUSD", type=0, entry=0, volume=.005,
                                   profit=0, swap=0, commission=0, time=int(time.time()),
                                   time_msc=int(time.time()*1000), magic=MAGIC, comment=order.comment))
        adapter.recover()
        current = adapter.store.command(result['id'])
        assert current['state'] == ('PARTIALLY_FILLED' if ticket == 888 else 'FILLED')
        assert current['result']['broker_confirmed']
    assert current['result']['filled_volume'] == .01
    assert len(vendor.sends) == 1


def test_command_history_reads_committed_snapshot_without_waiting_for_writer(execution):
    adapter, vendor, db = execution
    with db.connection() as c:
        for n in range(105):
            c.execute(
                "INSERT INTO execution_commands(id,account_id,action,state,payload,result,created,expires_ms,idempotency_key) "
                "VALUES(?, 'a', 'ENTRY', 'REJECTED', ?, ?, ?, 1, ?)",
                (f'history-{n}', '{"seq":' + str(n) + '}', '{"broker_confirmed":true}',
                 f'2020-01-01T00:00:00.{n:06d}+00:00', f'a:history-{n}'),
            )
    completed = threading.Event()
    observed = []

    def read_history():
        try:
            observed.extend(adapter.store.commands('a'))
        finally:
            completed.set()

    reader = threading.Thread(target=read_history)
    try:
        with db.connection() as c:
            c.execute(
                "INSERT INTO execution_commands(id,account_id,action,state,payload,result,created,expires_ms,idempotency_key) "
                "VALUES('uncommitted-history', 'a', 'ENTRY', 'REJECTED', '{}', '{}', '2099-01-01', 1, 'a:uncommitted-history')"
            )
            reader.start()
            assert completed.wait(5), 'READ_ONLY_HISTORY_BLOCKED_BY_WRITER'
            assert len(observed) == 100
            assert observed[0]['id'] == 'history-104'
            assert observed[-1]['id'] == 'history-5'
            assert observed[0]['payload'] == {'seq': 104}
            assert observed[0]['result'] == {'broker_confirmed': True}
            assert 'uncommitted-history' not in {row['id'] for row in observed}
    finally:
        reader.join(5)
    assert not reader.is_alive()
    assert not vendor.sends


def test_reconnect_disarm_reports_disabled_execution_and_retains_permission_reason(execution):
    adapter, vendor, _ = execution
    adapter.store.disarm("a", "WORKER_RECONNECT_DISARM", revoke=True)
    vendor.terminal.tradeapi_disabled = True
    adapter.verify()
    state = adapter.store.status('a')
    assert state['state'] == 'EXECUTION_DISABLED'
    assert 'MT5_EXTERNAL_PYTHON_TRADING_DISABLED' in state['verification']['errors']
    assert state['verification_fresh']
    assert not state['authorized'] and not vendor.sends


def test_duplicate_disabled_verification_does_not_churn_generation(execution):
    adapter, vendor, _ = execution
    vendor.terminal.trade_allowed = False
    report = adapter.verify()
    generation = adapter.store.control('a')['generation']
    for seconds in (0.1, 0.5, 2, 4):
        adapter.store.verified('a', {**report, 'checked_epoch': report['checked_epoch'] + seconds})
    state = adapter.store.control('a')
    assert state['generation'] == generation
    assert not any(state[k] for k in ('authorized', 'auto_enabled', 'acceptance_running'))
    assert not vendor.sends


def test_requested_permission_check_publishes_a_new_result_without_authorizing(execution, monkeypatch):
    import desitraderpro.mt5_execution as mt5_execution

    adapter, vendor, _ = execution
    vendor.terminal.trade_allowed = False
    report = adapter.verify(force=True)
    next_check = report['checked_epoch'] + 0.1
    monkeypatch.setattr(mt5_execution.time, 'time', lambda: next_check)
    adapter.verify()
    assert adapter.store.control('a')['verification']['checked_epoch'] == report['checked_epoch']
    adapter.verify(force=True)
    saved = adapter.store.control('a')
    assert saved['verification']['checked_epoch'] == next_check
    assert saved['verification']['errors'] == ['MT5_ALGO_TRADING_DISABLED']
    assert not saved['authorized'] and not saved['auto_enabled']
    assert not vendor.sends


def test_duplicate_report_reserves_writer_before_checking_concurrent_consent(execution):
    adapter, vendor, db = execution
    vendor.terminal.trade_allowed = False
    report = adapter.verify()
    entered, finished = threading.Event(), threading.Event()
    failures = []

    def verify():
        entered.set()
        try:
            adapter.store.verified('a', {**report, 'checked_epoch': report['checked_epoch'] + .1})
        except Exception as error:
            failures.append(error)
        finally:
            finished.set()

    thread = threading.Thread(target=verify)
    with db.connection() as c:
        c.execute('BEGIN IMMEDIATE')
        control = adapter.store._load(c, 'a')
        control.update(authorized=True, auto_enabled=True, acceptance_running=True)
        adapter.store._save(c, 'a', control)
        thread.start()
        assert entered.wait(2)
        assert not finished.wait(.2), 'Duplicate verification skipped the concurrent writer'
    thread.join(5)
    assert not thread.is_alive() and not failures
    state = adapter.store.control('a')
    assert not any(state[k] for k in ('authorized', 'auto_enabled', 'acceptance_running'))
    assert not vendor.sends


def test_journal_busy_blocks_identity_until_persistent_verification_recovers(execution, monkeypatch):
    adapter, vendor, db = execution
    original = adapter.store.verified

    def busy(*args, **kwargs):
        error = sqlite3.OperationalError('isolated fixture writer busy')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    monkeypatch.setattr(adapter.store, 'verified', busy)
    with pytest.raises(ExecutionBlocked, match='EXECUTION_JOURNAL_BUSY'):
        adapter.verify()
    assert adapter.execution_journal_unavailable
    monkeypatch.setattr(adapter.store, 'verified', original)
    assert adapter.verify(persist=False)['operational']
    with pytest.raises(ExecutionBlocked, match='EXECUTION_JOURNAL_BUSY'):
        adapter.require_identity(persist=False)
    adapter.verify()
    assert not adapter.execution_journal_unavailable
    assert adapter.require_identity() is vendor.account
    assert not vendor.sends


def test_authorization_rechecks_permission_after_concurrent_verification(execution, monkeypatch):
    adapter, vendor, _ = execution
    adapter.store.disarm("a", revoke=True)
    original = adapter.store.control

    def concurrent_report(aid):
        control = original(aid)
        vendor.terminal.trade_allowed = False
        adapter.verify()
        return control

    token = original("a")["identity_hash"]
    with monkeypatch.context() as patch:
        patch.setattr(adapter.store, "control", concurrent_report)
        with pytest.raises(ExecutionBlocked, match="MT5_ALGO_TRADING_DISABLED"):
            adapter.store.authorize("a", confirmed=True, identity_hash=token)
    assert not adapter.store.control("a")["authorized"] and not vendor.sends


def bind_current_terminal(adapter, vendor, db):
    """SIMULATED detected terminal binding in this test's temporary database."""
    binding = {"terminal_path": str(adapter.path / 'terminal64.exe'), "data_path": str(adapter.path)}
    adapter.config.update(connection_mode='CURRENT_TERMINAL', **binding)
    vendor.terminal.path = str(adapter.path)
    db.set_setting('mt5_terminal_connections', {adapter.aid: binding})
    assert adapter.verify()['operational']
    return binding


def test_current_terminal_binding_stays_disarmed_until_account_authorization(execution):
    adapter, vendor, db = execution
    bind_current_terminal(adapter, vendor, db)
    assert not adapter.store.control('a')['authorized']
    blocked = entry(adapter)
    assert blocked['result']['reason'] == 'ACCOUNT_AUTHORIZATION_REQUIRED'
    assert not vendor.sends
    adapter.store.authorize('a', confirmed=True, identity_hash=adapter.store.control('a')['identity_hash'])
    result = entry(adapter)
    assert result['state'] == 'FILLED' and result['result']['broker_confirmed']
    assert len(vendor.sends) == 1
    assert not adapter.store.control('a')['auto_enabled']


@pytest.mark.parametrize(('change', 'reason'), [
    ('missing', 'CURRENT_TERMINAL_BINDING_REQUIRED'),
    ('registry', 'CURRENT_TERMINAL_BINDING_CHANGED'),
    ('executable', 'TERMINAL_EXECUTABLE_MISMATCH'),
    ('data', 'TERMINAL_ISOLATION_MISMATCH'),
    ('duplicate_executable', 'TERMINAL_BINDING_NOT_UNIQUE'),
    ('duplicate_data', 'TERMINAL_BINDING_NOT_UNIQUE'),
    ('permissions', 'MT5_EXTERNAL_PYTHON_TRADING_DISABLED'),
    ('login', 'ACCOUNT_IDENTITY_MISMATCH'),
    ('server', 'ACCOUNT_IDENTITY_MISMATCH'),
    ('mode', 'ACCOUNT_MODE_MISMATCH'),
])
def test_current_terminal_rejects_changed_shared_or_unpermitted_binding(execution, change, reason):
    adapter, vendor, db = execution
    binding = bind_current_terminal(adapter, vendor, db)
    adapter.store.authorize('a', confirmed=True, identity_hash=adapter.store.control('a')['identity_hash'])
    other = adapter.path / 'different-terminal'
    if change == 'missing':
        db.set_setting('mt5_terminal_connections', {})
    elif change == 'registry':
        db.set_setting('mt5_terminal_connections', {'a': {**binding, 'data_path': str(other)}})
    elif change == 'executable':
        vendor.terminal.path = str(other)
    elif change == 'data':
        vendor.terminal.data_path = str(other)
    elif change.startswith('duplicate'):
        duplicate = {'terminal_path': str(other / 'terminal64.exe'), 'data_path': str(other)}
        field = 'terminal_path' if change == 'duplicate_executable' else 'data_path'
        duplicate[field] = binding[field]
        db.set_setting('mt5_terminal_connections', {'a': binding, 'other-account': duplicate})
    elif change == 'permissions':
        vendor.terminal.tradeapi_disabled = True
    elif change == 'login':
        vendor.account.login = 999
    elif change == 'server':
        vendor.account.server = 'UNEXPECTED-SERVER'
    elif change == 'mode':
        vendor.account.trade_mode = vendor.ACCOUNT_TRADE_MODE_REAL
    result = entry(adapter)
    assert result['state'] == 'REJECTED' and result['result']['reason'] == reason
    assert not vendor.sends and not adapter.store.control('a')['authorized']


def test_current_terminal_binding_rechecked_after_order_check(execution):
    adapter, vendor, db = execution
    bind_current_terminal(adapter, vendor, db)
    adapter.store.authorize('a', confirmed=True, identity_hash=adapter.store.control('a')['identity_hash'])
    check = vendor.order_check
    def switch_terminal_after_check(request):
        result = check(request)
        vendor.terminal.path = str(adapter.path / 'switched-after-check')
        return result
    vendor.order_check = switch_terminal_after_check
    result = entry(adapter)
    assert result['state'] == 'REJECTED'
    assert result['result']['reason'] == 'TERMINAL_EXECUTABLE_MISMATCH'
    assert not vendor.sends


class CaptureGoldMT5(SyntheticMT5):
    """Model broker-volume and deal evidence for partial hedging and netting reductions."""

    def __init__(self, path, netting):
        super().__init__(path)
        self.account.margin_mode = 0 if netting else 2
        self.account.margin = 0
        self.mid = 3500.0
        self.spec.name = "XAUUSD.a"
        self.spec.point = self.spec.trade_tick_size = .01
        self.spec.digits = 2
        self.spec.trade_stops_level = 4
        self.spec.currency_base, self.spec.currency_profit = "XAU", "USD"
        self.fill_cap = None

    def symbol_info(self, symbol):
        return self.spec if symbol == self.spec.name else None

    def symbol_select(self, symbol, visible):
        return self.symbol_info(symbol) is not None

    def symbol_info_tick(self, symbol):
        return Record(bid=round(self.mid - .05, 2), ask=round(self.mid + .05, 2), time_msc=ms())

    def order_calc_profit(self, side, symbol, volume, entry, stop):
        return (stop - entry) * 100 * volume * (1 if side == 0 else -1)

    def order_send(self, request):
        if request["action"] != self.TRADE_ACTION_DEAL or self.response_mode != "CONFIRMED":
            return super().order_send(request)
        previous = next((p for p in self.open_positions if p.ticket == request.get("position")), None)
        if previous is None and self.account.margin_mode == 0 and "position" not in request:
            previous = next(iter(self.open_positions), None)
        filled = min(request["volume"], self.fill_cap or request["volume"])
        self.fill_cap = None
        response = super().order_send({**request, "volume": filled})
        self.sends[-1]["volume"] = request["volume"]
        deal = self.deals[-1]
        if "position" in request:
            assert previous is not None
            deal.profit = self.order_calc_profit(previous.type, previous.symbol, filled,
                                                 previous.price_open, request["price"])
            previous.volume = round(previous.volume - filled, 10)
            if previous.volume:
                self.open_positions.append(previous)
        else:
            position = self.open_positions[-1]
            position.swap = 0
            if previous:
                deal.position_id = previous.identifier
                total = previous.volume + filled
                previous.price_open = (previous.price_open * previous.volume + deal.price * filled) / total
                previous.volume = total
                previous.sl, previous.tp = request["sl"], request["tp"]
                self.open_positions.pop()
        if filled < request["volume"]:
            response.retcode = self.TRADE_RETCODE_DONE_PARTIAL
        return response


def capture_setup(tmp_path, monkeypatch, side="BUY", netting=False, **config):
    from desitraderpro.basket import live

    db = Database(tmp_path / "capture.sqlite3")
    conf = add_account(db, tmp_path)
    vendor = CaptureGoldMT5(tmp_path, netting)
    clock = BrokerClock()
    clock.native(0)
    adapter = MT5ExecutionAdapter(vendor, conf, db, clock, tmp_path)
    now = ms()
    ticker = [now]
    monkeypatch.setattr(live, "ms", lambda: ticker[0])
    configure(db, global_key("DEMO"), LiveGlobalSettings(enabled=True, confirmed=True))
    cfg = LiveAccountSettings(execution_mode="AGGRESSIVE", enabled=True, confirmed=True,
                              broker_symbol=vendor.spec.name, **config)
    configure(db, account_key("a", "DEMO"), cfg)
    direction = 1 if side == "BUY" else -1
    signal = validate_signal(dict(id="capture-signal", source_id="capture-source", department="A",
                                  action=side, status="LIVE_SIGNALS_AVAILABLE", valid=True,
                                  symbol="XAUUSD", timeframe="M1", issued_at_ms=now,
                                  expires_at_ms=now+30000,
                                  references={"anchor": 3500, "stop": 3500-2*direction,
                                              "targets": [3500+10*direction]}), now)
    [(aid, bid)] = distribute(db, signal)
    for _ in range(5):
        adapter.baskets.tick(paced_only=True)
        ticker[0] += cfg.entry_interval_ms
    saved = adapter.baskets.manager.get(aid, bid)
    assert saved["state"] == "ACTIVE", saved["payload"].get("last_error")
    assert len(saved["payload"]["capture_profit"]["entries"]) == 5
    assert len(vendor.open_positions) == (1 if netting else 5)
    return db, conf, vendor, clock, adapter, bid


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_capture_closes_only_individually_eligible_hedging_entries(tmp_path, monkeypatch, count):
    _, _, vendor, _, adapter, bid = capture_setup(
        tmp_path, monkeypatch, basket_profit_enabled=False,
        individual_targets=[.15]*count + [5]*(5-count),
    )
    winning = {p.ticket for p in vendor.open_positions[:count]}
    for position in vendor.open_positions[count:]:
        position.price_open += 1
        next(deal for deal in vendor.deals if deal.position_id == position.identifier).price += 1
    vendor.mid += .50
    adapter.baskets.on_profit_tick()
    closes = [c for c in adapter.baskets.manager.commands(bid) if c["action"] == "CLOSE"]
    assert {c["payload"]["ticket"] for c in closes} == winning
    assert all(c["state"] == "FILLED" and c["result"]["broker_confirmed"] for c in closes)
    ledger = adapter.baskets.manager.get("a", bid)["payload"]["capture_profit"]
    assert sum(e.get("closing_status") == "CLOSED" for e in ledger["entries"]) == count
    assert ledger["realized_net"] == pytest.approx(.38 * count)
    assert ledger["floating_net"] <= 1e-7
    assert ledger["net_pnl"] == pytest.approx(ledger["realized_net"] + ledger["floating_net"])


@pytest.mark.parametrize("partial_first", [False, True])
def test_capture_whole_target_priority_includes_prior_realized(tmp_path, monkeypatch, partial_first):
    _, _, vendor, _, adapter, bid = capture_setup(
        tmp_path, monkeypatch, profit_target=2.1 if partial_first else 1.0,
        individual_targets=[.1, 5, 5, 5, 5],
    )
    vendor.mid += .50
    adapter.baskets.on_profit_tick()
    if partial_first:
        assert len(vendor.open_positions) == 4
        ledger = adapter.baskets.manager.get("a", bid)["payload"]["capture_profit"]
        assert ledger["realized_net"] == pytest.approx(.38)
        vendor.mid += .16
        adapter.baskets.on_profit_tick()
    assert not vendor.open_positions
    saved = adapter.baskets.manager.get("a", bid)
    assert saved["state"] == "CLOSED"
    assert saved["payload"]["exit_reason"] == "BASKET_NET_PROFIT_TARGET"
    closes = [c for c in adapter.baskets.manager.commands(bid) if c["action"] == "CLOSE"]
    assert sum("capture_whole" in c["payload"] for c in closes) == (4 if partial_first else 5)
    assert saved["payload"]["realized_pnl"] == pytest.approx(.38 * (1 if partial_first else 5)
                                                            + (.54 * 4 if partial_first else 0))


def test_capture_netting_partial_fill_then_restart_reduces_only_remaining_entry(tmp_path, monkeypatch):
    db, conf, vendor, clock, adapter, bid = capture_setup(
        tmp_path, monkeypatch, netting=True, basket_profit_enabled=False, individual_lot=.02,
        individual_targets=[.1, 5, 5, 5, 5],
    )
    vendor.mid += .50
    vendor.fill_cap = .01
    adapter.baskets.on_profit_tick()
    saved = adapter.baskets.manager.get("a", bid)["payload"]["capture_profit"]
    assert saved["entries"][0]["closing_status"] == "PARTIALLY_CLOSED"
    assert vendor.open_positions[0].volume == .09

    restarted = MT5ExecutionAdapter(vendor, conf, db, clock, tmp_path)
    restarted.recover()
    restarted.baskets.on_profit_tick()
    ledger = restarted.baskets.manager.get("a", bid)["payload"]["capture_profit"]
    assert ledger["entries"][0]["closing_status"] == "CLOSED"
    assert all(e["remaining_volume"] == pytest.approx(.02) for e in ledger["entries"][1:])
    assert vendor.open_positions[0].volume == .08
    assert [s["volume"] for s in vendor.sends if "position" in s] == [.02, .01]
    # One opening commission and two closing commissions over two partial deals.
    assert ledger["realized_net"] == pytest.approx(.77)


def test_capture_waits_when_individual_partial_capture_is_off(tmp_path, monkeypatch):
    _, _, vendor, _, adapter, _ = capture_setup(
        tmp_path, monkeypatch, basket_profit_enabled=False, partial_profit_enabled=False,
        individual_targets=[.1, .1, .1, .1, .6],
    )
    vendor.mid += .50
    adapter.baskets.on_profit_tick()
    assert len(vendor.sends) == 5
    vendor.mid += .40
    adapter.baskets.on_profit_tick()
    assert not vendor.open_positions


def test_capture_timeout_without_deal_evidence_preserves_position(tmp_path, monkeypatch):
    _, _, vendor, _, adapter, bid = capture_setup(
        tmp_path, monkeypatch, basket_profit_enabled=False, individual_targets=[.1, 5, 5, 5, 5],
    )
    vendor.mid += .50
    vendor.response_mode = "NO_RESPONSE"
    adapter.baskets.on_profit_tick()
    vendor.response_mode = "CONFIRMED"
    adapter.recover()
    adapter.baskets.tick()
    adapter.baskets.on_profit_tick()
    assert len(vendor.sends) == 6
    assert len(vendor.open_positions) == 5
    assert adapter.baskets.manager.get("a", bid)["state"] == "RECOVERY_REQUIRED"


def test_capture_netting_external_fill_prevents_close_and_trail(tmp_path, monkeypatch):
    _, _, vendor, _, adapter, bid = capture_setup(tmp_path, monkeypatch, netting=True, trailing_enabled=True)
    position = vendor.open_positions[0]
    position.volume += .01
    vendor.deals.append(Record(**{**vars(vendor.deals[-1]), "magic": 99, "ticket": 9999, "order": 9999}))
    vendor.mid += 2
    adapter.baskets.on_profit_tick()
    adapter.baskets.tick()
    assert len(vendor.sends) == 5
    assert adapter.baskets.manager.get("a", bid)["payload"]["capture_error"] == "BASKET_OPENING_DEAL_NOT_OWNED"


def test_capture_lost_response_reconciles_real_deal_without_resending(tmp_path, monkeypatch):
    db, conf, vendor, clock, adapter, bid = capture_setup(
        tmp_path, monkeypatch, basket_profit_enabled=False, individual_targets=[.1, 5, 5, 5, 5],
    )
    vendor.mid += .50
    send = vendor.order_send

    def disconnect_after_fill(request):
        send(request)
        return None

    monkeypatch.setattr(vendor, "order_send", disconnect_after_fill)
    adapter.baskets.on_profit_tick()
    adapter.baskets.on_profit_tick()
    assert len(vendor.sends) == 6
    assert adapter.baskets.manager.get("a", bid)["state"] == "RECOVERY_REQUIRED"
    monkeypatch.setattr(vendor, "order_send", send)
    restarted = MT5ExecutionAdapter(vendor, conf, db, clock, tmp_path)
    restarted.recover()
    restarted.baskets.tick()
    ledger = restarted.baskets.manager.get("a", bid)["payload"]["capture_profit"]
    assert ledger["entries"][0]["closing_status"] == "CLOSED"
    assert len(vendor.sends) == 6


@pytest.mark.parametrize("side,direction", [("BUY", 1), ("SELL", -1)])
def test_capture_adaptive_protection_tightens_and_respects_grid(tmp_path, monkeypatch, side, direction):
    _, _, vendor, _, adapter, bid = capture_setup(
        tmp_path, monkeypatch, side, basket_profit_enabled=False, micro_profit_enabled=False,
        intelligent_stop=True, tight_stop=True, stop_min_distance=.3, stop_max_distance=2.5,
        trailing_enabled=True, trailing_activation_net=.2, trailing_min_locked_net=.1,
        trailing_distance=.4, trailing_atr_multiplier=.5,
    )
    original = {p.ticket:p.sl for p in vendor.open_positions}
    worker = adapter.baskets.live
    monkeypatch.setattr(worker, "m1_structure", lambda _: (.4, 3499.65, 3500.35))
    basket = adapter.baskets.manager.get("a", bid)
    tick = vendor.symbol_info_tick(vendor.spec.name)
    entry = tick.ask if direction > 0 else tick.bid
    adaptive, _ = worker.paced_levels(basket, vendor.spec, entry, tick)
    assert direction * (entry - adaptive) == pytest.approx(.46)
    vendor.spec.trade_freeze_level = 300
    with pytest.raises(ExecutionBlocked, match="BASKET_STOP_MAX_BELOW_BROKER_MINIMUM"):
        worker.paced_levels(basket, vendor.spec, entry, tick)
    vendor.spec.trade_freeze_level = 8
    vendor.mid += 1.5 * direction
    adapter.baskets.tick()
    assert all(direction * (p.sl - original[p.ticket]) > 0 for p in vendor.open_positions)
    for p in vendor.open_positions:
        quote = vendor.symbol_info_tick(vendor.spec.name)
        mark = quote.bid if direction > 0 else quote.ask
        assert direction * (mark - p.sl) > vendor.spec.trade_freeze_level * vendor.spec.point
    sends = len(vendor.sends)
    adapter.baskets.tick()
    assert len(vendor.sends) == sends
