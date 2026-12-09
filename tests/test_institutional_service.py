"""Isolated approved-producer and delivery fixtures; no live vendor data."""
import asyncio
import json
import threading
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from desitraderpro.app import create_app
from desitraderpro.institutional.adapters import (
    APPROVAL_FILENAME,
    AdapterRegistry,
    HeatChartingDataAdapter,
    load_approvals,
)
from desitraderpro.institutional.engine import SignalEngine
from desitraderpro.institutional.models import Instrument, MarketEvent, SignalConfig, SourceApproval
from desitraderpro.institutional.service import InstitutionalSignalService


def instrument():
    return Instrument(symbol='XAUUSD', canonical_symbol='XAUUSD', provider='TEST_APPROVED_REPLAY',
                      instrument_type='SPOT_GOLD', tick_size=.01, precision=2,
                      quantity_unit='TEST_UNITS')


def approval(**changes):
    return SourceApproval.model_validate({
        'source': 'heatcharting', 'approved': True,
        'documentation_url': 'https://docs.example.com/approved-replay',
        'approved_interface': 'TEST_ONLY_AUTHORIZED_REPLAY', 'instrument': instrument(),
        'fields': ['quote', 'trade', 'book', 'reference'],
        'aggressor_method': 'VENDOR_EXECUTION_SIDE', 'contiguous_sequence': True, **changes})


def event(sequence=1, **changes):
    return MarketEvent.model_validate({
        'source': 'heatcharting', 'session_id': 'test-session', 'event_id': str(sequence),
        'sequence': sequence, 'instrument': instrument(), 'timestamp': datetime.now(timezone.utc),
        'kind': 'trade', 'quality': 'VERIFIED_EXECUTION', 'price': 100., 'quantity': 3.,
        'side': 'BUY', **changes})


def approve(directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / APPROVAL_FILENAME).write_text(
        json.dumps([approval().model_dump(mode='json')]), encoding='utf-8')


class FakeEngine:
    """Delivery fake; calculation and signal rules are tested against the real engine."""
    def __init__(self, config, approvals, database):
        self.config, self.approvals, self.database = config, approvals, database
        self.revision = 0
        self.events = []
        self.latencies = []
        self.closed = False
        self.block = None
        self.entered = threading.Event()
        self.lock = threading.RLock()

    def record_latency(self, name, milliseconds):
        with self.lock:
            self.latencies.append((name, milliseconds))

    def process(self, market_event, received_ms):
        self.entered.set()
        if self.block:
            assert self.block.wait(5), 'Test worker release timed out'
        with self.lock:
            duplicate = any(row[0].event_id == market_event.event_id for row in self.events)
            if not duplicate:
                self.events.append((market_event, received_ms))
                self.revision += 1
            return {'accepted': True, 'revision': self.revision, 'duplicate': duplicate}

    def configure(self, config):
        self.config = config
        self.revision += 1
        return config.model_dump()

    def maintain(self):
        return None

    def snapshot(self):
        with self.lock:
            return {'revision': self.revision, 'sources': [], 'signals': [],
                    'config': self.config.model_dump()}

    def close(self):
        self.closed = True


def test_unconfigured_and_malformed_permissions_fail_closed(tmp_path):
    path = tmp_path / APPROVAL_FILENAME
    assert load_approvals(path) == ([], 'NO_APPROVED_INTERFACE_CONFIGURED')
    path.write_text('{invalid', encoding='utf-8')
    assert load_approvals(path) == ([], 'INVALID_APPROVAL_CONFIGURATION')
    path.write_text('x' * 65537, encoding='utf-8')
    assert load_approvals(path) == ([], 'APPROVAL_FILE_TOO_LARGE')


@pytest.mark.parametrize('change,expected', [
    ({'documentation_url': 'https://user:private-secret@docs.example.com/'},
     'DOCUMENTATION_MUST_BE_PUBLIC_CREDENTIAL_FREE_HTTPS'),
    ({'documentation_url': 'https://docs.example.com/?token=private-secret'},
     'DOCUMENTATION_MUST_BE_PUBLIC_CREDENTIAL_FREE_HTTPS'),
    ({'api_key': 'private-secret'}, 'INVALID_APPROVAL_CONFIGURATION'),
    ({'fields': ['trade', 'trade']}, 'DUPLICATE_DECLARED_FIELD'),
])
def test_approval_validation_never_returns_secret_input(tmp_path, change, expected):
    record = approval().model_dump(mode='json') | change
    path = tmp_path / APPROVAL_FILENAME
    path.write_text(json.dumps([record]), encoding='utf-8')
    approvals, error = load_approvals(path)
    assert approvals == [] and error == expected
    assert 'private-secret' not in str((approvals, error))


