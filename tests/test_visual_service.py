"""Isolated service contracts. These fixtures are not live vendor acceptance."""
import asyncio
import hashlib
import threading
import time

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.institutional.service import InstitutionalSignalService


def observation(identity='software-contract', source='heatcharting'):
    text = 'Instrument: XAUUSD\nTimeframe: M1\nLast Price: 2650.00'
    return {'source': source, 'observation_id': identity,
            'observed_at_ms': int(time.time() * 1000), 'method': 'DOM_VISIBLE_TEXT',
            'state': 'READY', 'text': text, 'content_hash': hashlib.sha256(text.encode()).hexdigest(),
            'capture_ms': 1.0}


def test_qt_mailbox_publishes_visual_state_without_numerical_approval(tmp_path):
    async def run():
        service = InstitutionalSignalService(tmp_path)
        service.start()
        listener = service.subscribe()
        try:
            thread = threading.Thread(target=lambda: service.offer_visual(observation()))
            thread.start()
            thread.join(1)
            assert not thread.is_alive()
            await asyncio.sleep(0)
            await asyncio.wait_for(service.queue.join(), 3)
            snapshot = await service.snapshot()
            assert snapshot['visual']['observations']
            assert len(snapshot['visual']['strategy_agents']) == 9
            assert snapshot['visual']['agents'] == []
            assert set(snapshot['instrument_pipelines']) == {'BTCUSDT', 'XAUUSD'}
            assert snapshot['signals'] == []
            assert all(not row['fields']['quote'] for row in snapshot['sources'])
            assert all(row['reason'] == 'VERIFIED_MT5_QUOTE_UNAVAILABLE' for row in snapshot['sources'])
            assert not listener.empty()
            assert snapshot['visual']['delivery']['status'] == 'RUNNING'
        finally:
            service.unsubscribe(listener)
            await service.close()
        assert not service.offer_visual(observation('after-close'))
        assert not service.visual_pending
    asyncio.run(run())


def test_qt_mailbox_coalesces_source_frames_before_dispatch(tmp_path):
    async def run():
        service = InstitutionalSignalService(tmp_path)
        service.start()
        try:
            for index in range(100):
                assert service.offer_visual(observation(str(index)))
            assert len(service.visual_pending) == 1
            assert service.visual_coalesced == 99
            await asyncio.sleep(0)
            await asyncio.wait_for(service.queue.join(), 3)
            assert not service.visual_pending
            assert not service.offer_visual({'source': 'other', 'text': ''})
            assert not service.offer_visual({'source': 'tradfye', 'text': 'x' * 16001})
        finally:
            await service.close()
    asyncio.run(run())


def test_dom_capture_cannot_overwrite_completed_image_in_mailbox(tmp_path):
    async def run():
        service = InstitutionalSignalService(tmp_path)
        service.start()
        processed = []
        original = service.visual.process
        service.visual.process = lambda payload: processed.append(payload['method']) or original(payload)
        try:
            assert service.offer_visual(observation('image') | {'method': 'SCREENSHOT_OCR'})
            for index in range(20):
                assert service.offer_visual(observation('dom'+str(index)))
            assert len(service.visual_pending) == 2
            await asyncio.sleep(0)
            await asyncio.wait_for(service.queue.join(), 3)
            assert set(processed) == {'SCREENSHOT_OCR', 'DOM_VISIBLE_TEXT'}
        finally:
            await service.close()
    asyncio.run(run())


def test_live_snapshot_reads_each_pipeline_once_and_retains_full_decision_history(tmp_path):
    """A quote burst must not repeatedly stream an entire archived decision set."""
    async def run():
        service = InstitutionalSignalService(tmp_path)
        counts = {}
        try:
            for instrument, engine in service.dual.visuals.items():
                original = engine.snapshot
                def counted(original=original, instrument=instrument):
                    counts[instrument] = counts.get(instrument, 0) + 1
                    return original()
                engine.snapshot = counted
            gold = service.dual.visuals['XAUUSD']
            for index in range(80):
                gold._persist('decisions', {'id': str(index), 'created_at_ms': index,
                    'direction': 'NEUTRAL', 'explanation': ['isolated archived decision']})
            gold.db.commit()
            snapshot = await service.snapshot()
            assert counts == {'BTCUSDT': 1, 'XAUUSD': 1}
            assert len(snapshot['instrument_pipelines']['XAUUSD']['visual']['decisions']) == 20
            assert len(snapshot['visual']['decisions']) == 20
            history = gold.history('decisions', 0, 100)
            assert len(history) == 80 and history[-1]['id'] == '0'
        finally:
            await service.close()
    asyncio.run(run())


