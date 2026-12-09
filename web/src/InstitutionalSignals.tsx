import {AgentPortrait} from './CinematicPresentation';
import {instrumentLabel} from './instrumentLabel';
import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react';
import { Bell, ChevronDown, Radio, RefreshCw, Settings2 } from 'lucide-react';
import { InstitutionalVisualSignals, integrateVisualSignal, StrategySignalTable, VisualSignalDetails } from './InstitutionalVisualSignals';
import { TradingAgentsReport, TradingAgentsReview } from './TradingAgentsReview';
import { institutionalRequestError } from './institutionalRequestError';

type Row = Record<string, any>;
type Snapshot = { analysis_only: boolean; sources: Row[]; signals: Row[]; latency: Row; performance: Row; config: Row;
  agents: Row[]; rejected_signals: Row[]; audit: Row[]; pipeline: Row; visual?: Row; instrument_pipelines?: Record<string, Row>; external_websites_enabled?: boolean };
const groups = ['footprint', 'delta', 'absorption', 'dom', 'structure'];
const sections = [
  ['confirmed', 'Live confirmed signals'], ['developing', 'Developing signals'],
  ['buy', 'High-conviction BUY'], ['sell', 'High-conviction SELL'],
  ['momentum', 'Momentum signals'], ['opportunistic', 'Opportunistic signals'],
  ['rejected', 'Rejected signals'], ['expired', 'Expired signals'],
  ['history', 'Signal history'], ['agents', 'Agent status'],
] as const;
const title = (value: string) => value.toLowerCase().replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase());
const number = (value: unknown, digits = 3) => typeof value === 'number' && Number.isFinite(value)
  ? value.toLocaleString(undefined, { maximumFractionDigits: digits }) : 'Unavailable';
const json = (value: unknown) => JSON.stringify(value ?? null, null, 2);
const stamp = (value: unknown) => typeof value === 'number' && value > 0 ? new Date(value).toISOString() : 'Unavailable';
const providerNames: Record<string, string> = { heatcharting: 'HeatCharting', tradfye: 'Tradfye', mt5: 'MT5', xm_mt5: 'XM / MT5', binance: 'Binance', binance_public: 'Binance public market data' };
const providerLabel = (source: string) => providerNames[source] || source;
const numericalSources = (pipeline: Row): Row[] => Array.isArray(pipeline.sources) ? pipeline.sources : [];
const pipelineSourceLabel = (pipeline: Row) => {
  const approved = numericalSources(pipeline).filter(row => Object.values(row.fields || {}).some(value => value === true));
  const names = (approved.length ? approved : numericalSources(pipeline)).map(row => providerLabel(row.source || '')).filter(Boolean);
  return [...new Set(names)].join(' · ') || providerLabel(pipeline.source || '') || 'Source unavailable';
};
const instrumentOf = (signal: Row) => signal.symbol || (typeof signal.instrument === 'string' ? signal.instrument : signal.instrument?.symbol) || 'Unavailable';
const signalIdentity = (signal: Row) => `${instrumentOf(signal)}:${signal.id}`;

async function request(path: string, options: RequestInit = {}) {
  let response: Response;
  try { response = await fetch('/api/v1/institutional/' + path, {
    ...options, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', ...options.headers },
  }); } catch { throw new Error('The Windows signal host could not be reached. Check the local host connection and retry.'); }
  let body: Row;
  try { body = await response.json(); }
  catch { throw new Error(`Signal service returned a non-JSON response (HTTP ${response.status}). Check System Health and retry.`); }
  if (!response.ok) {
    throw new Error(institutionalRequestError(body.detail, `Signal service returned HTTP ${response.status}.`));
  }
  return body;
}

function normalize(value: Row): Snapshot {
  if (!value || value.analysis_only !== true || !Array.isArray(value.sources) || !Array.isArray(value.signals)) {
    throw new Error('The signal service returned an invalid analysis snapshot.');
  }
  return { ...value, latency: value.latency || {}, performance: value.performance || {}, config: value.config || {},
    agents: Array.isArray(value.agents) ? value.agents : [],
    rejected_signals: Array.isArray(value.rejected_signals) ? value.rejected_signals : [],
    audit: Array.isArray(value.audit) ? value.audit : [], pipeline: value.pipeline || {},
  } as Snapshot;
}

function agentEntries(value: unknown): [string, Row][] {
  if (Array.isArray(value)) return value.map((row, index) => [row.agent || row.id || String(index), row]);
  return value && typeof value === 'object' ? Object.entries(value) as [string, Row][] : [];
}

function AgentEvidence({ value }: { value: unknown }) {
  const rows = agentEntries(value);
  return <div className="agent-evidence" aria-label="Agent evidence summary">{rows.length ? rows.map(([id, row]) =>
    <details className="record-list" key={id}><summary>{row.name || title(id)} · {row.available === false ? 'Unavailable' : row.approved === true ? 'Approved' : row.approved === false ? 'Rejected / unconfirmed' : title(row.status || 'Unreported')}</summary>
      {Array.isArray(row.reasons) && <ul>{row.reasons.map((reason: string, index: number) => <li key={index}>{reason}</li>)}</ul>}
      <p>Processing: {number(row.duration_ms ?? row.latency_ms)} ms · source {providerLabel(row.source || '') || 'Unavailable'} · event {row.event_id || 'Unavailable'}</p>
      <pre className="data-preview">{json(row.details ?? row)}</pre></details>)
    : <p className="muted">No agent decisions were recorded for this observation.</p>}</div>;
}