def test_duplicate_approval_and_adapter_identity_validation(tmp_path):
    path = tmp_path / APPROVAL_FILENAME
    record = approval().model_dump(mode='json')
    path.write_text(json.dumps([record, record]), encoding='utf-8')
    assert load_approvals(path) == ([], 'DUPLICATE_SOURCE_APPROVAL')
    with pytest.raises(ValueError, match='source'):
        HeatChartingDataAdapter(approval(source='tradfye'))
    adapter = HeatChartingDataAdapter(approval(fields=['trade']))
    adapter.validate(event())
    with pytest.raises(ValueError, match='mapping'):
        adapter.validate(event(instrument=instrument().model_copy(update={'provider': 'other'})))
    with pytest.raises(ValueError, match='declare'):
        adapter.validate(event(kind='quote', quality='VERIFIED_QUOTE', price=None,
                               quantity=None, side=None, bid=100., ask=100.01))


def test_missing_sources_report_generic_unavailability():
    registry = AdapterRegistry([], 'NO_APPROVED_INTERFACE_CONFIGURED')
    snapshot = registry.annotate({'sources': []})
    assert len(snapshot['sources']) == 2
    assert snapshot['analysis_only'] and not snapshot['browser_data_extraction']
    for source in snapshot['sources']:
        assert source['status'] == 'UNAVAILABLE_APPROVED_INTERFACE'
        assert not any(source['fields'].values())
        assert 'screenshot' not in source['visible_workspace_note'].lower()
    with pytest.raises(ValueError, match='authorized'):
        registry.validate(event())


def test_payload_requires_matching_quality_and_exact_grid():
    for changes in ({'quality': 'VERIFIED_QUOTE'}, {'price': 100.001},
                    {'side': None}, {'timestamp': datetime.now()}):
        with pytest.raises(ValidationError):
            event(**changes)


def test_service_serializes_simultaneous_events_and_publishes_latest_revision(tmp_path):
    approve(tmp_path)

    async def run():
        service = InstitutionalSignalService(tmp_path, engine_factory=FakeEngine)
        listener = service.subscribe()
        service.start()
        results = await asyncio.gather(*(service.submit(event(i)) for i in range(1, 31)))
        assert all(result['accepted'] for result in results)
        assert [row[0].sequence for row in service.engine.events] == list(range(1, 31))
        assert listener.qsize() == 1 and await listener.get() == 30
        assert (await service.snapshot())['delivery']['internal_errors'] == 0
        assert {name for name, _ in service.engine.latencies} >= {
            'normalization_ms', 'queue_ms', 'publication_ms'}
        assert all(milliseconds >= 0 for _, milliseconds in service.engine.latencies)
        await service.configure(SignalConfig(min_confidence=72))
        assert service.engine.config.min_confidence == 72
        service.unsubscribe(listener)
        await service.close()
        await service.close()
        assert service.engine.closed and service.worker.done() and not service.listeners
        with pytest.raises(RuntimeError, match='closed'):
            service.start()

    asyncio.run(run())


def test_queue_overflow_rejects_without_losing_accepted_work(tmp_path):
    approve(tmp_path)

    async def run():
        service = InstitutionalSignalService(tmp_path, queue_limit=1, engine_factory=FakeEngine)
        service.engine.block = threading.Event()
        service.start()
        first = asyncio.create_task(service.submit(event(1)))
        assert await asyncio.to_thread(service.engine.entered.wait, 2)
        second = asyncio.create_task(service.submit(event(2)))
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match='queue is full'):
            await service.submit(event(3))
        service.engine.block.set()
        await asyncio.gather(first, second)
        assert service.queue_rejections == 1
        assert [row[0].sequence for row in service.engine.events] == [1, 2]
        await service.close()

    asyncio.run(run())


