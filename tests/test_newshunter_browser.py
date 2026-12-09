import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtWebEngineCore import QWebEngineLoadingInfo, QWebEnginePage

from desitraderpro.app import create_app
from desitraderpro.department_c.adapters import DepartmentAdapters
from desitraderpro.newshunter import NewsHunterService
from desitraderpro.newshunter_browser import NewsHunterBrowser, TerminalObservationBridge
from desitraderpro.newshunter_browser_state import (
    BrowserAction,
    BrowserLayout,
    NewsHunterBrowserState,
    official_navigation,
)
from desitraderpro.terminal_native import TerminalGoldReference, TerminalObservation


def test_native_validation_runs_off_window_thread_and_closes_cleanly():
    class Page(QObject):
        urlChanged = Signal(QUrl)

        def url(self):
            return QUrl("https://newshunterfx.com/terminal.html#BTC")

    offered = []
    event = threading.Event()

    def offer(value):
        offered.append((value, threading.current_thread().name))
        event.set()

    page = Page()
    bridge = TerminalObservationBridge(page, "BTCUSD", "isolated", offer)
    raw = TerminalObservation(
        symbol="BTCUSD",
        coin="BTC",
        observed_coin="BTC",
        timeframe="1m",
        session_id="isolated-1",
        revision=1,
        event_count=0,
        captured_at_ms=1795153200000,
        market_source="binance_futures",
        source_symbol="BTCUSDT",
        connected=True,
        access={},
    ).model_dump_json()
    try:
        bridge.observe(raw)
        assert event.wait(2)
        assert offered[0][1] == "terminal-bridge-BTCUSD"
        assert offered[0][0].source_symbol == "BTCUSDT"
        bridge.observe(raw.replace("isolated-1", "wrong-session"))
        deadline = time.monotonic() + 2
        while not bridge.rejected and time.monotonic() < deadline:
            time.sleep(0.01)
        assert bridge.rejected == 1
        assert len(offered) == 1
    finally:
        bridge.close()
    assert not bridge._thread.is_alive()


def test_gold_reference_keeps_exchange_time_and_clears_on_navigation(tmp_path):
    class Page(QObject):
        urlChanged = Signal(QUrl)
        location = QUrl("https://newshunterfx.com/terminal.html#xyz:GOLD")

        def url(self):
            return self.location

    service = NewsHunterService(tmp_path, tmp_path / "data")
    adapter = DepartmentAdapters(service)
    page = Page()
    bridge = TerminalObservationBridge(page, "XAUUSD", "isolated", None, service.offer_gold_reference)
    reference = TerminalGoldReference(
        source_symbol="XAUUSDT", market_source="binance_futures",
        session_id="isolated-1", connected=True, timestamp_ms=1795153200010, price=3782.12,
    )
    try:
        bridge.observeGoldReference(reference.model_dump_json())
        actual = adapter.binance_reference()
        assert actual["transport"] == "TERMINAL_EXCHANGE_TRADE"
        assert actual["timestamp_ms"] == reference.timestamp_ms
        assert actual["price"] == reference.price
        for overrides in (
            {"source_symbol": "PAXGUSDT"}, {"session_id": "other-1"}, {"timestamp_ms": None},
            {"timestamp_ms": reference.timestamp_ms - 1},
        ):
            bridge.observeGoldReference(json.dumps({**reference.model_dump(), **overrides}))
        assert adapter.binance_reference() == actual
        assert bridge.rejected == 3
        bridge.observeGoldReference(json.dumps({**reference.model_dump(), "connected": False,
                                               "price": None, "timestamp_ms": None}))
        assert adapter.binance_reference()["connected"] is False
        page.location = QUrl("https://newshunterfx.com/#/login")
        page.urlChanged.emit(page.location)
        bridge.observeGoldReference(reference.model_dump_json())
        assert adapter.binance_reference() == {}
    finally:
        bridge.close()


@pytest.mark.parametrize(
    "url",
    [
        "https://newshunterfx.com/terminal.html",
        "https://newshunterfx.com/#/login",
        "https://www.newshunterfx.com:443/#/signup",
    ],
)
def test_official_navigation(url):
    assert official_navigation(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://newshunterfx.com/",
        "https://newshunterfx.com.evil.test/",
        "https://newshunterfx.com@evil.test/",
        "https://user@newshunterfx.com/",
        "https://newshunterfx.com:8443/",
        "https://newshunterfx.com:bad/",
        "javascript:alert(1)",
        "file:///tmp/login.html",
        "https://tradfye.com/",
    ],
)
def test_untrusted_navigation_rejected(url):
    assert not official_navigation(url)


