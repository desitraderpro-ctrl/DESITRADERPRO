import asyncio
import io
import json
import time

from fastapi import Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ..microstructure.gate import config_hash
from .binance import SOURCE


class ConfirmationSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = False
    delta: bool = True
    imbalance: bool = True
    dom: bool = True
    absorption: bool = False
    exhaustion_warning: bool = True
    expiry_ms: int = Field(default=750, ge=100, le=750)
    quality_requirement: str = 'ACTUAL'


def register_orderflow(app, get_service, authenticated, operator, sessions):
    def service():
        value = get_service()
        if value is None:
            raise HTTPException(503, 'Order flow service is not started')
        return value

    def checked(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @app.get('/api/orderflow/sources')
    def sources(_=Depends(authenticated)):
        return {'sources': service().sources()}

    @app.get('/api/orderflow/status')
    def status(_=Depends(authenticated)):
        return {'sources': service().sources(), 'analytics': service().analytics.health(),
                'automatic_execution': False}

    @app.get('/api/orderflow/symbols')
    def symbols(_=Depends(authenticated)):
        return {'sources': service().sources()}

    @app.get('/api/orderflow/workspace/{symbol}')
    def workspace(symbol: str, source_id: str, seconds: int = 60, depth: int = 20, session: str = 'session', _=Depends(authenticated)):
        return checked(service().snapshot, source_id, symbol, seconds, depth, session)

    @app.get('/api/orderflow/visible-profile/{symbol}')
    def visible_profile(symbol: str, source_id: str, start_ms: int, end_ms: int, _=Depends(authenticated)):
        checked(service().validate_source, source_id, symbol)
        svc = service()
        if svc.marketdata and not svc.is_exchange(source_id):
            with svc.marketdata.lock:
                stream = svc.marketdata.streams.get((source_id, symbol))
                result = stream.range_profile(start_ms, end_ms) if stream else {'available': False, 'levels': []}
        else:
            result = checked(svc.analytics.range_profile, source_id, symbol, start_ms, end_ms)
        return {**result, 'source_id': source_id, 'symbol': symbol,
                'quantity_unit': service().quantity_unit(source_id)}

    @app.get('/api/orderflow/comparison/{symbol}')
    def comparison(symbol: str, source_id: str, _=Depends(authenticated)):
        svc = service()
        checked(svc.validate_source, source_id, symbol)
        if svc.is_exchange(source_id) or symbol.upper().find('BTC') < 0:
            raise HTTPException(422, 'Choose the actual broker BTCUSD instrument to compare with Binance BTCUSDT')
        broker = svc.analytics.snapshot(source_id, symbol)
        exchange = svc.analytics.snapshot(SOURCE, 'BTCUSDT')
        available = broker.get('price') is not None and exchange.get('price') is not None and broker['status'] in ('LIVE', 'ESTIMATED') and exchange['status'] == 'LIVE'
        return {'broker_source_id': source_id, 'broker_symbol': symbol, 'exchange_source_id': SOURCE,
                'exchange_symbol': 'BTCUSDT', 'status': 'AVAILABLE' if available else 'UNAVAILABLE',
                'broker_mid': broker.get('price'), 'exchange_mid': exchange.get('price'),
                'raw_quote_price_basis': broker['price'] - exchange['price'] if available else None,
                'broker_quote_ms': broker.get('last_ms'), 'exchange_quote_receive_ms': exchange.get('last_ms'),
                'time_basis': 'Latest received quotes; bookTicker supplies no original exchange timestamp',
                'quote_currency_limitation': 'Broker USD and Binance USDT quotes; no USD/USDT conversion assumed',
                'sources_combined': False, 'automatic_execution': False}

    # Register each chart route explicitly with a source requirement.
    for name, section in [('dom', 'dom'), ('footprint', 'footprint'), ('bid-ask', 'footprint'),
                          ('volume-profile', 'volume_profile'), ('cvd', 'cvd'), ('heatmap', 'heatmap'),
                          ('imbalance', 'imbalance'), ('absorption', 'analytics'), ('exhaustion', 'analytics')]:
        def make_endpoint(section, name):
            def endpoint(symbol: str, source_id: str, seconds: int = 60, depth: int = 20, session: str = 'session', _=Depends(authenticated)):
                snapshot = checked(service().snapshot, source_id, symbol, seconds, depth, session)
                data = snapshot[section]
                if name in ('absorption', 'exhaustion'):
                    data = {**data, 'events': [e for e in data['events'] if e['kind'] == name.upper()]}
                quality = ('EXCHANGE_LEVEL2' if service().is_exchange(source_id) else 'BROKER_DOM') if name in ('dom', 'heatmap', 'imbalance') else snapshot['data_quality']
                if name == 'volume-profile' and not service().is_exchange(source_id) and snapshot.get('configuration', {}).get('volume_source') == 'QUOTE_COUNT':
                    quality = 'ESTIMATED'
                return {'source_id': source_id, 'symbol': symbol, 'data_quality': quality,
                        'quantity_unit': snapshot['quantity_unit'], 'coverage': snapshot['coverage'], 'data': data}
            return endpoint
        app.add_api_route('/api/orderflow/' + name + '/{symbol}', make_endpoint(section, name), methods=['GET'])

    @app.patch('/api/orderflow/config/{symbol}')
    def configure(symbol: str, source_id: str, changes: dict, _=Depends(operator)):
        return {'configuration': checked(service().configure, source_id, symbol, changes), 'observed_window_reset': True}

    @app.put('/api/orderflow/confirmation/{symbol}')
    def confirmation(symbol: str, source_id: str, body: ConfirmationSettings, _=Depends(operator)):
        svc = service()
        checked(svc.validate_source, source_id, symbol)
        if service().is_exchange(source_id):
            raise HTTPException(422, 'Binance reference analytics cannot authorize or impersonate a broker confirmation')
        if body.quality_requirement != 'ACTUAL':
            raise HTTPException(422, 'Order flow confirmation requires actual source evidence')
        current = svc.analytics.snapshot(source_id, symbol)['configuration']
        selected = [name for name, enabled in [('delta', body.delta), ('book', body.imbalance or body.dom),
                                               ('absorption', body.absorption)] if enabled]
        if body.enabled and not selected:
            raise HTTPException(422, 'Select at least one confirmation factor')
        settings = {**current, 'execution_veto': body.enabled, 'allow_estimated_filter': False,
                    'max_age_ms': body.expiry_ms}
        if selected:
            settings.update(filter_required=selected, filter_weights={k: 1. for k in selected})
        config = checked(svc.analytics.configure, source_id, symbol, settings)
        svc.db.set_setting('micro_veto:' + source_id + ':' + symbol, {
            'enabled': body.enabled, 'config_hash': config_hash(config), 'orderflow': body.model_dump()})
        svc.db.audit('operator', 'ORDERFLOW_CONFIRMATION_CONFIGURED', payload={'source_id': source_id, 'symbol': symbol, **body.model_dump()})
        return {'enabled': body.enabled, 'automatic_execution': False, 'existing_authorization_required': True}

    @app.get('/api/orderflow/history/{symbol}')
    def history(symbol: str, source_id: str, start_ms: int = 0, end_ms: int = 4102444800000, count: int = 5000, _=Depends(authenticated)):
        return {'source_id': source_id, 'symbol': symbol, 'records': checked(service().records, source_id, symbol, start_ms, end_ms, count),
                'coverage': 'Actual bounded recordings; no missing history filled'}

    @app.get('/api/orderflow/replay/{symbol}')
    def replay(symbol: str, source_id: str, start_ms: int, end_ms: int, seconds: int = 60, count: int = 5000, _=Depends(authenticated)):
        return checked(service().replay, source_id, symbol, start_ms, end_ms, seconds, count)

    @app.post('/api/orderflow/historical-trades/{symbol}')
    async def historical_trades(symbol: str, source_id: str, start_ms: int, end_ms: int, count: int = 10000, _=Depends(operator)):
        checked(service().validate_source, source_id, symbol)
        if not service().is_exchange(source_id):
            raise HTTPException(422, 'Select a supported Binance Spot source')
        return await asyncio.to_thread(checked, service().import_exchange_history, start_ms, end_ms, count, source_id)

    @app.get('/api/orderflow/export/{symbol}')
    def export(symbol: str, source_id: str, start_ms: int = 0, end_ms: int = 4102444800000, count: int = 10000, _=Depends(authenticated)):
        import pandas as pd
        records = checked(service().records, source_id, symbol, start_ms, end_ms, count)
        frame = pd.DataFrame([{'source_id': source_id, 'symbol': symbol, 'kind': r['kind'],
            'time_msc': r['time_msc'], 'payload_json': json.dumps(r['payload'], allow_nan=False)} for r in records],
            columns=['source_id', 'symbol', 'kind', 'time_msc', 'payload_json'])
        output = io.BytesIO()
        frame.to_parquet(output, engine='pyarrow', index=False)
        output.seek(0)
        return StreamingResponse(output, media_type='application/vnd.apache.parquet',
                                 headers={'Content-Disposition': 'attachment; filename="orderflow-recorded.parquet"'})

    def delta(previous, current):
        updates = {k: v for k, v in current.items() if k not in ('footprint', 'cvd', 'dom', 'heatmap', 'imbalance') and previous.get(k) != v}
        for key in ('footprint', 'cvd', 'dom', 'heatmap', 'imbalance'):
            if previous.get(key) == current.get(key):
                continue
            value = current.get(key, {})
            if key == 'footprint':
                old_bars = {b['time']: b for b in previous.get(key, {}).get('bars', [])}
                updates[key] = {**{k: v for k, v in value.items() if k not in ('bars', 'periods', 'tape')},
                    'upsert_bars': [b for b in value.get('bars', []) if old_bars.get(b['time']) != b],
                    'retain_bar_times': [b['time'] for b in value.get('bars', [])]}
            elif key == 'heatmap':
                last = previous.get(key, {}).get('snapshots', [{}])[-1].get('time_msc', 0) if previous.get(key, {}).get('snapshots') else 0
                updates[key] = {'status': value.get('status'), 'append_snapshots': [s for s in value.get('snapshots', []) if s['time_msc'] > last],
                                'retain_from_ms': value.get('snapshots', [{}])[0].get('time_msc', 0) if value.get('snapshots') else 0}
            else:
                updates[key] = value
        return updates

    async def stream(ws: WebSocket, symbol: str, source_id: str, seconds: int = 60, depth: int = 20, session: str = 'session'):
        origin, host = ws.headers.get('origin'), ws.headers.get('host')
        if not sessions.get(ws.cookies.get('dtp_session')) or (origin and origin not in (f'http://{host}', f'https://{host}')):
            await ws.close(code=1008)
            return
        try:
            service().validate_source(source_id, symbol)
        except (ValueError, HTTPException):
            await ws.close(code=1008)
            return
        await ws.accept()
        service().activate_source(source_id, symbol)
        previous, revision = None, 0
        try:
            while sessions.get(ws.cookies.get('dtp_session')):
                snapshot = await asyncio.to_thread(service().snapshot, source_id, symbol, seconds, depth, session)
                channel = ws.url.path.split('/')[2]
                selected = {'footprint': 'footprint', 'dom': 'dom', 'heatmap': 'heatmap', 'analytics': 'analytics'}.get(channel)
                if selected:
                    snapshot = {k: v for k, v in snapshot.items() if k in (
                        'source_id', 'source_label', 'symbol', 'status', 'data_quality',
                        'quantity_unit', 'served_at_ms', 'coverage', selected)}
                revision += 1
                event = {'type': 'snapshot' if previous is None else 'patch', 'revision': revision,
                         'source_id': source_id, 'symbol': symbol, 'sent_at_ms': int(time.time() * 1000),
                         'data': snapshot if previous is None else delta(previous, snapshot)}
                await asyncio.wait_for(ws.send_json(event), 2)
                previous = snapshot
                await asyncio.sleep(.25)
        except WebSocketDisconnect:
            return
        except (TimeoutError, ValueError):
            try:
                await ws.close()
            except Exception:
                # A transport that has already closed needs no second close.
                pass

    for route in ('orderflow', 'footprint', 'dom', 'heatmap', 'analytics'):
        app.add_api_websocket_route('/ws/' + route + '/{symbol}', stream)
