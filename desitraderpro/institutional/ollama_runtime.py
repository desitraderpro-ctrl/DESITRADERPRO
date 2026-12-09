"""Recover the installed local Ollama server without downloading models.

Only the explicitly configured default loopback endpoint is managed. A live
server is observed, never terminated or replaced. Server startup runs outside
the GUI/event-processing thread and is limited by a shared service cooldown.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

OLLAMA_EXECUTABLE = Path('D:/Codex/runtimes/ollama/v0.40.16-cpu/ollama.exe')
OLLAMA_MODELS = Path('D:/Codex/runtimes/ollama/models')
LOCAL_ENDPOINTS = {'http://127.0.0.1:11434', 'http://127.0.0.1:11434/v1'}


def managed_local_ollama(config: dict) -> bool:
    """Remote endpoints, other ports/providers and disabled reviews stay external."""
    if config.get('enabled') is not True or config.get('provider') != 'ollama':
        return False
    endpoint = config.get('backend_url')
    if not isinstance(endpoint, str) or endpoint.rstrip('/') not in LOCAL_ENDPOINTS:
        return False
    parsed = urlparse(endpoint)
    return (parsed.scheme == 'http' and parsed.hostname == '127.0.0.1'
            and parsed.port == 11434 and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment)


class LocalOllamaRuntime:
    def __init__(self, executable: Path = OLLAMA_EXECUTABLE, models: Path = OLLAMA_MODELS,
                 cooldown_seconds: float = 60, startup_seconds: float = 5):
        self.executable = executable
        self.models = models
        self.cooldown_seconds = max(1, cooldown_seconds)
        self.startup_seconds = min(15, max(.1, startup_seconds))
        self.lock = asyncio.Lock()
        self.last_start: float | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.start_attempts = 0

    async def _health(self) -> str:
        try:
            # Windows can take about two seconds to report a refused loopback
            # connection. A one-second connect budget misclassified an absent
            # server as an occupied address and prevented authorized recovery.
            async with httpx.AsyncClient(timeout=httpx.Timeout(3, read=1, write=1, pool=1),
                                         follow_redirects=False, trust_env=False) as client:
                response = await client.get('http://127.0.0.1:11434/api/version')
            if response.is_success and len(response.content) <= 8192:
                body = response.json()
                if isinstance(body, dict) and isinstance(body.get('version'), str) and body['version']:
                    return 'AVAILABLE'
            # A listener already owns the address. Do not try to replace it.
            return 'OCCUPIED'
        except (ValueError, TypeError):
            return 'OCCUPIED'
        except httpx.ConnectTimeout:
            return 'DISCONNECTED'
        except httpx.TimeoutException:
            # A busy listener may already be running the user's server.
            return 'OCCUPIED'
        except (OSError, httpx.ConnectError):
            return 'DISCONNECTED'
        except httpx.HTTPError:
            return 'OCCUPIED'

    def _spawn(self) -> subprocess.Popen[bytes]:
        environment = os.environ.copy()
        environment.update(OLLAMA_HOST='127.0.0.1:11434', OLLAMA_MODELS=str(self.models),
                           OLLAMA_NUM_PARALLEL='1', OLLAMA_MAX_LOADED_MODELS='1',
                           OLLAMA_CONTEXT_LENGTH='8192', OLLAMA_NO_CLOUD='true')
        flags: dict[str, Any] = {}
        if sys.platform == 'win32':
            flags['creationflags'] = subprocess.CREATE_NO_WINDOW
        return subprocess.Popen([str(self.executable), 'serve'], cwd=self.executable.parent,
                                env=environment, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)

    def _result(self, status: str, reason: str, available: bool = False) -> dict:
        remaining = max(0, self.cooldown_seconds - (time.monotonic() - self.last_start)) if self.last_start is not None else 0
        return {'status': status, 'reason': reason, 'available': available,
                'checked_at_ms': int(time.time() * 1000), 'start_attempts': self.start_attempts,
                'retry_after_ms': round(remaining * 1000), 'executable': str(self.executable),
                'model_directory': str(self.models)}

    async def ensure(self, config: dict, allowed: Callable[[], bool] | None = None) -> dict:
        if not managed_local_ollama(config):
            return self._result('NOT_MANAGED', 'LOCAL_OLLAMA_AUTOSTART_NOT_APPLICABLE')
        if allowed is not None and not allowed():
            return self._result('NOT_MANAGED', 'OLLAMA_CONFIGURATION_CHANGED')
        health = await self._health()
        if health == 'AVAILABLE':
            return self._result('AVAILABLE', 'LOCAL_OLLAMA_ALREADY_AVAILABLE', True)
        if health == 'OCCUPIED':
            return self._result('UNAVAILABLE', 'LOCAL_MODEL_ADDRESS_OCCUPIED')
        async with self.lock:
            if allowed is not None and not allowed():
                return self._result('NOT_MANAGED', 'OLLAMA_CONFIGURATION_CHANGED')
            # A second instrument may have completed startup while this one waited.
            health = await self._health()
            if health == 'AVAILABLE':
                return self._result('AVAILABLE', 'LOCAL_OLLAMA_ALREADY_AVAILABLE', True)
            if health == 'OCCUPIED':
                return self._result('UNAVAILABLE', 'LOCAL_MODEL_ADDRESS_OCCUPIED')
            if not self.executable.is_file():
                return self._result('UNAVAILABLE', 'OLLAMA_RUNTIME_UNAVAILABLE')
            if not self.models.is_dir():
                return self._result('UNAVAILABLE', 'OLLAMA_MODELS_DIRECTORY_UNAVAILABLE')
            if self.process is not None and self.process.poll() is None:
                return self._result('DISCONNECTED', 'OLLAMA_START_PENDING')
            if self.last_start is not None and time.monotonic() - self.last_start < self.cooldown_seconds:
                return self._result('DISCONNECTED', 'OLLAMA_START_COOLDOWN')
            # Recheck after awaited health calls immediately before the side effect.
            if allowed is not None and not allowed():
                return self._result('NOT_MANAGED', 'OLLAMA_CONFIGURATION_CHANGED')
            self.last_start = time.monotonic()
            self.start_attempts += 1
            try:
                self.process = await asyncio.to_thread(self._spawn)
            except (OSError, ValueError, subprocess.SubprocessError):
                return self._result('DISCONNECTED', 'OLLAMA_START_FAILED')
            try:
                async with asyncio.timeout(self.startup_seconds):
                    while True:
                        health = await self._health()
                        if health == 'AVAILABLE':
                            return self._result('AVAILABLE', 'LOCAL_OLLAMA_STARTED', True)
                        if self.process.poll() is not None:
                            return self._result('DISCONNECTED', 'OLLAMA_START_EXITED')
                        if health == 'OCCUPIED':
                            return self._result('UNAVAILABLE', 'LOCAL_MODEL_ADDRESS_OCCUPIED')
                        await asyncio.sleep(.2)
            except TimeoutError:
                return self._result('DISCONNECTED', 'OLLAMA_START_TIMEOUT')