function AgentMonitor({ agents, pipeline, sources, instrument }: { agents: Row[]; pipeline: Row; sources: Row[]; instrument?: string }) {
  const counters: Row = { ...pipeline, candidates: pipeline.candidates ?? pipeline.candidate_signals,
    rejected: pipeline.rejected ?? pipeline.rejected_signals, confirmed: pipeline.confirmed ?? pipeline.confirmed_signals };
  return <Panel title={instrument ? `${instrumentLabel(instrument)} · Agent status monitor` : 'Agent status monitor'} subtitle="Actual worker telemetry and source connectivity. Waiting agents have no qualifying input to analyze.">
    <div className="agent-pipeline" aria-label="Signal pipeline counts">{[['events_received', 'Events received'], ['events_processed', 'Events processed'], ['candidates', 'Candidates'], ['rejected', 'Rejected'], ['confirmed', 'Confirmed']].map(([key, label]) =>
      <div key={key}><span>{label}</span><strong>{number(counters[key], 0)}</strong></div>)}</div>
    <div className="agent-monitor-grid">{agents.map((agent, index) => <article className="agent-monitor-card" key={agent.id || agent.agent || index}>
      <div className="agent-monitor-heading"><div className="agent-identity"><AgentPortrait id={String(agent.id||agent.agent||index)} name={agent.name||title(agent.id||agent.agent||'Agent')} department="b" status={agent.status} fresh={agent.available!==false}/><h3>{agent.name || title(agent.id || agent.agent || 'Agent')}</h3></div><span className={'badge ' + (agent.status === 'ERROR' ? 'red' : agent.status === 'RUNNING' ? 'blue' : 'gold')}>{title(agent.status || 'UNAVAILABLE')}</span></div>
      <p>{agent.reason || 'No status explanation supplied.'}</p>
      {agent.error && <p className="form-error">{agent.error}</p>}
      <dl>{[['events_received', 'Received'], ['events_processed', 'Processed'], ['candidates', 'Candidates'], ['rejected', 'Rejected'], ['confirmed', 'Confirmed'], ['errors', 'Errors']].map(([key, label]) =>
        <div key={key}><dt>{label}</dt><dd>{number(agent[key], 0)}</dd></div>)}</dl>
      <p>Last successful update: <time dateTime={stamp(agent.last_success_ms)}>{stamp(agent.last_success_ms)}</time></p>
      <p>Processing: {number(typeof agent.latency_ms === 'object' ? agent.latency_ms?.last : agent.latency_ms)} ms</p>
      <details><summary>Source connectivity and diagnostic details</summary><pre className="data-preview">{json(agent.source_status ?? agent.sources ?? sources.map(source => ({ source: source.source, status: source.status, field_health: source.field_health })))}</pre></details>
    </article>)}</div>
    {!agents.length && <div className="empty"><h3>Agent telemetry unavailable</h3><p>The service has not supplied agent measurements. No worker is assumed to be running.</p></div>}
  </Panel>;
}

function Panel({ title: heading, subtitle, action, children }: { title: string; subtitle?: string; action?: ReactNode; children: ReactNode }) {
  return <section className="panel"><div className="panel-head"><div><h2>{heading}</h2>{subtitle && <p>{subtitle}</p>}</div>{action}</div>{children}</section>;
}

