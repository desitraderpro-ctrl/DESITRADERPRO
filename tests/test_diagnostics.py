"""Probe real isolated startup snapshots without brokers or market fixtures."""
import copy

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.diagnostics import _assert_institutional_pipelines, _websocket_probe


@pytest.fixture
def isolated_snapshot(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.cookies.set('dtp_session', app.state.sessions.create('viewer'))
        response = client.get('/api/v1/institutional/snapshot')
        assert response.status_code == 200
        return response.json()


def test_distribution_probe_validates_actual_dual_pipeline_startup(isolated_snapshot):
    result = _assert_institutional_pipelines(isolated_snapshot)
    assert result['main_strategy_agents_initialized'] == 9
    assert result['specialist_subagents_initialized'] == 89
    assert result['excluded_strategy_generators'] == 0
    assert result['instrument_pipelines'] == {
        'BTCUSDT': {'source': 'mt5', 'main_strategy_agents': 0, 'excluded_generators': 0},
        'XAUUSD': {'source': 'mt5', 'main_strategy_agents': 9, 'excluded_generators': 0},
    }
    assert result['strict_source_routing_validated']


@pytest.mark.parametrize('failure', ['source_mapping', 'missing_main_agent', 'duplicate_strategy_agent', 'false_connectivity'])
def test_distribution_probe_rejects_broken_routing_and_agent_schema(isolated_snapshot, failure):
    # Mutate only a copied diagnostic response, never application/feed state.
    changed = copy.deepcopy(isolated_snapshot)
    pipeline = changed['instrument_pipelines']['XAUUSD']
    if failure == 'source_mapping':
        pipeline['source'] = 'tradfye'
    elif failure == 'missing_main_agent':
        pipeline['agents'].pop()
    elif failure == 'duplicate_strategy_agent':
        pipeline['visual']['strategy_agents'][0] = copy.deepcopy(pipeline['visual']['strategy_agents'][1])
    else:
        pipeline['visual']['sources']['heatcharting']['connected'] = True
    with pytest.raises(AssertionError):
        _assert_institutional_pipelines(changed)


def test_distribution_probe_checks_actual_authenticated_http_and_websocket_schema():
    result = _websocket_probe()
    assert result['main_strategy_agents_initialized'] == 9
    assert result['specialist_subagents_initialized'] == 89
    assert result['authenticated_snapshot_and_institutional_stream']
    assert result['no_market_observations_or_signals_seeded']
