"""Qt/OCR software-contract fixtures, not genuine vendor acceptance evidence."""
import json
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer, QUrl
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from desitraderpro.browser_observation import (
    VISIBLE_DOM_SCRIPT,
    BrowserObservationEngine,
    clean_context,
    clean_text,
    payload,
    scoped_ocr_context,
)
from desitraderpro.visual_ocr import read_viewport


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app

@pytest.fixture
def observer(qapp):
    values = []
    controller = BrowserObservationEngine({}, lambda value: values.append(value))
    controller.timer.stop()
    yield controller, values
    controller.shutdown()

def test_payload_preserves_capture_timestamp_and_content_identity():
    one = payload("tradfye", "DOM_VISIBLE_TEXT", "READY", "XAUUSD\nPrice: 2300", 4.2, 1700000000000)
    two = payload("tradfye", "DOM_VISIBLE_TEXT", "READY", "XAUUSD\nPrice: 2300", 5.2, 1700000001000)
    assert one["observed_at_ms"] == 1700000000000
    assert one["content_hash"] == two["content_hash"]
    assert one["observation_id"] != two["observation_id"]
    assert one["capture_ms"] == 4.2

def test_secret_lines_removed_and_capture_bounded():
    text = "XAUUSD\npassword: not-retained\nAPI key: not-retained\na@example.org\nPrice: 2300\n" + "x" * 20000
    result = clean_text(text)
    assert "password" not in result and "not-retained" not in result and "@" not in result
    assert len(result) == 16000 and "Price: 2300" in result

def test_scoped_context_has_bounded_safe_visible_text_only():
    result = clean_context({"chart_header_text":"XAU\npassword: private\n"+"x"*3000,
                            "quote_text":{},"private_state":"do not retain"})
    assert set(result) == {"chart_header_text"}
    assert len(result["chart_header_text"]) == 2000 and "private" not in result["chart_header_text"]
    assert clean_context([]) == {}

