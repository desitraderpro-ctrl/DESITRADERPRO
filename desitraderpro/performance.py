"""Performance derived from broker deals, exchange snapshots and recorded signals."""

import asyncio
import json
import logging
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from statistics import mean

from .binance_accounts import fingerprint
from .binance_client import ExchangeError
from .department_c.store import unpacked

ZERO = Decimal(0)
LOT_EPSILON = Decimal("0.0000001")
MT5_SIDES = {0, 1}
CONNECTED = {"CONNECTED_READ_ONLY", "LIVE_LOCKED"}
INCOME_TYPES = {"REALIZED_PNL", "COMMISSION", "FUNDING_FEE"}
log = logging.getLogger(__name__)


class DashboardSnapshots:
    """Run at most one read per dashboard service and bound the HTTP wait."""

    def __init__(self, name, fresh_seconds, wait_seconds=2):
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        self.fresh_seconds = fresh_seconds
        self.wait_seconds = wait_seconds
        self.cache = OrderedDict()
        self.task = None
        self.key = None

    async def _load(self, key, loader):
        try:
            value = await asyncio.get_running_loop().run_in_executor(self.executor, loader)
        except Exception:
            log.exception("dashboard_snapshot_read_failed")
            return None
        self.cache[key] = (time.monotonic(), value)
        self.cache.move_to_end(key)
        if len(self.cache) > 12:
            self.cache.popitem(last=False)
        return value

    async def read(self, key, loader):
        cached = self.cache.get(key)
        if cached and time.monotonic() - cached[0] < self.fresh_seconds:
            return cached[1]
        if self.task is None or self.task.done():
            self.key = key
            self.task = asyncio.create_task(self._load(key, loader))
        if self.key != key:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(self.task), self.wait_seconds)
        except TimeoutError:
            return None

    async def close(self):
        if self.task is not None:
            await self.task
        await asyncio.to_thread(self.executor.shutdown, wait=True)


class BinancePerformanceHistory:
    """Bounded read-only background collection using the enrolled Binance identity."""

    def __init__(self, db, accounts, enabled):
        self.db, self.accounts, self.enabled = db, accounts, enabled
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="binance-performance")
        self.lock = threading.Lock()
        self.next_refresh = 0.0
        self.job = None
        self.stopping = threading.Event()

    def refresh(self):
        if not self.enabled or self.stopping.is_set():
            return
        with self.lock:
            now = time.monotonic()
            if now < self.next_refresh or self.job is not None and not self.job.done():
                return
            self.next_refresh = now + 300
            self.job = self.executor.submit(self.collect)

    def close(self):
        self.stopping.set()
        self.executor.shutdown(wait=True, cancel_futures=True)

    def collect(self):
        with self.db.read_connection() as connection:
            accounts = connection.execute(
                "SELECT a.id,a.environment,a.revision,a.identity_hash,c.ciphertext "
                "FROM binance_accounts a JOIN binance_credentials c ON a.id=c.account_id "
                "WHERE a.enabled=1 AND a.product='USDM' AND a.status='CONNECTED'"
            ).fetchall()
        for account in accounts:
            if self.stopping.is_set():
                return
            try:
                self.collect_account(account)
            except (ExchangeError, InvalidOperation, TypeError, ValueError, RuntimeError, OSError) as error:
                log.info("binance_performance_history_unavailable", extra={"error_type": type(error).__name__})

    def collect_account(self, account):
        credential = self.accounts.vault.decrypt(account["ciphertext"])
        client = self.accounts.client
        environment = account["environment"]
        if fingerprint(client.usdm_identity(environment, credential)) != account["identity_hash"]:
            return
        until = int(time.time() * 1000)
        since = until - 89 * 86400000
        ledger = {}
        complete = False
        for page in range(1, 5):
            if self.stopping.is_set():
                return
            records = client.usdm_performance_income(environment, credential, since, until, page)
            for row in records:
                kind, stamp = row.get("incomeType"), row.get("time")
                if (kind in INCOME_TYPES and type(stamp) is int and since <= stamp <= until
                        and row.get("asset") and row.get("tranId") is not None):
                    value = Decimal(str(row.get("income")))
                    if not value.is_finite():
                        raise ValueError("Invalid exchange income")
                    ledger[(kind, str(row["tranId"]))] = dict(
                        kind=kind, timestamp=stamp, asset=row["asset"],
                        symbol=row.get("symbol", ""), value=str(value))
            if len(records) < 1000:
                complete = True
                break
        with self.db.connection() as connection:
            current = connection.execute(
                "SELECT revision,identity_hash FROM binance_accounts WHERE id=? AND enabled=1", (account["id"],)
            ).fetchone()
            if current is None or tuple(current) != (account["revision"], account["identity_hash"]):
                return
            connection.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (
                "performance_binance:" + account["id"], json.dumps(dict(
                    revision=account["revision"], since=since, until=until,
                    complete=complete, rows=list(ledger.values()))),
            ))


