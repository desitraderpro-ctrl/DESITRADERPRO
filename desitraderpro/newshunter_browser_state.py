"""Credential-free commands between the dashboard and the official browser view."""
import threading
import time
from collections import deque
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

OFFICIAL_ORIGIN = 'https://newshunterfx.com'
OFFICIAL_TERMINAL = OFFICIAL_ORIGIN + '/terminal.html'
OFFICIAL_LOGIN = OFFICIAL_ORIGIN + '/#/login'


def official_navigation(address: str) -> bool:
    try:
        url = urlsplit(address)
        return (url.scheme == 'https' and url.hostname in ('newshunterfx.com', 'www.newshunterfx.com')
                and not url.username and not url.password and url.port in (None, 443))
    except ValueError:
        return False


class BrowserLayout(BaseModel):
    model_config = ConfigDict(extra='forbid')
    visible: bool
    x: float = Field(default=0, ge=-10000, le=10000, allow_inf_nan=False)
    y: float = Field(default=0, ge=-10000, le=10000, allow_inf_nan=False)
    width: float = Field(default=0, ge=0, le=10000, allow_inf_nan=False)
    height: float = Field(default=0, ge=0, le=10000, allow_inf_nan=False)
    symbol: Literal['BTCUSD', 'XAUUSD'] = 'BTCUSD'


class BrowserAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['signin', 'terminal', 'reload', 'back']


class NewsHunterBrowserState:
    def __init__(self):
        self.lock = threading.Lock()
        self.available = False
        self.layout = BrowserLayout(visible=False)
        self.deadline = 0.0
        self.commands: deque[str] = deque(maxlen=8)
        self.loading = False
        self.error = ''
        self.page = 'terminal'

    def attach(self):
        with self.lock:
            self.available = True

    def update(self, body: BrowserLayout):
        with self.lock:
            self.layout = body
            self.deadline = time.monotonic() + 3

    def command(self, body: BrowserAction):
        with self.lock:
            if not self.available:
                return False
            self.commands.append(body.action)
            return True

    def drain(self):
        with self.lock:
            commands = list(self.commands)
            self.commands.clear()
            layout = self.layout.model_copy()
            if time.monotonic() > self.deadline:
                layout.visible = False
            return layout, commands

    def status(self, *, loading=None, error=None, page=None):
        with self.lock:
            if loading is not None:
                self.loading = loading
            if error is not None:
                self.error = error
            if page is not None:
                self.page = page

    def snapshot(self):
        with self.lock:
            return {'available': self.available, 'loading': self.loading, 'error': self.error,
                    'page': self.page, 'official_origin': OFFICIAL_ORIGIN,
                    'session_persistent': self.available}