@pytest.mark.parametrize(("host","path","html","expected_tf","expected_scope"),[
    ("heatcharting.com","chart",'''<button>1m</button><div><button><span>Gold Spot / U.S. Dollar</span>
    <span>30m</span><span>XAU</span><span>Time price opportunity</span></button>
    <span>O</span><span>2301</span><span>H</span><span>2302</span><span>L</span><span>2300</span>
    <span>C</span><span>2300.25</span></div><button><span>2300.25</span><span>SELL</span></button>
    <button><span>2300.35</span><span>BUY</span></button>''',["M30"],"SINGLE_CHART_LEGEND"),
    ("tradfye.com","terminal",'''<div aria-label="Shared timeframe"><button aria-pressed="true">1m</button>
    <button aria-pressed="false">5m</button></div><div aria-label="Profile timeframe">
    <button aria-pressed="true">30m</button></div><div aria-label="Footprint volume unit">
    <button aria-pressed="true">$</button><button aria-pressed="false">BTC</button></div>''',["M1"],"SINGLE_CHART_LEGEND"),
    ("tradfye.com","terminal",'''<div aria-label="Profile timeframe"><button aria-pressed="true">30m</button>
    </div>''',[],"UNAVAILABLE"),
    ("heatcharting.com","chart",'''<button>Gold Spot / U.S. Dollar<br>1m<br>XAU</button>
    <button>Gold Spot / U.S. Dollar<br>30m<br>XAU</button>''',["M1","M30"],"MULTI_CHART_LEGENDS"),
    ("heatcharting.com","chart",'''<iframe style="width:700px;height:180px" srcdoc="&lt;button&gt;Gold Spot / U.S. Dollar&lt;br&gt;1m&lt;br&gt;XAU&lt;/button&gt;&lt;p&gt;Delta: 2.4K&lt;/p&gt;&lt;canvas&gt;&lt;/canvas&gt;"></iframe>
    <iframe style="display:none" srcdoc="&lt;p&gt;Hidden frame value&lt;/p&gt;"></iframe>''',["M1"],"SINGLE_CHART_LEGEND"),
    ("heatcharting.com","chart",'''<iframe sandbox style="width:700px;height:180px" srcdoc="&lt;p&gt;Opaque frame value&lt;/p&gt;"></iframe>''',[],"UNAVAILABLE"),
    ("heatcharting.com","chart",'''<div id="custom-multi-canvas" style="position:relative;width:780px;height:500px">
    <span style="position:absolute;left:0;top:20px">30m XAU Time price opportunity</span>
    <span style="position:absolute;left:260px;top:20px">1m XAU Volume footprint</span>
    <button style="position:absolute;left:520px;top:20px;width:240px;height:25px">Gold Spot / U.S. Dollar<br>1m<br>XAU</button>
    <canvas style="position:absolute;left:0;top:60px;width:240px;height:250px"></canvas>
    <canvas style="position:absolute;left:260px;top:60px;width:240px;height:250px"></canvas>
    <canvas style="position:absolute;left:520px;top:60px;width:240px;height:250px"></canvas>
    </div>''',["M1"],"SINGLE_CHART_LEGEND"),
])
def test_source_specific_scope_qt_contract_fixture(qapp,host,path,html,expected_tf,expected_scope):
    """Offline shapes from observed public UI; never live acceptance evidence."""
    profile=QWebEngineProfile()
    view=QWebEngineView()
    page=QWebEnginePage(profile,view)
    view.setPage(page)
    view.resize(800,600)
    view.show()
    loop=QEventLoop()
    page.loadFinished.connect(loop.quit)
    page.setHtml("<!doctype html><body>"+html+"</body>",QUrl(f"https://{host}/{path}"))
    QTimer.singleShot(10000,loop.quit)
    loop.exec()
    results=[]
    page.runJavaScript(VISIBLE_DOM_SCRIPT,QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                       lambda value:(results.append(value),loop.quit()))
    QTimer.singleShot(10000,loop.quit)
    loop.exec()
    try:
        result=json.loads(results[0])
        assert result["selected_timeframes"] == expected_tf
        assert result["source_context"]["scope_status"] == expected_scope
        if host == "heatcharting.com" and "2300.25" in html:
            assert "Gold Spot / U.S. Dollar\n30m\nXAU" in result["source_context"]["chart_header_text"]
            assert result["source_context"]["quote_text"] == "2300.25\nSELL\n2300.35\nBUY"
        if "Delta: 2.4K" in html:
            assert "Delta: 2.4K" in result["text"] and "Hidden frame value" not in result["text"]
            assert result["canvas_count"] == 1
            assert result["source_context"]["frame_status"] == "VISIBLE_SAME_ORIGIN_FRAMES_CAPTURED"
        if "Opaque frame value" in html:
            assert "Opaque frame value" not in result["text"]
            assert result["source_context"]["frame_status"] == "VISIBLE_FRAME_CONTENT_UNAVAILABLE"
        if expected_scope == "MULTI_CHART_LEGENDS":
            assert [pane["timeframe"] for pane in json.loads(result["source_context"]["chart_panes"])] == ["M1","M30"]
        if 'custom-multi-canvas' in html:
            pane = json.loads(result['source_context']['chart_panes'])[0]
            assert pane['bounds']['x'] >= 520 and pane['bounds']['width'] <= 280
        if host == "tradfye.com" and expected_tf:
            assert result["source_context"]["shared_timeframe_text"] == "1m"
            assert result["source_context"]["displayed_quantity_unit"] == "USD"
    finally:
        view.close()
        view.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        profile.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)


def test_ocr_word_bounds_scope_actual_text_to_panes_and_exclude_cross_boundary_words():
    context = {"chart_panes": json.dumps([
        {"id":"left","header_text":"Gold Spot / U.S. Dollar\n30m\nXAU",
         "bounds":{"x":0,"y":0,"width":100,"height":100}},
        {"id":"right","header_text":"Gold Spot / U.S. Dollar\n1m\nXAU",
         "bounds":{"x":100,"y":0,"width":100,"height":100}},
    ])}
    def word(text,x,width=10):
        return {"text":text,"bounds":{"x":x,"y":20,"width":width,"height":10}}
    value = {"lines":[{"words":[word("Delta:",20),word("-2K",50),word("Delta:",220),
                                word("3K",250),word("unscoped",195,20)]}]}
    result = json.loads(scoped_ocr_context(value,context,2,2)["chart_panes"])
    assert result[0]["ocr_text"] == "Delta: -2K"
    assert result[1]["ocr_text"] == "Delta: 3K"
    assert "unscoped" not in result[0]["ocr_text"] + result[1]["ocr_text"]