def exchange_performance(ledger, since, until):
    grouped = defaultdict(lambda: dict(realized=ZERO, commission=ZERO, funding=ZERO, records=0))
    columns = {"REALIZED_PNL": "realized", "COMMISSION": "commission", "FUNDING_FEE": "funding"}
    for row in ledger.get("rows", ()):
        if since <= row["timestamp"] < until:
            item = grouped[(row["symbol"] or "Unattributed", row["asset"])]
            item[columns[row["kind"]]] += number(row["value"])
            item["records"] += 1
    return [dict(symbol=symbol, asset=asset, net=value["realized"] + value["commission"] + value["funding"], **value)
            for (symbol, asset), value in sorted(grouped.items())]


def number(value):
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else ZERO
    except (InvalidOperation, ValueError):
        return ZERO


def mt5_time(row):
    return int(row.get("time_msc") or (row.get("time") or 0) * 1000)


def closed_position(deals):
    traded = sorted((row for row in deals if row.get("type") in MT5_SIDES), key=mt5_time)
    if not traded or traded[0].get("entry") != 0 or any(row.get("entry") not in (0, 1, 3) for row in traded):
        return None
    opened = sum((number(row.get("volume")) for row in traded if row["entry"] == 0), ZERO)
    closed = sum((number(row.get("volume")) for row in traded if row["entry"] in (1, 3)), ZERO)
    if opened <= 0 or abs(opened - closed) > LOT_EPSILON:
        return None
    close = traded[-1]
    if close["entry"] not in (1, 3) or not mt5_time(close):
        return None
    gross = sum((number(row.get("profit")) for row in deals), ZERO)
    adjustments = {key: sum((number(row.get(key)) for row in deals), ZERO)
                   for key in ("commission", "swap", "fee")}
    return dict(position_id=close["position_id"], timestamp=mt5_time(close), closing_deal=close.get("ticket"),
                reason=close.get("reason"), symbol=traded[0]["symbol"], side="BUY" if traded[0]["type"] == 0 else "SELL",
                duration_seconds=max(0, (mt5_time(close) - mt5_time(traded[0])) / 1000),
                gross=gross, net=gross + sum(adjustments.values()), **adjustments)


def summaries(trades):
    net = sum((trade["net"] for trade in trades), ZERO)
    positive = [trade["net"] for trade in trades if trade["net"] > 0]
    negative = [trade["net"] for trade in trades if trade["net"] < 0]
    gross_profit = sum((max(ZERO, trade["gross"]) for trade in trades), ZERO)
    gross_loss = -sum((min(ZERO, trade["gross"]) for trade in trades), ZERO)
    cumulative = peak = drawdown = ZERO
    wins = losses = max_wins = max_losses = 0
    history = {}
    running_wins = 0
    for count, trade in enumerate(sorted(trades, key=lambda trade: trade["timestamp"]), 1):
        cumulative += trade["net"]
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
        wins = wins + 1 if trade["net"] > 0 else 0
        losses = losses + 1 if trade["net"] < 0 else 0
        max_wins, max_losses = max(wins, max_wins), max(losses, max_losses)
        running_wins += trade["net"] > 0
        day = datetime.fromtimestamp(trade["timestamp"] / 1000, timezone.utc).date().isoformat()
        row = history.setdefault(day, {"day": day, "pnl": ZERO})
        row.update(pnl=row["pnl"] + trade["net"], cumulative=cumulative,
                   wins=running_wins, closed=count, drawdown=peak - cumulative)
    return dict(closed=len(trades), wins=len(positive), losses=len(negative),
                break_even=len(trades) - len(positive) - len(negative),
                win_rate=100 * len(positive) / len(trades) if trades else None,
                profit_factor=gross_profit / gross_loss if gross_loss else None,
                gross_profit=gross_profit, gross_loss=gross_loss, net=net if trades else None,
                profitability=("PROFITABLE" if net > 0 else "NET LOSS" if net < 0 else "BREAK-EVEN") if trades else None,
                average_win=mean(positive) if positive else None, average_loss=mean(negative) if negative else None,
                largest_win=max(positive, default=None), largest_loss=min(negative, default=None),
                average_trade=net / len(trades) if trades else None,
                average_duration=mean(trade["duration_seconds"] for trade in trades) if trades else None,
                max_drawdown=drawdown if trades else None, recovery_factor=net / drawdown if drawdown else None,
                longest_win_streak=max_wins, longest_loss_streak=max_losses,
                commission=sum((t["commission"] for t in trades), ZERO), swap=sum((t["swap"] for t in trades), ZERO),
                fees=sum((t["fee"] for t in trades), ZERO), history=list(history.values()))


