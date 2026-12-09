"""Two provider-owned Terminal sessions and passive, credential-free observation."""

import ctypes
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from PySide6.QtCore import QFile, QIODevice, QObject, QRect, QTimer, QUrl, Slot
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEngineLoadingInfo,
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

from .newshunter_browser_state import (
    OFFICIAL_LOGIN,
    OFFICIAL_TERMINAL,
    NewsHunterBrowserState,
    official_navigation,
)
from .terminal_native import COINS, TerminalGoldReference, TerminalObservation

RENDERER_ERROR_DOMAIN = "RenderProcessTerminated"
RENDERER_RETRY_DELAYS_MS = (2000, 10000, 30000)
RENDERER_STABLE_SECONDS = 60
WINDOWS_CHROMIUM_OUT_OF_MEMORY = 0xE0000008
MIN_RENDERER_COMMIT_BYTES = 512 * 1024 * 1024


class _WindowsMemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("memory_load", ctypes.c_uint32),
        ("total_physical", ctypes.c_uint64),
        ("available_physical", ctypes.c_uint64),
        ("commit_limit", ctypes.c_uint64),
        ("available_commit", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64),
        ("available_virtual", ctypes.c_uint64),
        ("extended_virtual", ctypes.c_uint64),
    ]


def _available_commit_bytes():
    if sys.platform != "win32":
        return None
    status = _WindowsMemoryStatus(length=ctypes.sizeof(_WindowsMemoryStatus))
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status.available_commit
    return None


class OfficialNewsHunterPage(QWebEnginePage):
    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        return (
            not is_main_frame
            or url.toString() == "about:blank"
            or official_navigation(url.toString())
        )


class TerminalObservationBridge(QObject):
    def __init__(self, page, symbol, session, offer, offer_reference=None):
        super().__init__(page)
        self.page, self.symbol, self.session, self.offer = page, symbol, session, offer
        self.offer_reference = offer_reference if symbol == "XAUUSD" else None
        self.rejected = 0
        self.coalesced = 0
        self._condition = threading.Condition()
        self._pending: tuple[str, int] | None = None
        self._closed = False
        self._generation = 0
        self.page.urlChanged.connect(self.invalidate)
        self._thread = threading.Thread(
            target=self._run, name="terminal-bridge-" + symbol, daemon=True
        )
        self._thread.start()

    def invalidate(self, *_):
        with self._condition:
            self._generation += 1
            self._pending = None
        if self.offer_reference is not None:
            self.offer_reference(None)

    def _terminal_origin(self):
        try:
            parsed = urlsplit(self.page.url().toString())
            return (parsed.scheme == "https" and parsed.hostname == "newshunterfx.com"
                    and parsed.port in (None, 443) and not parsed.username and not parsed.password
                    and parsed.path == "/terminal.html")
        except ValueError:
            return False

    @Slot(str)
    def observeGoldReference(self, value):
        if self._closed or self.offer_reference is None or len(value) > 512:
            return
        try:
            if not self._terminal_origin():
                return
            reference = TerminalGoldReference.model_validate_json(value)
            if not reference.session_id.startswith(self.session + "-"):
                raise ValueError("Wrong native Terminal session")
            self.offer_reference(reference)
        except (ValueError, TypeError):
            self.rejected += 1

    @Slot(str)
    def observe(self, value):
        if self._closed or self.offer is None or len(value) > 2 * 1024 * 1024:
            return
        if not self._terminal_origin():
            return
        # Qt only validates the page binding and enqueues a bounded latest value.
        # Parsing 1,000 candles and executions must never block the window thread.
        with self._condition:
            if self._pending is not None:
                self.coalesced += 1
            self._pending = value, self._generation
            self._condition.notify()

    def _run(self):
        previous = 0.0
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._closed or self._pending is not None, timeout=0.5
                )
                if self._closed:
                    return
                delay = 0.15 - (time.monotonic() - previous)
                if delay > 0:
                    self._condition.wait(timeout=delay)
                    continue
                item, self._pending = self._pending, None
            if item is None:
                continue
            previous = time.monotonic()
            value, generation = item
            try:
                observation = TerminalObservation.model_validate_json(value)
                if observation.symbol != self.symbol or not observation.session_id.startswith(
                    self.session + "-"
                ):
                    raise ValueError("Wrong native Terminal session")
                with self._condition:
                    valid = not self._closed and generation == self._generation
                if valid and self.offer is not None:
                    self.offer(observation)
            except (ValueError, TypeError):
                self.rejected += 1

    def close(self):
        with self._condition:
            self._closed = True
            self._pending = None
            self._condition.notify_all()
        self._thread.join(timeout=2)
        self.offer = None
        if self.offer_reference is not None:
            self.offer_reference(None)
            self.offer_reference = None