def test_scoped_context_sanitizes_nested_pane_text_and_remains_bounded():
    context = clean_context({"chart_panes":json.dumps([{"id":"p","header_text":"XAU\npassword: hidden",
        "text":"Delta: 2K\nAPI key: hidden", "private_state":"hidden",
        "bounds":{"x":0,"y":0,"width":100,"height":100}}]*20)})
    assert len(context["chart_panes"]) <= 8000
    rows = json.loads(context["chart_panes"])
    assert len(rows) == 6 and "hidden" not in context["chart_panes"]
    assert set(rows[0]) == {"id","header_text","text","bounds"}


def test_ocr_delivery_retains_captured_source_pane_context(observer):
    engine, values = observer
    engine.views["heatcharting"] = SimpleNamespace(closing=False,
        browser=SimpleNamespace(isVisible=lambda:True),window=lambda:SimpleNamespace(isMinimized=lambda:False))
    engine.generations["heatcharting"] = 1
    engine._ocr_result("heatcharting",1,{"available":True,"text":"Vol20 25.95",
        "source_context":{"frame_status":"MAIN_DOCUMENT_ONLY","chart_panes":"[]"}})
    assert values[-1]["source_context"]["frame_status"] == "MAIN_DOCUMENT_ONLY"
    assert values[-1]["source_context"]["chart_panes"] == "[]"

def test_missing_workspaces_health_is_independent(observer):
    engine, values = observer
    engine.tick()
    assert {value["source"] for value in values} == {"heatcharting", "tradfye"}
    assert all(value["state"] == "UNAVAILABLE" for value in values)
    engine.tick()
    assert len(values) == 2

def test_disabled_capture_does_not_claim_running(observer):
    engine, values = observer
    engine.config_getter = lambda: {"enabled": False}
    engine.tick()
    assert values == []


def test_independent_source_capture_settings_control_real_dispatch(observer, monkeypatch):
    """Fake browser objects test Qt scheduling, with no live vendor request."""
    from desitraderpro.vendor_policy import WEBSITES

    engine, values = observer
    clock = [0.]
    monkeypatch.setattr('desitraderpro.browser_observation.time.monotonic', lambda: clock[0])
    counts = {'heatcharting': 0, 'tradfye': 0}
    config = {'enabled': True, 'observation_interval_ms': 500,
              'source_configs': {'heatcharting': {'enabled': True, 'observation_interval_ms': 500},
                                 'tradfye': {'enabled': True, 'observation_interval_ms': 2000}}}
    engine.config_getter = lambda: config

    def page(source):
        def capture(script, world, callback):
            counts[source] += 1
            callback({'text': 'ISOLATED_VISIBLE_CONTRACT_FIXTURE', 'canvas_count': 0})
        return SimpleNamespace(url=lambda: QUrl(WEBSITES[source].home), isLoading=lambda: False,
                               loadStarted=SimpleNamespace(connect=lambda *args: None),
                               renderProcessTerminated=SimpleNamespace(connect=lambda *args: None),
                               runJavaScript=capture)

    for source in counts:
        target = page(source)
        engine.views[source] = SimpleNamespace(closing=False, opened=True, website=WEBSITES[source],
                browser=SimpleNamespace(page=lambda p=target: p, isVisible=lambda: False),
                window=lambda: SimpleNamespace(isMinimized=lambda: False))
    engine.tick()
    assert counts == {'heatcharting': 1, 'tradfye': 1}
    clock[0] = 1.
    engine.tick()
    assert counts == {'heatcharting': 2, 'tradfye': 1}
    clock[0] = 2.
    engine.tick()
    assert counts == {'heatcharting': 3, 'tradfye': 2}
    config['source_configs']['heatcharting']['enabled'] = False
    clock[0] = 4.
    engine.tick()
    assert counts == {'heatcharting': 3, 'tradfye': 3}
    assert all(value['state'] == 'HIDDEN' for value in values)


