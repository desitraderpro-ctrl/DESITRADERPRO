"""Authenticated analysis-only API; original vendor pages have no access bridge."""
import asyncio

from fastapi import Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from .models import MarketEvent, SignalConfig


def register_institutional(app, service, authenticated, operator, sessions):
    def ready():
        instance = service()
        if instance is None:
            raise HTTPException(503, 'Institutional signal service has not started')
        return instance

    @app.get('/api/v1/institutional/snapshot')
    async def snapshot(_=Depends(authenticated)):
        return await asyncio.to_thread(JSONResponse, await ready().snapshot())

    @app.get('/api/v1/institutional/history')
    async def history(kind: str = 'signals', offset: int = Query(0, ge=0, le=1000000),
                      limit: int = Query(100, ge=1, le=500),
                      signal_id: str | None = Query(None, max_length=80), _=Depends(authenticated)):
        if kind not in ('signals', 'rejected', 'audit'):
            raise HTTPException(422, 'Unknown history kind')
        return await ready().history(kind, offset, limit, signal_id)

    @app.put('/api/v1/institutional/config')
    async def configure(body: SignalConfig, _=Depends(operator)):
        try:
            return await ready().configure(body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.put('/api/v1/institutional/visual/config')
    async def configure_visual(body: dict, _=Depends(operator)):
        if len(body) > 32:
            raise HTTPException(422, 'Too many visual configuration fields')
        try:
            return await ready().configure_visual(body)
        except ValueError:
            raise HTTPException(422, 'Invalid visual analysis configuration') from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.get('/api/v1/institutional/visual/history')
    async def visual_history(kind: str = 'signals', offset: int = Query(0, ge=0, le=1000000),
                             limit: int = Query(100, ge=1, le=500), _=Depends(authenticated)):
        if kind not in ('signals', 'observations', 'decisions', 'notifications', 'rejected', 'audit', 'structures'):
            raise HTTPException(422, 'Unknown visual history kind')
        try:
            return await ready().visual_history(kind, offset, limit)
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.post('/api/v1/institutional/events')
    async def event(body: MarketEvent, _=Depends(operator)):
        try:
            result = await asyncio.wait_for(ready().submit(body), timeout=5)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None
        except TimeoutError:
            raise HTTPException(503, 'Event processing timeout; retry the same identity to avoid duplication') from None
        if not result.get('accepted', False):
            raise HTTPException(422, result.get('reason') or 'Market event rejected')
        return result

    def valid_instrument(instrument):
        from .dual_pipelines import pipeline_instrument
        try:
            return pipeline_instrument(instrument)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @app.put('/api/v1/institutional/pipelines/{instrument}/config')
    async def pipeline_configure(instrument: str, body: SignalConfig, _=Depends(operator)):
        try:
            return await ready().configure_pipeline(valid_instrument(instrument), body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.put('/api/v1/institutional/pipelines/{instrument}/visual/config')
    async def pipeline_visual_configure(instrument: str, body: dict, _=Depends(operator)):
        if len(body) > 32:
            raise HTTPException(422, 'Too many visual configuration fields')
        try:
            return await ready().configure_pipeline_visual(valid_instrument(instrument), body)
        except ValueError:
            raise HTTPException(422, 'Invalid instrument visual configuration') from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.get('/api/v1/institutional/pipelines/{instrument}/history')
    async def pipeline_history(instrument: str, kind: str = 'signals',
                               offset: int = Query(0, ge=0, le=1000000),
                               limit: int = Query(100, ge=1, le=500),
                               signal_id: str | None = Query(None, max_length=80),
                               _=Depends(authenticated)):
        if kind not in ('signals', 'rejected', 'audit'):
            raise HTTPException(422, 'Unknown history kind')
        return await ready().pipeline_history(valid_instrument(instrument), kind, offset, limit, signal_id)

    @app.get('/api/v1/institutional/pipelines/{instrument}/visual/history')
    async def pipeline_visual_history(instrument: str, kind: str = 'signals',
                                      offset: int = Query(0, ge=0, le=1000000),
                                      limit: int = Query(100, ge=1, le=500), _=Depends(authenticated)):
        if kind not in ('signals', 'observations', 'decisions', 'notifications', 'rejected', 'audit', 'structures'):
            raise HTTPException(422, 'Unknown visual history kind')
        return await ready().pipeline_visual_history(valid_instrument(instrument), kind, offset, limit)

    @app.put('/api/v1/institutional/pipelines/{instrument}/review/config')
    async def review_configure(instrument: str, body: dict, _=Depends(operator)):
        if len(body) > 32:
            raise HTTPException(422, 'Too many provider configuration fields')
        try:
            return await ready().configure_review(valid_instrument(instrument), body)
        except ValueError:
            raise HTTPException(422, 'Invalid TradingAgents provider configuration') from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.post('/api/v1/institutional/pipelines/{instrument}/review/probe')
    async def review_probe(instrument: str, _=Depends(operator)):
        try:
            return await ready().probe_review(valid_instrument(instrument))
        except ValueError:
            raise HTTPException(422, 'Invalid TradingAgents provider configuration') from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @app.websocket('/api/v1/institutional/stream')
    async def stream(ws: WebSocket):
        host, origin = ws.headers.get('host'), ws.headers.get('origin')
        if (not sessions.get(ws.cookies.get('dtp_session'))
                or origin and origin not in (f'http://{host}', f'https://{host}')
                or ws.headers.get('sec-fetch-site') == 'cross-site' or service() is None):
            await ws.close(code=1008)
            return
        instance = service()
        try:
            listener = instance.subscribe()
        except RuntimeError:
            await ws.close(code=1013)
            return
        await ws.accept()
        try:
            while sessions.get(ws.cookies.get('dtp_session')):
                await asyncio.wait_for(ws.send_json(await instance.snapshot()), timeout=2)
                try:
                    await asyncio.wait_for(listener.get(), timeout=2)
                except TimeoutError:
                    # Heartbeat refreshes stale status and notices revoked sessions.
                    pass
                # The one-item listener retains the latest revision while bursts
                # of broker ticks coalesce; analytical updates still arrive at 4 Hz.
                await asyncio.sleep(.25)
            await ws.close(code=1008)
        except (WebSocketDisconnect, TimeoutError, RuntimeError):
            pass
        finally:
            instance.unsubscribe(listener)
