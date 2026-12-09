"""Regression and uncovered API contracts from the owner's full feature audit.

All accounts, passwords, terminal files and broker events here are synthetic.
Passing these tests does not establish a real broker connection or execution.
"""
import importlib
import json
import queue
import secrets
import threading
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.worker import account_worker

app_module = importlib.import_module("desitraderpro.app")


def setup_account(client, tmp_path):
    password = secrets.token_urlsafe(24)
    assert client.post('/api/v1/auth/setup', json={'password': password}).status_code == 200
    terminal = tmp_path / 'terminal64.exe'
    terminal.write_bytes(b'QA FIXTURE ONLY - NOT EXECUTABLE')
    response = client.post('/api/v1/accounts', json={
        'broker': 'QA FIXTURE', 'nickname': 'QA fixture account', 'login': 123,
        'server': 'QA-Offline', 'password': secrets.token_urlsafe(24),
        'terminal_path': str(terminal),
    })
    assert response.status_code == 201
    return response.json()['id']


def test_restore_removed_mt5_account_without_duplicating_history(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        aid = setup_account(client, tmp_path)
        db = app.state.db
        db.add('orders', {'fixture': True}, account_id=aid)
        db.set_setting('mt5_terminal_connections', {aid: {'terminal_path': 'old'}, 'other': {}})
        db.set_setting('data_auto_connect_accounts', [aid, 'other'])
        db.set_setting('department_c_auto_account', aid)
        db.set_setting(f'basket_demo_account:{aid}', {'enabled': True})
        assert client.delete(f'/api/v1/accounts/{aid}/credentials').status_code == 200
        assert client.delete(f'/api/v1/accounts/{aid}/credentials').status_code == 200
        assert client.post(f'/api/v1/accounts/{aid}/connect').status_code == 409
        assert db.setting('mt5_terminal_connections') == {'other': {}}
        assert db.setting('data_auto_connect_accounts') == ['other']
        assert db.setting('department_c_auto_account') == ''
        assert db.setting(f'basket_demo_account:{aid}') == {'enabled': False}
        payload = {
            'broker': 'QA FIXTURE', 'nickname': 'Restored account', 'login': 123,
            'server': 'qa-offline', 'password': secrets.token_urlsafe(24),
            'terminal_path': str(tmp_path / 'terminal64.exe'),
        }
        wrong_mode = client.post('/api/v1/accounts', json={**payload, 'mode': 'LIVE'})
        assert wrong_mode.status_code == 409 and 'Select Demo' in wrong_mode.json()['detail']
        assert list((tmp_path / 'vault').iterdir()) == []
        assert client.get(f'/api/v1/accounts/{aid}/status').json()['status'] == 'CREDENTIALS_REVOKED'

        restored = client.post('/api/v1/accounts', json=payload)
        assert restored.status_code == 201
        assert restored.json()['id'] == aid
        assert restored.json()['status'] == 'CREDENTIALS_STORED'
        assert restored.json()['nickname'] == 'Restored account'
        assert db.setting('mt5_terminal_connections') == {'other': {}}
        assert len(db.records('orders', account_id=aid)) == 1
        execution = client.get(f'/api/v1/accounts/{aid}/execution').json()
        assert execution['authorized'] is False and execution['auto_enabled'] is False
        assert client.post('/api/v1/accounts', json=payload).status_code == 409
        assert len(client.get('/api/v1/accounts').json()) == 1
        assert len(list((tmp_path / 'vault').iterdir())) == 1


@pytest.mark.parametrize(('retcode', 'code'), [
    (-6, 'MT5_AUTHENTICATION_FAILED'), (-10001, 'MT5_IPC_SEND_FAILED'),
    (-10002, 'MT5_IPC_RECEIVE_FAILED'), (-10003, 'MT5_IPC_INITIALIZATION_FAILED'),
    (-10004, 'MT5_IPC_CONNECTION_FAILED'), (-10005, 'MT5_IPC_TIMEOUT'),
    (-5, 'MT5_VERSION_UNSUPPORTED'), (-1, 'MT5_INITIALIZATION_FAILED'),
])
def test_terminal_startup_error_distinguishes_ipc_from_credentials(monkeypatch, tmp_path, retcode, code):
    # Regression QA-001: a terminal transport error must not accuse the password.
    import sys
    terminal = tmp_path / 'terminal64.exe'
    terminal.write_bytes(b'QA FIXTURE ONLY')
    fake = Mock()
    fake.initialize.return_value = False
    fake.last_error.return_value = (retcode, 'PRIVATE VENDOR DETAIL')
    monkeypatch.setitem(sys.modules, 'MetaTrader5', fake)
    monkeypatch.setattr('desitraderpro.worker.Vault.get', lambda self, ref: 'synthetic-only')
    monkeypatch.setattr('desitraderpro.worker._terminal_running', lambda path: False)
    launched = Mock()
    launched.poll.return_value = 0
    monkeypatch.setattr('desitraderpro.worker._launch_terminal', lambda *args: launched)
    events = queue.Queue()
    account_worker({'id': 'fixture', 'terminal_path': str(terminal), 'login': 123,
                    'server': 'QA-Offline', 'credential_ref': 'fixture'},
                   tmp_path, events, queue.Queue(), threading.Event())
    received = list(events.queue)
    assert [e['payload']['code'] for e in received if e['kind'] == 'error'] == [code]
    assert 'PRIVATE VENDOR DETAIL' not in str(received)
    attempts = 3 if retcode in (-10001, -10002, -10003, -10004, -10005) else 1
    assert fake.initialize.call_count == attempts
    assert fake.shutdown.call_count == attempts


def test_backup_names_do_not_overwrite_within_one_second(monkeypatch, tmp_path):
    # Regression QA-002: each requested export must retain its own snapshot.
    monkeypatch.setattr(app_module.time, 'time', lambda: 1_800_000_000)
    with TestClient(create_app(tmp_path, start_workers=False)) as client:
        setup_account(client, tmp_path)
        first = client.post('/api/v1/system/backup')
        second = client.post('/api/v1/system/backup')
        assert first.status_code == second.status_code == 200
        assert len(list((tmp_path / 'backups').glob('*.sqlite3'))) == 2
        assert first.headers['content-disposition'] != second.headers['content-disposition']


def test_full_symbol_queue_rejects_without_persisting_unapplied_selection(monkeypatch, tmp_path):
    # Regression QA-003: a failed queue submission must leave the stored subscription unchanged.
    class FixtureSupervisor:
        instance = None

        def __init__(self, *args):
            self.workers = {}
            FixtureSupervisor.instance = self

        def close(self):
            pass

    monkeypatch.setattr(app_module, 'Supervisor', FixtureSupervisor)
    app = create_app(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        aid = setup_account(client, tmp_path)
        app.state.on_event({'account_id': aid, 'kind': 'symbols', 'payload': {'specs': [{'name': 'QA.GOLD'}]}})
        commands = queue.Queue(maxsize=1)
        commands.put({'kind': 'symbols', 'symbols': []})
        FixtureSupervisor.instance.workers[aid] = {'commands': commands}
        response = client.post(f'/api/v1/accounts/{aid}/symbols', json={'symbols': ['QA.GOLD']})
        assert response.status_code == 409
        assert client.get(f'/api/v1/accounts/{aid}/status').json()['symbols'] == []


def test_market_risk_replay_and_account_api_workflow(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        aid = setup_account(client, tmp_path)
        assert client.post(f'/api/v1/accounts/{aid}/connect').status_code == 503
        assert client.get('/api/v1/accounts/missing/status').status_code == 404
        assert client.post(f'/api/v1/accounts/{aid}/disconnect', json={'confirmed': False}).status_code == 422
        assert client.post(f'/api/v1/accounts/{aid}/disconnect', json={'confirmed': True}).json()['positions_closed'] is False
        assert client.post(f'/api/v1/accounts/{aid}/symbols', json={'symbols': ['not-discovered']}).status_code == 422
        app.state.on_event({'account_id': aid, 'kind': 'symbols', 'payload': {'specs': [{'name': 'QA.GOLD', 'description': 'Synthetic fixture'}]}})
        assert client.get(f'/api/v1/accounts/{aid}/symbols').json()[0]['name'] == 'QA.GOLD'
        assert client.post(f'/api/v1/accounts/{aid}/symbols', json={'symbols': ['QA.GOLD']}).status_code == 200
        bars = [dict(time=1700000100+i*300, open='100', high='102', low='98', close='101', tick_volume=12) for i in range(40)]
        app.state.on_event({'account_id': aid, 'kind': 'bars', 'payload': {'symbol': 'QA.GOLD', 'timeframe': 'M5', 'bars': bars, 'source': 'QA_SYNTHETIC'}})
        assert len(client.get(f'/api/v1/market/QA.GOLD/bars?account_id={aid}').json()['bars']) == 40
        assert client.get(f'/api/v1/market/QA.GOLD/bars?account_id={aid}&timeframe=INVALID').status_code == 422
        assert client.get(f'/api/v1/market/QA.GOLD/features?account_id={aid}').json()['status'] == 'DERIVED'
        assert client.put(f'/api/v1/accounts/{aid}/risk', json={'risk_percent': 3}).status_code == 422
        assert client.put(f'/api/v1/accounts/{aid}/risk', json={'risk_percent': '0.5'}).status_code == 200
        assert client.get(f'/api/v1/accounts/{aid}/status').json()['risk']['risk_percent'] == '0.5'
        assert client.get('/api/v1/risk/summary').json()['paused']
        replay = {'symbol': 'QA.GOLD', 'label': 'QA SYNTHETIC', 'bars': bars, 'spread': '0.1', 'commission': '0.1', 'slippage': '0.1'}
        response = client.post('/api/v1/replay/sessions', json=replay)
        assert response.status_code == 200 and response.json()['status'] == 'RESEARCH_ONLY'
        assert len(client.get('/api/v1/records/replays').json()) == 1
        replay['bars'] = bars[::-1]
        assert client.post('/api/v1/replay/sessions', json=replay).status_code == 422
        assert len(client.get('/api/v1/records/replays').json()) == 1
        for collection in ['signals', 'orders', 'deals', 'positions', 'compounding_snapshots', 'audit_logs', 'system_events', 'lot_calculations', 'replays', 'account_signal_decisions']:
            assert client.get('/api/v1/records/' + collection).status_code == 200
        assert client.get('/api/v1/records/settings').status_code == 404
        for route in ['/positions', '/orders', '/market/quotes', '/system/health', '/system/terminals', '/openapi.json']:
            assert client.get('/api/v1' + route).status_code == 200
        assert client.post(f'/api/v1/accounts/{aid}/arm-demo', json={'confirmed': True}).status_code == 409
        assert client.post(f'/api/v1/accounts/{aid}/arm-live').status_code == 403
        assert client.delete(f'/api/v1/accounts/{aid}/credentials').status_code == 200
        assert client.get(f'/api/v1/accounts/{aid}/status').json()['status'] == 'CREDENTIALS_REVOKED'
        assert len(client.get('/api/v1/accounts').json()) == 1
        with app.state.db.connection() as connection:
            ref = connection.execute('SELECT credential_ref FROM accounts WHERE id=?', (aid,)).fetchone()[0]
        assert not (tmp_path / 'vault' / ref).exists()
        assert json.loads(client.get('/api/v1/openapi.json').text)['info']['title'] == 'DESITRADERPRO EA API'
