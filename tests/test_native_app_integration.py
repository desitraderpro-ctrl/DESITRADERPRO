"""SIMULATED notification tests. No terminal or broker order is contacted."""
import secrets

from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.db import utc_now


def test_native_transaction_is_evidence_not_order_confirmation(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.post('/api/v1/auth/setup', json={'password': secrets.token_urlsafe(24)})
        with app.state.db.connection() as db:
            db.execute("INSERT INTO brokers VALUES('test-broker','SIMULATED')")
            db.execute("INSERT INTO credential_refs VALUES('test-ref','TEST_ONLY',?)", (utc_now(),))
            db.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) VALUES('SIMULATED','test-broker','SIMULATED',1,'SIMULATED','DEMO','DISCONNECTED','test-ref','fixture','[]','{}',?)", (utc_now(),))
        app.state.on_event({'kind': 'trade_transaction', 'account_id': 'SIMULATED',
                            'payload': {'native_kind': 'transaction', 'order': 111, 'deal': 222}})
        records = app.state.db.records('broker_responses')
        assert records[0]['state'] == 'NATIVE_TRANSACTION'
        with app.state.db.connection() as db:
            assert db.execute('SELECT count(*) FROM execution_commands').fetchone()[0] == 0
        assert client.get('/api/v1/system/health').json()['native_bridge'] == 'NOT_CONNECTED'
