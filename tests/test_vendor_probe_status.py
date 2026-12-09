"""Public HTTP diagnostics cannot establish authenticated chart/feed health."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QObject
from PySide6.QtNetwork import QNetworkRequest

from desitraderpro.vendor_browser import WebsiteConnectionMonitor, public_probe_status
from desitraderpro.vendor_policy import WEBSITES


@pytest.mark.parametrize(('code', 'meaning'), [
    (307, 'redirect response 307'), (405, 'HEAD probe unsupported (405)'),
    (401, 'anonymous probe restricted (401)'), (403, 'anonymous probe restricted (403)'),
    (503, 'server error (503)'), (200, 'Public HTTPS response 200'),
])
def test_public_http_semantics(code, meaning):
    diagnostic = public_probe_status(code)
    assert meaning in diagnostic
    assert 'browser session' in diagnostic
    assert 'PAUSED' not in diagnostic and 'DISCONNECTED' not in diagnostic


@pytest.mark.parametrize('code', [307, 405, 503, None])
def test_probe_updates_diagnostics_without_reloading_or_pausing_browser(code):
    application = QCoreApplication.instance() or QCoreApplication([])
    connections = SimpleNamespace(connect=lambda callback: None, disconnect=lambda callback: None)
    browser = SimpleNamespace(reload=lambda: None, loadStarted=connections, page=lambda: SimpleNamespace(
        loadingChanged=connections, renderProcessTerminated=connections))
    monitor = WebsiteConnectionMonitor(WEBSITES['tradfye'], browser, QObject(application))
    monitor.status = 'Website loaded · sign-in and market feed are managed by the vendor'
    observed = []
    monitor.changed.connect(observed.append)
    reply = SimpleNamespace(attribute=lambda key: code, error=lambda: SimpleNamespace(value=7),
                            deleteLater=lambda: None, finished=connections)
    requests = []
    monitor.network = SimpleNamespace(head=lambda request: (requests.append(request), reply)[1])
    monitor.check_connection()
    assert requests[0].url().toString() == 'https://tradfye.com/'
    assert requests[0].attribute(QNetworkRequest.Attribute.RedirectPolicyAttribute) == QNetworkRequest.RedirectPolicy.ManualRedirectPolicy
    monitor.probe_finished()
    assert monitor.status.startswith('Website loaded')
    assert len(observed) == 1 and observed[0].startswith(monitor.status)
    assert monitor.probe is None
    assert not monitor.probe_timeout.isActive()
    if code is None:
        assert 'connection unavailable' in observed[0]
    monitor.shutdown()