def test_source_disable_blocks_late_dom_and_ocr_results(observer):
    engine, values = observer
    engine.config_getter = lambda: {'enabled': True, 'source_configs': {
        'heatcharting': {'enabled': False}, 'tradfye': {'enabled': True}}}
    engine.views['heatcharting'] = SimpleNamespace(closing=False)
    engine.generations['heatcharting'] = 1
    engine.pending['heatcharting'] = (1, time.monotonic())
    engine._dom_result('heatcharting', 1, {'text': 'ISOLATED_LATE_RESULT'})
    engine._ocr_result('heatcharting', 1, {'available': True, 'text': 'ISOLATED_LATE_OCR'})
    assert not values and 'heatcharting' not in engine.pending


def test_source_ocr_interval_is_independent(observer, monkeypatch):
    engine, _ = observer
    clock = [10.]
    monkeypatch.setattr('desitraderpro.browser_observation.time.monotonic', lambda: clock[0])
    engine.config_getter = lambda: {'enabled': True, 'analysis_interval_ms': 1500,
        'source_configs': {'heatcharting': {'enabled': True, 'analysis_interval_ms': 5000},
                           'tradfye': {'enabled': True, 'analysis_interval_ms': 1000}}}
    captures = []
    monkeypatch.setattr(engine, '_start_ocr', lambda *args: captures.append(args))
    for source in ('heatcharting', 'tradfye'):
        engine.views[source] = SimpleNamespace(closing=False,
            browser=SimpleNamespace(isVisible=lambda: True),
            window=lambda: SimpleNamespace(isMinimized=lambda: False))
        engine.generations[source] = 1
        engine.pending[source] = (1, clock[0])
        engine.last_ocr[source] = 8.
        engine._dom_result(source, 1, {'text': 'ISOLATED_VISIBLE_CANVAS', 'canvas_count': 1})
    assert [row[0] for row in captures] == ['tradfye']

def test_shutdown_prevents_late_dom_and_ocr_delivery(observer):
    engine, values = observer
    engine.pending["tradfye"] = (1, time.monotonic())
    engine.generations["tradfye"] = 1
    engine.shutdown()
    engine._dom_result("tradfye",1,{"text":"Price:2300"})
    engine._ocr_result("tradfye",1,{"available":True,"text":"Price:2300"})
    assert not values and not engine.pending and not engine.timer.isActive()

def test_timeout_marks_error_and_invalidates_late_callback(observer):
    engine, values = observer
    workspace = SimpleNamespace(closing=False,opened=True)
    engine.views["tradfye"] = workspace
    engine.pending["tradfye"] = (2,time.monotonic()-5)
    engine.generations["tradfye"] = 2
    engine.tick()
    tradfye = [value for value in values if value["source"] == "tradfye"]
    assert tradfye[-1]["state"] == "ERROR"
    assert tradfye[-1]["error_code"] == "BROWSER_OBSERVATION_TIMEOUT"
    assert "tradfye" in engine.pending and "tradfye" in engine.timed_out
    engine.tick()
    assert engine.generations["tradfye"] == 3
    engine._dom_result("tradfye",2,{"text":"Price:2300"})
    assert "tradfye" not in engine.pending
    assert len(values) == 2

def test_renderer_failure_is_explicit_and_no_observer_reload(observer):
    engine, values = observer
    engine._crashed("tradfye")
    assert "tradfye" in engine.disconnected
    assert values[-1]["state"] == "DISCONNECTED"
    assert values[-1]["error_code"] == "BROWSER_RENDERER_TERMINATED"
    engine._navigation("tradfye")
    assert "tradfye" not in engine.disconnected and values[-1]["state"] == "LOADING"

def test_invalid_dom_result_is_error_not_connected(observer):
    engine, values = observer
    engine.views["tradfye"] = SimpleNamespace(closing=False)
    engine.generations["tradfye"] = 1
    engine.pending["tradfye"] = (1,time.monotonic())
    engine._dom_result("tradfye",1,None)
    assert values[-1]["error_code"] == "BROWSER_DOM_RESPONSE_INVALID"
    assert values[-1]["state"] == "ERROR"

