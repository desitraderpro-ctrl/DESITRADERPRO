import os
import secrets
import sqlite3

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from desitraderpro.app import create_app
from desitraderpro.db import Database
from desitraderpro.security import Vault, password_hash, verify_password


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as c:
        yield c


def sign_in(client):
    password = secrets.token_urlsafe(24)
    response = client.post("/api/v1/auth/setup", json={"password": password})
    assert response.status_code == 200
    return password


def test_unauthorized_api_and_no_default_password(client):
    assert client.get("/api/v1/accounts").status_code == 401
    assert client.get("/api/v1/auth/status").json()["setup_required"]
    assert client.post("/api/v1/auth/setup", json={"password": "short"}).status_code == 422


def test_auth_cookie_setup_once_logout(client):
    sign_in(client)
    assert client.get("/api/v1/accounts").status_code == 200
    assert (
        client.post("/api/v1/auth/setup", json={"password": secrets.token_urlsafe(24)}).status_code
        == 409
    )
    response = client.post("/api/v1/auth/logout")
    assert response.status_code == 200
    assert client.get("/api/v1/accounts").status_code == 401


def test_cross_origin_and_host_block(client):
    sign_in(client)
    assert (
        client.post(
            "/api/v1/trading/kill-switch", headers={"origin": "https://attacker.example"}
        ).status_code
        == 403
    )
    assert client.get("/api/v1/accounts", headers={"host": "attacker.example"}).status_code == 400


def test_validation_never_echoes_secret(client):
    sign_in(client)
    secret = secrets.token_urlsafe(32)
    response = client.post(
        "/api/v1/accounts", json={"password": secret, "login": {"password": secret}}
    )
    assert response.status_code == 422
    assert secret not in response.text


def test_login_rate_limit(client):
    sign_in(client)
    client.post("/api/v1/auth/logout")
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"password": "wrong"}).status_code == 429


def test_kill_persists_restart_and_always_paused(tmp_path):
    with TestClient(create_app(tmp_path, start_workers=False)) as c:
        password = sign_in(c)
        assert c.post("/api/v1/trading/kill-switch").json()["policy"] == "BLOCK_NEW_ENTRIES"
    with TestClient(create_app(tmp_path, start_workers=False)) as c:
        c.post("/api/v1/auth/login", json={"password": password})
        risk = c.get("/api/v1/risk/summary").json()
        assert risk["kill_switch"] and risk["paused"] and not risk["live_enabled"]


def test_companion_cannot_reach_operator_actions(tmp_path):
    db = Database(tmp_path / "desitraderpro.sqlite3")
    password = secrets.token_urlsafe(24)
    db.set_setting("companion_hash", password_hash(password))
    with TestClient(
        create_app(tmp_path, scope="companion", start_workers=False), base_url="https://testserver"
    ) as c:
        assert c.post("/api/v1/auth/login", json={"password": password}).status_code == 200
        assert c.post("/api/v1/auth/setup", json={"password": password}).status_code == 403
        assert c.post("/api/v1/system/backup").status_code == 403
        assert c.post("/api/v1/accounts/none/connect").status_code == 403
        assert c.post("/api/v1/trading/pause").status_code == 200
        assert c.get("/api/v1/accounts").status_code == 200


@pytest.mark.skipif(os.name != "nt", reason="Actual Windows DPAPI required")
def test_dpapi_roundtrip_no_plaintext_and_revoke(tmp_path):
    vault = Vault(tmp_path / "vault")
    password = secrets.token_urlsafe(32)
    ref = vault.put(password)
    assert password.encode() not in (tmp_path / "vault" / ref).read_bytes()
    assert vault.get(ref) == password
    vault.delete(ref)
    assert not (tmp_path / "vault" / ref).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows account wizard requires DPAPI")
def test_account_registry_and_backup_redact_credentials(client, tmp_path):
    sign_in(client)
    terminal = tmp_path / "terminal64.exe"
    terminal.write_bytes(b"TEST FIXTURE ONLY - NOT AN EXECUTABLE")
    password = secrets.token_urlsafe(32)
    body = {
        "broker": "Fixture Broker",
        "nickname": "Fixture",
        "server": "Fixture-Demo",
        "login": 123,
        "password": password,
        "terminal_path": str(terminal),
    }
    created = client.post("/api/v1/accounts", json=body)
    assert created.status_code == 201
    aid = created.json()["id"]
    assert password not in created.text and "credential_ref" not in created.text
    assert client.post("/api/v1/accounts", json=body).status_code == 409
    assert client.post(f"/api/v1/accounts/{aid}/arm-live").status_code == 403
    assert (
        client.post(f"/api/v1/accounts/{aid}/arm-demo", json={"confirmed": True}).status_code == 409
    )
    backup = client.post("/api/v1/system/backup")
    assert backup.status_code == 200 and password.encode() not in backup.content
    path = tmp_path / "restore.sqlite3"
    path.write_bytes(backup.content)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    audit = client.get("/api/v1/records/audit_logs").text
    assert password not in audit


def test_hash_and_websocket_require_auth(client):
    password = secrets.token_urlsafe(24)
    assert verify_password(password, password_hash(password))
    assert not verify_password("incorrect", password_hash(password))
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/v1/ws"):
            pass
    assert closed.value.code == 1008


def test_authenticated_websocket_and_cross_origin_rejection(client):
    sign_in(client)
    with client.websocket_connect("/api/v1/ws", headers={"origin": "http://testserver"}) as ws:
        message = ws.receive_json()
        assert message["event_type"] == "system.health"
        assert message["payload"]["paused"] is True
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/v1/ws", headers={"origin": "https://attacker.example"}):
            pass
    assert closed.value.code == 1008
