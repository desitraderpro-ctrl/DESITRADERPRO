"""Connection regressions use synthetic broker state, never a trading account."""

import importlib

from fastapi.testclient import TestClient
from test_feature_audit import setup_account

from desitraderpro.app import create_app


def test_health_reflects_current_live_worker_bridge(monkeypatch, tmp_path):
    class FakeSupervisor:
        def __init__(self, *args):
            self.workers = {}
            self.rows = [
                {"account_id": "fixture", "alive": True, "native_bridge": {"status": "CONNECTED"}}
            ]
            FakeSupervisor.instance = self

        def health(self):
            return self.rows

        def close(self):
            pass

    monkeypatch.setattr(importlib.import_module("desitraderpro.app"), "Supervisor", FakeSupervisor)
    with TestClient(create_app(tmp_path)) as client:
        setup_account(client, tmp_path)
        assert client.get("/api/v1/system/health").json()["native_bridge"] == "CONNECTED"
        FakeSupervisor.instance.rows[0]["alive"] = False
        assert client.get("/api/v1/system/health").json()["native_bridge"] == "NOT_CONNECTED"
        FakeSupervisor.instance.rows[0].update(alive=True, native_bridge={"status": "LISTENING"})
        assert client.get("/api/v1/system/health").json()["native_bridge"] == "LISTENING"


def test_default_subscription_is_persisted_and_error_is_not_market_data(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        aid = setup_account(client, tmp_path)
        app.state.on_event(
            {"account_id": aid, "kind": "subscription", "payload": {"symbols": ["EURUSD"]}}
        )
        assert client.get(f"/api/v1/accounts/{aid}/status").json()["symbols"] == ["EURUSD"]
        app.state.on_event(
            {"account_id": aid, "kind": "error", "payload": {"code": "MT5_IPC_TIMEOUT"}}
        )
        assert client.get("/api/v1/system/health").json()["last_broker_update"] is None


def test_read_only_reconnect_is_saved_and_disconnect_disables_it(monkeypatch, tmp_path):
    class FakeSupervisor:
        def __init__(self, *args):
            self.workers = {}

        def connect(self, aid):
            return "synthetic-job"

        def disconnect(self, aid):
            pass

        def close(self):
            pass

    monkeypatch.setattr(importlib.import_module("desitraderpro.app"), "Supervisor", FakeSupervisor)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        aid = setup_account(client, tmp_path)
        response = client.post(f"/api/v1/accounts/{aid}/execution/verify")
        assert response.status_code == 202 and response.json()["connection_requested"]
        assert not app.state.execution.control(aid)["authorized"]
        assert app.state.db.setting("data_auto_connect_accounts") == [aid]
        assert app.state.db.setting("paused", True) is True
        assert (
            client.post(f"/api/v1/accounts/{aid}/disconnect", json={"confirmed": True}).status_code
            == 200
        )
        assert app.state.db.setting("data_auto_connect_accounts") == []
 