def test_visible_login_form_blocks_text_and_screenshot(observer):
    engine, values = observer
    engine.views["tradfye"] = SimpleNamespace(closing=False)
    engine.generations["tradfye"] = 1
    engine.pending["tradfye"] = (1,time.monotonic())
    engine._dom_result("tradfye",1,{"text":"Price:2300\nPrivate code","password_visible":True})
    assert values[-1]["state"] == "LOGIN_REQUIRED" and values[-1]["text"] == ""
    assert not engine.ocr_futures

def test_hidden_document_is_labeled_hidden_and_never_raster(observer):
    engine, values = observer
    browser=SimpleNamespace(isVisible=lambda:False)
    engine.views["tradfye"] = SimpleNamespace(closing=False,browser=browser,window=lambda:SimpleNamespace(isMinimized=lambda:False))
    engine.generations["tradfye"] = 1
    engine.pending["tradfye"] = (1,time.monotonic())
    engine._dom_result("tradfye",1,{"text":"XAUUSD\nM1\nPrice:2300","canvas_count":1})
    assert values[-1]["state"] == "HIDDEN"
    assert not values[-1]["browser_visible"] and not values[-1]["screenshot_available"]
    assert not engine.ocr_futures

def test_visible_canvas_ocr_is_not_suppressed_by_complete_dom_quotes(observer,monkeypatch):
    engine, values = observer
    engine.views["heatcharting"] = SimpleNamespace(
        closing=False,browser=SimpleNamespace(isVisible=lambda:True),
        window=lambda:SimpleNamespace(isMinimized=lambda:False))
    engine.generations["heatcharting"] = 1
    engine.pending["heatcharting"] = (1,time.monotonic())
    screenshots=[]
    monkeypatch.setattr(engine,"_start_ocr",lambda *args:screenshots.append(args))
    engine._dom_result("heatcharting",1,{"text":"Bid:2300\nAsk:2300.1","canvas_count":1,
        "source_context":{"quote_text":"2300\nSELL\n2300.1\nBUY"}})
    assert len(screenshots) == 1
    assert values[-1]["source_context"]["quote_text"] == "2300\nSELL\n2300.1\nBUY"

def test_capture_failure_logs_type_without_private_text(observer, caplog):
    engine, values = observer
    def broken(value):
        raise RuntimeError("never-log-this-secret")
    engine.sink = broken
    engine.publish(payload("tradfye","DOM_VISIBLE_TEXT","READY","never-log-this-secret",1))
    assert "RuntimeError" in caplog.text and "never-log-this-secret" not in caplog.text

def test_ocr_rejects_empty_or_oversized_images():
    assert not read_viewport(b"")["available"]
    assert not read_viewport(b"x"*(8*1024*1024+1))["available"]

def test_actual_qt_dom_fixture_reads_only_visible_rendered_labels(qapp):
    """This is an offline DOM contract fixture, explicitly not live market proof."""
    profile = QWebEngineProfile()
    view = QWebEngineView()
    page = QWebEnginePage(profile,view)
    view.setPage(page)
    view.resize(800,600)
    view.show()
    loop=QEventLoop()
    page.loadFinished.connect(loop.quit)
    page.setHtml("""<!doctype html><html><body>
    <h1>XAUUSD</h1><p>Price: 2300.25</p>
    <div role="list" aria-label="XAUUSD">Watchlist XAUUSD</div>
    <button role="tab" aria-selected="true" aria-label="1m">1m</button>
    <p style="display:none">Hidden Price:999</p>
    <p style="position:absolute;top:9000px">Offscreen Price:888</p>
    <form><p>Private form value</p><input type="password" value="secret"></form>
    <script>window.privateState='DO NOT READ'</script>
    </body></html>""")
    QTimer.singleShot(10000,loop.quit)
    loop.exec()
    result=[]
    page.runJavaScript(VISIBLE_DOM_SCRIPT,QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                       lambda value:(result.append(value),loop.quit()))
    QTimer.singleShot(10000,loop.quit)
    loop.exec()
    try:
        assert result
        result[0] = json.loads(result[0]) if isinstance(result[0], str) else result[0]
        assert isinstance(result[0],dict)
        assert "Price: 2300.25" in result[0]["text"]
        assert "Hidden Price" not in result[0]["text"] and "Offscreen" not in result[0]["text"]
        assert "Private form value" not in result[0]["text"] and "DO NOT READ" not in result[0]["text"]
        assert result[0]["selected_timeframes"] == ["M1"]
        assert result[0]["instrument_labels"] == []
        assert result[0]["password_visible"]
    finally:
        view.close()
        view.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        profile.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)

