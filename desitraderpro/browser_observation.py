"""Read-only live observation of existing authenticated Qt vendor documents.

Only the GUI thread touches Qt objects. Local OCR runs in a bounded pool and
returns by queued signal. Observation never reloads a website or opens a profile.
"""
import hashlib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, QRect, Qt, QTimer, Signal, Slot
from PySide6.QtWebEngineCore import QWebEngineScript

from .chart_image import read_chart_viewport
from .vendor_policy import public_https_host, vendor_host

LOG = logging.getLogger("desitraderpro.browser_observation")

VISIBLE_DOM_SCRIPT = r"""(() => {
  const forbidden = 'script,style,noscript,input,textarea,select,form,[contenteditable="true"],[aria-hidden="true"],[data-private]';
  const visible = (element) => {
    if (!element || element.closest(forbidden)) return false;
    const win = element.ownerDocument.defaultView;
    const style = win.getComputedStyle(element), rect = element.getBoundingClientRect();
    const local = style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity) !== 0 &&
      rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.right > 0 &&
      rect.top < win.innerHeight && rect.left < win.innerWidth;
    return local && (element.ownerDocument === document || (win.frameElement && visible(win.frameElement)));
  };
  const documents = [document];
  let inaccessibleFrames = 0;
  for (let index=0; index<documents.length && documents.length<12; index++) {
    for (const frame of documents[index].querySelectorAll('iframe')) {
      if (!visible(frame)) continue;
      try {
        const child = frame.contentDocument;
        if (child && child.documentElement && !documents.includes(child)) documents.push(child);
        else inaccessibleFrames++;
      } catch (_) { inaccessibleFrames++; }
      if (documents.length >= 12) break;
    }
  }
  const query = selector => documents.flatMap(doc => [...doc.querySelectorAll(selector)]);
  const viewportRect = element => {
    const rect = element.getBoundingClientRect();
    let x = rect.left, y = rect.top, win = element.ownerDocument.defaultView;
    while (win && win !== window && win.frameElement) {
      const frame = win.frameElement, parentRect = frame.getBoundingClientRect();
      x += parentRect.left + frame.clientLeft; y += parentRect.top + frame.clientTop;
      win = frame.ownerDocument.defaultView;
    }
    const left = Math.max(0,x), top = Math.max(0,y);
    return {x:left, y:top, width:Math.max(0,Math.min(x+rect.width,innerWidth)-left),
      height:Math.max(0,Math.min(y+rect.height,innerHeight)-top)};
  };
  const lines = [], labels = [], timeframes = [], instruments = [];
  const scopedText = (root) => {
    const rows = [], walk = root.ownerDocument.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let visited = 0, length = 0;
    while (walk.nextNode() && visited++ < 300 && length < 2000) {
      const node = walk.currentNode, text = (node.textContent || '').replace(/\s+/g, ' ').trim();
      if (text && visible(node.parentElement)) { rows.push(text); length += text.length + 1; }
    }
    return rows.join('\n').slice(0,2000);
  };
  const normalizeTf = text => {
    const match = text.trim().match(/^(\d+)\s*(m|min|mins|minutes|h|hour|hours)$/i);
    return match ? ((match[2].toLowerCase().startsWith('h') ? 'H' : 'M') + match[1]) : '';
  };
  const source_context = {scope_status:'UNAVAILABLE', chart_header_text:'', quote_text:'',
    shared_timeframe_text:'', selected_market_text:'',
    route_kind:location.pathname === '/chart' ? 'chart' : location.pathname === '/terminal' ? 'terminal' : 'other',
    frame_status:inaccessibleFrames ? 'VISIBLE_FRAME_CONTENT_UNAVAILABLE' : documents.length > 1 ? 'VISIBLE_SAME_ORIGIN_FRAMES_CAPTURED' : 'MAIN_DOCUMENT_ONLY'};
  let scopedTimeframes = null;
  if (/(^|\.)heatcharting\.com$/i.test(location.hostname) && source_context.route_kind === 'chart') {
    scopedTimeframes = [];
    const legendText = element => {
      const text = scopedText(element);
      if (/^Gold Spot\s*\/\s*U\.S\. Dollar\s*\n/.test(text)) return text;
      // Compact layouts may expose the full instrument as an accessible name
      // while displaying an abbreviation. A bare XAU label is insufficient.
      const description = [element.getAttribute('aria-label'), element.getAttribute('title')]
        .find(value => value && /^Gold Spot\s*\/\s*U\.S\. Dollar$/i.test(value.trim()));
      return description ? description.trim()+'\n'+text : text;
    };
    const legends = query('button').filter(element => visible(element) &&
      /^Gold Spot\s*\/\s*U\.S\. Dollar\s*\n/.test(legendText(element))).slice(0,6);
    const panes = [];
    for (const legend of legends) {
      const instrumentLegend = legendText(legend);
      let header = legend;
      for (let i=0; i<3 && header.parentElement; i++) {
        const ancestor = header.parentElement, rect = ancestor.getBoundingClientRect(), text = scopedText(ancestor);
        if (!visible(ancestor) || rect.height > 150 || text.length > 1500 ||
            [...ancestor.querySelectorAll('button')].filter(element => visible(element) &&
              /^Gold Spot\s*\/\s*U\.S\. Dollar\s*\n/.test(legendText(element))).length !== 1) break;
        header = ancestor;
        if (/\nO\n/.test(text) && /\nC\n/.test(text)) break;
      }
      let pane = header;
      for (let i=0; i<6 && pane.parentElement; i++) {
        const ancestor = pane.parentElement;
        if (!visible(ancestor) || [...ancestor.querySelectorAll('button')].filter(element => visible(element) &&
            /^Gold Spot\s*\/\s*U\.S\. Dollar\s*\n/.test(legendText(element))).length !== 1) break;
        pane = ancestor;
      }
      const paneTf = instrumentLegend.split('\n').map(normalizeTf).filter(Boolean);
      scopedTimeframes.push(...paneTf);
      let paneBounds = viewportRect(pane);
      // Vendor layouts may put full instrument text on only one of several
      // panes. Anchor that legend to its actual plotting canvas rather than
      // allowing an ancestor to expand across neighbouring chart types.
      const headerBounds = viewportRect(legend);
      const plots = [...legend.ownerDocument.querySelectorAll('canvas')].filter(visible)
        .map(element => ({element, bounds:viewportRect(element)}))
        .filter(({bounds}) => bounds.width >= 100 && bounds.height >= 100 &&
          bounds.y + bounds.height > headerBounds.y + headerBounds.height &&
          bounds.y >= headerBounds.y - 40 &&
          Math.min(bounds.x+bounds.width,headerBounds.x+headerBounds.width) -
            Math.max(bounds.x,headerBounds.x) >= Math.min(bounds.width,headerBounds.width)*.5)
        .sort((a,b) => a.bounds.y-b.bounds.y || b.bounds.width*b.bounds.height-a.bounds.width*a.bounds.height);
      if (plots.length && paneBounds.width > plots[0].bounds.width*1.6) {
        const plot = plots[0].bounds;
        const x = plot.x, y = Math.min(headerBounds.y,plot.y);
        const neighbours = query('canvas').filter(visible).map(viewportRect).filter(bounds =>
          bounds.width >= 100 && bounds.height >= 100 && bounds.x >= plot.x+plot.width &&
          bounds.y < plot.y+plot.height && bounds.y+bounds.height > plot.y);
        const right = Math.min(innerWidth, plot.x+plot.width+75,
          ...neighbours.map(bounds => bounds.x));
        paneBounds = {x,y,width:right-x,height:plot.y+plot.height-y};
      }
      const headerText = scopedText(header);
      panes.push({id:'pane-'+(panes.length+1), header_text:headerText.startsWith('Gold Spot') ? headerText : instrumentLegend+'\n'+headerText.replace(scopedText(legend), ''),
        text:scopedText(pane), bounds:paneBounds, timeframe:paneTf.length===1 ? paneTf[0] : null});
    }
    if (panes.length) {
      source_context.chart_panes = JSON.stringify(panes);
      source_context.chart_header_text = panes.map(pane => pane.header_text).join('\n');
      source_context.scope_status = panes.length === 1 ? 'SINGLE_CHART_LEGEND' : 'MULTI_CHART_LEGENDS';
      const quotes = query('button').filter(visible).map(scopedText);
      const sell = quotes.filter(text => /^\d[\d,.]*\s*\nSELL$/i.test(text));
      const buy = quotes.filter(text => /^\d[\d,.]*\s*\nBUY$/i.test(text));
      if (sell.length === 1 && buy.length === 1) source_context.quote_text = sell[0]+'\n'+buy[0];
    }
  } else if (/(^|\.)tradfye\.com$/i.test(location.hostname) && source_context.route_kind === 'terminal') {
    scopedTimeframes = [];
    const shared = query('[aria-label="Shared timeframe"]').filter(visible);
    source_context.scope_status = shared.length > 1 ? 'AMBIGUOUS' : 'UNAVAILABLE';
    if (shared.length === 1) {
      const selected = [...shared[0].querySelectorAll('[aria-pressed="true"],[aria-selected="true"]')].filter(visible);
      const captions = selected.map(scopedText).filter(text => normalizeTf(text));
      source_context.shared_timeframe_text = captions.join('\n');
      scopedTimeframes = captions.map(normalizeTf);
      if (captions.length === 1) source_context.scope_status = 'SINGLE_CHART_LEGEND';
    }
    const market = query('button').filter(element => {
      const rect = element.getBoundingClientRect();
      return visible(element) && rect.left < 220 && rect.top > 40 && rect.top < 120 &&
        /\u25be/.test(scopedText(element));
    });
    if (market.length === 1) source_context.selected_market_text = scopedText(market[0]);
    const units = query('[aria-pressed="true"],[aria-selected="true"]').filter(visible).map(scopedText)
      .filter(text => text === '$' || text === 'BTC');
    if (new Set(units).size === 1) source_context.displayed_quantity_unit = units[0] === '$' ? 'USD' : 'BTC';
  }
  let count = 0, chars = 0;
  for (const doc of documents) {
    const walk = doc.createTreeWalker(doc.body || doc.documentElement, NodeFilter.SHOW_TEXT);
    while (walk.nextNode() && count++ < 6000 && chars < 16000) {
      const node = walk.currentNode, element = node.parentElement;
      const text = (node.textContent || '').replace(/\s+/g, ' ').trim();
      if (text && visible(element)) { lines.push(text.slice(0,1000)); chars += text.length + 1; }
    }
  }
  let controls = 0;
  for (const element of query('[aria-label],[role="tab"],[aria-selected="true"],[aria-pressed="true"],[data-state="active"]')) {
    if (controls++ > 1000 || labels.length >= 100) break;
    if (!visible(element)) continue;
    const label = element.getAttribute('aria-label') || element.textContent || '';
    if (label.trim() && label.length <= 160 && !/password|account|email|token|secret|code|login/i.test(label)) labels.push(label.trim());
    const selected = element.getAttribute('aria-selected') === 'true' || element.getAttribute('aria-pressed') === 'true' || element.getAttribute('data-state') === 'active' || ['true','page'].includes(element.getAttribute('aria-current'));
    const chartLabel = label.match(/^(?:chart(?: for)?|instrument|symbol)\s*[:=]?\s*(BTC\/?USDT|XAU\/?USD|GC|MGC|GOLD)\b/i);
    const selectedSymbol = selected && label.trim().match(/^(BTC\/?USDT|XAU\/?USD|GC|MGC|GOLD)$/i);
    if (chartLabel || selectedSymbol) instruments.push((chartLabel || selectedSymbol)[1].toUpperCase());
    if ((element.getAttribute('aria-selected') === 'true' || element.getAttribute('aria-pressed') === 'true' || element.getAttribute('data-state') === 'active') && /^(M[1-9][0-9]*|H[1-9][0-9]*|[1-9][0-9]*\s*(?:m|min|mins|minutes|h|hour|hours))$/i.test(label.trim())) {
      const tf = label.trim().match(/^(\d+)\s*(m|min|mins|minutes|h|hour|hours)$/i);
      timeframes.push(tf ? ((tf[2].toLowerCase().startsWith('h') ? 'H' : 'M') + tf[1]) : label.trim().toUpperCase());
    }
  }
  const password = query('input[type="password"]').some(element => {
    const rect = element.getBoundingClientRect(); return rect.width > 0 && rect.height > 0;
  });
  return JSON.stringify({text:lines.join('\n').slice(0,16000), labels, source_context,
    selected_timeframes:[...new Set(scopedTimeframes === null ? timeframes : scopedTimeframes)],
    instrument_labels:[...new Set(instruments)], password_visible:password, canvas_count:query('canvas').filter(visible).length,
    ready:document.readyState === 'complete'});
})()"""

