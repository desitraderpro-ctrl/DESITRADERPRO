"""Twelve deterministic intelligence agents and one signal-only master controller."""
import copy
import time
from math import sqrt
from statistics import mean
from uuid import uuid4

from .adapters import number
from .config import AGENTS, SUBAGENTS
from .features import clip, sign
from .model import cost_signature

CONTROLLER = "MASTER_XAUUSD_DECISION_CONTROLLER"
SIGNAL_POLICY = "INDEPENDENT_A_B_STREAMS_NO_SCORE_GATE"
A_CLUSTERS = {"strategy_smc": "structure", "strategy_liquidity_sweep": "liquidity",
    "strategy_ema_momentum": "momentum", "strategy_vwap_ema": "momentum",
    "strategy_rsi_bollinger": "momentum", "strategy_breakout_momentum": "breakout",
    "strategy_asian_london": "session", "strategy_fibonacci_fvg": "structure",
    "strategy_ai_adaptive": "consensus"}


def a_evidence(source, now, config):
    a = source["department_a"]
    original = a["original"]
    captured = original.get("provenance", {}).get("captured_at_ms", 0)
    available = (a["status"] == "running" and original.get("ready")
        and 0 <= now-captured <= config.max_feed_age_ms
        and original.get("provenance", {}).get("source_symbol") == "XAUUSDT"
        and len(a["normalized_agents"]) == 9)
    clusters: dict[str, list[float]] = {}
    measured = a.get("measured_reliability", {})
    for row in a["normalized_agents"]:
        direction = 1 if row["direction"] == "BUY" else -1 if row["direction"] == "SELL" else 0
        strength = number(row.get("evidence_score"))
        if strength is None:
            strength = 0
        cluster = A_CLUSTERS.get(row["strategy"], row["strategy"])
        # Adaptive consensus aggregates the other strategies; it is displayed and
        # audited but does not add a second vote for the same underlying evidence.
        if cluster != "consensus":
            observed = measured.get(row["strategy"], {})
            multiplier = observed["directional_accuracy"] if observed.get("samples", 0) >= 20 else 1.
            clusters.setdefault(cluster, []).append(direction*clip(strength/100)*multiplier)
    values = [mean(rows) for rows in clusters.values()]
    score = mean(values) if available and values else 0
    return {"available": bool(available), "direction": sign(score), "score": score,
        "clusters": {key: mean(rows) for key, rows in clusters.items()},
        "agents_observed": len(a["normalized_agents"]),
        "historical_reliability": measured or None,
        "reliability_status": "OBSERVED_MT5_FORWARD_DIRECTIONAL_OUTCOMES" if measured else "FORWARD_OUTCOMES_REQUIRED"}


def mt5_direction(momentum, structure, candle, setups, impulse):
    """Choose the candidate side from actual XAUUSD findings only."""
    setup = max(setups, key=abs, default=0)
    return sign(.3*momentum+.2*structure+.2*candle+.2*setup+.1*clip(impulse))


def independent_weights(configured):
    """Keep saved relative weights, with A/B limited to a 10-point support bonus."""
    core = ("technical", "price_action", "prediction", "quality_regime")
    advisory = ("department_a", "department_b")
    core_total = sum(configured[k] for k in core)
    advisory_total = sum(configured[k] for k in advisory)
    budget = 10. if advisory_total else 0.
    return {**{k: configured[k]*(100-budget)/core_total for k in core},
            **{k: configured[k]*budget/advisory_total if advisory_total else 0. for k in advisory}}