def grouped_totals(trades, key):
    groups = defaultdict(list)
    for trade in trades:
        groups[key(trade)].append(trade)
    return [{"group": name, "closed": len(group), "net": sum((trade["net"] for trade in group), ZERO)}
            for name, group in sorted(groups.items())]


def recorded_accuracy(store, since, until, horizon, executed, criterion, tolerance_ms):
    with store.reader() as connection:
        # Keep the number of forward paths per dashboard request bounded.
        rows = connection.execute(
            "SELECT payload FROM independent_signal_events WHERE timestamp>=? AND timestamp<? "
            "ORDER BY timestamp DESC LIMIT 3000", (since, until)
        ).fetchall()
        samples = {}
        for raw, in reversed(rows):
            signal = unpacked(raw)
            department = signal.get("department")
            approved_pair = department == "C" and signal.get("pair_id") and signal.get("validation") == "APPROVED"
            if signal.get("status") == "LIVE_SIGNALS_AVAILABLE" and (department in {"A", "B"} or approved_pair):
                samples.setdefault(signal["id"], signal)
        outcomes = []
        candidates = [signal for signal in list(samples.values())[-200:]
                      if signal.get("quote_timestamp_ms")
                      and signal["quote_timestamp_ms"] + horizon * 1000 < until
                      and all((signal.get("references") or {}).get(k) for k in ("anchor", "stop", "targets"))]
        # SQLite joins the bounded set of quote intervals in one snapshot.
        intervals = json.dumps([[row["account_id"], row["session_id"], row["quote_timestamp_ms"],
                                 row["quote_timestamp_ms"] + horizon * 1000] for row in candidates])
        requested = (
            "WITH requested AS (SELECT CAST(key AS INTEGER) AS idx, "
            "json_extract(value,'$[0]') AS account, json_extract(value,'$[1]') AS session, "
            "json_extract(value,'$[2]') AS stamp, json_extract(value,'$[3]') AS deadline FROM json_each(?)) "
        )
        closing_quotes = {idx: unpacked(raw) for idx, raw in connection.execute(
            requested + "SELECT r.idx,o.payload FROM requested r JOIN observations o ON o.rowid=("
            "SELECT q.rowid FROM observations q WHERE q.account=r.account AND q.session=r.session "
            "AND q.timestamp BETWEEN r.deadline AND r.deadline+? ORDER BY q.timestamp,q.rowid LIMIT 1)",
            (intervals, tolerance_ms),
        ).fetchall()}
        paths = defaultdict(list)
        if criterion == "target_first":
            for idx, stamp, raw in connection.execute(
                requested + "SELECT r.idx,o.timestamp,o.payload FROM requested r JOIN observations o "
                "ON o.account=r.account AND o.session=r.session AND o.timestamp>r.stamp "
                "AND o.timestamp<=r.deadline ORDER BY r.idx,o.timestamp,o.rowid", (intervals,),
            ).fetchall():
                paths[idx].append((stamp, raw))
        for idx, signal in enumerate(candidates):
            final = closing_quotes.get(idx, {})
            if not final.get("quote_valid"):
                continue
            direction = 1 if signal["action"] == "BUY" else -1
            refs = signal["references"]
            quote_key = "bid" if direction > 0 else "ask"
            mark = final.get(quote_key)
            if mark is None:
                continue
            if criterion == "direction":
                correct = direction * (float(mark) - refs["anchor"]) > 0
            else:
                last = signal["quote_timestamp_ms"]
                correct = None
                for timestamp, tick in paths[idx]:
                    quote = unpacked(tick)
                    if timestamp - last > tolerance_ms or not quote.get("quote_valid"):
                        break
                    last = timestamp
                    value = quote.get(quote_key)
                    if value is None:
                        break
                    if direction * (float(value) - refs["stop"]) <= 0:
                        correct = False
                        break
                    if direction * (float(value) - refs["targets"][0]) >= 0:
                        correct = True
                        break
                if correct is None:
                    continue
            outcomes.append((signal["department"], signal["action"], correct))
        stored = connection.execute(
            "SELECT o.payload FROM outcomes o JOIN decisions d ON d.id=o.decision_id "
            "WHERE o.horizon=? AND o.state='COMPLETE' AND d.published=1 "
            "AND o.timestamp>=? AND o.timestamp+o.horizon*1000<?",
            (horizon, since, until),
        ).fetchall()
        observations = [unpacked(raw) for raw, in stored]
    forecast_outcomes = []
    for observation in observations:
        direction = observation.get("forecast_direction")
        if criterion == "direction" and direction in (-1, 1):
            forecast_outcomes.append(("C", "BUY" if direction == 1 else "SELL", observation["correct"] is True))
    calibration = []
    for observation in observations:
        probabilities = observation.get("calibrated_prediction") or {}
        if probabilities.get("calibration_status") != "HELD_OUT_VALIDATED":
            continue
        if all(isinstance(probabilities.get(key), (float, int)) for key in ("down", "up", "no_trade")):
            calibration.append(sum(
                (probabilities[key] - (observation["label"] == outcome)) ** 2
                for key, outcome in (("down", -1), ("no_trade", 0), ("up", 1))
            ))
    def card(name, admitted, executed_count, values):
        count = len(values)
        correct = sum(result for _, _, result in values)
        return dict(name=name, signals=admitted, executed=executed_count, evaluated=count, correct=correct,
                    incorrect=count-correct, accuracy=100 * correct / count if count >= 10 else None,
                    sides={side: {"evaluated": sum(v[1] == side for v in values),
                                  "correct": sum(v[1] == side and v[2] for v in values)} for side in ("BUY", "SELL")})
    mapped = [row for row in samples.values()]
    cards = [card("Department " + dept, sum(s["department"] == dept for s in mapped),
                  sum(s["department"] == dept and s["id"] in executed for s in mapped),
                  [row for row in outcomes if row[0] == dept]) for dept in ("A", "B")]
    cards.append(card("Department C forecasts", len(observations) if criterion == "direction" else None,
                      None, forecast_outcomes))
    cards[-1].update(calibration_samples=len(calibration),
                     brier_score=mean(calibration) if len(calibration) >= 10 else None)
    finals = [signal for signal in mapped if signal["department"] == "C"]
    cards.append(card("Final Department C signals", len(finals), sum(s["id"] in executed for s in finals),
                      [row for row in outcomes if row[0] == "C"]))
    return dict(horizon_seconds=horizon, criterion=criterion, minimum_sample=10, cards=cards,
                source="RECORDED_MT5_FORWARD_QUOTES", mapped_sample_limit=200)