def test_delayed_ocr_rechecks_current_visibility(observer):
    engine, values = observer
    engine.views["tradfye"] = SimpleNamespace(
        closing=False,browser=SimpleNamespace(isVisible=lambda:False),
        window=lambda:SimpleNamespace(isMinimized=lambda:False))
    engine.generations["tradfye"] = 1
    engine._ocr_result("tradfye",1,{"available":True,"text":"Price:2300",
                                  "observed_at_ms":1700000000000,"capture_ms":4000})
    assert values[-1]["state"] == "HIDDEN"
    assert values[-1]["observed_at_ms"] == 1700000000000
    assert not values[-1]["screenshot_available"]

def test_unchanged_fresh_screenshot_does_not_repeat_ocr(observer, monkeypatch):
    from concurrent.futures import Future

    from PySide6.QtGui import QColor, QPainter, QPixmap
    engine, values = observer
    pixmap=QPixmap(400,200)
    pixmap.fill(QColor("white"))
    painter = QPainter(pixmap)
    for index, color in enumerate(('red', 'green', 'blue', 'white')):
        painter.fillRect(index * 100, 0, 100, 200, QColor(color))
    painter.end()
    engine.views["tradfye"] = SimpleNamespace(
        closing=False,browser=SimpleNamespace(isVisible=lambda:True,grab=lambda:pixmap,
                                              width=lambda:400,height=lambda:200),
        window=lambda:SimpleNamespace(isMinimized=lambda:False))
    engine.generations["tradfye"] = 1
    calls=[]
    def submit(call,png):
        calls.append(png)
        future=Future()
        future.set_result({"available":True,"text":"LOCAL OCR UNIT FIXTURE"})
        return future
    monkeypatch.setattr(engine.executor,"submit",submit)
    monkeypatch.setattr(engine,"_native_viewport",lambda browser:None)
    engine._start_ocr("tradfye",1,{"browser_visible":True,"screenshot_available":True})
    QApplication.processEvents()
    engine._start_ocr("tradfye",1,{"browser_visible":True,"screenshot_available":True})
    assert len(calls) == 1
    assert values[-1]["method"] == "SCREENSHOT_OCR"


def test_blank_accelerated_capture_is_ocr_failure_without_erasing_dom(observer, monkeypatch):
    from PySide6.QtGui import QColor, QPixmap
    engine, values = observer
    pixmap = QPixmap(400, 200)
    pixmap.fill(QColor('black'))
    engine.views['tradfye'] = SimpleNamespace(closing=False, browser=SimpleNamespace(grab=lambda:pixmap))
    monkeypatch.setattr(engine, '_native_viewport', lambda browser: None)
    engine._start_ocr('tradfye', 1, {'browser_visible':True})
    assert values[-1]['method'] == 'SCREENSHOT_OCR'
    assert values[-1]['state'] == 'UNAVAILABLE'
    assert values[-1]['error_code'] == 'VIEWPORT_NOT_RENDERED'
    assert not engine.ocr_futures


def test_native_capture_never_reads_an_inactive_window(observer):
    from PySide6.QtCore import QPoint, QRect, QSize
    engine, _ = observer
    engine.capture_retry_at[123] = float('inf')
    host = SimpleNamespace(screen=lambda:object(), isActiveWindow=lambda:False,
                           isMinimized=lambda:False, rect=lambda:QRect(0, 0, 900, 700), winId=lambda:123)
    browser = SimpleNamespace(window=lambda:host, isVisible=lambda:True,
                              mapTo=lambda target, point:QPoint(100, 80), size=lambda:QSize(600, 400))
    assert engine._native_viewport(browser) is None