def clean_text(text: str) -> str:
    secret = re.compile(r"password|authorization|bearer\s|access.?token|refresh.?token|api.?key|private.?code|\b\S+@\S+\b", re.I)
    return "\n".join(line for line in text.splitlines() if not secret.search(line))[:16000]

def clean_context(value: Any) -> dict[str,str]:
    allowed = {"scope_status","chart_header_text","quote_text","shared_timeframe_text",
               "selected_market_text","route_kind","chart_panes","frame_status","displayed_quantity_unit"}
    if not isinstance(value,dict):
        return {}
    cleaned = {name:clean_text(text)[:2000] for name,text in value.items()
               if name in allowed and name != "chart_panes" and isinstance(text,str)}
    if isinstance(value.get("chart_panes"),str):
        try:
            panes = json.loads(value["chart_panes"])
            bounded: list[dict[str,Any]] = []
            for pane in panes[:6] if isinstance(panes,list) else []:
                if not isinstance(pane,dict):
                    continue
                row: dict[str,Any] = {key:clean_text(pane[key])[:600 if key == "header_text" else 1000]
                       for key in ("id","header_text","text","ocr_text","timeframe","axis_price_text")
                       if isinstance(pane.get(key),str)}
                bounds = pane.get("bounds",{})
                if isinstance(bounds,dict) and all(isinstance(bounds.get(key),(int,float)) and
                        0 <= bounds[key] <= 10000 for key in ("x","y","width","height")):
                    row["bounds"] = {key:bounds[key] for key in ("x","y","width","height")}
                if len(json.dumps(bounded+[row])) > 8000:
                    break
                bounded.append(row)
            cleaned["chart_panes"] = json.dumps(bounded)
        except (ValueError,TypeError):
            cleaned["chart_panes"] = "[]"
    return cleaned


