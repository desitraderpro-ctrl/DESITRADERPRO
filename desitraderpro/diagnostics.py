"""Local distribution probe. Uses a temporary database; never connects a broker."""

import importlib
import json
import multiprocessing as mp
import queue
import secrets
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from pathlib import Path
from typing import Any

import uvicorn

from .app import create_app
from .worker import account_worker


def _assert_institutional_pipelines(snapshot):
    """Validate the real isolated startup schema without seeding market data."""
    if snapshot.get('architecture') == 'NINE_MAIN_STRATEGY_AGENTS':
        from .institutional.strategy_visual import STRATEGIES
        expected = {'strategy_'+name for name, _ in STRATEGIES}
        assert snapshot['analysis_only'] is True
        assert set(snapshot['instrument_pipelines']) == {'XAUUSD', 'BTCUSDT'}
        assert len(snapshot['agents']) == 9 and {a['key'] for a in snapshot['agents']} == expected
        counts = {}
        for instrument, source in {'XAUUSD': 'heatcharting', 'BTCUSDT': 'tradfye'}.items():
            p = snapshot['instrument_pipelines'][instrument]
            routed_source = source if snapshot.get('external_websites_enabled', True) else 'mt5'
            assert p['source'] == routed_source and p['instrument'] == instrument and p['timeframe'] == 'M1'
            assert p['visual']['agents'] == []
            assert len(p['agents']) == (9 if instrument == 'XAUUSD' else 0)
            assert set(p['visual']['sources']) == {source}
            assert not p['visual']['sources'][source]['connected']
            assert p['signals'] == [] and p['visual']['signals'] == []
            counts[instrument] = {'source': routed_source, 'main_strategy_agents': len(p['agents']), 'excluded_generators': 0}
        xau = snapshot['instrument_pipelines']['XAUUSD']['visual']['strategy_agents']
        assert {a['key'] for a in xau} == expected and len(xau) == 9
        assert sum(len(a['details']['specialists']) for a in xau) == 89
        assert snapshot['visual']['agents'] == [] and len(snapshot['visual']['strategy_agents']) == 9
        assert snapshot['visual']['delivery']['errors'] == 0
        if snapshot.get('external_websites_enabled') is False:
            assert snapshot['browser_data_extraction'] is False
            assert snapshot['browser_observation'] == 'DISABLED'
            assert snapshot['visual']['delivery']['status'] == 'DISABLED'
        return {'visual_agents_initialized': 0, 'numerical_agents_initialized': 0,
                'main_strategy_agents_initialized': 9, 'specialist_subagents_initialized': 89,
                'excluded_strategy_generators': 0, 'instrument_pipelines': counts,
                'strict_source_routing_validated': True}
    expected_sources = {"BTCUSDT": "tradfye", "XAUUSD": "heatcharting"}
    numerical_agents = {"capture", "footprint", "delta", "absorption", "dom", "profile",
                        "structure", "validation", "filtering", "decision", "exhaustion_momentum"}
    visual_analysts = {"visual_structure", "visual_liquidity", "visual_orderflow", "visual_momentum",
                       "visual_volatility", "visual_trap", "visual_multitimeframe", "visual_risk", "visual_consensus"}
    assert snapshot["analysis_only"] is True
    pipelines = snapshot["instrument_pipelines"]
    assert set(pipelines) == set(expected_sources)
    counts = {}
    for instrument, source in expected_sources.items():
        pipeline = pipelines[instrument]
        assert pipeline["instrument"] == pipeline["config"]["primary_instrument"] == instrument
        assert pipeline["source"] == source
        assert pipeline["timeframe"] == pipeline["config"]["primary_timeframe"] == "M1"
        assert pipeline["config"]["require_verified_data"] is True
        assert len(pipeline["agents"]) == 11
        assert {agent["id"] for agent in pipeline["agents"]} == numerical_agents
        assert all(agent["instrument"] == instrument for agent in pipeline["agents"])
        assert {row["source"] for row in pipeline["sources"]} == {source}
        assert pipeline["signals"] == []
        visual = pipeline["visual"]
        assert len(visual["agents"]) == 10
        assert {agent["key"] for agent in visual["agents"]} == visual_analysts | {source + "_visual"}
        assert set(visual["sources"]) == {source}
        assert visual["config"]["enabled"] is True
        assert visual["signals"] == [] and visual["observations"] == []
        source_state = visual["sources"][source]
        assert not source_state["connected"]
        assert all(not source_state["capabilities"][name]["available"] for name in
                   ("numerical_feed", "verified_trades", "verified_book"))
        counts[instrument] = {"source": source, "numerical_agents": 11, "visual_agents": 10}
    visual = snapshot["visual"]
    assert len(visual["agents"]) == 20
    assert set(visual["sources"]) == set(expected_sources.values())
    assert visual["delivery"]["errors"] == 0 and visual["delivery"]["error_code"] is None
    assert visual["signals"] == [] and visual["observations"] == []
    assert all(not row["connected"] for row in visual["sources"].values())
    return {"visual_agents_initialized": 20, "numerical_agents_initialized": 22,
            "instrument_pipelines": counts, "strict_source_routing_validated": True}