class NewsHunterBrowser(QObject):
    def __init__(
        self, dashboard: QWebEngineView, directory: Path, state: NewsHunterBrowserState,
        offer=None, offer_reference=None
    ):
        super().__init__(dashboard)
        self.state, self.dashboard = state, dashboard
        directory.mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile("desitraderpro-newshunter-official", self)
        self.profile.setPersistentStoragePath(str(directory / "storage"))
        self.profile.setCachePath(str(directory / "cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
        )
        self.symbol = "BTCUSD"
        self.closed = False
        self.requested = False
        self.loaded = False
        self.views: dict[str, QWebEngineView] = {}
        self.load_states = {
            symbol: {"loading": False, "loaded": False, "error": "", "code": 0, "domain": ""}
            for symbol in COINS
        }
        self.retries = dict.fromkeys(COINS, 0)
        self.renderer_retries = dict.fromkeys(COINS, 0)
        self.loaded_since = dict.fromkeys(COINS, 0.0)
        self.load_revision = dict.fromkeys(COINS, 0)
        self.connection_report = directory / "connection-status.json"
        self.channels = []
        self.bridges = {}
        resource = QFile(":/qtwebchannel/qwebchannel.js")
        if not resource.open(QIODevice.OpenModeFlag.ReadOnly):
            raise RuntimeError("Qt market-observation bridge resource is unavailable")
        channel_source = bytes(resource.readAll().data()).decode("utf-8")
        resource.close()
        observer_source = (
            Path(__file__).resolve().parents[1] / "native/newshunter-observer.js"
        ).read_text(encoding="utf-8")
        for symbol in COINS:
            view = QWebEngineView(dashboard)
            view.resize(1300, 850)
            page = OfficialNewsHunterPage(self.profile, view)
            view.setPage(page)
            channel = QWebChannel(page)
            session = str(uuid4())
            bridge = TerminalObservationBridge(page, symbol, session, offer, offer_reference)
            channel.registerObject("terminalObserver", bridge)
            page.setWebChannel(channel)
            self.channels.append(channel)
            self.bridges[symbol] = bridge
            script = QWebEngineScript()
            script.setName("desitraderpro-terminal-market-observer")
            script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
            script.setRunsOnSubFrames(False)
            script.setSourceCode(
                channel_source
                + "\n"
                + observer_source.replace("__DTP_SYMBOL__", symbol).replace(
                    "__DTP_SESSION__", session
                )
            )
            page.scripts().insert(script)
            view.hide()
            view.loadStarted.connect(lambda s=symbol: self._loading(s))
            view.loadFinished.connect(lambda ok, s=symbol: self._finished(s, ok))
            view.urlChanged.connect(lambda url, s=symbol: self._location(s, url))
            page.renderProcessTerminated.connect(
                lambda status, code, s=symbol: self._crashed(s, status, code)
            )
            page.loadingChanged.connect(lambda info, s=symbol: self._load_info(s, info))
            self.views[symbol] = view
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._sync)
        self.timer.start(100)
        state.attach()

    @property
    def view(self):
        return self.views[self.symbol]

    def _loading(self, symbol):
        self.load_revision[symbol] += 1
        self.load_states[symbol].update(loading=True, loaded=False, error="", code=0, domain="")
        self._publish(symbol)

    def _finished(self, symbol, ok):
        load = self.load_states[symbol]
        if self.closed or load["domain"] == RENDERER_ERROR_DOMAIN:
            return
        load.update(
            loading=False, loaded=bool(ok),
            error="" if ok else "News Hunter FX could not load. Press Reload to reconnect.",
        )
        if ok:
            self.retries[symbol] = 0
            self.loaded_since[symbol] = time.monotonic()
        self._publish(symbol)

    def _publish(self, symbol):
        load = self.load_states[symbol]
        if symbol == self.symbol:
            self.loaded = bool(load["loaded"])
            self.state.status(loading=load["loading"], error=load["error"])

    def _load_info(self, symbol, info):
        load = self.load_states[symbol]
        if self.closed or load["domain"] == RENDERER_ERROR_DOMAIN:
            return
        if info.status() not in (
            QWebEngineLoadingInfo.LoadStatus.LoadSucceededStatus,
            QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus,
        ):
            return
        load.update(code=info.errorCode(), domain=info.errorDomain().name)
        failed = info.status() == QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus
        load.update(loading=False, loaded=not failed)
        if failed:
            load["error"] = (
                "News Hunter FX could not load "
                f"({info.errorDomain().name}, {info.errorCode()}). Press Reload to reconnect."
            )
        else:
            load["error"] = ""
        self._publish(symbol)
        self._save_connection_report()
        # Retry transient network failures twice. Certificate/account gates retain
        # the provider's normal UI and are never bypassed or automatically acted on.
        transient_domain = info.errorDomain() in (
            QWebEngineLoadingInfo.ErrorDomain.InternalErrorDomain,
            QWebEngineLoadingInfo.ErrorDomain.ConnectionErrorDomain,
            QWebEngineLoadingInfo.ErrorDomain.DnsErrorDomain,
        )
        if failed and transient_domain and info.errorCode() in (
            -2, -7, -21, -100, -101, -102, -105, -106, -118
        ):
            if self.retries[symbol] < 2:
                self.retries[symbol] += 1
                revision = self.load_revision[symbol]
                url = self.views[symbol].url().toString()
                delay = 2000 if self.retries[symbol] == 1 else 10000
                QTimer.singleShot(delay, lambda: self._recover(symbol, revision, url))

    def _save_connection_report(self):
        # Connection metadata contains no URLs, cookies, or page contents.
        try:
            self.connection_report.write_text(
                json.dumps({"captured_at_ms": int(time.time() * 1000), "sessions": self.load_states}),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _recover(self, symbol, revision, url):
        if (self.closed or self.load_revision[symbol] != revision
                or self.views[symbol].url().toString() != url or not official_navigation(url)):
            return
        load = self.load_states[symbol]
        if (load["domain"] == RENDERER_ERROR_DOMAIN
                and (load["code"] & 0xFFFFFFFF) == WINDOWS_CHROMIUM_OUT_OF_MEMORY):
            available = _available_commit_bytes()
            if available is not None and available < MIN_RENDERER_COMMIT_BYTES:
                load["error"] = "Windows is low on memory. News Hunter FX will retry automatically."
                self._publish(symbol)
                QTimer.singleShot(10000, lambda: self._recover(symbol, revision, url))
                return
        self._reload(symbol)

    def _reload(self, symbol):
        self.load_revision[symbol] += 1
        self.views[symbol].page().triggerAction(QWebEnginePage.WebAction.ReloadAndBypassCache)

    def _location(self, symbol, url):
        if symbol != self.symbol:
            return
        parsed = urlsplit(url.toString())
        page = (
            "signin"
            if parsed.fragment.startswith(("login", "signup", "/login", "/signup"))
            else "terminal"
            if parsed.path == "/terminal.html"
            else "website"
        )
        self.state.status(page=page)

    def _crashed(self, symbol, status, code):
        load = self.load_states[symbol]
        if self.closed or load["domain"] == RENDERER_ERROR_DOMAIN:
            return
        if load["loaded"] and time.monotonic() - self.loaded_since[symbol] >= RENDERER_STABLE_SECONDS:
            self.renderer_retries[symbol] = 0
        self.load_revision[symbol] += 1
        self.bridges[symbol].invalidate()
        url = self.views[symbol].url().toString()
        attempt = self.renderer_retries[symbol]
        error = "The News Hunter FX browser stopped. Select Reload to reopen it."
        if (official_navigation(url) and urlsplit(url).path == "/terminal.html"
                and attempt < len(RENDERER_RETRY_DELAYS_MS)):
            self.renderer_retries[symbol] += 1
            revision = self.load_revision[symbol]
            delay = RENDERER_RETRY_DELAYS_MS[attempt] + (1000 if symbol != self.symbol else 0)
            QTimer.singleShot(delay, lambda: self._recover(symbol, revision, url))
            error = "The News Hunter FX browser stopped. Recovering automatically."
        load.update(
            loaded=False, loading=False, error=error, code=code, domain=RENDERER_ERROR_DOMAIN,
            last_renderer_exit={"status": status.name, "code": code, "at_ms": int(time.time() * 1000)},
        )
        self._publish(symbol)
        self._save_connection_report()

    def _terminal(self, symbol):
        # The website selects the fragment's market when the document initializes.
        # A distinct query forces navigation if sign-in returned to plain /terminal.html.
        view = self.views[symbol]
        terminal = QUrl(f"{OFFICIAL_TERMINAL}?dtp_market={symbol}#{COINS[symbol]}")
        self.retries[symbol] = 0
        self.renderer_retries[symbol] = 0
        if view.url() == terminal:
            self._reload(symbol)
        else:
            self.load_revision[symbol] += 1
            view.setUrl(terminal)

    def _sync(self):
        if self.closed:
            return
        layout, commands = self.state.drain()
        if not self.requested:
            self.requested = True
            for symbol in self.views:
                self._terminal(symbol)
        # Both user-approved market sessions stay active while their QWidget is hidden.
        # This preserves the Terminal's own 60 ms trade flush and avoids background timer throttling.
        for view in self.views.values():
            view.page().setVisible(True)
        if layout.symbol != self.symbol:
            self.view.hide()
            self.symbol = layout.symbol
            self._location(self.symbol, self.view.url())
            self._publish(self.symbol)
        for command in commands:
            if command == "signin":
                self.load_revision[self.symbol] += 1
                self.view.setUrl(QUrl(OFFICIAL_LOGIN))
            elif command == "terminal":
                # Both documents read the shared account access when they load.
                for symbol in self.views:
                    self._terminal(symbol)
            elif command == "reload":
                self.retries[self.symbol] = 0
                self.renderer_retries[self.symbol] = 0
                self._reload(self.symbol)
                for symbol in self.views:
                    if symbol != self.symbol and not self.load_states[symbol]["loaded"]:
                        self.retries[symbol] = 0
                        self.renderer_retries[symbol] = 0
                        self._reload(symbol)
            elif command == "back":
                self.load_revision[self.symbol] += 1
                self.view.back()
        if not layout.visible or layout.width < 100 or layout.height < 100:
            self.view.hide()
            self.view.page().setVisible(True)
            return
        self.view.setGeometry(
            QRect(round(layout.x), round(layout.y), round(layout.width), round(layout.height))
        )
        self.view.show()
        self.view.raise_()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        for bridge in self.bridges.values():
            bridge.close()
        for view in self.views.values():
            view.hide()
            view.stop()
            view.setPage(QWebEnginePage(view))