def test_visual_configuration_rejects_invalid_input_without_stopping_worker(tmp_path):
    async def run():
        service = InstitutionalSignalService(tmp_path)
        service.start()
        try:
            with pytest.raises(ValueError):
                await service.configure_visual({'observation_interval_ms': 1})
            result = await service.configure_visual({'observation_interval_ms': 750})
            assert result['config']['observation_interval_ms'] == 750
            assert service.visual_capture_config['observation_interval_ms'] == 750
            assert not service.worker.done()
            assert service.internal_errors == 0
        finally:
            await service.close()
    asyncio.run(run())


def test_live_history_window_retains_active_setups_and_durable_totals(tmp_path):
    from desitraderpro.institutional.visual_engine import VisualSignalEngine
    engine = VisualSignalEngine(tmp_path/'window.sqlite3', master_contract=True)
    try:
        for index in range(550):
            engine._persist('signals', {'id': str(index), 'status': 'INVALIDATED',
                'details': {'historical_evidence': 'x'*12000}})
            engine._persist('rejected', {'id': str(index), 'reasons': ['isolated history'],
                'specialists': [{'finding': 'x'*12000}]})
        for index in range(2):
            engine._persist('signals', {'id': f'active-{index}', 'status': 'DEVELOPING'})
        engine.db.commit()
        snapshot = engine.snapshot()
        assert len(snapshot['signals']) == 22
        assert {s['id'] for s in snapshot['signals'] if s['status'] == 'DEVELOPING'} == {'active-0', 'active-1'}
        assert len(snapshot['rejected_signals']) == 20
        assert snapshot['history_counts'] == {'signals': 552, 'rejected': 550, 'invalidated': 550, 'expired': 0}
        assert len(engine.history('signals', 500, 100)) == 52
        assert len(engine.history('rejected', 500, 100)) == 50
        assert engine.history('signals', 551, 1)[0]['id'] == '0'
        engine._persist('signals', {'id': 'active-0', 'status': 'EXPIRED'})
        assert engine.snapshot()['history_counts']['expired'] == 1
    finally:
        engine.close()


def test_visual_engine_error_is_reported_and_numerical_worker_survives(tmp_path):
    async def run():
        service = InstitutionalSignalService(tmp_path)
        service.start()
        original = service.visual.process
        def broken(_):
            raise RuntimeError('SOFTWARE_CONTRACT_FAILURE')
        service.visual.process = broken
        try:
            assert service.offer_visual(observation())
            await asyncio.sleep(0)
            await asyncio.wait_for(service.queue.join(), 3)
            snapshot = await service.snapshot()
            assert snapshot['visual']['delivery']['status'] == 'ERROR'
            assert snapshot['visual']['delivery']['errors'] == 1
            assert not service.worker.done()
            service.visual.process = original
            assert service.offer_visual(observation('recovery'))
            await asyncio.sleep(0)
            await asyncio.wait_for(service.queue.join(), 3)
            assert (await service.snapshot())['visual']['delivery']['status'] == 'RUNNING'
        finally:
            await service.close()
    asyncio.run(run())


def test_visual_routes_remain_authenticated_and_have_no_public_ingest(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        assert client.get('/api/v1/institutional/visual/history').status_code == 401
        assert client.put('/api/v1/institutional/visual/config', json={}).status_code == 401
        setup = client.post('/api/v1/auth/setup', json={'password': 'SOFTWARE_TEST_ONLY_PASSWORD_0123456789'},
                            headers={'Origin': 'http://testserver'})
        assert setup.status_code == 200
        headers = {'Origin': 'http://testserver'}
        assert client.put('/api/v1/institutional/visual/config', json={'max_age_ms': 1}, headers=headers).status_code == 422
        assert client.put('/api/v1/institutional/visual/config', json={'min_confidence': 65}, headers=headers).status_code == 200
        for kind in ('signals', 'decisions', 'observations', 'notifications', 'audit'):
            response = client.get('/api/v1/institutional/visual/history', params={'kind': kind})
            assert response.status_code == 200
            rows = response.json()
            assert isinstance(rows, list)
            if kind == 'decisions':
                assert all(row['direction'] in ('WAIT', 'NEUTRAL') for row in rows)
            elif kind == 'notifications':
                assert all(not row['type'].startswith('CONFIRMED_') for row in rows)
            else:
                assert rows == []
        assert client.get('/api/v1/institutional/visual/history?kind=unknown').status_code == 422
        assert client.post('/api/v1/institutional/visual/events', json=observation(), headers=headers).status_code in (404, 405)