function SignalDetails({ signal }: { signal: Row }) {
  if (signal.visual_record) return <><VisualSignalDetails signal={signal.visual_record}/>{signal.tradingagents_review && <div className="settings-content"><h3>Original TradingAgents candidate review</h3><TradingAgentsReport review={signal.tradingagents_review}/></div>}</>;
  const precision = signal.instrument?.precision ?? 3;
  const metrics = signal.metrics || {};
  const evidence = signal.evidence || {};
  const fieldRows: [string, ReactNode][] = [
    ['Instrument', instrumentLabel(signal.symbol || signal.instrument?.symbol || 'Unavailable')],
    ['Original provider instrument', signal.instrument?.symbol || 'Unavailable'],
    ['Provider / instrument type', [signal.instrument?.provider, signal.instrument?.instrument_type].filter(Boolean).join(' · ') || 'Unavailable'],
    ['Direction', signal.direction || 'Developing — proposed ' + (signal.bias || 'bias unavailable')],
    ['Signal tier / timeframe', `${signal.tier || 'Unavailable'} / ${signal.timeframe || 'Unavailable'}`],
    ['Entry reference', number(signal.entry, precision)], ['Structural invalidation', number(signal.stop, precision)],
    ['Evidence score', `${number(signal.confidence, 1)} / 100 — uncalibrated evidence strength`],
    ['Footprint', metrics.footprint || evidence.footprint?.status || 'See verified evidence below'],
    ['Bar delta', number(metrics.bar_delta ?? metrics.delta)], ['Rolling delta', number(metrics.rolling_delta)],
    ['Session CVD', number(metrics.session_cvd)], ['Delta percentage', number(metrics.delta_percentage)],
    ['Absorption', metrics.absorption || evidence.absorption?.status || (evidence.absorption?.confirmed ? 'Confirmed with price response' : 'Not confirmed')],
    ['DOM', evidence.dom?.available ? (metrics.dom || evidence.dom?.status || 'Available — inspect evidence') : 'Unavailable'],
    ['Liquidity event', signal.liquidity_event || 'Not confirmed'],
    ['Market structure', metrics.structure || evidence.structure?.status || 'See verified evidence below'],
    ['Data source', providerLabel(signal.source || '') || 'Unavailable'],
    ['Source timestamp / timezone', signal.source_timestamp || stamp(signal.timestamp_ms)],
    ['Data quality', typeof signal.data_quality === 'string' ? title(signal.data_quality) : signal.data_quality ? json(signal.data_quality) : 'Unavailable'],
    ['Last lifecycle update (UTC)', stamp(signal.updated_ms)], ['Status', signal.status || 'Unavailable'],
    ['Target / stop monitoring', signal.lifecycle_status || 'Awaiting target or invalidation'],
    ['Publication rule', signal.review_required ? 'Mandatory strategy evidence and TradingAgents review' : 'Mandatory strategy evidence; TradingAgents research is advisory'],
  ];
  return <div aria-label="Signal evidence and references">
    <div className="calculation-result"><dl>{fieldRows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      <div><h3>Target references</h3>{Array.isArray(signal.targets) && signal.targets.length
        ? signal.targets.map((target: Row, index: number) => <p key={index}>TP{index + 1}: {number(target.price, precision)} · {target.basis || 'Basis unavailable'} · R/R {number(signal.risk_reward?.[index], 2)}</p>)
        : <p className="muted">No verified target references available.</p>}</div></div>
    <div className="settings-content"><h3>Why this signal exists</h3>
      {Array.isArray(signal.explanation) && signal.explanation.length ? <ul>{signal.explanation.map((reason: string, index: number) => <li key={index}>{reason}</li>)}</ul> : <p>No explanation supplied.</p>}
      <p>Scores express the configured evidence weights. They are not calibrated win probabilities. Developing signals are not confirmed entries.</p>
    </div>
    {groups.map(group => {
      const row = evidence[group] || {};
      return <details className="record-list" key={group}><summary>{title(group)} · {row.available ? (row.confirmed ? 'Confirmed' : 'Unconfirmed') : 'Unavailable'} · score {number(row.score, 1)}</summary>
        <pre className="data-preview">{json(row.details ?? row)}</pre></details>;
    })}
    <div className="settings-content"><h3>Agent evidence summary</h3><AgentEvidence value={signal.agent_evidence}/></div>
    {(signal.tradingagents_review || signal.review_status) && <div className="settings-content"><h3>Original TradingAgents candidate review</h3><p>Review status: {title(signal.review_status || signal.tradingagents_review?.status || 'UNAVAILABLE')}</p><TradingAgentsReport review={signal.tradingagents_review}/></div>}
    <details className="record-list"><summary>Signal lifecycle history</summary><pre className="data-preview">{json(signal.history || [])}</pre></details>
    <details className="record-list"><summary>Observed signal performance and coverage</summary><pre className="data-preview">{json(signal.performance || {})}</pre></details>
    <details className="record-list"><summary>Complete source-specific measurements</summary><pre className="data-preview">{json(metrics)}</pre></details>
  </div>;
}

function StoredNumericalHistory({ instrument }: { instrument: string }) {
  const [items, setItems] = useState<Row[] | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState(''), [more, setMore] = useState(false);
  const load = async (reset = true) => {
    setBusy(true); setError('');
    try {
      const result = await request(`pipelines/${instrument}/history?kind=signals&offset=${reset ? 0 : items?.length || 0}&limit=100`);
      const page: Row[] = Array.isArray(result) ? result : result.items || result.records || [];
      if (!Array.isArray(page) || page.some(signal => instrumentOf(signal) !== instrument)) throw new Error('The history service returned an unexpected instrument identity.');
      setItems(current => reset ? page : [...(current || []), ...page.filter(signal => !current?.some(item => item.id === signal.id))]);
      setMore(page.length === 100);
    } catch (exception) { setError((exception as Error).message); }
    finally { setBusy(false); }
  };
  return <div className="settings-content"><button className="secondary" disabled={busy} onClick={() => void load()}>{busy ? 'Loading stored signal history…' : `Load ${instrumentLabel(instrument)} stored signal history`}</button>
    {error && <p className="form-error" role="alert">{error}</p>}
    {items && <div className="record-list"><p>{items.length} stored {instrumentLabel(instrument)} signal records shown.</p>{items.map(signal => <details className="record-list" key={signal.id}><summary>{signal.direction || title(signal.status || 'UNAVAILABLE')} · {instrumentLabel(instrument)} · Tier {signal.tier || 'Unavailable'} · {stamp(signal.timestamp_ms)}</summary><SignalDetails signal={signal}/></details>)}
      {more && <button className="secondary" disabled={busy} onClick={() => void load(false)}>Load more {instrumentLabel(instrument)} stored signals</button>}
    </div>}
  </div>;
}

export function InstitutionalSignals({ operator }: { operator: boolean }) {
  const [data, setData] = useState<Snapshot | null>(null), [error, setError] = useState('');
  const [connection, setConnection] = useState('Connecting'), [search, setSearch] = useState('');
  const [source, setSource] = useState('ALL'), [status, setStatus] = useState('ALL');
  const [instrument, setInstrument] = useState('ALL'), [configurationInstrument, setConfigurationInstrument] = useState('XAUUSD');
  const [direction, setDirection] = useState('ALL'), [tier, setTier] = useState('ALL');
  const [section, setSection] = useState('history'), [selectedRejected, setSelectedRejected] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null), [notify, setNotify] = useState(false), [announcement, setAnnouncement] = useState('');
  const [configuration, setConfiguration] = useState<string | null>(null), [saving, setSaving] = useState(false), [saved, setSaved] = useState('');
  const [configurationError, setConfigurationError] = useState('');
  const settingsError = useRef<HTMLDivElement>(null);
  const notifications = useRef(false), observed = useRef(new Set<string>()), initialized = useRef(false);
  const refresh = useRef<() => void>(() => {});
  notifications.current = notify;

  useEffect(() => {
    let active = true, polling = false, socket: WebSocket | null = null, lastReceived = 0, retryAfter = 0;
    let attempts = 0;
    const controller = new AbortController();
    const receive = (value: Row) => {
      if (!active) return;
      const snapshot = normalize(value);
      lastReceived = Date.now();
      setData(snapshot); setError('');
      const confirmed = snapshot.signals.filter(signal => signal.status === 'CONFIRMED' && signal.direction && typeof signal.id === 'string');
      const fresh = confirmed.filter(signal => !observed.current.has(signalIdentity(signal)));
      if (initialized.current && notifications.current && fresh.length) {
        const signal = fresh[0];
        setAnnouncement(`${fresh.length} new confirmed signal${fresh.length > 1 ? 's' : ''}: ${signal.direction} ${instrumentLabel(signal.symbol || 'XAUUSD')} · tier ${signal.tier} · ${providerLabel(signal.source)}.`);
      }
      confirmed.forEach(signal => observed.current.add(signalIdentity(signal)));
      if (observed.current.size > 5000) observed.current = new Set(confirmed.map(signalIdentity));
      initialized.current = true;
    };
    const poll = async (force = false) => {
      if (!active || polling || !force && socket?.readyState === WebSocket.OPEN && Date.now() - lastReceived < 2500) return;
      polling = true;
      try { receive(await request('snapshot', { signal: controller.signal })); if (active) setConnection(socket?.readyState === WebSocket.OPEN ? 'Streaming' : 'HTTP refresh'); }
      catch (exception) { if (active) { setError((exception as Error).message); setConnection('Connection interrupted'); } }
      finally { polling = false; }
    };
    const open = () => {
      if (!active || socket?.readyState === WebSocket.OPEN || socket?.readyState === WebSocket.CONNECTING || Date.now() < retryAfter) return;
      try {
        socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/v1/institutional/stream`);
        socket.onopen = () => { if (active) { attempts = 0; setConnection('Streaming'); } };
        socket.onmessage = event => { try { receive(JSON.parse(event.data)); } catch (exception) { if (active) setError((exception as Error).message); } };
        socket.onclose = () => { if (active) { retryAfter = Date.now() + Math.min(30000, 1000 * 2 ** Math.min(attempts++, 5)); setConnection('Reconnecting — HTTP refresh available'); } };
        socket.onerror = () => { if (active) setConnection('Reconnecting — HTTP refresh available'); };
      } catch { retryAfter = Date.now() + 5000; if (active) setConnection('HTTP refresh'); }
    };
    refresh.current = () => { void poll(true); };
    void poll(true); open();
    const timer = setInterval(() => { open(); void poll(); }, 1000);
    return () => { active = false; controller.abort(); clearInterval(timer); socket?.close(); refresh.current = () => {}; };
  }, []);

  const pipelines = Object.entries(data?.instrument_pipelines || {}).filter(([key]) => ['BTCUSDT', 'XAUUSD'].includes(key));
  const dual = pipelines.length > 0;
  const master = data?.visual?.architecture === 'NINE_MAIN_STRATEGY_AGENTS';
  const visiblePipelines = pipelines.filter(([key]) => instrument === 'ALL' || instrument === key);
  const sources = data?.sources || [], signals = dual ? pipelines.flatMap(([key, pipeline]) => [
    ...(Array.isArray(pipeline.signals) ? pipeline.signals.map((signal: Row) => ({ ...signal, symbol: key })) : []),
    ...(Array.isArray(pipeline.visual?.signals) ? pipeline.visual.signals.map((signal: Row) => ({ ...integrateVisualSignal(signal), symbol: key })) : []),
  ]) : [...(data?.signals || []), ...(Array.isArray(data?.visual?.signals) ? data.visual.signals.map(integrateVisualSignal) : [])];
  const inSection = (signal: Row, view: string) => view === 'history'
    || view === 'confirmed' && signal.status === 'CONFIRMED' && ['BUY', 'SELL'].includes(signal.direction)
    || view === 'developing' && signal.status === 'DEVELOPING'
    || view === 'buy' && signal.status === 'CONFIRMED' && signal.tier === 'A' && signal.direction === 'BUY'
    || view === 'sell' && signal.status === 'CONFIRMED' && signal.tier === 'A' && signal.direction === 'SELL'
    || view === 'momentum' && signal.tier === 'B' || view === 'opportunistic' && signal.tier === 'C'
    || view === 'expired' && signal.status === 'EXPIRED';
  const matchesTextAndSource = (signal: Row) => {
    const searchable = [signal.id, signal.event_id, signal.symbol, instrumentLabel(signal.symbol || ''), signal.source, signal.agent_name, signal.strategy_agent, signal.market_condition, signal.tier, signal.status, signal.direction, signal.bias,
      ...(Array.isArray(signal.explanation) ? signal.explanation : []), ...(Array.isArray(signal.reasons) ? signal.reasons : [])].join(' ').toLowerCase();
    return (instrument === 'ALL' || instrumentOf(signal) === instrument) && (source === 'ALL' || signal.source === source || signal.source_websites?.includes(source)) && (tier === 'ALL' || signal.tier === tier)
      && searchable.includes(search.toLowerCase());
  };
  const filtered = signals.filter(signal => {
    const matchesStatus = status === 'ALL' || status === 'ACTIVE' && ['DEVELOPING', 'CONFIRMED'].includes(signal.status) || signal.status === status;
    return inSection(signal, section) && matchesStatus && matchesTextAndSource(signal)
      && (direction === 'ALL' || signal.direction === direction);
  });
  const allRejected = dual ? pipelines.flatMap(([key, pipeline]) => (pipeline.rejected_signals || []).map((row: Row) => ({ ...row, symbol: key }))) : data?.rejected_signals || [];
  const rejected = allRejected.filter(matchesTextAndSource);
  const sectionCount = (view: string) => view === 'rejected' ? allRejected.length
    : view === 'agents' ? master ? (data?.agents.length || 0) : (data?.agents.length || 0) + (Array.isArray(data?.visual?.agents) ? data.visual.agents.length : 0) + (Array.isArray(data?.visual?.strategy_agents) ? data.visual.strategy_agents.length : 0) : signals.filter(signal => inSection(signal, view)).length;
  const sectionTitle = sections.find(([id]) => id === section)?.[1] || 'Signal history';
  const noApprovedFeed = !master && data && !sources.some(row => row.fields?.trade === true);
  const browserEnabled = !!data && data.external_websites_enabled !== false;
  let editableConfig: Row | null = null;
  if (configuration !== null) {
    try { const parsed = JSON.parse(configuration); if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) editableConfig = parsed; }
    catch { /* The textarea and existing save validation retain invalid input. */ }
  }
  const editConfig = (key: string, value: unknown) => {
    if (!editableConfig) return;
    setConfiguration(json({ ...editableConfig, [key]: value })); setConfigurationError('');
  };
  const save = async () => {
    if (!configuration || !operator) return;
    setSaving(true); setSaved(''); setConfigurationError('');
    try {
      const parsed = JSON.parse(configuration);
      await request(dual ? `pipelines/${configurationInstrument}/config` : 'config', { method: 'PUT', body: JSON.stringify(parsed) });
      setConfiguration(null); setSaved('Signal configuration saved. Existing broker permissions are unchanged.'); refresh.current();
    } catch (exception) {
      setConfigurationError((exception as Error).message);
      requestAnimationFrame(() => settingsError.current?.focus());
    }
    finally { setSaving(false); }
  };
  return <div className="institutional-signals" aria-label={master ? 'Nine-agent XAUUSDT scalping signals' : 'Institutional order-flow signals'}>
    <Panel title={master ? 'Nine-agent XAUUSDT scalping signals' : 'Institutional order-flow signals'} subtitle={master ? 'XAUUSDT · M1 primary · M3/M5/M15/M30/H1 context · analysis only' : dual ? 'BTCUSDT / XAUUSDT · M1 · source provenance shown per instrument · analysis only' : 'XAUUSDT · M1 · analysis only · each provider instrument is evaluated independently.'}
      action={<button className="secondary" onClick={() => refresh.current()}><RefreshCw size={16} aria-hidden="true"/> Refresh signals</button>}>
      <div className="settings-content"><span className="badge gold">ANALYSIS ONLY</span><p role="status">Signal service: {connection}. Market-data health is listed separately for each provider.</p>
        {data?.external_websites_enabled === false && <p role="status">External chart sources have been removed. Strategies requiring chart images are inactive. Broker data and stored signal history remain available.</p>}
        {noApprovedFeed && <div className="alert info"><Radio size={18} aria-hidden="true"/><span>No approved numerical execution feed is available. Price-based strategies can evaluate approved quotes when their mandatory conditions are satisfied. Verified footprint, delta and DOM remain unavailable until their permitted numerical events arrive. Authorized browser observations have a separate analysis path below.</span></div>}
        {!data && !error && <p role="status">Loading the signal service…</p>}
        {error && <div className="form-error" role="alert">{error} {data ? 'Displayed observations may be stale.' : ''}</div>}
        {saved && <p role="status">{saved}</p>}
        <div className="button-row"><label><input type="checkbox" checked={notify} onChange={event => setNotify(event.target.checked)}/> Notify new confirmed signals in this workspace</label>
          {operator && <button className="quiet" disabled={!data} onClick={() => { setConfiguration(json(dual ? data?.instrument_pipelines?.[configurationInstrument]?.config : data?.config)); setSaved(''); setConfigurationError(''); }}><Settings2 size={16} aria-hidden="true"/> Signal settings</button>}</div>
        <p aria-live="polite" aria-atomic="true">{announcement}</p>
      </div>
    </Panel>
    {dual ? visiblePipelines.map(([key, pipeline]) => <Fragment key={key}>
      <Panel title={`${instrumentLabel(key)} — ${pipelineSourceLabel(pipeline)}`} subtitle="Independent market data, strategy state, signal history and advisory model reviews.">
        <div className="gate-list"><div><span>Numerical source routing</span><strong>{pipelineSourceLabel(pipeline)} → {instrumentLabel(key)} → M1</strong></div>
          {browserEnabled && <div><span>Browser observation source</span><strong>{providerLabel(pipeline.source || '') || 'Unavailable'}</strong></div>}
          <div><span>Numerical source state</span><strong>{title(pipeline.source_state?.status || (typeof pipeline.source_state === 'string' ? pipeline.source_state : '') || pipeline.sources?.[0]?.status || 'UNAVAILABLE')}</strong></div>
          <div><span>Signal observations / rejected candidates</span><strong>{pipeline.visual?.history_counts?.signals ?? pipeline.signals?.length ?? 0} / {pipeline.visual?.history_counts?.rejected ?? pipeline.rejected_signals?.length ?? 0}</strong></div>
          <div><span>Evaluated performance samples</span><strong>{number(pipeline.performance?.samples, 0)}</strong></div></div>
        <details className="settings-content"><summary>{instrumentLabel(key)} measured latency and recorded outcome coverage</summary><pre className="data-preview">{json({ latency: pipeline.latency, performance: pipeline.performance })}</pre></details>
        {section === 'history' && <StoredNumericalHistory instrument={key}/>}
      </Panel>
      {!master && <TradingAgentsReview instrument={key} review={pipeline.review} operator={operator} monitoring={section === 'agents'} onRefresh={() => refresh.current()}/>}
      {browserEnabled && <InstitutionalVisualSignals instrument={key} data={pipeline.visual} operator={operator} notify={notify} onRefresh={() => refresh.current()} section={section}/>}
    </Fragment>) : browserEnabled && <InstitutionalVisualSignals data={data?.visual} operator={operator} notify={notify} onRefresh={() => refresh.current()} section={section}/>}
    {!master && <Panel title="Numerical source capabilities" subtitle="These approvals describe numerical inputs. Visual observation health is reported separately above.">
      <div className="gate-list">{sources.map((row, index) => <div key={`${row.source}:${row.instrument?.canonical_symbol || row.instrument?.symbol || index}`}><div><strong>{row.label || providerLabel(row.source)} · {title(row.status || 'UNAVAILABLE')}</strong>
        <p>{row.reason || 'No capability explanation supplied.'}</p><p>Original instrument: {row.instrument?.symbol || 'Unverified'} · {row.instrument?.provider || 'Provider unverified'} · {row.instrument?.instrument_type || 'Type unverified'}</p>
        <p>{['quote', 'trade', 'book', 'reference'].map(field => `${title(field)}: ${row.fields?.[field] ? 'approved' : 'unavailable'}`).join(' · ')}</p>
        {row.field_health && <p>Current field health: {['quote', 'trade', 'book', 'reference'].map(field => `${title(field)} ${title(row.field_health[field] || 'UNAVAILABLE')}`).join(' · ')}</p>}
        <p>Last event: {stamp(row.last_event_ms)} · {row.clock_note || 'Source clock synchronization not verified.'}</p>{row.visible_workspace_note && <p>{row.visible_workspace_note}</p>}</div></div>)}</div>
      {data && !sources.length && <div className="empty"><h3>No source capability records</h3><p>The service has not supplied an approved source configuration.</p></div>}
    </Panel>}
    <nav className="intelligence-sections" aria-label="Signal intelligence sections">{sections.map(([id, label]) =>
      <button className={section === id ? 'secondary selected' : 'quiet'} key={id} aria-pressed={section === id}
        onClick={() => { setSection(id); setSelected(null); setSelectedRejected(null); setStatus('ALL'); setDirection('ALL'); setTier('ALL'); }}>
        <span>{label}</span><span className="badge" aria-hidden="true">{sectionCount(id)}</span></button>)}</nav>
    <div className="filters" aria-label="Signal filters">
      <input aria-label="Search institutional signals" placeholder="Search instrument, event or evidence" value={search} onChange={event => setSearch(event.target.value)}/>
      {dual && <select aria-label="Signal instrument" value={instrument} onChange={event => { setInstrument(event.target.value); setSelected(null); setSelectedRejected(null); }}><option value="ALL">All instruments</option><option value="BTCUSDT">BTCUSDT only</option><option value="XAUUSD">XAUUSDT only</option></select>}
      <select aria-label="Signal source" value={source} onChange={event => setSource(event.target.value)}><option value="ALL">All sources</option>{[...new Map(sources.map(row => [row.source, row])).values()].map(row => <option value={row.source} key={row.source}>{row.label || providerLabel(row.source)}</option>)}</select>
      <select aria-label="Signal status" value={status} onChange={event => { setStatus(event.target.value); if (event.target.value === 'REJECTED') setSection('rejected'); else if (status === 'REJECTED') setSection('history'); }}>{['ALL', 'ACTIVE', 'DEVELOPING', 'CONFIRMED', 'REJECTED', 'INVALIDATED', 'EXPIRED', 'TARGET_HIT'].map(value => <option key={value} value={value}>{value === 'ALL' ? 'All statuses' : title(value)}</option>)}</select>
      <select aria-label="Confirmed direction" value={direction} onChange={event => setDirection(event.target.value)}><option value="ALL">All directions</option><option value="BUY">Confirmed BUY</option><option value="SELL">Confirmed SELL</option></select>
      <select aria-label="Signal tier" value={tier} onChange={event => setTier(event.target.value)}><option value="ALL">All tiers</option>{['A', 'B', 'C'].map(value => <option key={value} value={value}>Tier {value}</option>)}</select>
    </div>
    {section === 'agents' && !master ? dual ? visiblePipelines.map(([key, pipeline]) => <AgentMonitor key={key} instrument={key} agents={pipeline.agents || []} pipeline={pipeline.pipeline || pipeline.status || {}} sources={pipeline.sources || []}/>) : <AgentMonitor agents={data?.agents || []} pipeline={data?.pipeline || {}} sources={sources}/>
      : section === 'rejected' ? <Panel title="Rejected signal audit" subtitle="Filtered candidates remain separate from confirmed signals. Each reason and recorded agent decision can be inspected."
        action={<span className="badge">{rejected.length} rejected candidates</span>}>
        <div className="record-list">{rejected.map((candidate, index) => {
          const id = candidate.id ? signalIdentity(candidate) : `${candidate.source}:${candidate.event_id}:${index}`;
          return <article className="record rejected-record" key={id}><button aria-expanded={selectedRejected === id} onClick={() => setSelectedRejected(selectedRejected === id ? null : id)}>
            <span><strong>Rejected · {candidate.bias || 'Bias unavailable'} · {instrumentLabel(candidate.symbol || 'XAUUSD')} · Tier {candidate.tier || 'Unavailable'}</strong></span>
            <span className="badge gold">REJECTED</span><span>{providerLabel(candidate.source || '')}</span><time dateTime={stamp(candidate.timestamp_ms)}>{stamp(candidate.timestamp_ms)}</time><ChevronDown size={16} aria-hidden="true"/>
          </button>{selectedRejected === id && <div className="settings-content" aria-label="Rejected candidate details">
            <h3>Rejection reasons</h3><ul>{(Array.isArray(candidate.reasons) ? candidate.reasons : ['No rejection reason supplied.']).map((reason: string, reasonIndex: number) => <li key={reasonIndex}>{reason}</li>)}</ul>
            <p>Candidate ID: {candidate.id || 'Unavailable'} · event {candidate.event_id || 'Unavailable'} · evidence score {number(candidate.confidence, 1)}</p>
            <p>Entry reference: {number(candidate.entry)} · structural invalidation: {number(candidate.stop)}</p>
            <h3>Agent approval and rejection decisions</h3><AgentEvidence value={candidate.agent_decisions}/>
            {candidate.tradingagents_review && <><h3>Original TradingAgents candidate review</h3><TradingAgentsReport review={candidate.tradingagents_review}/></>}
          </div>}</article>;
        })}</div>{!rejected.length && <div className="empty"><h3>No rejected candidates recorded</h3><p>{allRejected.length ? 'Change the instrument, source, tier or search filter.' : 'The audit will list evaluated candidates and their rejection reasons when qualifying market input arrives.'}</p></div>}
      </Panel> : <Panel title={section === 'history' ? 'Live signal feed and history' : sectionTitle} subtitle="Developing, confirmed, invalidated and expired observations. No order is submitted by this engine."
      action={<span className="badge">{filtered.length} observations</span>}>
      <p className="signal-view-status" role="status" aria-atomic="true">{sectionTitle}: {filtered.length} displayed observations.</p>
      <StrategySignalTable signals={filtered}/>
      <div className="record-list">{(dual ? visiblePipelines.map(([key, pipeline]) => ({ key, source: pipelineSourceLabel(pipeline), rows: filtered.filter(signal => instrumentOf(signal) === key) })) : [{ key: '', source: '', rows: filtered }]).map(group => <Fragment key={group.key}>
        {dual && <h3 className="instrument-feed-heading">{instrumentLabel(group.key)} — {group.source} · {group.rows.length} observations</h3>}
        {group.rows.filter(signal => !signal.strategy_agent).map(signal => <article className="record" key={signalIdentity(signal)}>
        <button style={{flexWrap:'wrap'}} aria-expanded={selected === signalIdentity(signal)} onClick={() => setSelected(selected === signalIdentity(signal) ? null : signalIdentity(signal))}>
          <span><Bell size={15} aria-hidden="true"/><strong>{signal.visual_record ? `${signal.category || signal.direction || 'WAIT'} · ${instrumentLabel(signal.symbol || 'Instrument unavailable')} · ${signal.timeframe || 'Timeframe unavailable'}` : <>{signal.status === 'DEVELOPING' ? `Developing · proposed ${signal.bias || 'bias unavailable'}` : signal.direction || title(signal.status || 'UNAVAILABLE')} · {instrumentLabel(signal.symbol || 'Instrument unavailable')} · Tier {signal.tier || 'unavailable'}</>}</strong></span>
          <span className={'badge ' + (signal.status === 'CONFIRMED' ? 'blue' : 'gold')}>{signal.status || 'Unavailable'}</span>{signal.visual_record && <span className="badge gold">{signal.strategy_agent ? signal.agent_name : 'VISUAL CONSENSUS'}</span>}<span>{signal.visual_record ? (signal.source_websites || []).map(providerLabel).join(' · ') : providerLabel(signal.source || '')}</span><time dateTime={stamp(signal.timestamp_ms)}>{stamp(signal.timestamp_ms)}</time><ChevronDown size={16} aria-hidden="true"/>
        </button>{selected === signalIdentity(signal) && <SignalDetails signal={signal}/>}</article>)}
      </Fragment>)}</div>
      {!filtered.length && <div className="empty"><span className="empty-icon"><Radio size={26} aria-hidden="true"/></span><h3>{signals.length ? 'No signals match these filters' : master ? 'NO_VALID_SETUP' : 'No verified institutional signals yet'}</h3><p>{signals.length ? 'Change the source, status, direction, tier or search filter.' : 'Numerical and visual signals each require fresh source evidence and independent confirmation. The visual decision above explains WAIT conditions. Missing data is not replaced with simulated values.'}</p></div>}
    </Panel>}
    {data && data.audit.length > 0 && <details className="pipeline-audit settings-content"><summary>Pipeline lifecycle audit · {data.audit.length} recorded stages</summary>
      <div className="pipeline-audit-list">{data.audit.slice(0, 100).map((event, index) => <article key={event.id || index}><strong>{title(event.stage || 'UNREPORTED')}</strong>
        <p>{event.reason || 'No reason supplied.'}</p><p>Signal {event.signal_id || 'Unavailable'} · event {event.event_id || 'Unavailable'} · {providerLabel(event.source || '')}</p><time dateTime={stamp(event.timestamp_ms)}>{stamp(event.timestamp_ms)}</time></article>)}</div>
      {data.audit.length > 100 && <p>Showing the latest 100 stages supplied by the service.</p>}
    </details>}
    <Panel title="Measured signal latency" subtitle="Provider event age includes clock offset uncertainty. Processing figures are measurements, not execution guarantees.">
      <div className="gate-list">{[['provider_age_ms', 'Provider → application event age'], ['normalization_ms', 'Data normalization'], ['queue_ms', 'Event queue'], ['strategy_ms', 'Strategy processing'], ['publication_ms', 'Signal publication']].map(([key, label]) => {
        const sample = data?.latency[key];
        return <div key={key}><span>{label}</span><strong style={{overflowWrap:'anywhere',minWidth:0}}>{sample?.samples ? `Last ${number(sample.last)} ms · p50 ${number(sample.p50)} ms · p95 ${number(sample.p95)} ms · ${sample.samples} samples` : 'No measured samples'}</strong></div>;
      })}</div>
    </Panel>
    <Panel title="Signal performance research" subtitle="Recorded observations and a defined simulation model. These results are not account profits.">
      <div className="gate-list">{[['samples', 'Evaluated signals'], ['accuracy', 'Historical signal accuracy'], ['average_mfe', 'Average favorable excursion'], ['average_mae', 'Average adverse excursion'], ['average_time_to_target_ms', 'Average time to target (ms)'], ['expectancy', 'Simulated expectancy'], ['profit_factor', 'Simulated profit factor']].map(([key, label]) => <div key={key}><span>{label}</span><strong>{number(data?.performance[key])}</strong></div>)}</div>
      <details className="settings-content"><summary>Simulation costs, outcome coverage, tier and direction breakdown</summary><pre className="data-preview">{json(data?.performance || null)}</pre></details>
    </Panel>
    {configuration !== null && <Panel title="Signal settings" subtitle="Research thresholds and evidence weights. Saving does not enable trading.">
      <div className="settings-content">{configurationError && <div className="form-error" role="alert" tabIndex={-1} ref={settingsError}>Signal settings were not saved. {configurationError}</div>}
        {dual && <label className="field"><span>Instrument settings</span><select aria-label="Instrument settings" value={configurationInstrument} onChange={event => { setConfigurationInstrument(event.target.value); setConfiguration(json(data?.instrument_pipelines?.[event.target.value]?.config)); setConfigurationError(''); }}><option value="XAUUSD">XAUUSDT — {pipelineSourceLabel(data?.instrument_pipelines?.XAUUSD || {})}</option><option value="BTCUSDT">BTCUSDT — {pipelineSourceLabel(data?.instrument_pipelines?.BTCUSDT || {})}</option></select></label>}
        <div className="form-grid"><label className="field"><span>Primary instrument</span><input aria-label="Primary instrument" aria-describedby="institutional-instrument-note" readOnly value={instrumentLabel(editableConfig?.primary_instrument || configurationInstrument)}/><small id="institutional-instrument-note">{dual ? 'Settings and state apply only to the selected instrument and its assigned source.' : 'Verified XAUUSDT mappings are supported.'}</small></label>
          <label className="field"><span>Primary timeframe</span><input aria-label="Primary timeframe" aria-describedby="institutional-timeframe-note" readOnly value={editableConfig?.primary_timeframe || 'M1'}/><small id="institutional-timeframe-note">Intrabar events are evaluated on M1.</small></label>
          {([['imbalance_ratio', 'Diagonal imbalance ratio'], ['stacked_levels', 'Consecutive imbalance levels'],
            ['minimum_executions', 'Minimum actual executions'], ['baseline_bars', 'Comparable volume / delta baseline bars'],
            ['rolling_bars', 'Rolling delta / CVD period'], ['absorption_confirm_score', 'Absorption confirmation threshold'],
            ['depth_levels', 'DOM depth levels'], ['min_confidence', 'Minimum evidence score'],
            ['minimum_groups', 'Minimum independent evidence groups'], ['max_age_ms', 'Maximum event age (ms)'],
            ['max_skew_ms', 'Maximum source timestamp skew (ms)'], ['duplicate_window_ms', 'Duplicate detection window (ms)'],
            ['expiry_ms', 'Signal expiry duration (ms)']] as const).filter(([key]) => !dual || !['min_confidence', 'minimum_groups'].includes(key)).map(([key, label]) => <label className="field" key={key}><span>{label}</span>
            <input type="number" step="any" disabled={!editableConfig} value={editableConfig?.[key] ?? ''}
              onChange={event => editConfig(key, event.target.value === '' ? '' : Number(event.target.value))}/></label>)}
        </div>
        <fieldset className="agent-setting-options"><legend>Signal tier eligibility</legend>{['A', 'B', 'C'].map(value => <label key={value}><input type="checkbox" disabled={!editableConfig}
          checked={(editableConfig?.enabled_tiers || ['A', 'B', 'C']).includes(value)} onChange={event => {
            const enabled = editableConfig?.enabled_tiers || ['A', 'B', 'C'];
            editConfig('enabled_tiers', event.target.checked ? [...enabled, value] : enabled.filter((tierValue: string) => tierValue !== value));
          }}/> Tier {value}</label>)}
          <label><input type="checkbox" disabled={!editableConfig} checked={!!editableConfig?.tier_a_require_dom}
            onChange={event => editConfig('tier_a_require_dom', event.target.checked)}/> Require DOM confirmation for Tier A</label>
          <p>Verified data is required for confirmation. Missing fields remain unavailable.</p>
          {dual && <label><input type="checkbox" disabled={!editableConfig} checked={!!editableConfig?.tradingagents_review_required}
            onChange={event => editConfig('tradingagents_review_required', event.target.checked)}/> Require TradingAgents approval before signal publication</label>}
          {dual && <p>By default, qualifying M1 signals publish immediately after deterministic validation. Research runs separately. Enabling mandatory review holds candidates until review completes and fresh evidence passes again.</p>}
        </fieldset>
        {dual && <fieldset className="agent-setting-weights"><legend>Tier confirmation requirements</legend><div className="form-grid">{['A', 'B', 'C'].map(tierValue => <Fragment key={tierValue}>
          <label className="field"><span>Tier {tierValue} minimum evidence score</span><input type="number" min={0} max={100} step="any" disabled={!editableConfig}
            value={editableConfig?.tier_score_thresholds?.[tierValue] ?? ({ A: 60, B: 50, C: 35 } as Row)[tierValue]}
            onChange={event => editConfig('tier_score_thresholds', { ...(editableConfig?.tier_score_thresholds || { A: 60, B: 50, C: 35 }), [tierValue]: event.target.value === '' ? '' : Number(event.target.value) })}/></label>
          <label className="field"><span>Tier {tierValue} minimum independent groups</span><input type="number" min={1} max={5} step={1} disabled={!editableConfig}
            value={editableConfig?.tier_minimum_groups?.[tierValue] ?? ({ A: 4, B: 3, C: 2 } as Row)[tierValue]}
            onChange={event => editConfig('tier_minimum_groups', { ...(editableConfig?.tier_minimum_groups || { A: 4, B: 3, C: 2 }), [tierValue]: event.target.value === '' ? '' : Number(event.target.value) })}/></label>
        </Fragment>)}</div><p>Each tier also requires its mandatory strategy evidence and valid price confirmation. Scores are weighted research evidence, not measured win probabilities.</p></fieldset>}
        <fieldset className="agent-setting-weights"><legend>Five evidence group weights</legend><div className="form-grid">{groups.map(group =>
          <label className="field" key={group}><span>{title(group)} weight</span><input type="number" min={0} max={100} step="any" disabled={!editableConfig}
            value={editableConfig?.group_weights?.[group] ?? ''} onChange={event => editConfig('group_weights', {
              ...(editableConfig?.group_weights || {}), [group]: event.target.value === '' ? '' : Number(event.target.value),
            })}/></label>)}</div></fieldset>
        <label className="field"><span>Signal configuration JSON</span><textarea className="data-preview" aria-label="Signal configuration JSON" aria-invalid={!!configurationError} rows={16} value={configuration} onChange={event => { setConfiguration(event.target.value); setConfigurationError(''); }}/></label>
        <div className="button-row"><button className="primary" disabled={saving || !operator} onClick={() => void save()}>{saving ? 'Saving…' : 'Save signal settings'}</button><button className="secondary" onClick={() => setConfiguration(null)}>Cancel settings</button></div></div>
    </Panel>}
  </div>;
}

