"""Local startup contracts; all processes and HTTP responses are test doubles."""
import asyncio
import subprocess
import sys
from functools import partial
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from desitraderpro.institutional import ollama_runtime
from desitraderpro.institutional.ollama_runtime import LocalOllamaRuntime, managed_local_ollama
from desitraderpro.institutional.tradingagents_review import TradingAgentsReviewService

LOCAL = {'enabled': True, 'provider': 'ollama', 'backend_url': 'http://127.0.0.1:11434/v1'}


def runtime(tmp_path):
    executable = tmp_path / 'ollama.exe'
    executable.touch()
    models = tmp_path / 'models'
    models.mkdir()
    return LocalOllamaRuntime(executable, models, startup_seconds=.1)


@pytest.mark.parametrize('patch', [
    {'enabled': False}, {'provider': 'openai'}, {'backend_url': None},
    {'backend_url': 'http://127.0.0.1:11435/v1'}, {'backend_url': 'http://localhost:11434/v1'},
    {'backend_url': 'https://remote.example/v1'}, {'backend_url': 'http://127.0.0.1:11434/v1?key=x'},
    {'backend_url': 'http://user:pass@127.0.0.1:11434/v1'},
])
def test_other_endpoints_and_disabled_reviews_cannot_start_local_process(tmp_path, patch):
    local = runtime(tmp_path)
    local._health = AsyncMock(side_effect=AssertionError('Unexpected HTTP action'))
    local._spawn = Mock(side_effect=AssertionError('Unexpected process action'))
    result = asyncio.run(local.ensure(LOCAL | patch))
    assert result['status'] == 'NOT_MANAGED'
    local._health.assert_not_called()
    local._spawn.assert_not_called()


@pytest.mark.parametrize('endpoint', ['http://127.0.0.1:11434', 'http://127.0.0.1:11434/v1/'])
def test_exact_default_local_endpoints_are_supported(endpoint):
    assert managed_local_ollama(LOCAL | {'backend_url': endpoint})


def test_existing_server_is_reused_even_when_the_bundled_binary_is_missing(tmp_path):
    local = runtime(tmp_path)
    local.executable.unlink()
    local._health = AsyncMock(return_value='AVAILABLE')
    local._spawn = Mock()
    result = asyncio.run(local.ensure(LOCAL))
    assert result['available'] and result['reason'] == 'LOCAL_OLLAMA_ALREADY_AVAILABLE'
    local._spawn.assert_not_called()


def test_occupied_or_unresponsive_address_is_not_replaced(tmp_path):
    local = runtime(tmp_path)
    local._health = AsyncMock(return_value='OCCUPIED')
    local._spawn = Mock()
    result = asyncio.run(local.ensure(LOCAL))
    assert not result['available'] and result['reason'] == 'LOCAL_MODEL_ADDRESS_OCCUPIED'
    local._spawn.assert_not_called()


@pytest.mark.parametrize('missing,reason', [('executable', 'OLLAMA_RUNTIME_UNAVAILABLE'),
                                           ('models', 'OLLAMA_MODELS_DIRECTORY_UNAVAILABLE')])
def test_missing_installation_is_truthful_without_creating_or_downloading(tmp_path, missing, reason):
    local = runtime(tmp_path)
    (local.executable.unlink if missing == 'executable' else local.models.rmdir)()
    local._health = AsyncMock(return_value='DISCONNECTED')
    local._spawn = Mock()
    result = asyncio.run(local.ensure(LOCAL))
    assert result['reason'] == reason and not result['available']
    local._spawn.assert_not_called()


def test_success_requires_observed_health_after_start(tmp_path):
    local = runtime(tmp_path)
    local._health = AsyncMock(side_effect=['DISCONNECTED', 'DISCONNECTED', 'AVAILABLE'])
    process = Mock()
    process.poll.return_value = None
    local._spawn = Mock(return_value=process)
    result = asyncio.run(local.ensure(LOCAL))
    assert result['available'] and result['reason'] == 'LOCAL_OLLAMA_STARTED'
    assert result['start_attempts'] == 1
    process.kill.assert_not_called()
    process.terminate.assert_not_called()


def test_failed_start_has_cooldown_and_can_retry_after_cooldown(tmp_path):
    async def run():
        local = runtime(tmp_path)
        local._health = AsyncMock(return_value='DISCONNECTED')
        local._spawn = Mock(side_effect=OSError('test-only launch failure'))
        assert (await local.ensure(LOCAL))['reason'] == 'OLLAMA_START_FAILED'
        assert (await local.ensure(LOCAL))['reason'] == 'OLLAMA_START_COOLDOWN'
        assert local._spawn.call_count == 1
        local.last_start -= 61
        assert (await local.ensure(LOCAL))['reason'] == 'OLLAMA_START_FAILED'
        assert local._spawn.call_count == 2
    asyncio.run(run())


def test_startup_timeout_is_bounded_and_does_not_spawn_a_second_live_process(tmp_path):
    async def run():
        local = runtime(tmp_path)
        local._health = AsyncMock(return_value='DISCONNECTED')
        process = Mock()
        process.poll.return_value = None
        local._spawn = Mock(return_value=process)
        result = await asyncio.wait_for(local.ensure(LOCAL), timeout=1)
        assert result['reason'] == 'OLLAMA_START_TIMEOUT' and not result['available']
        assert (await local.ensure(LOCAL))['reason'] == 'OLLAMA_START_PENDING'
        assert local._spawn.call_count == 1
        process.kill.assert_not_called()
        process.terminate.assert_not_called()
    asyncio.run(run())


