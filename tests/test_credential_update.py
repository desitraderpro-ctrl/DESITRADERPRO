from fastapi.testclient import TestClient
from test_feature_audit import setup_account

from desitraderpro.app import create_app


def test_broker_password_replacement_is_encrypted_and_redacted(tmp_path):
    from desitraderpro.security import Vault

    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        aid = setup_account(client, tmp_path)
        with app.state.db.connection() as c:
            old = c.execute("SELECT credential_ref FROM accounts WHERE id=?", (aid,)).fetchone()[0]
        secret = "synthetic-new-broker-password"
        response = client.put(f"/api/v1/accounts/{aid}/credentials", json={"password": secret})
        assert response.status_code == 200 and response.json()["execution_enabled"] is False
        assert secret not in response.text
        with app.state.db.connection() as c:
            new = c.execute("SELECT credential_ref FROM accounts WHERE id=?", (aid,)).fetchone()[0]
        assert old != new
        assert not (tmp_path / "vault" / old).exists()
        assert Vault(tmp_path / "vault").get(new) == secret
        assert secret not in str(app.state.db.records("audit_logs"))
        assert secret not in str(app.state.db.accounts())
        assert (
            client.put(f"/api/v1/accounts/{aid}/credentials", json={"password": ""}).status_code
            == 422
        )
        assert Vault(tmp_path / "vault").get(new) == secret
        client.post("/api/v1/auth/logout")
        assert (
            client.put(f"/api/v1/accounts/{aid}/credentials", json={"password": secret}).status_code
            == 401
        )
