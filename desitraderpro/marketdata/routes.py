import asyncio
import csv
import io
import json
import queue
import time
from uuid import uuid4

from fastapi import Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .providers import BIQUOTE_SOURCE


class PaperOrder(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    source_id: str
    symbol: str
    side: str
    volume: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    take_profit: float = Field(gt=0)
    idempotency_key: str = Field(min_length=8, max_length=100)


def register_marketdata(app, get_service, get_supervisor, authenticated, operator):
    def service():
        svc = get_service()
        if svc is None:
            raise HTTPException(503, 'Market data service is unavailable')
        return svc

    def checked(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, 'Invalid market-data settings, instrument or range') from None

    def validate(source, symbol):
        if source == BIQUOTE_SOURCE and symbol == 'XAUUSD':
            return
        if (source, symbol) not in service().analytics.specs:
            raise HTTPException(422, 'Select an exact discovered broker symbol')

    @app.get('/api/marketdata/diagnostics')
    def diagnostics(_=Depends(authenticated)):
        return service().diagnostics()

    @app.get('/api/marketdata/diagnostics/export')
    def diagnostic_export(_=Depends(authenticated)):
        return StreamingResponse(iter([json.dumps(service().diagnostics(), indent=2)]), media_type='application/json',
                                 headers={'Content-Disposition': 'attachment; filename="market-data-diagnostics.json"'})

    @app.patch('/api/marketdata/config')
    async def configure(changes: dict, _=Depends(operator)):
        try:
            return await service().update(changes)
        except ValueError:
            raise HTTPException(422, 'Invalid configuration; only existing XM accounts may be primary') from None

    @app.get('/api/marketdata/comparison')
    def comparison(_=Depends(authenticated)):
        return service().comparison()

    @app.get('/api/marketdata/ticks')
    def ticks(source_id: str, symbol: str, start_ms: int = 0, end_ms: int = 4102444800000, count: int = 1000, _=Depends(authenticated)):
        validate(source_id, symbol)
        return {'records': checked(service().records, source_id, symbol, start_ms, end_ms, count)}

    @app.get('/api/marketdata/export.csv')
    def export(source_id: str, symbol: str, start_ms: int = 0, end_ms: int = 4102444800000, count: int = 10000, _=Depends(authenticated)):
        validate(source_id, symbol)
        rows = checked(service().records, source_id, symbol, start_ms, end_ms, count)
        output = io.StringIO()
        keys = ['source', 'source_id', 'symbol', 'timestamp_utc', 'source_timestamp', 'received_timestamp_utc', 'bid', 'ask', 'last', 'tick_volume', 'real_volume', 'spread', 'flags', 'data_quality']
        writer = csv.DictWriter(output, fieldnames=keys, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("'"+v if isinstance(v, str) and v[:1] in ('=', '+', '-', '@') else v) for k, v in row['tick'].items()})
        return StreamingResponse(iter([output.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="market-ticks.csv"'})

    @app.post('/api/marketdata/history', status_code=202)
    async def history(source_id: str, symbol: str, start_ms: int, end_ms: int, count: int = 10000, _=Depends(operator)):
        validate(source_id, symbol)
        if not 0 < start_ms < end_ms <= int(time.time()*1000) or end_ms-start_ms > 3600000 or not 1 <= count <= 20000:
            raise HTTPException(422, 'Select up to one past hour and 1–20,000 records')
        svc, job_id = service(), str(uuid4())
        if source_id == BIQUOTE_SOURCE:
            try:
                rows = await asyncio.to_thread(svc.external.rest, '/api/XAUUSD/history?count='+str(min(count, 1000)))
                if not isinstance(rows, list):
                    raise ValueError('Unexpected provider history envelope')
                with svc.lock:
                    received = int(time.time()*1000)
                    kept = 0
                    from .normalization import TickNormalizer
                    normalizer = TickNormalizer()
                    for row in rows:
                        normalized = normalizer.normalize(source_id, row, received, historical=True)
                        if start_ms <= normalized['time_msc'] <= end_ms:
                            svc.ingest(source_id, row, received, historical=True)
                            kept += 1
                return {'job_id': job_id, 'state': 'COMPLETED', 'records': kept, 'coverage': 'Provider latest 1,000 records; requested interval may be absent'}
            except Exception:
                raise HTTPException(503, 'BiQuote history is unavailable or its response could not be verified') from None
        supervisor = get_supervisor()
        worker = supervisor.workers.get(source_id) if supervisor else None
        if not worker:
            raise HTTPException(409, 'Connect the existing broker worker first')
        if any(j.get('source_id') == source_id and j.get('state') == 'RUNNING' for j in svc.jobs.values()):
            raise HTTPException(409, 'A historical job is already running for this account')
        job = {'kind': 'tick_history', 'job_id': job_id, 'source_id': source_id, 'symbol': symbol, 'start_ms': start_ms, 'end_ms': end_ms, 'count': count}
        try:
            worker['commands'].put_nowait(job)
        except queue.Full:
            raise HTTPException(503, 'Broker command queue is full') from None
        svc.jobs[job_id] = {**job, 'state': 'RUNNING'}
        return svc.jobs[job_id]

    @app.post('/api/marketdata/backup')
    def backup(_=Depends(operator)):
        svc = service()
        destination = svc.store.backup(svc.store.path.parent / 'backups')
        return {'filename': destination.name, 'state': 'BACKED_UP'}

    @app.post('/api/marketdata/paper')
    def paper(body: PaperOrder, _=Depends(operator)):
        return checked(service().paper, body.source_id, body.symbol, body.side, body.volume, body.stop_loss, body.take_profit, body.idempotency_key)

    @app.get('/api/marketdata/paper')
    def paper_records(_=Depends(authenticated)):
        return {'mode': 'PAPER', 'records': service().paper_records(), 'broker_orders_sent': 0}