def test_cancelled_caller_does_not_cancel_accepted_event(tmp_path):
    approve(tmp_path)

    async def run():
        service = InstitutionalSignalService(tmp_path, engine_factory=FakeEngine)
        service.engine.block = threading.Event()
        service.start()
        payload = event()
        first = asyncio.create_task(service.submit(payload))
        assert await asyncio.to_thread(service.engine.entered.wait, 2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        service.engine.block.set()
        retry = await service.submit(payload)
        assert retry['duplicate'] and len(service.engine.events) == 1
        await service.close()

    asyncio.run(run())


def test_receive_clock_is_captured_before_adapter_validation(tmp_path, monkeypatch):
    approve(tmp_path)

    async def run():
        service = InstitutionalSignalService(tmp_path, engine_factory=FakeEngine)
        actual_validate = service.registry.validate

        def validate(payload):
            time.sleep(.02)
            actual_validate(payload)

        monkeypatch.setattr(service.registry, 'validate', validate)
        service.start()
        before = int(time.time() * 1000)
        await service.submit(event())
        received = service.engine.events[0][1]
        assert before <= received < int(time.time() * 1000) - 10
        await service.close()

    asyncio.run(run())


def test_subscriber_limit_and_unstarted_service(tmp_path):
    service = InstitutionalSignalService(tmp_path, engine_factory=FakeEngine)
    for _ in range(32):
        service.subscribe()
    with pytest.raises(RuntimeError, match='subscriber'):
        service.subscribe()
    with pytest.raises(RuntimeError, match='not running'):
        asyncio.run(service.configure(SignalConfig()))
    asyncio.run(service.close())


def test_registered_api_requires_operator_and_preserves_execution_settings(tmp_path, monkeypatch):
    approve(tmp_path / 'analytics')
    monkeypatch.setattr('desitraderpro.app.InstitutionalSignalService',
                        lambda directory, **policy: InstitutionalSignalService(directory, engine_factory=FakeEngine, **policy))
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        endpoint = '/api/v1/institutional'
        assert client.get(endpoint + '/snapshot').status_code == 401
        client.cookies.set('dtp_session', app.state.sessions.create('viewer'))
        assert client.get(endpoint + '/snapshot').status_code == 200
        assert client.post(endpoint + '/events', json=event().model_dump(mode='json')).status_code == 403
        assert client.put(endpoint + '/config', json={}).status_code == 403
        client.cookies.set('dtp_session', app.state.sessions.create('operator'))
        settings = {key: app.state.db.setting(key, None) for key in ('paused', 'live_enabled')}
        removed = client.post(endpoint + '/events', json=event().model_dump(mode='json'))
        assert removed.status_code == 422
        assert removed.json()['detail'] == 'EXTERNAL_WEBSITES_REMOVED'
        assert client.put(endpoint + '/config', json={'min_confidence': 70}).status_code == 200
        assert client.put(endpoint + '/config', json={'minimum_groups': 1}).status_code == 422
        assert client.post(endpoint + '/events', json=event(2, source='tradfye').model_dump(mode='json')).status_code == 422
        assert client.post(endpoint + '/events', json=event(2).model_dump(mode='json'),
                           headers={'Origin': 'https://heatcharting.com'}).status_code == 403
        assert {key: app.state.db.setting(key, None) for key in settings} == settings
        assert not app.state.supervisor if hasattr(app.state, 'supervisor') else True
    assert app.state.institutional.engine.closed


def test_websocket_rejects_cross_origin_and_streams_authenticated_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr('desitraderpro.app.InstitutionalSignalService',
                        lambda directory, **policy: InstitutionalSignalService(directory, engine_factory=FakeEngine, **policy))
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        endpoint = '/api/v1/institutional/stream'
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect(endpoint):
                pass
        assert rejected.value.code == 1008
        client.cookies.set('dtp_session', app.state.sessions.create('operator'))
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect(endpoint, headers={'Origin': 'https://tradfye.com'}):
                pass
        assert rejected.value.code == 1008
        with client.websocket_connect(endpoint, headers={'Origin': 'http://testserver'}) as stream:
            snapshot = stream.receive_json()
            assert snapshot['analysis_only']
            assert snapshot['external_websites_enabled'] is False
            assert snapshot['sources'] == []
        assert len(app.state.institutional.listeners) == 0


def test_real_engine_delivery_deduplication_and_configuration_persistence(tmp_path):
    approve(tmp_path)

    async def run():
        service = InstitutionalSignalService(tmp_path, engine_factory=SignalEngine)
        service.start()
        quote = event(1, kind='quote', quality='VERIFIED_QUOTE', price=None,
                      quantity=None, side=None, bid=100., ask=100.01)
        execution = event(2, quantity=7., side='SELL')
        assert (await service.submit(quote))['accepted']
        assert (await service.submit(execution))['accepted']
        assert (await service.submit(execution))['duplicate']
        snapshot = await service.snapshot()
        assert snapshot['signals'] == []  # Thin input cannot invent a qualifying signal.
        heat = next(row for row in snapshot['sources'] if row['source'] == 'heatcharting')
        assert heat['status'] == 'LIVE' and heat['field_timestamps']['trade']
        assert service.engine.sources['heatcharting']['flow'].snapshot()['delta'] == -7
        assert snapshot['latency']['strategy_ms']['samples'] == 2
        await service.configure(SignalConfig.model_validate({'min_confidence': 74}))
        await service.close()
        restored = InstitutionalSignalService(tmp_path, engine_factory=SignalEngine)
        assert restored.engine.config.min_confidence == 74
        assert (await restored.snapshot())['signals'] == []
        await restored.close()

    asyncio.run(run())


def test_real_engine_application_boot_and_analysis_only_endpoint(tmp_path):
    approve(tmp_path / 'analytics')
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.cookies.set('dtp_session', app.state.sessions.create('operator'))
        initial = client.get('/api/v1/institutional/snapshot').json()
        assert initial['analysis_only'] and initial['signals'] == []
        assert initial['sources'] == []
        assert initial['external_websites_enabled'] is False
        assert initial['visual']['architecture'] == 'NINE_MAIN_STRATEGY_AGENTS'
        quote = event(1, kind='quote', quality='VERIFIED_QUOTE', price=None,
                      quantity=None, side=None, bid=100., ask=100.01)
        assert client.post('/api/v1/institutional/events', json=quote.model_dump(mode='json')).status_code == 422
        result = client.post('/api/v1/institutional/events', json=event(2).model_dump(mode='json'))
        assert result.status_code == 422
        assert result.json()['detail'] == 'EXTERNAL_WEBSITES_REMOVED'
        with client.websocket_connect('/api/v1/institutional/stream') as stream:
            snapshot = stream.receive_json()
            assert snapshot['sources'] == []
            assert snapshot['browser_observation'] == 'DISABLED'
            assert snapshot['signals'] == []
            assert len(snapshot['visual']['strategy_agents']) == 9
        assert app.state.db.setting('paused', False) is True
    assert app.state.institutional.engine.closed


def test_authenticated_permanent_history_and_capture_rejection(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        assert client.get('/api/v1/institutional/history').status_code == 401
        client.cookies.set('dtp_session', app.state.sessions.create('operator'))
        result = client.post('/api/v1/institutional/events', json=event(1).model_dump(mode='json'))
        assert result.status_code == 422
        rejected = client.get('/api/v1/institutional/history?kind=rejected').json()
        assert rejected and rejected[0]['status'] == 'REJECTED'
        assert client.get('/api/v1/institutional/history?kind=audit').json()[0]['stage'] == 'REJECTED'
        assert client.get('/api/v1/institutional/history?kind=unknown').status_code == 422
        assert client.get('/api/v1/institutional/history?limit=501').status_code == 422
        snapshot = client.get('/api/v1/institutional/snapshot').json()
        assert len(snapshot['agents']) == 9
        assert snapshot['signals'] == []


def test_high_frequency_shared_capture_distributes_each_event_once(tmp_path):
    approve(tmp_path)

    async def run():
        service = InstitutionalSignalService(tmp_path, engine_factory=SignalEngine)
        service.start()
        await service.configure(SignalConfig.model_validate({'max_age_ms': 10000}))
        stamp = datetime.now(timezone.utc)
        events = [event(index + 1, timestamp=stamp, quantity=1., side='BUY') for index in range(500)]
        results = await asyncio.gather(*(service.submit(item) for item in events))
        assert all(result['accepted'] for result in results)
        snapshot = await service.snapshot()
        assert snapshot['pipeline']['events_received'] == 500
        assert snapshot['pipeline']['events_processed'] == 500
        assert service.engine.sources['heatcharting']['flow'].snapshot()['delta'] == 500
        assert snapshot['delivery']['internal_errors'] == 0
        assert snapshot['signals'] == []
        assert next(row for row in snapshot['agents'] if row['id'] == 'delta')['events_processed'] == 500
        await service.close()

    asyncio.run(run())