class MasterDecisionController:
    def __init__(self):
        self.candidate = None
        self.candidate_at = self.last_issued = 0
        self.latest = {}
        self.issued = set()
        self.active_signal = None

    def evaluate(self, buffer, inputs, settings, model, now=None):
        started = time.perf_counter()
        now = now if now is not None else int(time.time()*1000)
        tick = dict(buffer.ticks[-1]) if buffer.ticks else {}
        technical = buffer.technical()
        synchronization = buffer.synchronize(inputs["binance"], settings, now)
        m1, m5, m15 = (technical.get("timeframes", {}).get(tf, {}) for tf in ("M1", "M5", "M15"))
        atr = m1.get("atr", 0)
        a = a_evidence(inputs, now, settings)
        original_b = inputs["department_b"]["original"]
        b_captured = original_b.get("provenance", {}).get("captured_at_ms", 0)
        b_available = (inputs["department_b"]["status"] == "running"
            and original_b.get("ready") and 0 <= now-b_captured <= settings.max_feed_age_ms)
        b_score = clip((number(original_b.get("score")) or 0)/100) if b_available else 0
        b_direction = sign(b_score)
        momentum = m1.get("momentum", 0)
        structure = m1.get("structure", 0) or m1.get("bos", 0)
        sweep, breakout = m1.get("sweep", 0), m1.get("breakout", 0)
        candle = m1.get("body_ratio", 0)
        liquidity = sweep
        reversal = (sweep if abs(candle) >= .25 else 0)
        body_range = m1.get("range", 0)
        if not reversal and body_range and m1.get("momentum_divergence"):
            if m1.get("lower_wick", 0)/body_range > .5:
                reversal = 1
            elif m1.get("upper_wick", 0)/body_range > .5:
                reversal = -1
        regime = "UNAVAILABLE"
        if technical.get("available"):
            regime = "STRONG_BULLISH" if momentum > .5 else "STRONG_BEARISH" if momentum < -.5 else "SIDEWAYS"
            if m1.get("range_expansion", 0) > 2:
                regime = "VOLATILITY_EXPANSION"
            elif m1.get("range_expansion", 1) < .5:
                regime = "VOLATILITY_CONTRACTION"
            if breakout:
                regime = "BREAKOUT_ENVIRONMENT"
            elif reversal:
                regime = "REVERSAL_ENVIRONMENT"
            if technical.get("jump", 0) > 2*atr:
                regime = "UNSTABLE_MARKET"
        impulse = (technical.get("change_5s") or 0)/max(atr, settings.min_movement_price)
        direction = mt5_direction(momentum, structure, candle, (sweep, breakout, reversal), impulse)
        velocity = (technical.get("change_15s") or 0)/15
        if synchronization.get("available") and synchronization.get("mapping_beta") is not None:
            mapped_velocity = synchronization.get("binance_return", 0)*synchronization["mapping_beta"]*tick["price"]/max(synchronization.get("span_seconds", 1), 1)
            velocity = .8*velocity+.2*mapped_velocity
        forecasts = {}
        variation = buffer.movement_variation(settings.rolling_seconds, settings.outcome_tolerance_ms)
        for horizon in (15, 30, 60):
            movement = clip(velocity*horizon, max(atr*2, settings.min_movement_price))
            allowance = variation["price_variation_per_sqrt_second"]*sqrt(horizon) if variation.get("available") else None
            forecasts[str(horizon)] = {"horizon_seconds": horizon,
                "direction": "UP" if movement > settings.min_movement_price else (
                    "DOWN" if movement < -settings.min_movement_price else "NO_TRADE"),
                "estimated_movement": movement, "method": "RULE_BASED_MT5_RETURN_ESTIMATE",
                "favorable_variation_estimate": max(0., direction*movement+allowance) if allowance is not None else None,
                "adverse_variation_estimate": max(0., allowance-direction*movement) if allowance is not None else None,
                "risk_estimate_method": variation.get("method"), "risk_observations": variation.get("samples", 0),
                "probabilities": None, "model_status": "MODEL NOT TRAINED"}
        vector = [momentum, structure, candle, sweep, breakout, m5.get("momentum", 0),
            m15.get("momentum", 0), synchronization.get("mt5_return", 0),
            synchronization.get("binance_return", 0), synchronization.get("correlation") or 0,
            synchronization.get("basis_z", 0), a["score"], b_score,
            atr/tick["price"] if tick else 0, (tick.get("spread") or 0)/atr if atr else 0]
        for horizon in (15, 30, 60):
            calibrated = model.predict(tick.get("account_id", ""), vector, horizon, cost_signature(settings)) if (
                technical.get("available") and synchronization.get("available")
                and tick.get("quote_valid")
                and settings.commission_price is not None and settings.slippage_price is not None
            ) else None
            if calibrated:
                forecast = forecasts[str(horizon)]
                forecast.update(probabilities=calibrated, model_status="CALIBRATED",
                    method=calibrated["backend"], direction=max(
                        (("UP", calibrated["up"]), ("DOWN", calibrated["down"]),
                         ("NO_TRADE", calibrated["no_trade"])), key=lambda x: x[1])[0])
        costs_known = settings.commission_price is not None and settings.slippage_price is not None
        cost = (tick.get("spread") or 0)+(settings.commission_price or 0)+(settings.slippage_price or 0)
        movement = direction*forecasts["30"]["estimated_movement"]
        prediction_strength = clip(movement/max(atr, settings.min_movement_price)) if technical.get("change_15s") is not None else 0
        quality = bool(synchronization.get("available") and technical.get("available"))
        raw_sub = {
            "timestamps": (synchronization, 0, synchronization.get("available", False)),
            "relative_returns": (synchronization.get("relative_movement"), sign(synchronization.get("mt5_return", 0)), synchronization.get("available", False)),
            "feed_health": ({"mt5_age_ms": now-tick.get("timestamp_ms", 0), "binance_age_ms": synchronization.get("binance_age_ms")}, 0, quality),
            "trend": ({tf: v.get("momentum") for tf, v in technical.get("timeframes", {}).items()}, sign(momentum), technical.get("available", False)),
            "range": ({"support": m1.get("support"), "resistance": m1.get("resistance")}, 0, technical.get("available", False)),
            "transition": (regime, sign(breakout or reversal), technical.get("available", False)),
            "atr": (atr if atr else None, 0, atr > 0),
            "acceleration": ({"five_second_change": technical.get("change_5s"), "fifteen_second_change": technical.get("change_15s")}, sign(velocity), technical.get("change_15s") is not None),
            "abnormal": ({"jump": technical.get("jump"), "range_expansion": m1.get("range_expansion")}, 0, atr > 0),
            "swing_structure": ({k: m1.get(k) for k in ("structure", "bos", "choch", "support", "resistance")}, sign(structure), technical.get("available", False)),
            "momentum_composite": ({k: m1.get(k) for k in ("ema8", "ema21", "ema_slope", "rsi", "vwap", "vwap_classification", "momentum_divergence")}, sign(momentum), technical.get("available", False)),
            "sweep_reclaim": ({"sweep": sweep, "equal_highs": m1.get("equal_highs"), "equal_lows": m1.get("equal_lows"), "department_b": inputs["department_b"]["features"].get("market_structure")}, sign(liquidity), technical.get("available", False)),
            "breakout_retest": ({"breakout": breakout, "strong_body": abs(candle) > .5, "retest": m1.get("retest"), "failed_breakout": m1.get("failed_breakout")}, sign(breakout), technical.get("available", False)),
            "exhaustion_reversal": ({"reversal": reversal, "absorption": inputs["department_b"]["features"].get("absorption"), "exhaustion": inputs["department_b"]["features"].get("exhaustion")}, sign(reversal), technical.get("available", False)),
            "candle_acceptance": ({k: m1.get(k) for k in ("body_ratio", "upper_wick", "lower_wick", "consecutive_direction", "partial_bar", "price_acceptance", "micro_pullback")}, sign(candle), technical.get("available", False)),
            "evidence_fusion": {"value": {"department_a": a, "department_b_score": b_score,
                    "opposition": bool(a["direction"] and b_direction and a["direction"] != b_direction),
                    "role": "ADVISORY_ONLY", "agreement_required": False,
                    "price_synchronization_only": True},
                "direction": sign(a["score"]+b_score), "available": a["available"] or b_available},
            "forward_outcomes": (forecasts, sign(velocity), technical.get("change_15s") is not None),
            "cost_validity": ({"spread": tick.get("spread"), "commission_assumption": settings.commission_price,
                    "slippage_assumption": settings.slippage_price, "total_cost": cost if costs_known else None},
                0, costs_known and tick.get("quote_valid", False)),
        }
        subagents = []
        for key, parent, label in SUBAGENTS:
            raw = raw_sub[key]
            value, interpretation, available = (raw["value"], raw["direction"], raw["available"]) if isinstance(raw, dict) else raw
            enabled = settings.subagent_enabled[key]
            subagents.append({"key": key, "parent": parent, "name": label,
                "value": value, "direction": interpretation, "timestamp_ms": now,
                "available": bool(available and enabled), "reliability": None,
                "reliability_status": "NOT_EMPIRICALLY_ESTIMATED", "enabled": enabled,
                "validation": "PASSED" if available and enabled else "UNAVAILABLE" if enabled else "DISABLED"})
        findings = {"synchronization": 0, "regime": momentum, "volatility": sign(velocity),
            "structure": structure, "momentum": momentum, "liquidity": liquidity,
            "breakout": breakout, "reversal": reversal, "candle": candle,
            "fusion": a["score"]+b_score, "prediction": sign(velocity), "validation": direction}
        agents = []
        for key, label in AGENTS:
            agent_started = time.perf_counter()
            children = [s for s in subagents if s["parent"] == key]
            available = all(s["available"] for s in children)
            finding = clip(findings[key]) if available else 0
            agents.append({"key": key, "name": label, "direction": sign(finding),
                "interpretation": "BULLISH" if finding > 0 else "BEARISH" if finding < 0 else "NEUTRAL",
                "evidence_score": abs(finding)*100, "confidence_probability": None,
                "available": available, "status": "READY" if available else "UNAVAILABLE",
                "timestamp_ms": now, "subagents": [s["key"] for s in children],
                "findings": {s["key"]: s["value"] for s in children}, "contribution": 0,
                "processing_ms": (time.perf_counter()-agent_started)*1000,
                "processing_mode": "SHARED_FEATURES_WITH_MEASURED_PARENT_AGGREGATION"})
        permitted = {row["key"]: findings[row["key"]] if row["available"] else 0 for row in agents}
        availability = {row["key"]: row["available"] for row in agents}
        direction = mt5_direction(permitted["momentum"], permitted["structure"], permitted["candle"],
            (permitted["liquidity"], permitted["breakout"], permitted["reversal"]),
            impulse if availability["volatility"] else 0)
        movement = direction*forecasts["30"]["estimated_movement"]
        prediction_strength = clip(movement/max(atr, settings.min_movement_price)) if technical.get("change_15s") is not None else 0
        for forecast in forecasts.values():
            if variation.get("available"):
                allowance = variation["price_variation_per_sqrt_second"]*sqrt(forecast["horizon_seconds"])
                forecast.update(favorable_variation_estimate=max(0., direction*forecast["estimated_movement"]+allowance),
                    adverse_variation_estimate=max(0., allowance-direction*forecast["estimated_movement"]))
        strength = {"department_a": max(0, direction*a["score"]) if availability["fusion"] else 0,
            "department_b": max(0, direction*b_score) if availability["fusion"] else 0,
            "technical": max(max(0, direction*permitted[k]) for k in ("structure", "momentum")),
            "price_action": max(max(0, direction*permitted[k]) for k in ("liquidity", "breakout", "reversal", "candle")),
            "prediction": max(0, prediction_strength) if permitted["prediction"] else 0,
            "quality_regime": 1. if quality and availability["synchronization"] and availability["regime"] and regime != "UNSTABLE_MARKET" else 0.}
        effective_weights = independent_weights(settings.weights)
        components = {k: {"weight": weight, "configured_weight": settings.weights[k], "evidence_fraction": strength[k],
                           "points": strength[k]*weight} for k, weight in effective_weights.items()}
        score = sum(v["points"] for v in components.values())
        local_score = sum(components[k]["points"] for k in ("technical", "price_action", "prediction", "quality_regime"))
        gates = []
        def reject(condition, reason):
            if condition:
                gates.append(reason)
        reject(not settings.enabled, "Department C is disabled")
        reject(not tick or not -settings.max_clock_lead_ms <= now-tick.get("timestamp_ms", 0) <= settings.max_feed_age_ms, "Stale or unavailable MT5 quote")
        reject(not tick.get("quote_valid") or tick.get("spread") is None, "Actual MT5 bid/ask and spread are unavailable or invalid")
        reject(tick.get("spread", 0) is not None and tick.get("spread", 0) > settings.max_spread_price, "MT5 spread exceeds the configured limit")
        reject(not technical.get("available"), "Insufficient actual MT5 M1 bars")
        reject(0 < now-buffer.last_regression_at_ms < settings.min_sync_span_seconds*1000,
               "Recent MT5 timestamp regression; rebuilding trustworthy coverage")
        reject(regime == "UNSTABLE_MARKET", "Abnormal XAUUSD price displacement")
        entry = tick.get("ask") if direction > 0 else tick.get("bid") if direction < 0 else None
        stop = m1.get("stop_low")-.1*atr if direction > 0 and atr else (m1.get("stop_high", 0)+.1*atr if direction < 0 and atr else None)
        distance = direction*(entry-stop) if entry and stop else 0
        reference_valid = distance > 0 and atr > 0 and distance <= settings.max_stop_atr*atr
        targets = [entry+direction*distance*rr for rr in (.8, 1.3, 2.)] if reference_valid else []
        reject(not reference_valid, "MT5 structural stop / target references are invalid or too distant")
        reject(not variation.get("available"), "Continuous collected MT5 observations are insufficient for adverse-movement validation")
        adverse = forecasts["30"]["adverse_variation_estimate"]
        reject(adverse is not None and reference_valid and adverse > distance*settings.max_adverse_stop_ratio,
               "Observed-variation adverse-movement estimate exceeds the structural stop allowance")
        reject(movement < max(settings.min_movement_price, cost*settings.min_movement_cost_ratio), "Estimated XAUUSD movement does not cover the configured costs")
        reject(forecasts["30"]["probabilities"] is not None and forecasts["30"]["direction"] != (
            "UP" if direction > 0 else "DOWN"), "Calibrated movement predictor opposes the proposed direction")
        elapsed = (time.perf_counter()-started)*1000
        reject(elapsed > settings.processing_deadline_ms, "Master processing deadline exceeded")
        category = "VALID" if not gates and direction else "REJECT"
        action = "BUY" if direction > 0 else "SELL" if direction < 0 else "WAIT"
        pattern = "sweep_reversal" if sweep and reversal else "liquidity_sweep" if sweep else (
            "breakout_retest" if m1.get("retest") else "breakout" if breakout else
            "micro_pullback" if m1.get("micro_pullback") else "continuation")
        setup_key = (tick.get("account_id"), tick.get("session_id"),
                     m1.get("observed_bar_time"), direction, pattern)
        published = False
        publication_notes = []
        hard_gates = bool(gates)
        early = f"EARLY {action} WATCH" if not gates and category == "WATCH" and direction else None
        decision = "WAIT" if gates else f"{category} {action}" if category in ("PREMIUM", "VALID") and direction else "REJECT" if category == "REJECT" else "WAIT"
        if decision.startswith(("PREMIUM", "VALID")):
            candidate = setup_key
            if self.candidate != candidate:
                self.candidate, self.candidate_at = candidate, now
            if setup_key in self.issued:
                decision = "WAIT"
                publication_notes.append("This observed M1 setup has already been published")
            elif now-self.last_issued < settings.cooldown_ms:
                decision = "WAIT"
                publication_notes.append("Master signal cooldown is active")
            else:
                self.last_issued = now
                self.issued.add(setup_key)
                published = True
                if len(self.issued) > 2000:
                    self.issued = {setup_key}
        else:
            self.candidate = None
        contributions = {"fusion": components["department_a"]["points"]+components["department_b"]["points"],
            "prediction": components["prediction"]["points"],
            "synchronization": components["quality_regime"]["points"]/2,
            "regime": components["quality_regime"]["points"]/2}
        for component, keys in (("technical", ("structure", "momentum")),
                                ("price_action", ("liquidity", "breakout", "reversal", "candle"))):
            winner = max(keys, key=lambda key: max(0, direction*permitted[key]))
            contributions[winner] = components[component]["points"]
        for row in agents:
            row["contribution"] = contributions.get(row["key"], 0)
            if row["key"] == "validation":
                row["findings"]["master_gates"] = list(gates)
                row["status"] = "PASSED" if not gates else "REJECTED"
                row["direction"] = direction if not gates else 0
        result = {"id": str(uuid4()), "controller": CONTROLLER, "symbol": "XAUUSD", "timeframe": "M1",
            "timestamp_ms": now, "expires_at_ms": now+settings.signal_ttl_seconds*1000,
            "decision": decision, "early_signal": early, "category": category,
            "score": round(score, 3), "score_kind": "EVIDENCE_SCORE_NOT_WIN_PROBABILITY",
            "local_mt5_score": round(local_score, 3), "signal_policy": SIGNAL_POLICY,
            "score_gate_used":False, "external_quote_required":False, "higher_timeframe_confirmation_required":False,
            "decision_source": "INDEPENDENT_MT5_XAUUSD_ANALYSIS", "synchronization_scope": "PRICES_AND_RELATIVE_RETURNS_ONLY",
            "upstream_signal_agreement_required": False,
            "direction": direction, "regime": regime, "mt5": tick, "synchronization": synchronization,
            "department_a": a, "department_b": {"available": bool(b_available), "direction": b_direction, "score": b_score},
            "agents": agents, "subagents": subagents, "score_components": components,
            "technical": technical, "forecasts": forecasts, "model_features": vector,
            "model_status": model.status, "training_eligible": quality and costs_known,
            "forward_feature_eligible": quality,
            "references": {"entry": entry, "stop": stop if reference_valid else None, "targets": targets,
                "source": "ACTUAL_MT5_XAUUSD", "indicative": tick.get("indicative", True),
                "reference_only": True, "total_cost": cost if costs_known else None,
                "commission_and_slippage": "CONFIGURED_ASSUMPTIONS"},
            "gates": gates, "reason": " · ".join(gates) if gates else "Evidence passed master validation" if decision.startswith(("PREMIUM", "VALID")) else "Scanning for sufficient independent evidence",
            "processing_ms": elapsed, "execution_eligible": False, "automatic_execution": False}
        result.update(published=published, setup_key=list(setup_key))
        if published:
            self.active_signal = {"id": result["id"], "decision": decision, "score": result["score"],
                "direction": direction, "issued_at_ms": now, "expires_at_ms": result["expires_at_ms"],
                "references": copy.deepcopy(result["references"])}
        active = self.active_signal
        if active and (hard_gates or category not in ("PREMIUM", "VALID") or
            direction != active["direction"] or now >= active["expires_at_ms"] or
            (direction > 0 and (tick["price"] <= active["references"]["stop"] or tick["price"] >= active["references"]["targets"][-1])) or
            (direction < 0 and (tick["price"] >= active["references"]["stop"] or tick["price"] <= active["references"]["targets"][-1]))):
            self.active_signal = None
        result["active_signal"] = copy.deepcopy(self.active_signal)
        result["publication_notes"] = publication_notes
        if not gates and publication_notes:
            result["reason"] = "Existing validated signal remains active until expiration or invalidation" if self.active_signal else " · ".join(publication_notes)
        result["cost_signature"] = cost_signature(settings)
        result["upstream_a_directions"] = {row["strategy"]: 1 if row["direction"] == "BUY" else -1
            for row in inputs["department_a"]["normalized_agents"]
            if a["available"] and row["direction"] in ("BUY", "SELL")}
        result["agent_directions"] = {row["key"]: row["direction"] for row in agents if row["available"]}
        self.latest = result
        return result