def test_compositor_fallback_is_bounded_to_visible_browser(observer, monkeypatch):
    engine, _ = observer
    engine.capture_retry_at[123] = float("inf")
    from PySide6.QtCore import QPoint, QRect, QSize
    calls = []
    screen = SimpleNamespace(
        geometry=lambda:QRect(0, 0, 1920, 1080),
        grabWindow=lambda *args:calls.append(args) or object())
    host = SimpleNamespace(screen=lambda:screen, isActiveWindow=lambda:True,
                           isMinimized=lambda:False, rect=lambda:QRect(0, 0, 900, 700),
                           winId=lambda:123)
    browser = SimpleNamespace(window=lambda:host, isVisible=lambda:True,
                              mapTo=lambda target, point:QPoint(100, 80),
                              mapToGlobal=lambda point:QPoint(150, 110),
                              size=lambda:QSize(600, 400))
    monkeypatch.setattr(BrowserObservationEngine, '_rendered_viewport', lambda pixmap:False)
    assert engine._native_viewport(browser) is not None
    assert calls == [(123, 100, 80, 600, 400), (0, 150, 110, 600, 400)]


def test_compositor_fallback_refuses_offscreen_browser(observer, monkeypatch):
    engine, _ = observer
    engine.capture_retry_at[123] = float("inf")
    from PySide6.QtCore import QPoint, QRect, QSize
    calls = []
    screen = SimpleNamespace(geometry=lambda:QRect(0, 0, 1920, 1080),
                             grabWindow=lambda *args:calls.append(args) or object())
    host = SimpleNamespace(screen=lambda:screen, isActiveWindow=lambda:True,
                           isMinimized=lambda:False, rect=lambda:QRect(0, 0, 900, 700),
                           winId=lambda:123)
    browser = SimpleNamespace(window=lambda:host, isVisible=lambda:True,
                              mapTo=lambda target, point:QPoint(100, 80),
                              mapToGlobal=lambda point:QPoint(1800, 110),
                              size=lambda:QSize(600, 400))
    monkeypatch.setattr(BrowserObservationEngine, '_rendered_viewport', lambda pixmap:False)
    assert engine._native_viewport(browser) is None
    assert calls == [(123, 100, 80, 600, 400)]

def test_ocr_worker_return_is_marshaled_to_gui_thread(observer):
    from concurrent.futures import ThreadPoolExecutor

    from PySide6.QtCore import QThread
    engine, values = observer
    def gui_visibility():
        assert QThread.currentThread() == engine.thread()
        return False
    engine.views["tradfye"] = SimpleNamespace(
        closing=False,browser=SimpleNamespace(isVisible=gui_visibility),
        window=lambda:SimpleNamespace(isMinimized=lambda:False))
    engine.generations["tradfye"] = 1
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(engine.ocr_ready.emit,"tradfye",1,
                      {"available":True,"text":"LOCAL OCR UNIT FIXTURE",
                       "observed_at_ms":1700000000000}).result()
    assert not values
    QApplication.processEvents()
    assert values[-1]["state"] == "HIDDEN"

def test_automatic_source_initialisation_respects_disabled_config(qapp):
    from PySide6.QtCore import QUrl

    from desitraderpro.vendor_browser import InstitutionalWebsiteWorkspaces
    attempts=[]
    fake=SimpleNamespace(closed=False,observer=SimpleNamespace(_config=lambda:{"enabled":False}),
                         dashboard=SimpleNamespace(url=lambda:QUrl("http://127.0.0.1:8765/")),
                         _ensure_view=lambda key:attempts.append(key))
    InstitutionalWebsiteWorkspaces.ensure_observation_sources(fake)
    assert attempts == []

