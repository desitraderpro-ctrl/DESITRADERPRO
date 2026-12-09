"""Bounded, source-only upstream reviews in an isolated Python subprocess.

The high-frequency engine never waits for an LLM. A completed review is a
proposal: the originating controller must revalidate its live deterministic
evidence before publishing it. This module has no broker interface.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import sqlite3
import sys
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import psutil
from pydantic import BaseModel, ConfigDict, Field, model_validator

from desitraderpro.security import Vault

from .ollama_runtime import LocalOllamaRuntime, managed_local_ollama

log = logging.getLogger(__name__)


def _kill_worker_descendants(pid: int) -> None:
    """Stop children owned by a review launcher, leaving the model server alone."""
    try:
        children = psutil.Process(pid).children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return
    for child in reversed(children):
        try:
            child.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    psutil.wait_procs(children, timeout=2)


INSTRUMENT_SOURCES = {'BTCUSDT': 'tradfye', 'XAUUSD': 'heatcharting'}
ORIGINAL_AGENTS = (
    'Market Analyst', 'Sentiment Analyst', 'News Analyst', 'Fundamentals Analyst',
    'Bull Researcher', 'Bear Researcher', 'Research Manager', 'Trader',
    'Aggressive Analyst', 'Conservative Analyst', 'Neutral Analyst',
    'Portfolio Manager',
)
PROVIDER_KEYS = {
    'openai': 'OPENAI_API_KEY', 'anthropic': 'ANTHROPIC_API_KEY', 'google': 'GOOGLE_API_KEY',
    'xai': 'XAI_API_KEY', 'deepseek': 'DEEPSEEK_API_KEY', 'qwen': 'DASHSCOPE_API_KEY',
    'qwen-cn': 'DASHSCOPE_CN_API_KEY', 'glm': 'ZHIPU_API_KEY', 'glm-cn': 'ZHIPU_CN_API_KEY',
    'minimax': 'MINIMAX_API_KEY', 'minimax-cn': 'MINIMAX_CN_API_KEY',
    'openrouter': 'OPENROUTER_API_KEY', 'mistral': 'MISTRAL_API_KEY', 'kimi': 'MOONSHOT_API_KEY',
    'groq': 'GROQ_API_KEY', 'nvidia': 'NVIDIA_API_KEY',
    'openai_compatible': 'OPENAI_COMPATIBLE_API_KEY', 'ollama': None,
}


class ReviewConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    enabled: bool = True
    provider: str = 'ollama'
    quick_model: str = Field('qwen3:1.7b', min_length=1, max_length=160)
    deep_model: str = Field('qwen3:1.7b', min_length=1, max_length=160)
    backend_url: str | None = 'http://127.0.0.1:11434/v1'
    timeout_seconds: int = Field(600, ge=10, le=1800)
    max_tokens: int = Field(128, ge=128, le=8192)
    max_debate_rounds: int = Field(1, ge=1, le=3)
    max_risk_rounds: int = Field(1, ge=1, le=3)
    max_tool_rounds: int = Field(2, ge=1, le=6)
    minimum_trigger_interval_ms: int = Field(3000, ge=0, le=120000)

    @model_validator(mode='after')
    def valid_settings(self):
        if self.provider not in PROVIDER_KEYS:
            raise ValueError('Unsupported TradingAgents provider')
        if any(c in self.quick_model + self.deep_model for c in '\r\n\x00'):
            raise ValueError('Invalid model identifier')
        if self.backend_url:
            parsed = urlparse(self.backend_url)
            local = parsed.hostname in {'127.0.0.1', 'localhost', '::1'}
            if (parsed.scheme not in {'http', 'https'} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment
                    or (parsed.scheme == 'http' and not local)):
                raise ValueError('Use HTTPS for remote model servers or HTTP for a local server')
            self.backend_url = self.backend_url.rstrip('/')
        if self.provider in {'ollama', 'openai_compatible'} and not self.backend_url:
            raise ValueError('A local or compatible model server URL is required')
        return self


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def runtime_python() -> Path | None:
    """Use a configured integration runtime; never scrape unrelated credentials."""
    configured = os.environ.get('DESITRADERPRO_TRADINGAGENTS_PYTHON')
    candidates = [Path(configured)] if configured else []
    root = project_root()
    manifest = root / 'vendor' / 'tradingagents-runtime.json'
    if manifest.is_file():
        try:
            value = json.loads(manifest.read_text(encoding='utf8')).get('python_executable')
            if value:
                candidates.append(Path(value))
        except (OSError, ValueError, TypeError):
            pass
    candidates.extend([
        root / 'vendor' / 'runtime' / 'Scripts' / 'python.exe',
        Path('D:/Codex/runtimes/desitraderpro-tradingagents/.venv/Scripts/python.exe'),
        Path.home() / 'Documents/Codex/product-toolkit/envs/tradingagents/Scripts/python.exe',
    ])
    return next((item for item in candidates if item.is_file()), None)


def repository_info() -> dict:
    manifest = project_root() / 'vendor' / 'tradingagents-runtime.json'
    try:
        saved = json.loads(manifest.read_text(encoding='utf8'))
    except (OSError, ValueError):
        saved = {}
    return {key: saved.get(key) for key in ('repository', 'version', 'commit', 'license')}


class TradingAgentsReviewService:
    def __init__(self, directory: Path, queue_limit: int = 16):
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.db = sqlite3.connect(directory / 'tradingagents-reviews.sqlite3', check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS config (instrument TEXT PRIMARY KEY, payload TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY, instrument TEXT, payload TEXT)')
        self.vault = Vault(directory / 'llm-vault')
        self.configs: dict[str, ReviewConfig] = {}
        self.generations: dict[str, int] = {}
        self.credentials: dict[str, str | None] = {}
        self.states: dict[str, dict] = {}
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=queue_limit)
        self.completed: deque = deque()
        self.seen: OrderedDict = OrderedDict()
        self.last_trigger: dict[str, float] = {}
        self.worker: asyncio.Task | None = None
        self.probes: set[asyncio.Task] = set()
        self.local_ollama = LocalOllamaRuntime()
        self.health_worker: asyncio.Task | None = None
        self.health_poll_seconds = 30
        self.process: asyncio.subprocess.Process | None = None
        self.closed = False
        self.running = False
        for instrument in INSTRUMENT_SOURCES:
            row = self.db.execute('SELECT payload FROM config WHERE instrument=?', (instrument,)).fetchone()
            saved = json.loads(row[0]) if row else {}
            self.configs[instrument] = ReviewConfig.model_validate(saved.get('config', {}))
            self.generations[instrument] = saved.get('generation', 0)
            self.credentials[instrument] = saved.get('credential_ref')
            previous = self.db.execute('SELECT payload FROM reviews WHERE instrument=? ORDER BY rowid DESC LIMIT 50',
                                       (instrument,)).fetchall()
            history = [json.loads(item[0]) for item in previous]
            self.states[instrument] = {
                'status': 'WAITING', 'error': None, 'error_code': None, 'available_models': [],
                'agents': [self._agent(name) for name in ORIGINAL_AGENTS], 'reviews': history,
                'last_review': history[0] if history else None, 'latency_ms': None,
                'provider_checked_at_ms': None, 'provider_status': 'UNCHECKED',
                'events_processed': 0, 'reviews_completed': 0, 'queue_rejections': 0,
            }

    @staticmethod
    def _agent(name):
        return {'name': name, 'status': 'WAITING', 'report': None, 'decision': None,
                'processing_ms': None, 'error': None, 'last_update_ms': None,
                'analysis_completed': 0}

    def start(self) -> None:
        if self.closed:
            raise RuntimeError('TradingAgents review service is closed')
        if self.running:
            return
        self.running = True
        self.worker = asyncio.create_task(self._run(), name='tradingagents-candidate-review')
        self.health_worker = asyncio.create_task(self._monitor_local_provider_health(), name='tradingagents-local-model-health')
        for instrument in INSTRUMENT_SOURCES:
            task = asyncio.create_task(self.probe(instrument), name=f'tradingagents-probe-{instrument}')
            self.probes.add(task)
            task.add_done_callback(self.probes.discard)

    def snapshot(self, instrument: str | None = None) -> dict:
        if instrument is None:
            return {key: self.snapshot(key) for key in INSTRUMENT_SOURCES}
        self._instrument(instrument)
        config = self.configs[instrument]
        result = copy.deepcopy(self.states[instrument])
        result.update(config.model_dump())
        result.update({'config_generation': self.generations[instrument],
                       'credential_configured': bool(self.credentials[instrument]),
                       'queue_size': self.queue.qsize(), 'repository': repository_info(),
                       'runtime': {'available': runtime_python() is not None,
                                   'python_executable': str(runtime_python() or '')}})
        if not config.enabled:
            result['status'] = 'DISABLED'
        if self.closed:
            result['status'] = 'STOPPED'
        return result

    @staticmethod
    def _instrument(instrument):
        if instrument not in INSTRUMENT_SOURCES:
            raise ValueError('Only BTCUSDT and XAUUSD are supported')

    async def configure(self, instrument: str, body: dict) -> dict:
        self._instrument(instrument)
        values = dict(body)
        key = values.pop('api_key', None)
        clear = values.pop('clear_api_key', False)
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 4096):
            raise ValueError('Invalid provider credential')
        if not isinstance(clear, bool) or key and clear:
            raise ValueError('Invalid credential update')
        config = ReviewConfig.model_validate(self.configs[instrument].model_dump() | values)
        old_ref = self.credentials[instrument]
        changed_provider = config.provider != self.configs[instrument].provider
        new_ref = self.vault.put(key) if key else None if clear or changed_provider else old_ref
        generation = self.generations[instrument] + 1
        payload = {'config': config.model_dump(), 'credential_ref': new_ref, 'generation': generation}
        try:
            self.db.execute('INSERT OR REPLACE INTO config VALUES (?,?)', (instrument, json.dumps(payload)))
            self.db.commit()
        except Exception:
            if new_ref and new_ref != old_ref:
                self.vault.delete(new_ref)
            raise
        self.configs[instrument] = config
        self.credentials[instrument] = new_ref
        self.generations[instrument] = generation
        if old_ref and old_ref != new_ref:
            self.vault.delete(old_ref)
        self.states[instrument].update(status='WAITING', error=None, error_code=None,
                                       provider_status='UNCHECKED', available_models=[])
        return self.snapshot(instrument)

    async def probe(self, instrument: str) -> dict:
        self._instrument(instrument)
        config = self.configs[instrument].model_copy(deep=True)
        generation = self.generations[instrument]
        state = self.states[instrument]
        status, code, models = 'AVAILABLE', None, []
        started = time.perf_counter()
        local_runtime = None
        try:
            if managed_local_ollama(config.model_dump()):
                local_runtime = await self.local_ollama.ensure(config.model_dump(), allowed=lambda:
                    generation == self.generations[instrument] and self.configs[instrument].enabled
                    and managed_local_ollama(self.configs[instrument].model_dump()))
            if config.provider not in {'ollama', 'openai_compatible', 'openai'}:
                status = 'CREDENTIAL_CONFIGURED' if self.credentials[instrument] else 'CREDENTIAL_REQUIRED'
                code = None if self.credentials[instrument] else 'LLM_CREDENTIAL_REQUIRED'
            else:
                endpoint = config.backend_url or 'https://api.openai.com/v1'
                headers = {}
                if self.credentials[instrument]:
                    headers['Authorization'] = 'Bearer ' + self.vault.get(self.credentials[instrument])
                elif config.provider == 'openai':
                    raise PermissionError('Provider credential is required')
                async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
                    response = await client.get(endpoint + '/models', headers=headers)
                    response.raise_for_status()
                    if len(response.content) > 1024 * 1024:
                        raise ValueError('Model inventory exceeds limit')
                    data = response.json()
                    models = [item['id'] for item in data.get('data', [])[:500]
                              if isinstance(item, dict) and isinstance(item.get('id'), str)]
                    if not {config.quick_model, config.deep_model}.issubset(models):
                        status, code = 'MODEL_UNAVAILABLE', 'CONFIGURED_MODEL_NOT_INSTALLED'
        except PermissionError:
            status, code = 'CREDENTIAL_REQUIRED', 'LLM_CREDENTIAL_REQUIRED'
        except (OSError, httpx.HTTPError, ValueError, TypeError):
            status, code = 'DISCONNECTED', 'LLM_PROVIDER_UNAVAILABLE'
        if generation == self.generations[instrument]:
            if local_runtime is not None:
                state['ollama_runtime'] = local_runtime
            state.update(provider_status=status, provider_checked_at_ms=int(time.time() * 1000),
                         provider_probe_ms=(time.perf_counter() - started) * 1000, available_models=models)
            if state['status'] != 'RUNNING':
                state.update(status='WAITING' if not code else 'DISCONNECTED', error=code, error_code=code)
        return self.snapshot(instrument)

    async def _monitor_local_provider_health(self):
        """Retry only enabled default-local Ollama providers, never remote services."""
        while True:
            await asyncio.sleep(self.health_poll_seconds)
            for instrument in INSTRUMENT_SOURCES:
                if self.closed:
                    return
                if managed_local_ollama(self.configs[instrument].model_dump()):
                    try:
                        await self.probe(instrument)
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        log.error('LOCAL_OLLAMA_HEALTH_CHECK_FAILED type=%s', type(error).__name__)
                        self.states[instrument].update(provider_status='DISCONNECTED',
                                                       error='LOCAL_OLLAMA_HEALTH_CHECK_FAILED')

    async def enqueue(self, context: dict) -> dict:
        instrument = str(context.get('instrument', ''))
        self._instrument(instrument)
        if context.get('source') != INSTRUMENT_SOURCES[instrument] or context.get('timeframe') != 'M1':
            raise ValueError('Review context violates instrument/source routing')
        if not isinstance(context.get('candidate'), dict) or not context.get('candidate_id'):
            raise ValueError('A deterministic candidate identity is required')
        # JSON copy creates a real immutable boundary; no live controller dictionaries.
        serialized = json.dumps(context, allow_nan=False, default=str)
        if len(serialized.encode('utf8')) > 65536:
            raise ValueError('Review context exceeds 64 KiB; bound source evidence before review')
        if self.closed or not self.running:
            return {'accepted': False, 'reason': 'REVIEW_SERVICE_STOPPED'}
        config = self.configs[instrument]
        if not config.enabled:
            return {'accepted': False, 'reason': 'TRADINGAGENTS_REVIEW_DISABLED'}
        identity = (instrument, context['candidate_id'], context.get('config_generation'),
                    self.generations[instrument], context.get('candidate_version'))
        if identity in self.seen:
            return {'accepted': False, 'reason': 'REVIEW_ALREADY_REQUESTED'}
        now = time.monotonic()
        if ((now - self.last_trigger.get(instrument, -1e9)) * 1000
                < config.minimum_trigger_interval_ms):
            return {'accepted': False, 'reason': 'REVIEW_TRIGGER_COOLDOWN'}
        if self.queue.full() or len(self.completed) >= 128:
            self.states[instrument]['queue_rejections'] += 1
            return {'accepted': False, 'reason': 'REVIEW_QUEUE_FULL'}
        value = json.loads(serialized)
        value['review_config_generation'] = self.generations[instrument]
        value['review_id'] = hashlib.sha256(repr(identity).encode()).hexdigest()[:32]
        self.queue.put_nowait((value, config.model_dump(), self.credentials[instrument]))
        self.last_trigger[instrument] = now
        self.seen[identity] = True
        if len(self.seen) > 4096:
            self.seen.popitem(last=False)
        return {'accepted': True, 'review_id': value['review_id']}

    def drain_results(self) -> list[dict]:
        result = list(self.completed)
        self.completed.clear()
        for row in result:
            instrument = row['instrument']
            if (row['review_config_generation'] != self.generations[instrument]
                    or not self.configs[instrument].enabled):
                row.update(status='INVALIDATED', reason='REVIEW_CONFIGURATION_CHANGED')
        return result

    async def _run(self):
        while True:
            item = await self.queue.get()
            try:
                context, config, credential = item
                instrument = context['instrument']
                state = self.states[instrument]
                result: dict[str, Any]
                if context['review_config_generation'] != self.generations[instrument]:
                    result = {'status': 'INVALIDATED', 'reason': 'REVIEW_CONFIGURATION_CHANGED'}
                else:
                    state.update(status='RUNNING', error=None, error_code=None)
                    state['events_processed'] += 1
                    result = await self._execute(context, config, credential)
                if context['review_config_generation'] != self.generations[instrument]:
                    result.update(status='INVALIDATED', reason='REVIEW_CONFIGURATION_CHANGED')
                result.update({key: context.get(key) for key in
                               ('candidate_id', 'instrument', 'source', 'config_generation',
                                'review_config_generation', 'source_timestamp_ms', 'candidate_version',
                                'review_kind', 'observed_at_ms', 'source_timestamp_verified')})
                result.update(id=context['review_id'], completed_at_ms=int(time.time() * 1000),
                              created_at_ms=context.get('created_at_ms'),
                              candidate=copy.deepcopy(context['candidate']))
                result.setdefault('agents', [])
                result.setdefault('direction', None)
                for agent in result['agents']:
                    self._progress(instrument, agent)
                self.db.execute('INSERT OR REPLACE INTO reviews VALUES (?,?,?)',
                                (result['id'], instrument, json.dumps(result, allow_nan=False)))
                self.db.commit()
                self.completed.append(result)
                state['last_review'] = result
                state['reviews'].insert(0, result)
                del state['reviews'][50:]
                state['reviews_completed'] += 1
                state['latency_ms'] = result.get('latency_ms')
                error = result.get('error_code') if result['status'] == 'ERROR' else None
                state.update(status='ERROR' if error else 'WAITING', error=error, error_code=error)
                if result['status'] in {'ERROR', 'INVALIDATED'}:
                    identity = (instrument, context['candidate_id'], context.get('config_generation'),
                                context['review_config_generation'], context.get('candidate_version'))
                    self.seen.pop(identity, None)
                for agent in state['agents']:
                    if agent['status'] == 'RUNNING':
                        agent['status'] = 'ERROR' if error else 'WAITING'
                        agent['error'] = error
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.error('TRADINGAGENTS_REVIEW_INTERNAL_ERROR type=%s', type(error).__name__)
                instrument = context['instrument']
                code = 'TRADINGAGENTS_REVIEW_INTERNAL_ERROR'
                self.states[instrument].update(status='ERROR', error=code, error_code=code)
                for agent in self.states[instrument]['agents']:
                    if agent['status'] == 'RUNNING':
                        agent.update(status='ERROR', error=code)
                failed = {key: context.get(key) for key in
                          ('candidate_id', 'instrument', 'source', 'config_generation',
                           'review_config_generation', 'source_timestamp_ms', 'candidate_version',
                           'review_kind', 'observed_at_ms', 'source_timestamp_verified')}
                failed.update(id=context['review_id'], status='ERROR', reason=code,
                              error_code=code, agents=[], candidate=context['candidate'])
                self.completed.append(failed)
                identity = (instrument, context['candidate_id'], context.get('config_generation'),
                            context['review_config_generation'], context.get('candidate_version'))
                self.seen.pop(identity, None)
            finally:
                self.queue.task_done()

    async def _execute(self, context: dict, config: dict, credential: str | None) -> dict:
        began = time.perf_counter()
        python = runtime_python()
        if python is None:
            return {'status': 'ERROR', 'reason': 'TRADINGAGENTS_RUNTIME_UNAVAILABLE',
                    'error_code': 'TRADINGAGENTS_RUNTIME_UNAVAILABLE'}
        environment = os.environ.copy()
        # Only the explicitly configured credential enters this instrument's process.
        for name in {*filter(None, PROVIDER_KEYS.values()), 'AZURE_OPENAI_API_KEY',
                     'TRADINGAGENTS_LLM_PROVIDER', 'TRADINGAGENTS_QUICK_THINK_PROVIDER',
                     'TRADINGAGENTS_DEEP_THINK_PROVIDER', 'OLLAMA_BASE_URL'}:
            environment.pop(name, None)
        key_name = PROVIDER_KEYS[config['provider']]
        if credential and key_name:
            try:
                environment[key_name] = self.vault.get(credential)
            except (OSError, RuntimeError, ValueError):
                return {'status': 'ERROR', 'reason': 'LLM_CREDENTIAL_UNAVAILABLE',
                        'error_code': 'LLM_CREDENTIAL_UNAVAILABLE'}
        source = project_root()
        environment['PYTHONPATH'] = os.pathsep.join((str(source / 'vendor/TradingAgents'), str(source)))
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        environment['PYTHON_DOTENV_DISABLED'] = '1'
        environment['TRADINGAGENTS_NO_UPDATE_CHECK'] = '1'
        environment['LANGCHAIN_TRACING_V2'] = 'false'
        environment['LANGSMITH_TRACING'] = 'false'
        environment.pop('LANGCHAIN_API_KEY', None)
        environment.pop('LANGSMITH_API_KEY', None)
        work = self.directory / context['instrument']
        work.mkdir(parents=True, exist_ok=True)
        environment['TEMP'] = environment['TMP'] = str(work)
        flags: dict[str, Any] = {'creationflags': 0x08000000} if sys.platform == 'win32' else {}
        try:
            self.process = await asyncio.create_subprocess_exec(
                str(python), '-u', '-m', 'desitraderpro.institutional.tradingagents_worker',
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, cwd=work, env=environment,
                limit=262144, **flags)
            process = self.process
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(json.dumps({'context': context, 'config': config}).encode() + b'\n')
            await process.stdin.drain()
            process.stdin.close()
            result = None
            async with asyncio.timeout(config['timeout_seconds']):
                total = 0
                while line := await process.stdout.readline():
                    total += len(line)
                    if total > 2 * 1024 * 1024:
                        raise ValueError('Review output exceeds limit')
                    try:
                        message = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if message.get('type') == 'agent':
                        self._progress(context['instrument'], message.get('agent', {}))
                    elif message.get('type') == 'result':
                        result = message.get('result')
                code = await process.wait()
            if code or not isinstance(result, dict):
                return {'status': 'ERROR', 'reason': 'UPSTREAM_REVIEW_FAILED',
                        'error_code': 'UPSTREAM_REVIEW_FAILED'}
            result['latency_ms'] = (time.perf_counter() - began) * 1000
            return result
        except TimeoutError:
            return {'status': 'ERROR', 'reason': 'TRADINGAGENTS_REVIEW_TIMEOUT',
                    'error_code': 'TRADINGAGENTS_REVIEW_TIMEOUT',
                    'latency_ms': (time.perf_counter() - began) * 1000}
        except (OSError, ValueError, RuntimeError):
            return {'status': 'ERROR', 'reason': 'TRADINGAGENTS_RUNTIME_FAILED',
                    'error_code': 'TRADINGAGENTS_RUNTIME_FAILED'}
        finally:
            if self.process is not None:
                if self.process.returncode is None:
                    # Windows venv launchers may delegate the worker to a child
                    # interpreter. Stop only descendants of this owned worker.
                    if sys.platform == 'win32' and isinstance(self.process.pid, int):
                        await asyncio.to_thread(_kill_worker_descendants, self.process.pid)
                    try:
                        self.process.kill()
                    except ProcessLookupError:
                        pass
                await self.process.wait()
                self.process = None

    def _progress(self, instrument: str, value: dict):
        if not isinstance(value, dict) or not isinstance(value.get('name'), str):
            return
        agents = self.states[instrument]['agents']
        row = next((item for item in agents if item['name'] == value['name']), None)
        if row is None:
            row = self._agent(value['name'])
            agents.append(row)
        row.update({key: value[key] for key in
                    ('status', 'report', 'decision', 'processing_ms', 'error', 'data_availability')
                    if key in value})
        row['last_update_ms'] = int(time.time() * 1000)
        if row['status'] in {'COMPLETED', 'APPROVED', 'REJECTED', 'UNAVAILABLE'}:
            row['analysis_completed'] += 1

    async def close(self):
        if self.closed:
            return
        self.closed, self.running = True, False
        for task in self.probes:
            task.cancel()
        if self.probes:
            await asyncio.gather(*self.probes, return_exceptions=True)
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        if self.health_worker:
            self.health_worker.cancel()
            await asyncio.gather(self.health_worker, return_exceptions=True)
        self.db.close()