def report(db, signal_store, since, until, horizon, criterion, tolerance_ms):
    by_account, by_currency, attributed, broker_deals = {}, defaultdict(list), defaultdict(list), defaultdict(dict)
    exit_evidence, owners, mt5_strategies, executed, latency = {}, {}, {}, set(), defaultdict(list)
    with db.read_connection() as connection:
        connection.execute("BEGIN")
        accounts = connection.execute(
            "SELECT id,nickname,mode,status,snapshot FROM accounts WHERE status!='CREDENTIALS_REVOKED'"
        ).fetchall()
        mt5_flags = {key: json.loads(value) for key, value in connection.execute(
            "SELECT key,value FROM settings WHERE key GLOB 'performance_mt5_history:*' OR "
            "key GLOB 'basket_demo_account:*' OR key GLOB 'basket_live_account:*' OR "
            "key IN ('basket_demo_global','basket_live_global','kill_switch')"
        ).fetchall()}
        deals = connection.execute("SELECT account_id,payload FROM deals").fetchall()
        baskets = connection.execute("SELECT id,account_id,strategy,symbol,state,payload FROM baskets").fetchall()
        commands = connection.execute(
            "SELECT e.id,e.account_id,e.action,e.state,e.payload,e.result,e.created,bc.basket_id "
            "FROM execution_commands e LEFT JOIN basket_commands bc ON bc.command_id=e.id"
        ).fetchall()
        exchange = connection.execute(
            "SELECT a.id,a.name,a.environment,a.product,a.status,s.payload,s.synced_at,a.revision,h.value "
            "FROM binance_accounts a LEFT JOIN binance_account_snapshots s ON s.account_id=a.id "
            "LEFT JOIN settings h ON h.key='performance_binance:'||a.id"
        ).fetchall()
    for aid, raw in deals:
        deal = json.loads(raw)
        if deal.get("ticket") and deal.get("position_id"):
            broker_deals[aid][deal["ticket"]] = deal
    gold = {}
    for bid, aid, strategy, symbol, state, raw in baskets:
        basket = json.loads(raw)
        for identifier in basket.get("position_ids", ()):
            owners[(aid, identifier)] = (bid, strategy, symbol)
        for deal in basket.get("broker_confirmed_deals", ()):
            if deal.get("ticket") and deal.get("position_id"):
                broker_deals[aid][deal["ticket"]] = deal
        if strategy == "DEPARTMENT_C":
            gold[bid] = dict(id=bid, account_id=aid, state=state, broker_symbol=symbol,
                             signal_id=(basket.get("signal") or {}).get("id"),
                             positions=len(basket.get("positions", ())), reason=basket.get("exit_reason"),
                             floating=basket.get("metrics", {}).get("floating_pnl"),
                             realized=basket.get("metrics", {}).get("realized_pnl"),
                             micro_closes=0, close_fills=0, close_failures=0)
    attempts = confirmed = filled = 0
    for _, aid, action, state, payload, result, created, bid in commands:
        payload, result = json.loads(payload), json.loads(result)
        stamp = int(datetime.fromisoformat(created).timestamp() * 1000)
        raw_evidence = result.get("deal_evidence") or []
        evidence = [raw_evidence] if isinstance(raw_evidence, dict) else raw_evidence
        if result.get("broker_confirmed"):
            for deal in evidence:
                if deal.get("ticket") and deal.get("position_id"):
                    broker_deals[aid][deal["ticket"]] = deal
            if action == "ENTRY" and result.get("deal"):
                key = payload.get("department_c_signal_id")
                if not key and bid in gold:
                    key = gold[bid].get("signal_id")
                if key:
                    executed.add(key)
                if result.get("position_id") and not bid:
                    mt5_strategies[(aid, result["position_id"])] = (
                        "Department C direct" if payload.get("department_c_signal_id")
                        else "MT5 Auto Bot" if payload.get("automatic") else "EA manual request"
                    )
            if action == "CLOSE" and result.get("deal") and bid:
                exit_evidence[(aid, result["deal"])] = payload.get("exit_reason", "EA_CLOSE")
        if not since <= stamp < until:
            continue
        if action == "ENTRY" and state not in ("QUEUED", "VALIDATING", "CANCELLED"):
            attempts += 1
            confirmed += bool(result.get("broker_confirmed") and (result.get("deal") or result.get("pending_order")))
            filled += bool(result.get("broker_confirmed") and result.get("deal"))
        if payload.get("exit_reason") == "MICRO_PROFIT" and bid in gold:
            gold[bid]["close_fills"] += bool(result.get("broker_confirmed") and result.get("deal"))
            gold[bid]["close_failures"] += state == "REJECTED"
        for key in ("broker_response_ms", "latency_ms", "detection_to_confirmation_ms", "detection_to_send_ms"):
            if isinstance(result.get(key), (int, float)):
                latency[f"{action.lower()}_{key}"].append(result[key])
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    periods = {"today": today, "week": today - timedelta(days=today.weekday()), "month": today.replace(day=1)}
    for aid, name, mode, status, raw in accounts:
        snapshot = json.loads(raw)
        account = snapshot.get("account") or {}
        position_snapshot = snapshot.get("positions", [])
        open_ids = {int(p.get("identifier") or p["ticket"]) for p in position_snapshot}
        groups = defaultdict(list)
        for deal in broker_deals[aid].values():
            groups[deal["position_id"]].append(deal)
        trades = []
        for identifier, rows in groups.items():
            trade = closed_position(rows)
            if trade is None or identifier in open_ids and status in CONNECTED:
                continue
            owner = owners.get((aid, identifier))
            trade.update(strategy=owner[1] if owner else mt5_strategies.get((aid, identifier), "Unattributed"),
                         symbol="XAUUSD" if owner and owner[1] == "DEPARTMENT_C" else trade["symbol"],
                         exit_reason=exit_evidence.get((aid, trade["closing_deal"]),
                                                       {4: "BROKER_STOP_LOSS", 5: "BROKER_TAKE_PROFIT"}.get(
                                                           trade["reason"], "OTHER")))
            if owner and owner[0] in gold and since <= trade["timestamp"] < until and trade["exit_reason"] == "MICRO_PROFIT":
                gold[owner[0]]["micro_closes"] += 1
            trades.append(trade)
        selected = [trade for trade in trades if since <= trade["timestamp"] < until]
        currency = account.get("currency")
        floating = [number(p.get("profit")) + number(p.get("swap")) for p in position_snapshot]
        available = status in CONNECTED and bool(snapshot.get("reconciled"))
        pcfg = mt5_flags.get(f"basket_{mode.lower()}_account:{aid}", {})
        coverages = [v for key, v in mt5_flags.items() if key.startswith(f"performance_mt5_history:{aid}:")]
        by_account[aid] = dict(id=aid, name=name, mode=mode, connected=status in CONNECTED, currency=currency,
                               floating=sum(floating, ZERO) if available else None, snapshot_at=snapshot.get("as_of"),
                               balance=account.get("balance"), equity=account.get("equity"),
                               open_positions=len(floating) if available else None,
                               coverage_since=min((v["since"] for v in coverages), default=None),
                               coverage_until=max((v["until"] for v in coverages), default=None),
                               micro_profit_enabled=pcfg.get("micro_profit_enabled", True),
                               micro_profit_min_net=pcfg.get("micro_profit_min_net", 0.01),
                               trailing_enabled=pcfg.get("trailing_enabled", False),
                               basket_entries_enabled=bool(pcfg.get("enabled")
                                   and mt5_flags.get(f"basket_{mode.lower()}_global", {}).get("enabled")
                                   and not mt5_flags.get("kill_switch")),
                               profitable_positions=sum(p > 0 for p in floating) if available else None,
                               losing_positions=sum(p < 0 for p in floating) if available else None,
                               metrics=summaries(selected), instrument=grouped_totals(selected, lambda t: t["symbol"]),
                               strategy=grouped_totals(selected, lambda t: t["strategy"]),
                               exits=grouped_totals(selected, lambda t: t["exit_reason"]),
                               periods={name: sum((t["net"] for t in trades
                                                   if t["timestamp"] >= start.timestamp() * 1000), ZERO)
                                        if trades else None for name, start in periods.items()},
                               all_history_net=sum((t["net"] for t in trades), ZERO) if trades else None,
                               history_start=min((mt5_time(row) for row in broker_deals[aid].values()), default=None))
        if currency:
            by_currency[(mode, currency)].extend(selected)
            attributed[(mode, currency)].extend(t for t in selected if t["strategy"] != "Unattributed")
    venues = []
    for aid, name, mode, product, status, raw, timestamp, revision, history in exchange:
        data = json.loads(raw) if raw else {}
        ledger = json.loads(history) if history else {}
        if ledger.get("revision") != revision:
            ledger = {}
        venues.append(dict(id=aid, name=name, mode=mode, product=product, connected=status == "CONNECTED",
                           snapshot_at=timestamp, positions=data.get("positions"), balances=data.get("balances"),
                           income=exchange_performance(ledger, since, until),
                           income_coverage={key: ledger[key] for key in ("since", "until", "complete")} if ledger else None))
    accuracy = recorded_accuracy(signal_store, since, until, horizon, executed, criterion, tolerance_ms)
    return dict(accounts=list(by_account.values()), binance=venues, accuracy=accuracy,
                totals=[dict(mode=mode, currency=currency, metrics=summaries(records),
                             ea_metrics=summaries(attributed[(mode, currency)]),
                             session=grouped_totals(records, lambda t: session_name(t["timestamp"])))
                        for (mode, currency), records in sorted(by_currency.items())],
                gold_baskets=[row for row in gold.values() if row["state"] != "CLOSED" or row["close_fills"]
                              or row["close_failures"]],
                execution=dict(entry_attempts=attempts, entry_confirmed=confirmed, entry_filled=filled,
                               latency={key: {"samples": len(values), "mean_ms": mean(values)}
                                        for key, values in sorted(latency.items())}))


def session_name(timestamp):
    hour = datetime.fromtimestamp(timestamp / 1000, timezone.utc).hour
    return "Asia 00–08 UTC" if hour < 8 else "Europe 08–16 UTC" if hour < 16 else "Americas 16–24 UTC"