def test_automatic_source_initialisation_does_not_reopen_or_relayout_existing_views(qapp):
    from PySide6.QtCore import QSize, QUrl

    from desitraderpro.vendor_browser import InstitutionalWebsiteWorkspaces
    calls=[]
    size=QSize(1440,940)
    view=SimpleNamespace(opened=True,isVisible=lambda:False,size=lambda:size,
                         resize=lambda value:calls.append("resize"),
                         layout=lambda:SimpleNamespace(activate=lambda:calls.append("layout")),
                         ensure_open=lambda:calls.append("reopen"))
    fake=SimpleNamespace(closed=False,observer=SimpleNamespace(_config=lambda:{"enabled":True}),
                         dashboard=SimpleNamespace(url=lambda:QUrl("http://127.0.0.1:8765/"),size=lambda:size),
                         views={"heatcharting":view,"tradfye":view},_ensure_view=lambda key:None)
    InstitutionalWebsiteWorkspaces.ensure_observation_sources(fake)
    InstitutionalWebsiteWorkspaces.ensure_observation_sources(fake)
    assert calls == []


def test_fullscreen_reparent_shows_same_browser_and_restores_without_reloading(qapp):
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from desitraderpro.vendor_browser import OriginalWebsiteView

    class TestView(QWidget):
        fullscreen = OriginalWebsiteView.fullscreen
        exit_fullscreen = OriginalWebsiteView.exit_fullscreen
        restore_browser = OriginalWebsiteView.restore_browser

    host = TestView()
    host.website = SimpleNamespace(name='TEST_ONLY Chart')
    host.fullscreen_dialog = None
    host.content_layout = QVBoxLayout(host)
    host.browser = QLabel('TEST_ONLY existing chart', host)
    host.content_layout.addWidget(host.browser)
    host.show()
    qapp.processEvents()
    original = host.browser
    host.fullscreen()
    qapp.processEvents()
    assert host.browser is original
    assert original.isVisible()
    assert original.window() is host.fullscreen_dialog
    assert host.fullscreen_dialog.width() > 400
    host.fullscreen_dialog.close()
    qapp.processEvents()
    assert host.fullscreen_dialog is None
    assert original.isVisible() and original.window() is host
    host.close()


def test_native_capture_reads_only_selected_browser_when_host_is_occluded(observer):
    import numpy as np
    from PySide6.QtCore import QPoint, QRect, QSize
    engine, _ = observer
    calls = []
    screen = SimpleNamespace(devicePixelRatio=lambda:1.5)
    host = SimpleNamespace(screen=lambda:screen, isMinimized=lambda:False,
                           isActiveWindow=lambda:False, rect=lambda:QRect(0, 0, 900, 700), winId=lambda:123)
    browser = SimpleNamespace(window=lambda:host, isVisible=lambda:True,
                              mapTo=lambda target, point:QPoint(100, 80), size=lambda:QSize(600, 400))
    pixels = np.zeros((600, 900, 4), dtype=np.uint8)
    pixels[:, :, 3] = 255
    def region(*bounds):
        calls.append(bounds)
        return pixels, 1700000000123
    engine.window_captures[123] = SimpleNamespace(region=region, closed=False, close=lambda:None)
    pixmap, stamp = engine._native_viewport(browser)
    assert calls == [(150., 120., 900., 600.)]
    assert (pixmap.width(), pixmap.height(), stamp) == (900, 600, 1700000000123)


def test_native_frame_timestamp_survives_ocr_completion(observer, monkeypatch):
    from concurrent.futures import Future

    from PySide6.QtGui import QColor, QPixmap
    engine, values = observer
    pixmap = QPixmap(400, 200)
    pixmap.fill(QColor('black'))
    engine.generations['tradfye'] = 1
    engine.views['tradfye'] = SimpleNamespace(closing=False,
        browser=SimpleNamespace(width=lambda:400, height=lambda:200, isVisible=lambda:True),
        window=lambda:SimpleNamespace(isMinimized=lambda:False))
    monkeypatch.setattr(engine, '_native_viewport', lambda browser:(pixmap, 1700000000123))
    monkeypatch.setattr(engine, '_rendered_viewport', lambda value:True)
    def submit(reader, png):
        future = Future()
        future.set_result({'available':True, 'text':'LOCAL OCR UNIT FIXTURE'})
        return future
    monkeypatch.setattr(engine.executor, 'submit', submit)
    engine._start_ocr('tradfye', 1, {'browser_visible':True})
    QApplication.processEvents()
    assert values[-1]['observed_at_ms'] == 1700000000123
