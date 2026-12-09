"""Queue, lifecycle, persistence and credential boundaries for optional reviews."""
import asyncio
import copy
import json

import pytest

from desitraderpro.institutional.tradingagents_review import (
    ORIGINAL_AGENTS,
    ReviewConfig,
    TradingAgentsReviewService,
    _kill_worker_descendants,
)


def test_worker_cleanup_targets_only_owned_launcher_descendants(monkeypatch):
    from types import SimpleNamespace

    from desitraderpro.institutional import tradingagents_review as module

    killed = []
    children = [SimpleNamespace(kill=lambda: killed.append('worker')),
                SimpleNamespace(kill=lambda: killed.append('tool'))]
    requested = []
    monkeypatch.setattr(module.psutil, 'Process', lambda pid: (
        requested.append(pid) or SimpleNamespace(children=lambda recursive: children)))
    waited = []
    monkeypatch.setattr(module.psutil, 'wait_procs', lambda values, timeout: waited.extend(values))
    _kill_worker_descendants(12345)
    assert requested == [12345]
    assert killed == ['tool', 'worker']
    assert waited == children


def candidate(instrument='BTCUSDT', identity='candidate-1'):
    return {'instrument': instrument, 'source': 'tradfye' if instrument == 'BTCUSDT' else 'heatcharting',
            'timeframe': 'M1', 'candidate_id': identity, 'config_generation': 1,
            'source_timestamp_ms': 1794900000000, 'created_at_ms': 1794900000000,
            'candidate': {'bias': 'BUY', 'entry': 100, 'stop': 99, 'targets': [101, 102, 103]},
            'market': {'fixture': True, 'bar_delta': 4}}


class FixtureReviews(TradingAgentsReviewService):
    async def probe(self, instrument):
        return self.snapshot(instrument)

    async def _execute(self, context, config, credential):
        await asyncio.sleep(0)
        return {'status': 'APPROVED', 'direction': context['candidate']['bias'],
                'reason': 'Deterministic test double; no model acceptance claim', 'latency_ms': 1,
                'agents': [{'name': name, 'status': 'COMPLETED', 'report': 'fixture report',
                            'decision': 'ANALYZED'} for name in ORIGINAL_AGENTS]}


@pytest.mark.parametrize('body', [
    {'provider': 'invented'}, {'backend_url': 'http://remote.example/v1'},
    {'backend_url': 'https://user:secret@remote.example/v1'},
    {'backend_url': 'https://remote.example/v1?key=secret'}, {'quick_model': 'bad\nmodel'},
    {'timeout_seconds': 0}, {'max_tool_rounds': 50}, {'unknown': True},
])
def test_invalid_model_settings_are_rejected(body):
    with pytest.raises(ValueError):
        ReviewConfig.model_validate(body)


def test_source_binding_and_immutable_queue_context(tmp_path):
    async def run():
        service = FixtureReviews(tmp_path)
        service.start()
        context = candidate()
        before = copy.deepcopy(context)
        assert (await service.enqueue(context))['accepted']
        assert not (await service.enqueue(context))['accepted']
        context['market']['bar_delta'] = 9999
        await service.queue.join()
        result, = service.drain_results()
        assert result['instrument'] == 'BTCUSDT' and result['source'] == 'tradfye'
        assert result['candidate'] == before['candidate']
        assert not service.drain_results()
        with pytest.raises(ValueError):
            await service.enqueue(candidate() | {'source': 'heatcharting'})
        await service.close()
        restored = FixtureReviews(tmp_path)
        assert restored.snapshot('BTCUSDT')['last_review']['id'] == result['id']
        assert restored.snapshot('XAUUSD')['last_review'] is None
        await restored.close()
    asyncio.run(run())


def test_disabled_review_keeps_rule_engine_preliminary_and_config_is_isolated(tmp_path):
    async def run():
        service = FixtureReviews(tmp_path)
        service.start()
        await service.configure('BTCUSDT', {'enabled': False, 'quick_model': 'local-model'})
        assert not (await service.enqueue(candidate()))['accepted']
        assert service.snapshot('BTCUSDT')['status'] == 'DISABLED'
        assert service.snapshot('XAUUSD')['enabled']
        assert service.snapshot('XAUUSD')['quick_model'] != 'local-model'
        await service.close()
    asyncio.run(run())


def test_configuration_change_invalidates_inflight_review(tmp_path):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        service = FixtureReviews(tmp_path)
        original = service._execute

        async def delayed(*args):
            entered.set()
            await release.wait()
            return await original(*args)

        service._execute = delayed
        service.start()
        await service.enqueue(candidate())
        await entered.wait()
        await service.configure('BTCUSDT', {'max_tokens': 1024})
        release.set()
        await service.queue.join()
        result, = service.drain_results()
        assert result['status'] == 'INVALIDATED'
        assert result['reason'] == 'REVIEW_CONFIGURATION_CHANGED'
        await service.close()
    asyncio.run(run())


def test_bounded_queue_reports_backpressure(tmp_path):
    async def run():
        service = FixtureReviews(tmp_path, queue_limit=1)
        service.running = True
        await service.configure('BTCUSDT', {'minimum_trigger_interval_ms': 0})
        assert (await service.enqueue(candidate()))['accepted']
        second = await service.enqueue(candidate(identity='candidate-2'))
        assert second == {'accepted': False, 'reason': 'REVIEW_QUEUE_FULL'}
        assert service.snapshot('BTCUSDT')['queue_rejections'] == 1
        await service.close()
    asyncio.run(run())


def test_completed_review_cannot_be_consumed_after_configuration_changes(tmp_path):
    async def run():
        service = FixtureReviews(tmp_path)
        service.start()
        await service.enqueue(candidate())
        await service.queue.join()
        await service.configure('BTCUSDT', {'enabled': False})
        result, = service.drain_results()
        assert result['status'] == 'INVALIDATED'
        await service.close()
    asyncio.run(run())


def test_dpapi_key_never_enters_config_snapshot_or_database_payload(tmp_path):
    async def run():
        service = FixtureReviews(tmp_path)
        secret = 'fixture-private-api-key'
        await service.configure('BTCUSDT', {'provider': 'openai',
                                          'backend_url': 'https://api.openai.com/v1', 'api_key': secret})
        snapshot = service.snapshot('BTCUSDT')
        assert snapshot['credential_configured']
        assert secret not in json.dumps(snapshot)
        payload, = service.db.execute('SELECT payload FROM config WHERE instrument="BTCUSDT"').fetchone()
        assert secret not in payload
        assert service.vault.get(service.credentials['BTCUSDT']) == secret
        await service.configure('BTCUSDT', {'provider': 'ollama',
                                          'backend_url': 'http://127.0.0.1:11434/v1'})
        assert not service.snapshot('BTCUSDT')['credential_configured']
        await service.close()
    asyncio.run(run())