def test_visibility_lease_and_commands(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("desitraderpro.newshunter_browser_state.time.monotonic", lambda: clock[0])
    state = NewsHunterBrowserState()
    assert not state.command(BrowserAction(action="signin"))
    state.attach()
    state.update(BrowserLayout(visible=True, x=200, y=300, width=900, height=850, symbol="XAUUSD"))
    assert state.command(BrowserAction(action="signin"))
    layout, commands = state.drain()
    assert layout.visible and layout.symbol == "XAUUSD"
    assert commands == ["signin"]
    assert state.drain()[1] == []
    clock[0] += 3.1
    assert not state.drain()[0].visible
    assert state.layout.visible  # The lease only affects the drained copy.


@pytest.mark.parametrize(
    "body",
    [
        {"visible": True, "password": "never accepted"},
        {"visible": True, "width": float("nan")},
        {"visible": True, "symbol": "ETHUSD"},
    ],
)
def test_layout_rejects_credentials_and_invalid_geometry(body):
    with pytest.raises(ValidationError):
        BrowserLayout(**body)


def test_actions_do_not_accept_urls_or_credentials():
    for body in (
        {"action": "signin", "url": "https://evil.test"},
        {"action": "signin", "password": "never accepted"},
        {"action": "execute"},
    ):
        with pytest.raises(ValidationError):
            BrowserAction(**body)


def test_authenticated_browser_bridge_and_origin_guard(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    prefix = "/api/v1/institutional/newshunter"
    with TestClient(app) as client:
        assert client.post(prefix + "/browser/action", json={"action": "signin"}).status_code == 401
        assert client.post(prefix + "/browser/layout", json={"visible": True}).status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.post(prefix + "/browser/action", json={"action": "signin"}).status_code == 409
        app.state.newshunter.browser.attach()
        assert client.post(prefix + "/browser/action", json={"action": "signin"}).json() == {
            "queued": True
        }
        assert (
            client.post(
                prefix + "/browser/layout",
                json={"visible": True, "width": 900, "height": 850, "symbol": "XAUUSD"},
            ).status_code
            == 200
        )
        assert app.state.newshunter.browser.drain()[1] == ["signin"]
        assert (
            client.post(
                prefix + "/browser/action",
                json={"action": "signin"},
                headers={"Origin": "https://newshunterfx.com"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                prefix + "/browser/action", json={"action": "signin", "password": "never accepted"}
            ).status_code
            == 422
        )
        browser = client.get(prefix).json()["browser"]
        assert browser["available"] and browser["session_persistent"]
        assert set(browser) == {
            "available",
            "loading",
            "error",
            "page",
            "official_origin",
            "session_persistent",
        }
        assert not any(word in json.dumps(browser) for word in ("password", "token", "cookie"))


class BrowserRecoveryHarness:
    _publish = NewsHunterBrowser._publish
    _loading = NewsHunterBrowser._loading
    _finished = NewsHunterBrowser._finished
    _load_info = NewsHunterBrowser._load_info
    _save_connection_report = NewsHunterBrowser._save_connection_report
    _crashed = NewsHunterBrowser._crashed
    _recover = NewsHunterBrowser._recover
    _reload = NewsHunterBrowser._reload
    _terminal = NewsHunterBrowser._terminal
    _sync = NewsHunterBrowser._sync

    @property
    def view(self):
        return self.views[self.symbol]

    def __init__(self, tmp_path):
        self.symbol = "BTCUSD"
        self.closed = False
        self.state = NewsHunterBrowserState()
        self.state.attach()
        self.requested = True
        self.load_states = {
            symbol: {"loading": False, "loaded": False, "error": "", "code": 0, "domain": ""}
            for symbol in ("BTCUSD", "XAUUSD")
        }
        self.retries = dict.fromkeys(self.load_states, 0)
        self.renderer_retries = dict.fromkeys(self.load_states, 0)
        self.loaded_since = dict.fromkeys(self.load_states, 0.0)
        self.load_revision = dict.fromkeys(self.load_states, 0)
        self.connection_report = tmp_path / "connection-status.json"
        self.actions = []
        self.invalidated = []
        self.bridges = {
            symbol: SimpleNamespace(invalidate=lambda s=symbol: self.invalidated.append(s))
            for symbol in self.load_states
        }
        self.addresses = {
            "BTCUSD": "https://newshunterfx.com/terminal.html?dtp_market=BTCUSD#BTC",
            "XAUUSD": "https://newshunterfx.com/terminal.html?dtp_market=XAUUSD#xyz:GOLD",
        }
        self.views = {
            symbol: SimpleNamespace(
                url=lambda s=symbol: QUrl(self.addresses[s]),
                setUrl=lambda url, s=symbol: self.addresses.update({s: url.toString()}),
                hide=lambda: None,
                page=lambda s=symbol: SimpleNamespace(
                    setVisible=lambda visible: None,
                    triggerAction=lambda action: self.actions.append((s, action)),
                ),
            ) for symbol in self.load_states
        }


def load_info(code, domain):
    return SimpleNamespace(
        status=lambda: QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus,
        errorCode=lambda: code,
        errorDomain=lambda: domain,
    )


def test_transient_recovery_is_bounded_and_bypasses_cache(tmp_path, monkeypatch):
    scheduled = []
    monkeypatch.setattr("desitraderpro.newshunter_browser.QTimer.singleShot",
                        lambda delay, callback: scheduled.append((delay, callback)))
    browser = BrowserRecoveryHarness(tmp_path)
    failure = load_info(-2, QWebEngineLoadingInfo.ErrorDomain.InternalErrorDomain)
    for _ in range(3):
        browser._loading("BTCUSD")
        browser._finished("BTCUSD", False)
        browser._load_info("BTCUSD", failure)
        if len(scheduled) > len(browser.actions):
            scheduled[-1][1]()
    assert [delay for delay, _ in scheduled] == [2000, 10000]
    assert browser.actions == [("BTCUSD", QWebEnginePage.WebAction.ReloadAndBypassCache)] * 2
    assert browser.retries["BTCUSD"] == 2
    report = json.loads(browser.connection_report.read_text())
    assert report["sessions"]["BTCUSD"]["code"] == -2
    assert not any(word in json.dumps(report) for word in ("https", "cookie", "password", "token"))


def test_renderer_exit_recovers_the_affected_market_and_clears_old_observations(tmp_path, monkeypatch):
    scheduled = []
    monkeypatch.setattr("desitraderpro.newshunter_browser.QTimer.singleShot",
                        lambda delay, callback: scheduled.append((delay, callback)))
    browser = BrowserRecoveryHarness(tmp_path)
    browser.symbol = "XAUUSD"
    browser._finished("BTCUSD", True)
    browser._finished("XAUUSD", True)

    termination = QWebEnginePage.RenderProcessTerminationStatus.KilledTerminationStatus
    browser._crashed("XAUUSD", termination, 9)
    browser._crashed("XAUUSD", termination, 9)
    browser._finished("XAUUSD", True)  # A late signal from the failed document.
    assert browser.invalidated == ["XAUUSD"]
    assert browser.load_states["BTCUSD"]["loaded"]
    assert not browser.loaded and "Recovering automatically" in browser.state.snapshot()["error"]
    assert [delay for delay, _ in scheduled] == [2000]
    scheduled[0][1]()
    assert browser.actions == [("XAUUSD", QWebEnginePage.WebAction.ReloadAndBypassCache)]

    browser._loading("XAUUSD")
    browser._finished("XAUUSD", True)
    browser._save_connection_report()
    assert browser.loaded and not browser.state.snapshot()["error"]
    report = json.loads(browser.connection_report.read_text())
    incident = report["sessions"]["XAUUSD"]["last_renderer_exit"]
    assert incident["status"] == "KilledTerminationStatus" and incident["code"] == 9


def test_repeated_renderer_exits_back_off_until_the_browser_is_stable(tmp_path, monkeypatch):
    scheduled = []
    clock = [100.]
    monkeypatch.setattr("desitraderpro.newshunter_browser.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("desitraderpro.newshunter_browser.QTimer.singleShot",
                        lambda delay, callback: scheduled.append((delay, callback)))
    browser = BrowserRecoveryHarness(tmp_path)
    termination = QWebEnginePage.RenderProcessTerminationStatus.CrashedTerminationStatus
    for _ in range(4):
        browser._loading("BTCUSD")
        browser._finished("BTCUSD", True)
        clock[0] += 1
        browser._crashed("BTCUSD", termination, 1)
    assert [delay for delay, _ in scheduled] == [2000, 10000, 30000]
    assert "Select Reload" in browser.state.snapshot()["error"]

    browser._loading("BTCUSD")
    browser._finished("BTCUSD", True)
    clock[0] += 61
    browser._crashed("BTCUSD", termination, 1)
    assert [delay for delay, _ in scheduled] == [2000, 10000, 30000, 2000]


def test_renderer_retry_leaves_signin_and_operator_navigation_alone(tmp_path, monkeypatch):
    scheduled = []
    monkeypatch.setattr("desitraderpro.newshunter_browser.QTimer.singleShot",
                        lambda delay, callback: scheduled.append((delay, callback)))
    browser = BrowserRecoveryHarness(tmp_path)
    termination = QWebEnginePage.RenderProcessTerminationStatus.CrashedTerminationStatus
    browser._crashed("BTCUSD", termination, 1)
    assert len(scheduled) == 1
    assert browser.state.command(BrowserAction(action="signin"))
    browser._sync()
    scheduled[0][1]()
    browser._loading("BTCUSD")
    browser._crashed("BTCUSD", termination, 1)
    assert browser.addresses["BTCUSD"] == "https://newshunterfx.com/#/login"
    assert len(scheduled) == 1 and not browser.actions


def test_out_of_memory_recovery_waits_for_commit_headroom(tmp_path, monkeypatch):
    scheduled = []
    samples = iter((64 * 1024**2, 1024**3))
    monkeypatch.setattr("desitraderpro.newshunter_browser.QTimer.singleShot",
                        lambda delay, callback: scheduled.append((delay, callback)))
    monkeypatch.setattr("desitraderpro.newshunter_browser._available_commit_bytes", lambda: next(samples))
    browser = BrowserRecoveryHarness(tmp_path)
    termination = QWebEnginePage.RenderProcessTerminationStatus.KilledTerminationStatus
    browser._crashed("BTCUSD", termination, -536870904)

    scheduled[0][1]()
    assert [delay for delay, _ in scheduled] == [2000, 10000]
    assert "Windows is low on memory" in browser.state.snapshot()["error"]
    assert not browser.actions

    scheduled[1][1]()
    assert browser.actions == [("BTCUSD", QWebEnginePage.WebAction.ReloadAndBypassCache)]
    assert browser.renderer_retries["BTCUSD"] == 1


@pytest.mark.parametrize("code,domain", [
    (-202, QWebEngineLoadingInfo.ErrorDomain.CertificateErrorDomain),
    (-2, QWebEngineLoadingInfo.ErrorDomain.CertificateErrorDomain),
    (401, QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain),
    (403, QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain),
])
def test_account_and_certificate_failures_never_retry(tmp_path, monkeypatch, code, domain):
    scheduled = []
    monkeypatch.setattr("desitraderpro.newshunter_browser.QTimer.singleShot",
                        lambda *args: scheduled.append(args))
    browser = BrowserRecoveryHarness(tmp_path)
    browser._load_info("BTCUSD", load_info(code, domain))
    assert not scheduled and not browser.actions
    assert not browser.loaded


def test_pending_recovery_cannot_interrupt_navigation_or_closed_browser(tmp_path):
    browser = BrowserRecoveryHarness(tmp_path)
    url = browser.addresses["BTCUSD"]
    browser._loading("BTCUSD")
    browser._recover("BTCUSD", 0, url)
    browser.addresses["BTCUSD"] = "https://newshunterfx.com/#/login"
    browser._recover("BTCUSD", 1, url)
    browser.closed = True
    browser.addresses["BTCUSD"] = url
    browser._recover("BTCUSD", 1, url)
    assert not browser.actions


@pytest.mark.parametrize("selected", ["BTCUSD", "XAUUSD"])
def test_return_from_official_signin_refreshes_both_terminal_sessions(tmp_path, selected):
    browser = BrowserRecoveryHarness(tmp_path)
    browser.symbol = selected
    other = next(symbol for symbol in browser.views if symbol != selected)
    terminal = browser.addresses[selected]
    browser.addresses[selected] = "https://newshunterfx.com/terminal.html#BTC"
    browser.retries[other] = 2
    browser.state.update(BrowserLayout(visible=False, symbol=selected))
    assert browser.state.command(BrowserAction(action="terminal"))

    browser._sync()

    assert browser.addresses[selected] == terminal
    assert browser.actions == [(other, QWebEnginePage.WebAction.ReloadAndBypassCache)]
    assert browser.retries[other] == 0


def test_each_market_retains_its_own_connection_state(tmp_path):
    browser = BrowserRecoveryHarness(tmp_path)
    browser._finished("BTCUSD", True)
    browser._finished("XAUUSD", False)
    assert browser.loaded and browser.state.snapshot()["error"] == ""
    browser.symbol = "XAUUSD"
    browser._publish("XAUUSD")
    assert not browser.loaded and browser.state.snapshot()["error"]
    browser.symbol = "BTCUSD"
    browser._publish("BTCUSD")
    assert browser.loaded and browser.state.snapshot()["error"] == ""