def test_exited_process_is_not_reported_as_running(tmp_path):
    local = runtime(tmp_path)
    local._health = AsyncMock(return_value='DISCONNECTED')
    process = Mock()
    process.poll.return_value = 1
    local._spawn = Mock(return_value=process)
    result = asyncio.run(local.ensure(LOCAL))
    assert result['reason'] == 'OLLAMA_START_EXITED' and not result['available']


def test_configuration_change_while_health_is_checked_prevents_launch(tmp_path):
    local = runtime(tmp_path)
    allowed = True

    async def health():
        nonlocal allowed
        allowed = False
        return 'DISCONNECTED'

    local._health = health
    local._spawn = Mock()
    result = asyncio.run(local.ensure(LOCAL, allowed=lambda: allowed))
    assert result['reason'] == 'OLLAMA_CONFIGURATION_CHANGED'
    local._spawn.assert_not_called()


def test_two_instruments_share_a_single_startup(tmp_path):
    async def run():
        local = runtime(tmp_path)
        started = False

        async def health():
            await asyncio.sleep(0)
            return 'AVAILABLE' if started else 'DISCONNECTED'

        def spawn():
            nonlocal started
            started = True
            process = Mock()
            process.poll.return_value = None
            return process

        local._health = health
        local._spawn = Mock(side_effect=spawn)
        results = await asyncio.gather(local.ensure(LOCAL), local.ensure(LOCAL))
        assert all(result['available'] for result in results)
        assert local._spawn.call_count == 1
    asyncio.run(run())


def test_hidden_server_process_uses_existing_models_and_has_no_pull_command(tmp_path, monkeypatch):
    local = runtime(tmp_path)
    popen = Mock()
    monkeypatch.setattr(ollama_runtime.subprocess, 'Popen', popen)
    local._spawn()
    args, kwargs = popen.call_args
    assert args[0] == [str(local.executable), 'serve']
    assert kwargs['env']['OLLAMA_MODELS'] == str(local.models)
    assert kwargs['env']['OLLAMA_HOST'] == '127.0.0.1:11434'
    assert kwargs['env']['OLLAMA_NO_CLOUD'] == 'true'
    assert kwargs['env']['OLLAMA_NUM_PARALLEL'] == '1'
    assert kwargs['stdin'] == kwargs['stdout'] == kwargs['stderr'] == subprocess.DEVNULL
    if sys.platform == 'win32':
        assert kwargs['creationflags'] & subprocess.CREATE_NO_WINDOW


@pytest.mark.parametrize('response,expected', [
    (httpx.Response(200, json={'version': 'test-only-version'}), 'AVAILABLE'),
    (httpx.Response(404, text='Different local server'), 'OCCUPIED'),
    (httpx.Response(200, text='invalid JSON'), 'OCCUPIED'),
    (httpx.ReadTimeout('test-only busy server'), 'OCCUPIED'),
    (httpx.ConnectError('test-only refused port'), 'DISCONNECTED'),
])
def test_http_health_preserves_busy_servers_and_distinguishes_refused_connections(monkeypatch, response, expected):
    original = httpx.AsyncClient

    def handler(request):
        assert str(request.url) == 'http://127.0.0.1:11434/api/version'
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(ollama_runtime.httpx, 'AsyncClient', partial(original, transport=httpx.MockTransport(handler)))
    assert asyncio.run(LocalOllamaRuntime()._health()) == expected


def test_probe_uses_launcher_and_reports_real_model_inventory_without_inference(tmp_path, monkeypatch):
    async def run():
        service = TradingAgentsReviewService(tmp_path)
        service.local_ollama.ensure = AsyncMock(return_value={'status': 'AVAILABLE', 'reason': 'LOCAL_OLLAMA_STARTED'})
        original = httpx.AsyncClient

        def handler(request):
            assert request.method == 'GET' and request.url.path == '/v1/models'
            return httpx.Response(200, json={'data': [{'id': 'qwen3:1.7b'}]})

        monkeypatch.setattr(httpx, 'AsyncClient', partial(original, transport=httpx.MockTransport(handler)))
        result = await service.probe('BTCUSDT')
        assert result['provider_status'] == 'AVAILABLE'
        assert result['available_models'] == ['qwen3:1.7b']
        assert result['ollama_runtime']['reason'] == 'LOCAL_OLLAMA_STARTED'
        service.local_ollama.ensure.assert_awaited_once()
        await service.close()
    asyncio.run(run())


def test_periodic_reconnection_checks_only_enabled_exact_local_ollama_and_closes_cleanly(tmp_path):
    async def run():
        service = TradingAgentsReviewService(tmp_path)
        await service.configure('XAUUSD', {'enabled': False})
        service.health_poll_seconds = .01
        service.probe = AsyncMock(return_value={})
        service.health_worker = asyncio.create_task(service._monitor_local_provider_health())
        await asyncio.sleep(.04)
        assert service.probe.await_count >= 1
        assert all(call.args == ('BTCUSDT',) for call in service.probe.await_args_list)
        await service.close()
        assert service.health_worker.done()
    asyncio.run(run())