def scoped_ocr_context(value, context, scale_x, scale_y):
    """Assign only actual OCR words inside observed DOM pane rectangles."""
    context = clean_context(context)
    try:
        panes = json.loads(context.get("chart_panes","[]"))
        for pane in panes:
            bounds = pane.get("bounds")
            if not bounds:
                continue
            left, top = bounds["x"] * scale_x, bounds["y"] * scale_y
            right, bottom = left + bounds["width"] * scale_x, top + bounds["height"] * scale_y
            rows = []
            axis_words = []
            for line in value.get("lines",[])[:300]:
                words = []
                for word in line.get("words",[])[:100]:
                    box = word.get("bounds",{})
                    if all(isinstance(box.get(key),(int,float)) for key in ("x","y","width","height")):
                        if (left <= box["x"] and top <= box["y"] and
                                box["x"] + box["width"] <= right and box["y"] + box["height"] <= bottom):
                            words.append(str(word.get("text","")))
                            if box["x"] >= right - min(90 * scale_x, (right-left)*.25):
                                axis_words.append(word)
                if words:
                    rows.append(" ".join(words))
            pane["ocr_text"] = clean_text("\n".join(rows))[:1000]
            # A price-axis tick by itself is never a current quote. The observed
            # current-price badge has a candle countdown immediately underneath.
            # Match that spatial pair in this same pane/screenshot only.
            badges = []
            for word in axis_words:
                price_text = str(word.get("text", ""))
                box = word["bounds"]
                if not re.fullmatch(r"\d{1,6}(?:,\d{3})*\.\d{2,3}", price_text):
                    continue
                for clock in axis_words:
                    clock_text = str(clock.get("text", ""))
                    timer = clock["bounds"]
                    if (re.fullmatch(r"(?:[0-5]\d:[0-5]\d|[0-5]\d:[0-5]\d:[0-5]\d)", clock_text)
                            and 0 <= timer["y"] - box["y"] - box["height"] <= box["height"] + 10 * scale_y
                            and abs(timer["x"] - box["x"]) <= 18 * scale_x):
                        badges.append(price_text + "\n" + clock_text)
            pane["axis_price_text"] = badges[0] if len(badges) == 1 else ""
        context["chart_panes"] = json.dumps(panes)
    except (ValueError,TypeError,AttributeError):
        context["chart_panes"] = "[]"
    return clean_context(context)

