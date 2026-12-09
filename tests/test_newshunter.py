import asyncio
import json

from fastapi.testclient import TestClient

from desitraderpro.app import ROOT, create_app
from desitraderpro.newshunter import NewsHunterService, NewsHunterSettings


def test_auth_settings_validation_and_execution_unchanged(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    path = "/api/v1/institutional/newshunter"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("viewer"))
        snapshot = client.get(path).json()
        assert snapshot["status"] == "disabled"
        assert app.state.newshunter.process is None
        settings = NewsHunterSettings(**snapshot["config"]).model_dump()
        assert client.post(path + "/settings", json=settings).status_code == 403
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        before = {key: app.state.db.setting(key) for key in ("paused", "live_enabled")}
        assert (
            client.post(path + "/settings", json={**settings, "signalThreshold": 1}).status_code
            == 422
        )
        assert (
            client.post(
                path + "/settings", json=settings, headers={"Origin": "http://localhost:9999"}
            ).status_code
            == 403
        )
        assert (
            client.post(path + "/settings", json={**settings, "signalThreshold": 25}).status_code
            == 200
        )
        assert client.get(path + "/signal/ETHUSD").status_code == 400
        assert client.get(path + "/signal/BTCUSD").json()["action"] == "WAIT"
        assert client.get(path + "/export").headers["content-disposition"].startswith("attachment")
        assert {key: app.state.db.setting(key) for key in before} == before
        assert "frame-src 'none'" in client.get("/").headers["content-security-policy"]
    restored = NewsHunterService(ROOT, tmp_path / "analytics/newshunter")
    assert restored.config["signalThreshold"] == 25


def test_bridge_rejects_expired_or_unavailable_buy_without_mutating_history(tmp_path):
    service = NewsHunterService(ROOT, tmp_path)
    service.state = "running"
    service.latest = {
        "symbols": {
            "BTCUSD": {"action": "BUY", "ready": True, "signal_id": "old", "expires_at_ms": 1}
        }
    }
    service.history = [{"action": "BUY", "signal_id": "old"}]
    assert service.snapshot()["snapshot"]["symbols"]["BTCUSD"]["action"] == "WAIT"
    assert service.latest["symbols"]["BTCUSD"]["action"] == "BUY"
    assert service.snapshot()["history"][0]["action"] == "BUY"


def test_terminal_service_waits_without_independent_feed_and_preserves_legacy_history(tmp_path):
    (tmp_path / "signals-2026-11-19.ndjson").write_text(
        json.dumps(
            {
                "symbol": "BTCUSD",
                "source_symbol": "BTCUSDT",
                "action": "BUY",
                "signal_id": "stored",
                "issued_at_ms": 1,
            }
        )
        + "\n"
    )
    service = NewsHunterService(ROOT, tmp_path)
    service.start()
    try:
        assert service.state == "awaiting_terminal"
        assert service.process is None
        assert service.terminal_origin == ""
        snapshot = service.snapshot()
        assert snapshot["legacy_history"][0]["signal_id"] == "stored"
        assert snapshot["history"] == []
        assert all(s["action"] == "WAIT" for s in snapshot["snapshot"]["symbols"].values())
        assert snapshot["independent_analysis_feed"] is False
        assert snapshot["mt5_pipeline_retained"] is True
        service.settings(NewsHunterSettings(**service.config))
        assert service.process is None
    finally:
        asyncio.run(service.close())
        assert service.state == "stopped"
