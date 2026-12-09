import json
import time
from types import SimpleNamespace

import pytest

from desitraderpro.db import Database
from desitraderpro.execution_store import ExecutionBlocked
from desitraderpro.microstructure.config import AnalyticsConfig
from desitraderpro.microstructure.gate import (
    config_hash,
    gate_path,
    require_confirmation,
    write_gate,
)
from desitraderpro.mt5_connector import MT5Connector


def test_entry_veto_fails_closed_and_never_changes_account_controls(tmp_path):
    db = Database(tmp_path / 'test.db')
    config = AnalyticsConfig(execution_veto=True)
    key = 'micro_veto:a:EURUSD'
    db.set_setting(key, {'enabled': True, 'config_hash': config_hash(config)})
    with pytest.raises(ExecutionBlocked, match='DATA_UNAVAILABLE'):
        require_confirmation(db, 'a', 'EURUSD', 'BUY')
    now = int(time.time() * 1000)
    directory = tmp_path / 'analytics/gates'
    write_gate(directory, 'a', 'EURUSD', config, {'decision': 'BUY CONFIRMATION'}, now, now)
    require_confirmation(db, 'a', 'EURUSD', 'BUY')
    with pytest.raises(ExecutionBlocked, match='BUY_CONFIRMATION'):
        require_confirmation(db, 'a', 'EURUSD', 'SELL')
    path = gate_path(directory, 'a', 'EURUSD')
    value = json.loads(path.read_text())
    value['account_id'] = 'b'
    path.write_text(json.dumps(value))
    with pytest.raises(ExecutionBlocked, match='STALE'):
        require_confirmation(db, 'a', 'EURUSD', 'BUY')
    write_gate(directory, 'a', 'EURUSD', config, {'decision': 'BUY CONFIRMATION'}, now - 10000, now - 10000)
    with pytest.raises(ExecutionBlocked, match='STALE'):
        require_confirmation(db, 'a', 'EURUSD', 'BUY')
    # A changed policy invalidates any evidence from the earlier configuration.
    changed = config.model_copy(update={'minimum_confidence': .9})
    db.set_setting(key, {'enabled': True, 'config_hash': config_hash(changed)})
    write_gate(directory, 'a', 'EURUSD', config, {'decision': 'BUY CONFIRMATION'}, now, now)
    with pytest.raises(ExecutionBlocked, match='STALE'):
        require_confirmation(db, 'a', 'EURUSD', 'BUY')
    db.set_setting(key, {'enabled': False})
    require_confirmation(db, 'a', 'EURUSD', 'SELL')


def test_python_book_poll_uses_real_depth_and_releases_subscription():
    releases = []
    vendor = SimpleNamespace(
        market_book_add=lambda symbol: symbol == 'SUPPORTED',
        market_book_get=lambda symbol: [SimpleNamespace(type=2, price=100., volume=5, volume_dbl=5.)],
        market_book_release=releases.append, shutdown=lambda: None,
    )
    connector = MT5Connector(vendor)
    available, missing = connector.books(['SUPPORTED', 'MISSING'])
    assert available['status'] == 'AVAILABLE'
    assert available['levels'] == [{'side': 'BID', 'price': 100., 'volume': 5.}]
    assert missing['status'] == 'UNAVAILABLE' and not missing['levels']
    assert available['source'] == 'MT5_PYTHON_MARKET_BOOK'
    connector.close()
    assert releases == ['SUPPORTED']