def _worker_probe(destination):
    try:
        versions = {}
        for name in ("numpy", "MetaTrader5", "websockets"):
            module = importlib.import_module(name)
            versions[name] = module.__version__
        with tempfile.TemporaryDirectory(prefix="dtp-worker-probe-") as temporary:
            events: queue.Queue[dict] = queue.Queue()
            account_worker(
                {"id": "diagnostic-fixture", "terminal_path": str(Path(temporary) / "absent")},
                temporary,
                events,
                queue.Queue(),
                threading.Event(),
            )
            received = list(events.queue)
            assert any(e["payload"].get("code") == "WORKER_FAILED" for e in received)
            assert received[-1]["payload"] == {"status": "DISCONNECTED"}
        destination.put({"ok": True, "versions": versions, "worker_failure_handled": True})
    except Exception as exc:
        destination.put({"ok": False, "error_type": type(exc).__name__})


def _websocket_probe():
    from websockets.sync.client import connect
    from websockets.typing import Origin

    with tempfile.TemporaryDirectory(prefix="dtp-websocket-probe-") as temporary:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(16)
            port = listener.getsockname()[1]
            server = uvicorn.Server(
                uvicorn.Config(
                    create_app(Path(temporary), start_workers=False),
                    access_log=False,
                    proxy_headers=False,
                    log_config=None,
                )
            )
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [listener]}, daemon=True
            )
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not server.started:
                    raise RuntimeError("Probe server did not start")
                origin = f"http://127.0.0.1:{port}"
                request = urllib.request.Request(
                    origin + "/api/v1/auth/setup",
                    data=json.dumps({"password": secrets.token_urlsafe(24)}).encode(),
                    headers={"Content-Type": "application/json", "Origin": origin},
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                request = urllib.request.Request(
                    origin + "/api/v1/institutional/snapshot", headers={"Cookie": cookie}
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    institutional = json.load(response)
                initialized = _assert_institutional_pipelines(institutional)
                with connect(
                    f"ws://127.0.0.1:{port}/api/v1/institutional/stream",
                    origin=Origin(origin),
                    additional_headers={"Cookie": cookie},
                    open_timeout=10,
                    close_timeout=3,
                    proxy=None,
                ) as institutional_stream:
                    streamed = json.loads(institutional_stream.recv(timeout=5))
                    assert _assert_institutional_pipelines(streamed) == initialized
                with connect(
                    f"ws://127.0.0.1:{port}/api/v1/ws",
                    origin=Origin(origin),
                    additional_headers={"Cookie": cookie},
                    open_timeout=10,
                    close_timeout=3,
                    proxy=None,
                ) as websocket:
                    received = json.loads(websocket.recv(timeout=5))
                    assert received["event_type"] == "system.health"
                    assert received["payload"]["paused"] is True
                return {**initialized,
                        "authenticated_snapshot_and_institutional_stream": True,
                        "unavailable_sources_not_reported_connected": True,
                        "no_market_observations_or_signals_seeded": True}
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("Probe server did not stop")


def run(report_path):
    report: dict[str, Any] = {
        "product": "DESITRADERPRO EA", "frozen": bool(getattr(sys, "frozen", False))
    }
    try:
        for name in ("PySide6.QtCore", "PySide6.QtWidgets", "PySide6.QtWebEngineWidgets"):
            importlib.import_module(name)
        report["qt_imports"] = True
        context = mp.get_context("spawn")
        destination = context.Queue(maxsize=1)
        process = context.Process(target=_worker_probe, args=(destination,), daemon=True)
        process.start()
        try:
            report["spawned_worker"] = destination.get(timeout=45)
        finally:
            process.join(timeout=5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=3)
        assert process.exitcode == 0 and report["spawned_worker"]["ok"]
        report["institutional_visual_runtime"] = _websocket_probe()
        report["authenticated_websocket"] = True
        from .terminal_scalping import TerminalScalpingService
        with tempfile.TemporaryDirectory(prefix='terminal-nine-self-check-') as directory:
            scalping = TerminalScalpingService(Path(directory))
            markets = {symbol: {'main_agents':len(engine.strategies.agents),
                'specialists':sum(len(agent.specialists) for agent in engine.strategies.agents),
                'initial_action':engine.latest['action']} for symbol, engine in scalping.engines.items()}
            assert set(markets)=={'XAUUSD','BTCUSD'}
            assert all(row['main_agents']==9 and row['specialists']==89 and row['initial_action']=='WAIT' for row in markets.values())
            report['terminal_nine_agent_scalping_runtime'] = {'markets':markets,
                'independent_strategy_instances':scalping.engines['XAUUSD'].strategies is not scalping.engines['BTCUSD'].strategies,
                'mt5_inputs_used':False,'news_hunter_weighted_signals_used':False,
                'initial_history_empty':not scalping.history,'mode':scalping.config.mode}
        import io

        import pandas as pd
        import pyarrow

        from .orderflow.binance import DepthBook
        probe = DepthBook('0.01')
        assert not probe.valid and probe.levels() == []
        buffer = io.BytesIO()
        pd.DataFrame([{'source': 'ISOLATED_SELF_CHECK_TEST_DATA', 'value': 1}]).to_parquet(buffer, engine='pyarrow')
        buffer.seek(0)
        assert pd.read_parquet(buffer).iloc[0]['source'] == 'ISOLATED_SELF_CHECK_TEST_DATA'
        report["orderflow_imports_and_parquet_roundtrip"] = True
        report["history_versions"] = {"pandas": pd.__version__, "pyarrow": pyarrow.__version__}
        import lightgbm
        import numpy as np
        import scipy

        from .department_c.config import AGENTS, SUBAGENTS
        from .department_c.model import MovementModel
        with tempfile.TemporaryDirectory(prefix="department-c-self-check-") as temporary:
            movement_model = MovementModel(Path(temporary))
            assert not movement_model.models and movement_model.status == "MODEL NOT TRAINED"
            assert len(AGENTS) == 12 and len(SUBAGENTS) == 18
            # Tiny native dependency probe only. This fixture is never published
            # as a signal, saved as a live model, or connected to a broker.
            x = np.array([[float(i), float(i % 3)] for i in range(12)])
            estimator = lightgbm.train({"objective": "multiclass", "num_class": 3,
                "num_threads": 1, "min_data_in_leaf": 1, "verbosity": -1},
                lightgbm.Dataset(x, label=np.array([i % 3 for i in range(12)])), num_boost_round=2)
            assert np.asarray(estimator.predict(x, num_threads=1)).shape == (12, 3)
            report["department_c"] = {"agents": 12, "subagents": 18,
                "initial_model_status": movement_model.status, "execution_eligible": False,
                "lightgbm": lightgbm.__version__, "scipy": scipy.__version__,
                "native_model_dependency_probe": True, "probe_data": "ISOLATED_FIXTURE_ONLY"}
        report["ok"] = True
    except Exception as exc:
        report.update(ok=False, error_type=type(exc).__name__)
        report["failure_frames"] = [
            {"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
            for frame in traceback.extract_tb(exc.__traceback__)
        ]
        if isinstance(exc, OSError):
            report["os_error"] = {"errno": exc.errno, "filename": exc.filename}
    Path(report_path).write_text(json.dumps(report, indent=2), encoding="utf8")
    return 0 if report["ok"] else 1