def payload(source: str, method: str, state: str, text: str, duration: float,
            observed_at_ms: int | None = None, **metadata: Any) -> dict:
    now = observed_at_ms if observed_at_ms is not None else int(time.time() * 1000)
    cleaned = clean_text(text)
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    return {"source":source, "method":method, "state":state, "text":cleaned,
            "observation_id":f"{source}:{now}:{digest[:16]}:{method}",
            "observed_at_ms":now, "content_hash":digest, "capture_ms":max(0.0,duration), **metadata}

class BrowserObservationEngine(QObject):
    ocr_ready = Signal(str, int, object)

    def __init__(self, views, sink, config_getter=None, parent=None):
        super().__init__(parent)
        self.views, self.sink, self.config_getter = views, sink, config_getter
        self.closed = False
        self.generations: dict[str,int] = {}
        self.pending: dict[str,tuple[int,float]] = {}
        self.timed_out: set[str] = set()
        self.next_attempt: dict[str,float] = {}
        self.last_ocr: dict[str,float] = {}
        self.last_dom_capture: dict[str,float] = {}
        self.last_screenshot_hash: dict[str,str] = {}
        self.window_captures: dict[int,Any] = {}
        self.capture_retry_at: dict[int,float] = {}
        self.ocr_futures: dict[str,Any] = {}
        self.watched: set[str] = set()
        self.disconnected: set[str] = set()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dtp-viewport-ocr")
        self.ocr_ready.connect(self._ocr_result, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

    def _config(self, source=None) -> dict:
        value = self.config_getter() if self.config_getter else {}
        if not isinstance(value,dict):
            return {}
        source_configs = value.get("source_configs")
        if source and isinstance(source_configs,dict) and isinstance(source_configs.get(source),dict):
            return {key: row for key, row in value.items() if key != "source_configs"} | source_configs[source]
        return value

    def _source_enabled(self, source) -> bool:
        try:
            return bool(self._config(source).get("enabled", True))
        except Exception as error:
            LOG.error("VISUAL_CAPTURE_CONFIG_FAILED source=%s type=%s", source, type(error).__name__)
            return False

    def publish(self, value: dict) -> None:
        if self.closed or not self.sink:
            return
        try:
            value.setdefault("browser_generation", self.generations.get(value["source"], 0))
            if self.sink(value) is False:
                LOG.warning("VISUAL_CAPTURE_BACKPRESSURE source=%s",value["source"])
        except Exception as error:
            LOG.error("VISUAL_CAPTURE_DELIVERY_FAILED source=%s type=%s",
                      value["source"],type(error).__name__)

    def _health(self,key,state,error_code=None) -> None:
        self.publish(payload(key,"DOM_VISIBLE_TEXT",state,"",0,browser_visible=False,
                             screenshot_available=False,error_code=error_code))

    def _navigation(self,key) -> None:
        self.generations[key] = self.generations.get(key,0)+1
        self.pending.pop(key,None)
        self.timed_out.discard(key)
        self.disconnected.discard(key)
        self._health(key,"LOADING")

    def _crashed(self,key) -> None:
        self.generations[key] = self.generations.get(key,0)+1
        self.pending.pop(key,None)
        self.timed_out.discard(key)
        self.disconnected.add(key)
        self._health(key,"DISCONNECTED","BROWSER_RENDERER_TERMINATED")

    def tick(self) -> None:
        if self.closed:
            return
        try:
            config = self._config()
            interval = max(500,min(10000,int(config.get("observation_interval_ms",1000))))
            self.timer.setInterval(interval)
        except Exception as error:
            LOG.error("VISUAL_CAPTURE_CONFIG_FAILED type=%s",type(error).__name__)
            return
        if not config.get("enabled",True):
            return
        now = time.monotonic()
        for key in ("heatcharting","tradfye"):
            try:
                source_configs = config.get("source_configs", {})
                override = source_configs.get(key, {}) if isinstance(source_configs,dict) else {}
                source_config = config | override if isinstance(override,dict) else config
                source_interval = max(500,min(10000,int(source_config.get("observation_interval_ms",1000))))/1000
            except Exception as error:
                LOG.error("VISUAL_CAPTURE_CONFIG_FAILED source=%s type=%s", key, type(error).__name__)
                continue
            if not source_config.get("enabled", True):
                continue
            workspace = self.views.get(key)
            if workspace is None or workspace.closing or not workspace.opened:
                if now >= self.next_attempt.get(key,0):
                    self._health(key,"UNAVAILABLE","BROWSER_WORKSPACE_NOT_OPEN")
                    self.next_attempt[key] = now+5
                continue
            if key in self.pending:
                generation,started = self.pending[key]
                if now-started > 4 and key not in self.timed_out:
                    self.timed_out.add(key)
                    self.generations[key] = generation+1
                    self.next_attempt[key] = now+3
                    self._health(key,"ERROR","BROWSER_OBSERVATION_TIMEOUT")
                continue
            if key in self.disconnected or now < self.next_attempt.get(key,0):
                continue
            if (isinstance(config.get("source_configs"),dict) and
                    now - self.last_dom_capture.get(key, -1e9) <
                    source_interval):
                continue
            try:
                page = workspace.browser.page()
                if key not in self.watched:
                    page.loadStarted.connect(lambda k=key:self._navigation(k))
                    page.renderProcessTerminated.connect(lambda status,code,k=key:self._crashed(k))
                    self.watched.add(key)
                host = public_https_host(page.url().toString())
                if not host or not vendor_host(workspace.website,host):
                    self._health(key,"LOGIN_REQUIRED","VENDOR_DOCUMENT_UNAVAILABLE")
                    self.next_attempt[key] = now+3
                    continue
                if page.isLoading():
                    self._health(key,"LOADING")
                    continue
                generation = self.generations.setdefault(key,0)
                self.pending[key] = (generation,now)
                self.last_dom_capture[key] = now
                page.runJavaScript(VISIBLE_DOM_SCRIPT,QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                                   lambda result,k=key,g=generation:self._dom_result(k,g,result))
            except Exception as error:
                self.pending.pop(key,None)
                self.next_attempt[key] = now+3
                self._health(key,"ERROR","BROWSER_OBJECT_UNAVAILABLE")
                LOG.error("VISUAL_CAPTURE_FAILED source=%s type=%s",key,type(error).__name__)

    def _dom_result(self,key: str,generation: int,result) -> None:
        if self.closed:
            return
        pending = self.pending.get(key)
        if pending is None or pending[0] != generation:
            return
        _,started = self.pending.pop(key)
        self.timed_out.discard(key)
        if not self._source_enabled(key):
            return
        if generation != self.generations.get(key):
            return
        workspace = self.views.get(key)
        if workspace is None or workspace.closing:
            return
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                result = None
        if not isinstance(result,dict):
            self.next_attempt[key] = time.monotonic()+3
            self._health(key,"ERROR","BROWSER_DOM_RESPONSE_INVALID")
            return
        if result.get("password_visible"):
            self.generations[key] = self.generations.get(key, 0) + 1
            self._health(key,"LOGIN_REQUIRED","VISIBLE_SIGN_IN_FORM")
            return
        labels = [str(label)[:160] for label in result.get("labels",[])][:100]
        text = clean_text(str(result.get("text",""))+"\n"+"\n".join(labels))
        visible = bool(workspace.browser.isVisible() and not workspace.window().isMinimized())
        metadata = {"browser_visible":visible,"screenshot_available":visible,
                    "selected_timeframes":result.get("selected_timeframes",[])[:40],
                    "instrument_labels":result.get("instrument_labels",[])[:40],
                    "source_context":clean_context(result.get("source_context"))}
        state = ("READY" if visible else "HIDDEN") if text else "UNAVAILABLE"
        self.publish(payload(key,"DOM_VISIBLE_TEXT",state,text,
                             (time.monotonic()-started)*1000,**metadata))
        try:
            config = self._config(key)
            ocr_interval = max(1000,min(30000,int(config.get("screenshot_interval_ms", config.get("analysis_interval_ms",1500)))))/1000
            if (config.get("ocr_enabled",True) and
                    (result.get("canvas_count",0) or not text or
                     metadata["source_context"].get("frame_status") == "VISIBLE_FRAME_CONTENT_UNAVAILABLE") and
                    time.monotonic()-self.last_ocr.get(key,0) >= ocr_interval):
                self._start_ocr(key,generation,metadata)
        except Exception as error:
            LOG.error("VISUAL_CAPTURE_CONFIG_FAILED type=%s",type(error).__name__)

    @staticmethod
    def _rendered_viewport(pixmap):
        if pixmap is None or pixmap.isNull():
            return False
        image = pixmap.toImage()
        colors = {image.pixelColor(x, y).rgba()
                  for x in range(0, image.width(), max(1, image.width() // 16))
                  for y in range(0, image.height(), max(1, image.height() // 16))}
        return len(colors) >= 4

    def _native_viewport(self, browser):
        # Accelerated WebEngine surfaces can be absent from QWidget.grab().
        # Target the exact EA window, including when another window covers it.
        host = browser.window()
        screen = host.screen()
        if screen is None or host.isMinimized() or not browser.isVisible():
            return None
        origin = browser.mapTo(host, QPoint(0, 0))
        region = QRect(origin, browser.size())
        if region.isEmpty() or not host.rect().contains(region):
            return None
        hwnd = int(host.winId())
        try:
            from PySide6.QtGui import QImage, QPixmap

            from .viewport_capture import ViewportCapture
            capture = self.window_captures.get(hwnd)
            if capture is None and time.monotonic() >= self.capture_retry_at.get(hwnd, 0):
                capture = ViewportCapture(hwnd)
                self.window_captures[hwnd] = capture
            if capture is not None:
                scale = float(screen.devicePixelRatio())
                frame = capture.region(origin.x()*scale, origin.y()*scale,
                                       region.width()*scale, region.height()*scale)
                if frame is not None:
                    pixels, captured = frame
                    image = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0],
                                   QImage.Format.Format_ARGB32).copy()
                    # Preserve the actual native frame timestamp through OCR completion.
                    return QPixmap.fromImage(image), captured
                if capture.closed:
                    capture.close()
                    self.window_captures.pop(hwnd, None)
                    self.capture_retry_at[hwnd] = time.monotonic()+3
        except Exception as error:
            failed = self.window_captures.pop(hwnd, None)
            if failed is not None:
                failed.close()
            self.capture_retry_at[hwnd] = time.monotonic()+30
            LOG.error('WINDOW_GRAPHICS_CAPTURE_FAILED type=%s', type(error).__name__)
        if not host.isActiveWindow():
            return None
        pixmap = screen.grabWindow(host.winId(), region.x(), region.y(), region.width(), region.height())
        if BrowserObservationEngine._rendered_viewport(pixmap):
            return pixmap
        # Some Windows GPU surfaces are absent from the window DC as well.
        # Read only the on-screen browser rectangle, never the whole desktop.
        # The host must still be active when this second capture is performed.
        if not host.isActiveWindow() or host.isMinimized() or not browser.isVisible():
            return None
        global_region = QRect(browser.mapToGlobal(QPoint(0, 0)), browser.size())
        if not screen.geometry().contains(global_region):
            return None
        origin = global_region.topLeft() - screen.geometry().topLeft()
        return screen.grabWindow(0, origin.x(), origin.y(), global_region.width(), global_region.height())

    def _start_ocr(self,key,generation,metadata) -> None:
        workspace = self.views.get(key)
        if self.closed or key in self.ocr_futures or workspace is None or workspace.closing:
            return
        started = time.monotonic()
        self.last_ocr[key] = started
        if metadata.get('browser_visible') is False:
            return
        try:
            # Prefer the compositor's actual browser pixels when the host is
            # visible and active; QWidget.grab can contain chrome plus blank GPU canvases.
            pixmap = self._native_viewport(workspace.browser)
            native_captured = None
            if isinstance(pixmap, tuple):
                pixmap, native_captured = pixmap
            if not self._rendered_viewport(pixmap):
                pixmap = workspace.browser.grab()
                native_captured = None
            if not self._rendered_viewport(pixmap):
                self.publish(payload(key,"SCREENSHOT_OCR","UNAVAILABLE","",0,
                                     error_code="VIEWPORT_NOT_RENDERED",
                                     browser_visible=metadata.get("browser_visible",False),
                                     screenshot_available=False))
                return
            if pixmap.width() > 2400 or pixmap.height() > 2400:
                pixmap = pixmap.scaled(2400,2400,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
            scale_x = pixmap.width()/max(1,workspace.browser.width())
            scale_y = pixmap.height()/max(1,workspace.browser.height())
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if not pixmap.save(buffer,"PNG"):
                raise RuntimeError("Viewport encoding failed")
            png = bytes(buffer.data().data())
            buffer.close()
            image_hash = hashlib.sha256(png).hexdigest()
            self.last_ocr[key] = started
            if image_hash == self.last_screenshot_hash.get(key):
                return
            self.last_screenshot_hash[key] = image_hash
            captured = native_captured or int(time.time()*1000)
            reader = partial(read_chart_viewport, context=metadata.get("source_context", {}),
                             scale_x=scale_x, scale_y=scale_y, captured_at_ms=captured, screenshot_hash=image_hash)
            future = self.executor.submit(reader, png)
            self.ocr_futures[key] = future
            def done(completed):
                try:
                    value = completed.result()
                except Exception as error:
                    LOG.error("VISUAL_OCR_WORKER_FAILED source=%s type=%s",key,type(error).__name__)
                    value = {"available":False,"error_code":"OCR_WORKER_FAILED","text":""}
                if self.closed:
                    return
                value.update(metadata,observed_at_ms=captured,capture_ms=(time.monotonic()-started)*1000,
                             screenshot_hash=image_hash)
                value["source_context"] = scoped_ocr_context(value,metadata.get("source_context",{}),scale_x,scale_y)
                try:
                    self.ocr_ready.emit(key,generation,value)
                except RuntimeError:
                    LOG.info("VISUAL_OCR_RESULT_AFTER_SHUTDOWN source=%s",key)
            future.add_done_callback(done)
        except Exception as error:
            LOG.error("VISUAL_SCREENSHOT_FAILED source=%s type=%s",key,type(error).__name__)
            self.next_attempt[key] = started+3

    @Slot(str, int, object)
    def _ocr_result(self,key,generation,value) -> None:
        self.ocr_futures.pop(key,None)
        if self.closed or generation != self.generations.get(key):
            return
        if not self._source_enabled(key):
            return
        workspace = self.views.get(key)
        if workspace is None or workspace.closing:
            return
        visible = bool(workspace.browser.isVisible() and not workspace.window().isMinimized())
        value["browser_visible"] = visible
        value["screenshot_available"] = bool(value.get("screenshot_hash"))
        metadata = {name:value.get(name) for name in ("browser_visible","screenshot_available",
                    "selected_timeframes","instrument_labels","screenshot_hash")}
        metadata["source_context"] = clean_context(value.get("source_context"))
        metadata["chart_image"] = value.get("chart_image")
        if value.get("available"):
            self.publish(payload(key,"SCREENSHOT_OCR","READY" if visible else "HIDDEN",value.get("text",""),
                                 value.get("capture_ms",0),value.get("observed_at_ms"),**metadata))
        else:
            self.last_screenshot_hash.pop(key, None)
            self.next_attempt[key] = time.monotonic() + 3
            self.publish(payload(key,"SCREENSHOT_OCR","UNAVAILABLE","",value.get("capture_ms",0),
                                 value.get("observed_at_ms"),error_code=value.get("error_code","WINDOWS_OCR_UNAVAILABLE"),
                                 **metadata))

    def shutdown(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        self.pending.clear()
        self.timed_out.clear()
        for future in self.ocr_futures.values():
            future.cancel()
        self.ocr_futures.clear()
        for capture in self.window_captures.values():
            capture.close()
        self.window_captures.clear()
        self.executor.shutdown(wait=False,cancel_futures=True)
