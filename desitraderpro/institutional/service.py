"""Bounded asynchronous delivery of approved analysis events; no broker calls."""
import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .adapters import APPROVAL_FILENAME, AdapterRegistry, load_approvals
from .models import MarketEvent, SignalConfig

log = logging.getLogger(__name__)


@dataclass
class _Command:
    kind: str
    value: Any
    received_ms: int
    queued_at: float
    future: asyncio.Future | None


class InstitutionalSignalService:
    def __init__(self, directory: Path, queue_limit: int = 2048, engine_factory=None, *, website_observations=True):
        self.website_observations = website_observations
        if not 1 <= queue_limit <= 65536:
            raise ValueError('Signal queue capacity must be between 1 and 65536')
        dual_enabled = engine_factory is None
        if engine_factory is None:
            from .engine import SignalEngine
            engine_factory = SignalEngine
        directory.mkdir(parents=True, exist_ok=True)
        approvals, approval_error = load_approvals(directory / APPROVAL_FILENAME)
        self.registry = AdapterRegistry(approvals, approval_error)
        self.dual = None
        self.review: Any = None
        if dual_enabled:
            from .dual_pipelines import DualPipelineManager
            self.dual = DualPipelineManager(directory, approvals, approval_error, master_contract=True)
            self.engine = self.dual
            try:
                from .tradingagents_review import TradingAgentsReviewService
                # Retain optional research code, but register no additional
                # strategy or review signal generator in this nine-agent runtime.
                if not self.dual.master_contract:
                    self.review = TradingAgentsReviewService(directory / 'tradingagents')
                    self.dual.review = self.review
            except Exception as error:
                log.error('TRADINGAGENTS_REVIEW_STARTUP_FAILED type=%s', type(error).__name__)
        else:
            self.engine = engine_factory(
                SignalConfig.model_validate({}), approvals, directory / 'institutional-signals.sqlite3')
        self.queue: asyncio.Queue[_Command | None] = asyncio.Queue(maxsize=queue_limit)
        self.listeners: set[asyncio.Queue[int]] = set()
        self.worker: asyncio.Task | None = None
        self.timer: asyncio.Task | None = None
        self.running = False
        self.closed = False
        self.last_revision = -1
        self.queue_rejections = 0
        self.internal_errors = 0
        self.loop: asyncio.AbstractEventLoop | None = None
        self.visual_lock = threading.Lock()
        self.visual_pending: dict[tuple[str, str | None], dict] = {}
        self.visual_dispatch_scheduled = False
        self.visual_coalesced = 0
        self.visual_queue_rejections = 0
        self.visual_errors = 0
        self.visual_error: str | None = None
        self.visual_capture_config: dict = {'enabled': True, 'observation_interval_ms': 1000,
                                          'analysis_interval_ms': 1500}
        self.numeric_revision = 0
        self.visual_revision = 0
        self.visual = None
        try:
            from .visual_engine import VisualSignalEngine
            self.visual = self.dual.visual if self.dual else VisualSignalEngine(directory / 'institutional-visual.sqlite3')
            self.visual_capture_config = self.dual.capture_config() if self.dual else self.visual.snapshot()['config']
        except Exception as error:
            self.visual_error = 'VISUAL_ENGINE_STARTUP_FAILED'
            log.error('%s type=%s', self.visual_error, type(error).__name__)
        self._apply_capture_policy()

    def _apply_capture_policy(self):
        if not self.website_observations:
            self.visual_capture_config = {**self.visual_capture_config, 'enabled': False,
                                          'reason': 'EXTERNAL_WEBSITES_REMOVED'}

    def start(self) -> None:
        if self.closed:
            raise RuntimeError('Institutional signal service is closed')
        if self.running:
            return
        self.running = True
        self.loop = asyncio.get_running_loop()
        self.worker = asyncio.create_task(self._run(), name='institutional-signal-worker')
        self.timer = asyncio.create_task(self._maintenance(), name='institutional-signal-expiry')
        if self.review is not None:
            self.review.start()

    async def submit(self, event: MarketEvent) -> dict:
        received_ms = int(time.time() * 1000)
        normalization_start = time.perf_counter()
        try:
            if not self.website_observations:
                raise ValueError('EXTERNAL_WEBSITES_REMOVED')
            self.registry.validate(event)
        except ValueError as error:
            if hasattr(self.engine, 'record_capture_rejection'):
                await asyncio.to_thread(self.engine.record_capture_rejection, event, str(error))
            raise
        self.engine.record_latency('normalization_ms',
                                   (time.perf_counter() - normalization_start) * 1000)
        return await self._enqueue('event', event, received_ms)

    async def configure(self, config: SignalConfig) -> dict:
        return await self._enqueue('config', config)

    async def configure_pipeline(self, instrument: str, config: SignalConfig) -> dict:
        if self.dual is None:
            raise RuntimeError('Dual market analysis is unavailable')
        from .dual_pipelines import pipeline_instrument
        if config.primary_instrument != pipeline_instrument(instrument):
            raise ValueError('Configuration instrument must match its pipeline')
        return await self.configure(config)

    async def configure_pipeline_visual(self, instrument: str, body: dict) -> dict:
        from .dual_pipelines import pipeline_instrument
        if self.dual is None:
            raise RuntimeError('Dual market analysis is unavailable')
        return await self._enqueue('pipeline_visual_config', (pipeline_instrument(instrument), body))

    async def pipeline_history(self, instrument, kind='signals', offset=0, limit=100, signal_id=None):
        if self.dual is None:
            raise RuntimeError('Dual market analysis is unavailable')
        return await asyncio.to_thread(self.dual.history, kind, offset, limit, signal_id, instrument)

    async def pipeline_visual_history(self, instrument, kind='signals', offset=0, limit=100):
        from .dual_pipelines import pipeline_instrument
        if self.dual is None:
            raise RuntimeError('Dual market analysis is unavailable')
        return await asyncio.to_thread(self.dual.visuals[pipeline_instrument(instrument)].history,
                                       kind, offset, limit)

    async def configure_review(self, instrument, body):
        if self.review is None:
            raise RuntimeError('TradingAgents review service is unavailable')
        result = await self.review.configure(instrument, body)
        if self.dual is not None:
            self.dual.generations[instrument] += 1
        return result

    async def probe_review(self, instrument):
        if self.review is None:
            raise RuntimeError('TradingAgents review service is unavailable')
        return await self.review.probe(instrument)

    def offer_visual(self, payload: dict) -> bool:
        """Qt-only bounded mailbox. Vendor documents cannot call this bridge.

        Screens are observations, not exchange events: coalesce a delayed source's
        frames rather than accumulating an unbounded queue on the GUI thread.
        """
        if (not self.website_observations or not self.running or self.closed or self.loop is None or self.visual is None
                or not isinstance(payload, dict)
                or payload.get('source') not in ('heatcharting', 'tradfye')
                or not isinstance(payload.get('text', ''), str)
                or len(payload.get('text', '')) > 16000):
            return False
        with self.visual_lock:
            source = (payload['source'], payload.get('method'))
            if source in self.visual_pending:
                self.visual_coalesced += 1
            self.visual_pending[source] = dict(payload)
            if self.visual_dispatch_scheduled:
                return True
            self.visual_dispatch_scheduled = True
        try:
            self.loop.call_soon_threadsafe(self._dispatch_visual)
        except RuntimeError:
            with self.visual_lock:
                self.visual_pending.clear()
                self.visual_dispatch_scheduled = False
            return False
        return True

    def _dispatch_visual(self) -> None:
        with self.visual_lock:
            pending = self.visual_pending
            self.visual_pending = {}
            self.visual_dispatch_scheduled = False
        if not self.running or self.closed:
            return
        for payload in pending.values():
            try:
                self.queue.put_nowait(_Command('visual', payload, int(time.time() * 1000),
                                              time.perf_counter(), None))
            except asyncio.QueueFull:
                self.visual_queue_rejections += 1
                log.warning('VISUAL_OBSERVATION_QUEUE_FULL source=%s', payload['source'])

    async def configure_visual(self, config: dict) -> dict:
        if self.visual is None:
            raise RuntimeError(self.visual_error or 'Visual analysis is unavailable')
        return await self._enqueue('visual_config', config)

    def offer_broker_quote(self, payload: dict, *, kind='broker_quote') -> bool:
        """Internal read-only bridge; called after TickPipeline accepts a tick."""
        if not self.running or self.loop is None or self.dual is None:
            return False
        def dispatch():
            try:
                self.queue.put_nowait(_Command(kind, payload, int(time.time() * 1000),
                                              time.perf_counter(), None))
            except asyncio.QueueFull:
                self.visual_queue_rejections += 1
                log.warning('VISUAL_BROKER_QUOTE_QUEUE_FULL')
        self.loop.call_soon_threadsafe(dispatch)
        return True

    def offer_broker_bars(self, payload: dict) -> bool:
        return self.offer_broker_quote(payload, kind='broker_bars')

    async def visual_history(self, kind='signals', offset=0, limit=100) -> list:
        if self.visual is None:
            raise RuntimeError(self.visual_error or 'Visual analysis is unavailable')
        return await asyncio.to_thread(self.visual.history, kind, offset, limit)

    async def _enqueue(self, kind: str, value: Any, received_ms: int | None = None) -> dict:
        if not self.running:
            raise RuntimeError('Institutional signal service is not running')
        future = asyncio.get_running_loop().create_future()
        command = _Command(kind, value, received_ms if received_ms is not None else int(time.time() * 1000),
                           time.perf_counter(), future)
        try:
            self.queue.put_nowait(command)
        except asyncio.QueueFull:
            self.queue_rejections += 1
            raise RuntimeError('Signal input queue is full; retry the same event identity') from None
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # A timed-out caller may retry the identity while the accepted event
            # still drains. Consume any eventual error without cancelling work.
            future.add_done_callback(lambda completed: completed.exception()
                                     if not completed.cancelled() else None)
            raise

    def _notify(self, revision: int) -> None:
        if revision == self.last_revision:
            return
        started = time.perf_counter()
        self.last_revision = revision
        for listener in tuple(self.listeners):
            if listener.full():
                listener.get_nowait()
            listener.put_nowait(revision)
        self.engine.record_latency('publication_ms', (time.perf_counter() - started) * 1000)

    async def _run(self) -> None:
        while True:
            command = await self.queue.get()
            try:
                if command is None:
                    return
                self.engine.record_latency('queue_ms',
                                           (time.perf_counter() - command.queued_at) * 1000)
                if command.kind == 'event':
                    processor = getattr(self.engine, 'process_received', self.engine.process)
                    result = await asyncio.to_thread(processor, command.value,
                                                     received_ms=command.received_ms)
                    if (self.visual is not None and result.get('accepted')
                            and not result.get('duplicate') and command.value.kind == 'quote'):
                        try:
                            await asyncio.to_thread(self.visual.observe_verified_price, command.value)
                        except Exception as error:
                            self.visual_errors += 1
                            self.visual_error = 'VISUAL_VERIFIED_OUTCOME_FAILED'
                            log.error('%s type=%s', self.visual_error, type(error).__name__)
                elif command.kind == 'config':
                    result = {'config': await asyncio.to_thread(self.engine.configure, command.value)}
                elif command.kind == 'visual':
                    if self.visual is None:
                        continue
                    result = await asyncio.to_thread(self.visual.process, command.value)
                    self.visual_error = None
                elif command.kind == 'visual_config':
                    if self.visual is None:
                        raise RuntimeError('Visual analysis is unavailable')
                    config = await asyncio.to_thread(self.visual.configure, command.value)
                    self.visual_capture_config = self.dual.capture_config() if self.dual else dict(config)
                    self._apply_capture_policy()
                    result = {'config': config}
                elif command.kind == 'broker_quote':
                    if self.dual is None:
                        continue
                    result = await asyncio.to_thread(self.dual.visuals['XAUUSD'].observe_broker_quote,
                                                     command.value)
                elif command.kind == 'broker_bars':
                    if self.dual is None:
                        continue
                    result = await asyncio.to_thread(self.dual.visuals['XAUUSD'].observe_broker_bars,
                                                     command.value)
                elif command.kind == 'pipeline_visual_config':
                    if self.dual is None or self.visual is None:
                        raise RuntimeError('Dual market visual analysis is unavailable')
                    instrument, body = command.value
                    config = await asyncio.to_thread(self.dual.visuals[instrument].configure, body)
                    self.visual_capture_config = self.dual.capture_config()
                    self._apply_capture_policy()
                    result = {'instrument': instrument, 'config': config}
                else:
                    await asyncio.to_thread(self.engine.maintain)
                    if self.visual is not None:
                        await asyncio.to_thread(self.visual.maintain)
                    result = {}
                if self.dual is not None and self.review is not None:
                    for completed in self.review.drain_results():
                        await asyncio.to_thread(self.dual.complete_review, completed)
                    for context in await asyncio.to_thread(self.dual.review_contexts):
                        accepted = await self.review.enqueue(context)
                        if (accepted is False or isinstance(accepted, dict)
                                and not accepted.get('accepted', False)
                                and accepted.get('reason') != 'REVIEW_ALREADY_REQUESTED'):
                            self.dual.review_enqueue_failed(context)
                numeric_revision = getattr(self.engine, 'revision', None)
                if numeric_revision is None:
                    numeric_revision = (await asyncio.to_thread(self.engine.snapshot)).get('revision', 0)
                self.numeric_revision = int(numeric_revision)
                if self.visual is not None:
                    visual_revision = getattr(self.visual, 'revision', None)
                    if visual_revision is None:
                        visual_revision = (await asyncio.to_thread(self.visual.snapshot)).get('revision', 0)
                    self.visual_revision = int(visual_revision)
                revision = self.numeric_revision + self.visual_revision + self.visual_errors
                result['revision'] = revision
                self._notify(revision)
                if command.future is not None and not command.future.done():
                    command.future.set_result(result)
            except ValueError as error:
                if command is not None and command.kind in ('visual_config', 'pipeline_visual_config', 'config'):
                    if command.future is not None and not command.future.done():
                        command.future.set_exception(ValueError('Invalid visual analysis configuration'))
                else:
                    self.internal_errors += 1
                    self.visual_errors += 1
                    self.visual_error = 'INVALID_VISUAL_OBSERVATION'
                    fields = [str(item['loc'])+':'+item['type'] for item in error.errors(include_input=False)] if hasattr(error, 'errors') else []
                    log.error('%s type=%s command=%s fields=%s', self.visual_error, type(error).__name__,
                              command.kind if command else 'none', fields[:5])
                    if command is not None and command.future is not None and not command.future.done():
                        command.future.set_exception(RuntimeError('Institutional input validation failed'))
            except Exception as error:
                self.internal_errors += 1
                if command is not None and command.kind.startswith('visual'):
                    self.visual_errors += 1
                    self.visual_error = 'VISUAL_PROCESSING_FAILED'
                # Error type and stable code only. No market payload or credentials.
                log.error('INSTITUTIONAL_PROCESSING_FAILED type=%s', type(error).__name__)
                if command is not None and command.future is not None and not command.future.done():
                    command.future.set_exception(RuntimeError('Institutional processing failed; inspect source status'))
            finally:
                self.queue.task_done()

    async def _maintenance(self) -> None:
        while self.running:
            await asyncio.sleep(.5)
            if self.running:
                try:
                    self.queue.put_nowait(_Command('maintain', None, int(time.time() * 1000),
                                                  time.perf_counter(), None))
                except asyncio.QueueFull:
                    # The worker maintains every accepted event; retry expiry next tick.
                    pass

    async def snapshot(self) -> dict:
        result = await asyncio.to_thread(self.engine.snapshot)
        result['external_websites_enabled'] = self.website_observations
        if not (self.dual and self.dual.master_contract):
            result = self.registry.annotate(result)
        result['numerical_revision'] = result.get('revision', 0)
        if self.visual is not None:
            if self.dual is not None:
                captured = {instrument: row['visual']
                            for instrument, row in result['instrument_pipelines'].items()}
                result['visual'] = self.visual.snapshot(captured)
            else:
                result['visual'] = await asyncio.to_thread(self.visual.snapshot)
        else:
            result['visual'] = {'sources': {}, 'agents': [], 'signals': [], 'observations': [],
                                'decisions': [], 'notifications': [], 'performance': {},
                                'config': self.visual_capture_config, 'revision': 0}
        result['visual']['delivery'] = {'queue_rejections': self.visual_queue_rejections,
                                        'coalesced_frames': self.visual_coalesced,
                                        'errors': self.visual_errors,
                                        'error_code': self.visual_error,
                                        'status': 'ERROR' if self.visual_error else 'RUNNING' if self.running else 'STOPPED'}
        result['revision'] = result['numerical_revision'] + result['visual'].get('revision', 0) + self.visual_errors
        result['browser_data_extraction'] = self.website_observations
        result['browser_observation'] = 'VISIBLE_CONTENT_ONLY' if self.website_observations else 'DISABLED'
        if not self.website_observations:
            # Current broker routing is separate from the original provenance of
            # archived signals. Keep historical records intact.
            def broker_sources(rows):
                return [row | {'source': 'mt5', 'label': 'MT5 broker data'}
                        for row in rows if row.get('quote_source') == 'MT5']
            result['sources'] = broker_sources(result.get('sources', []))
            for pipeline in result.get('instrument_pipelines', {}).values():
                pipeline['source'] = 'mt5'
                pipeline['sources'] = broker_sources(pipeline.get('sources', []))
            result['visual']['delivery'].update(status='DISABLED', reason='EXTERNAL_WEBSITES_REMOVED')
        result['delivery'] = {'queued_events': self.queue.qsize(), 'queue_limit': self.queue.maxsize,
                              'queue_rejections': self.queue_rejections,
                              'internal_errors': self.internal_errors,
                              'publisher': 'EVENT_DRIVEN_BOUNDED_LATEST_REVISION'}
        return result

    async def history(self, kind='signals', offset=0, limit=100, signal_id=None) -> list:
        return await asyncio.to_thread(self.engine.history, kind, offset, limit, signal_id)

    def subscribe(self) -> asyncio.Queue[int]:
        if len(self.listeners) >= 32:
            raise RuntimeError('Signal subscriber limit reached')
        listener: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
        self.listeners.add(listener)
        return listener

    def unsubscribe(self, listener: asyncio.Queue[int]) -> None:
        self.listeners.discard(listener)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.running = False
        with self.visual_lock:
            self.visual_pending.clear()
        if self.timer:
            self.timer.cancel()
            try:
                await self.timer
            except asyncio.CancelledError:
                pass
        if self.worker:
            # Drain accepted events before closing the separate analysis store.
            await self.queue.put(None)
            await self.worker
        if self.review is not None:
            await self.review.close()
        self.listeners.clear()
        await asyncio.to_thread(self.engine.close)
        if self.visual is not None:
            await asyncio.to_thread(self.visual.close)
