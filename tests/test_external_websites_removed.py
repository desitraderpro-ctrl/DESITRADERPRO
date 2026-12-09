"""Isolated removal checks, with no real websites, accounts, or orders."""
import asyncio
from unittest.mock import Mock

from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.institutional.service import InstitutionalSignalService


def test_app_disables_website_capture_even_after_saved_config_is_enabled(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        service = app.state.institutional
        assert service.website_observations is False
        client.cookies.set('dtp_session', app.state.sessions.create('operator'))
        snapshot = client.get('/api/v1/institutional/snapshot').json()
        assert snapshot['external_websites_enabled'] is False
        assert snapshot['browser_data_extraction'] is False
        assert snapshot['visual']['delivery']['status'] == 'DISABLED'
        for source in ('heatcharting', 'tradfye'):
            assert not service.offer_visual({'source': source, 'text': 'ISOLATED_REMOVED_SOURCE'})
        response = client.put('/api/v1/institutional/visual/config', json={'enabled': True},
                              headers={'Origin': 'http://testserver'})
        assert response.status_code == 200
        assert service.visual_capture_config['enabled'] is False
        assert not service.visual_pending


def test_disabled_websites_keep_archived_provenance_and_broker_mailbox(tmp_path):
    async def run():
        service = InstitutionalSignalService(tmp_path, website_observations=False)
        gold = service.dual.visuals['XAUUSD']
        gold._persist('signals', {'id': 'ISOLATED_ARCHIVE', 'created_at_ms': 1,
            'status': 'EXPIRED', 'source_websites': ['heatcharting'], 'origin': 'VISUAL_STRATEGY'})
        gold.db.commit()
        quote, bars = Mock(return_value={}), Mock(return_value={})
        gold.observe_broker_quote, gold.observe_broker_bars = quote, bars
        service.start()
        try:
            assert service.offer_broker_quote({'id': 'ISOLATED_QUOTE'})
            assert service.offer_broker_bars({'id': 'ISOLATED_BARS'})
            await asyncio.sleep(0)
            await asyncio.wait_for(service.queue.join(), 3)
            quote.assert_called_once_with({'id': 'ISOLATED_QUOTE'})
            bars.assert_called_once_with({'id': 'ISOLATED_BARS'})
            history = await service.visual_history()
            assert any(row['id'] == 'ISOLATED_ARCHIVE' and row['source_websites'] == ['heatcharting'] for row in history)
        finally:
            await service.close()
    asyncio.run(run())
