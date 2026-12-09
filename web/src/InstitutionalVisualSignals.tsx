import {AgentPortrait} from './CinematicPresentation';
import {instrumentLabel} from './instrumentLabel';
import { Fragment, useEffect, useRef, useState } from 'react';
import { institutionalRequestError } from './institutionalRequestError';
import { Bell, Eye, Settings2 } from 'lucide-react';

type Row = Record<string, any>;
const label = (item: unknown) => String(item ?? 'Unavailable').replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, character => character.toUpperCase());
const num = (item: unknown, digits = 3) => typeof item === 'number' && Number.isFinite(item) ? item.toLocaleString(undefined, { maximumFractionDigits: digits }) : 'Unavailable';
const stamp = (item: unknown) => typeof item === 'number' && item > 0 ? new Date(item).toISOString() : 'Unavailable';
const website = (key: string) => key === 'heatcharting' ? 'HeatCharting' : key === 'tradfye' ? 'Tradfye' : key;
const rows = (item: unknown): Row[] => Array.isArray(item) ? item : item && typeof item === 'object' ? Object.values(item) : [];
const json = (item: unknown) => JSON.stringify(item ?? null, null, 2);
const capabilities = [['visual_observation', 'Visual observation'], ['dom_observation', 'Visible DOM / accessibility'], ['numerical_feed', 'Numerical market feed'], ['verified_trades', 'Verified trade events'], ['verified_book', 'Verified order book'], ['verified_source_timestamp', 'Verified source timestamp']] as const;
const weightLabels = [['structure', 'Market structure'], ['liquidity', 'Liquidity'], ['orderflow', 'Order flow'], ['momentum', 'Momentum'], ['multitimeframe', 'Multi-timeframe'], ['source_agreement', 'Source agreement'], ['risk', 'Risk suitability']] as const;

export function integrateVisualSignal(signal: Row): Row {
  const category = String(signal.category || '');
  return { ...signal, visual_record: signal, symbol: signal.instrument || 'Instrument unavailable', source: signal.source_websites?.[0],
    timestamp_ms: signal.created_at_ms, updated_ms: signal.last_observation_ms,
    tier: category.includes('HIGH-CONVICTION') ? 'A' : /MOMENTUM|BREAKOUT/.test(category) ? 'B' : 'C',
    explanation: rows(signal.supporting_evidence).flatMap(row => row.reasons || []),
  };
}

function Reasons({ items, empty }: { items: unknown; empty: string }) {
  return Array.isArray(items) && items.length ? <ul>{items.map((item, index) => <li key={index}>{typeof item === 'string' ? item : json(item)}</li>)}</ul> : <p className="muted">{empty}</p>;
}

function ObservedIdentity({ record }: { record: Row }) {
  const facts: [string, unknown][] = [
    ['Original displayed ticker', record.original_symbol],
    ['Displayed instrument description', record.instrument_description],
    ['Observed mapping basis', record.mapping_basis],
    ['Observed chart timeframe', record.timeframe_context?.chart_timeframe],
    ['Observed profile-local timeframe', record.timeframe_context?.profile_timeframe],
    ['Observed shared chart timeframe', record.timeframe_context?.shared_timeframe],
  ];
  const supplied = facts.filter(([, item]) => typeof item === 'string' && item.trim().length > 0);
  return supplied.length ? <dl className="visual-facts" aria-label="Observed instrument provenance">{supplied.map(([heading, item]) =>
    <div key={heading}><dt>{heading}</dt><dd>{String(item)}</dd></div>)}</dl> : null;
}

function AgentEvidence({ agents }: { agents: Row[] }) {
  return <div>{agents.map((agent, index) => <details className="visual-breakdown" key={agent.key || index}>
    <summary>{agent.label || label(agent.key)} · {agent.available === false ? 'Unavailable' : agent.approved === true ? 'Supporting' : 'Unconfirmed'} · {label(agent.status)}</summary>
    <Reasons items={agent.reasons} empty="No analytical reason supplied."/><pre className="data-preview">{json(agent.details)}</pre>
    <p>Observation identities: {(agent.observation_ids || []).join(' · ') || 'Unavailable'}</p>
  </details>)}</div>;
}

export function StrategySignalTable({ signals }: { signals: Row[] }) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const strategySignals = signals.filter(signal => signal.strategy_agent);
  if (!strategySignals.length) return null;
  return <div className="strategy-signal-scroll" role="region" aria-label="Nine strategy live signal table" tabIndex={0}>
    <table className="strategy-signal-table"><caption>Nine strategy observations · XAUUSDT</caption>
      <thead><tr>{['Timestamp', 'Instrument', 'Timeframe', 'Strategy agent', 'Specialist subagent', 'Direction', 'Signal stage', 'Confidence', 'Setup quality', 'Entry zone', 'Stop loss', 'Take profit', 'Risk/reward', 'MTF agreement', 'Market condition', 'Evidence', 'Data quality', 'Signal status'].map(name => <th scope="col" key={name}>{name}</th>)}</tr></thead>
      <tbody>{strategySignals.map(signal => <Fragment key={signal.id}><tr>
        <td><time dateTime={stamp(signal.last_observation_ms)}>{stamp(signal.last_observation_ms)}</time></td>
        <td>{instrumentLabel(signal.instrument)}</td><td>{signal.timeframe}</td><td>{signal.agent_name}</td>
        <td>{(signal.specialist_subagents || []).slice(0, 3).join(' · ') || 'See evidence'}</td>
        <td><span className={'badge ' + (signal.direction === 'BUY' ? 'blue' : 'gold')}>{signal.direction}</span></td>
        <td>{signal.signal_state || signal.status}</td><td>{num(signal.calibrated_confidence ?? signal.confidence, 1)} / 100<small>{label(signal.confidence_status || 'Uncalibrated evidence score')}</small></td><td>{signal.setup_quality || 'Unavailable'}</td>
        <td>{signal.entry_zone?.map((price: number) => num(price)).join(' – ') || 'Unavailable'}</td>
        <td>{num(signal.stop)}</td><td>TP1 {num(signal.tp1)}<br/>TP2 {num(signal.tp2)}<br/>TP3 {num(signal.tp3)}</td><td>{Array.isArray(signal.risk_reward) ? signal.risk_reward.map((value: number) => num(value, 2)).join(' / ') : num(signal.risk_reward, 2)}</td>
        <td>{(signal.mtf_agreement || []).join(' · ') || 'Unavailable'}<small>Opposing: {(signal.mtf_conflicts || []).join(' · ') || 'None observed'}</small></td>
        <td>{signal.market_condition}</td><td><button className="quiet" aria-expanded={expanded === signal.id} onClick={() => setExpanded(expanded === signal.id ? null : signal.id)}>View {signal.agent_name} evidence</button></td>
        <td>{label(signal.data_quality)}<small>{label(signal.verification_status)}</small></td>
        <td>{signal.status}</td></tr>{expanded === signal.id && <tr><td colSpan={18}><VisualSignalDetails signal={signal.visual_record || signal}/></td></tr>}</Fragment>)}</tbody>
    </table>
  </div>;
}

function VisualActivity({ data }: { data: Row }) {
  const activity = data.activity;
  if (!activity || !data.strategy_agents?.length) return null;
  return <section className="settings-content" aria-label="Autonomous visual analysis activity">
    <h3>AI activity and chart structures</h3>
    <dl className="visual-facts">
      <div><dt>Chart observation</dt><dd>{label(activity.observation_status)}</dd></div>
      <div><dt>Last chart frame (UTC)</dt><dd>{stamp(activity.last_frame_ms)}</dd></div>
      <div><dt>Latest analysis (UTC)</dt><dd>{stamp(activity.last_analysis_ms)}</dd></div>
      <div><dt>Visible candle recognition</dt><dd>{label(activity.candle_recognition_status)}</dd></div>
      <div><dt>Signal activity</dt><dd>{label(activity.signal_state)}</dd></div>
      <div><dt>Automatic chart drawings</dt><dd>{label(activity.drawing_status)} · {activity.drawings_applied ?? 0} applied</dd></div>
    </dl>
    <p>Patterns: {rows(activity.patterns).length} · current structures: {rows(activity.structures).length}. Each finding records its source and capture time.</p>
    <details className="visual-breakdown"><summary>Detected patterns and their evidence</summary>{rows(activity.patterns).map((pattern, index) => <p key={index}>{label(pattern.pattern)} · {pattern.direction} · {num(pattern.price)} · {label(pattern.basis)} · {stamp(pattern.chart_timestamp_ms)}</p>)}{!rows(activity.patterns).length && <p>No current pattern recognition evidence.</p>}</details>
    <details className="visual-breakdown"><summary>Current analytical structures and levels</summary>{rows(activity.structures).map(structure => <p key={structure.key}>{label(structure.kind)} · {num(structure.low)} – {num(structure.high)} · {label(structure.basis)} · {label(structure.chart_object_status)}</p>)}</details>
    <details className="visual-breakdown"><summary>Recorded structure changes</summary><pre className="data-preview">{json(activity.structure_events)}</pre></details>
  </section>;
}

function MarketDecision({ data }: { data: Row }) {
  const decision = data.ai_market_decision || {};
  const agents = rows(data.strategy_agents);
  const signals = rows(data.signals), active = signals.filter(row => ['DEVELOPING', 'CONFIRMED'].includes(row.status));
  const cards: [string, number][] = [
    ['Live Confirmed BUY', active.filter(row => row.status === 'CONFIRMED' && row.direction === 'BUY').length],
    ['Live Confirmed SELL', active.filter(row => row.status === 'CONFIRMED' && row.direction === 'SELL').length],
    ['Developing BUY', active.filter(row => row.status === 'DEVELOPING' && row.direction === 'BUY').length],
    ['Developing SELL', active.filter(row => row.status === 'DEVELOPING' && row.direction === 'SELL').length],
    ['High-Quality Setups', active.filter(row => row.setup_quality === 'HIGH').length],
    ['Active Agents', agents.filter(row => row.available).length], ['Rejected Signals', data.history_counts?.rejected ?? rows(data.rejected_signals).length],
    ['Invalidated Signals', data.history_counts?.invalidated ?? signals.filter(row => row.status === 'INVALIDATED').length],
    ['Expired Signals', data.history_counts?.expired ?? signals.filter(row => row.status === 'EXPIRED').length], ['Signal History', data.history_counts?.signals ?? signals.length],
  ];
  if (!agents.length) return null;
  return <section className="settings-content ai-market-decision" aria-label="AI market decision">
    <h3>AI MARKET DECISION</h3><p><span className="badge gold">{decision.direction || 'NEUTRAL'}</span> {label(decision.market_regime)} · confidence {num(decision.calibrated_confidence ?? decision.confidence, 1)} / 100</p>
    <div className="master-strategy-counts">{cards.map(([name, value]) => <div key={name}><span>{name}</span><strong>{value}</strong></div>)}</div>
    <p>{agents.length} main strategy agents · {decision.specialist_subagent_count ?? 89} specialist subagents · {decision.active_specialist_subagents ?? 0} specialists with available evidence.</p>
    <p>{decision.setup_status || 'NO_VALID_SETUP'} · {label(decision.confidence_status || 'Uncalibrated evidence score')}. Historical out-of-sample calibration is required before a calibrated confidence value is available.</p>
    <p>Strongest applicable strategy: {(decision.selected_strategies || []).map(label).join(' · ') || 'Unavailable'}</p>
    <div className="master-mtf-layers" aria-label="Six timeframe analysis layers">{['M1', 'M3', 'M5', 'M15', 'M30', 'H1'].map(frame => {
      const layer = decision.mtf_analysis?.[frame] || {};
      return <article key={frame}><h4>{frame}{frame === 'M1' ? ' · Primary' : ' · Context'}</h4><p>{layer.bias || 'Unavailable'} · {label(layer.status)}</p><p>{layer.bar_count ?? 0} complete candles · {num(layer.age_ms, 0)} ms age</p><p>Support {num(layer.support)} · Resistance {num(layer.resistance)}</p><p>{label(layer.verification_status)}</p></article>;
    })}</div>
    <dl className="visual-facts">{[['BUY strength', `${num(decision.buy_strength, 1)} / 100`], ['SELL strength', `${num(decision.sell_strength, 1)} / 100`], ['Active strategies', num(decision.active_strategy_count, 0)], ['Independent confirmations', num(decision.independent_confirmations, 0)], ['Conflicting strategies', (decision.conflicting_signals || []).map(label).join(' · ') || 'None'], ['Entry zone', decision.entry_zone?.map((price: number) => num(price)).join(' – ') || 'Unavailable'], ['Stop loss', num(decision.stop)], ['Take profit', num(decision.take_profit)], ['Chart captured (UTC)', stamp(decision.chart_timestamp_ms)]].map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    <Reasons items={decision.explanation} empty="Waiting for a fresh visible XAUUSDT candle image."/>
    <p>Strength measures current evidence. Strategies sharing one chart count as one independent evidence source.</p>
    <div className="visual-agent-grid">{agents.map(agent => <article className="visual-agent-card" key={agent.key}>
      <div className="visual-card-heading"><div className="agent-identity"><AgentPortrait id={agent.key} name={agent.label} department="a" status={agent.status} fresh={agent.available!==false}/><h3>{agent.label}</h3></div><span className="badge">{label(agent.status)}</span></div>
      <p>{agent.approved ? `${agent.details?.stage === 'CONFIRMED' ? 'CONFIRMED' : 'EARLY'} ${agent.bias} · ${num(agent.details?.confidence, 1)} / 100` : 'Waiting for a qualifying setup'}</p>
      <Reasons items={agent.reasons} empty="No observation yet."/>
      <p>Processed: {num(agent.processed, 0)} · Errors: {num(agent.errors, 0)} · {num(agent.duration_ms, 2)} ms</p>
      <p>Last successful analysis: {stamp(agent.last_success_ms)}</p>
      <details className="visual-breakdown"><summary>{agent.details?.specialists?.length || 0} specialist subagents</summary>
        {rows(agent.details?.specialists).map(child => <article className="specialist-observation" key={child.key}>
          <div className="agent-identity"><AgentPortrait id={child.key} name={child.label} department="a" status={child.status} fresh={child.available!==false} compact/><h4>{child.label}</h4></div><p>{label(child.status)} · {child.supporting ? 'Supporting evidence' : 'No supporting pattern'} · processed {child.processed ?? 0} · errors {child.errors ?? 0}</p>
          <p>{label(child.data_quality)} · {label(child.verification_status)} · {stamp(child.observation_timestamp_ms)}</p>
          <Reasons items={child.reasons} empty=""/><pre className="data-preview">{json(child.finding)}</pre>
        </article>)}
      </details>
    </article>)}</div>
  </section>;
}

export function VisualSignalDetails({ signal }: { signal: Row }) {
  const fields = [
    ['Signal ID', signal.id], ['Instrument / timeframe', `${signal.instrument || 'Unavailable'} / ${signal.timeframe || 'Unavailable'}`],
    ['Direction / category', `${signal.direction || 'WAIT'} / ${signal.category || 'Unavailable'}`], ['Status', signal.status],
    ['Entry zone', Array.isArray(signal.entry_zone) ? signal.entry_zone.map((price: unknown) => num(price)).join(' – ') : 'Unavailable'],
    ['Suggested entry', num(signal.suggested_entry ?? signal.entry)], ['Suggested structural stop', num(signal.stop)],
    ['Suggested target 1', num(signal.tp1)], ['Suggested target 2', num(signal.tp2)], ['Suggested target 3', num(signal.tp3)],
    ['Target progress', signal.target_progress ? `Target ${signal.target_progress} observed` : 'No target observed'],
    ['Primary strategy', label(signal.primary_strategy)], ['Entry confirmation', label(signal.entry_confirmation)],
    ['Publication scope', label(signal.publication_scope)],
    ['MT5 price validation', label(signal.broker_validation?.status)],
    ['Suggested reward/risk', Array.isArray(signal.risk_reward) ? signal.risk_reward.map((ratio: unknown) => num(ratio, 2)).join(' / ') : num(signal.risk_reward, 2)],
    ['Evidence score', `${num(signal.confidence, 1)} / 100 — uncalibrated evidence strength`], ['Data quality', label(signal.data_quality)],
    ['Source websites', (signal.source_websites || []).map(website).join(' · ') || 'Unavailable'],
    ['Created (UTC)', stamp(signal.created_at_ms)], ['Last observation (UTC)', stamp(signal.last_observation_ms)], ['Expires (UTC)', stamp(signal.expires_at_ms)],
  ];
  return <div className="settings-content visual-signal-detail" aria-label="Visual consensus signal breakdown">
    <p><span className="badge gold">{signal.strategy_agent ? signal.agent_name : 'VISUAL CONSENSUS'}</span> Displayed market information supports this analysis. Chart levels are analytical references.</p>
    <dl className="visual-facts">{fields.map(([heading, content]) => <div key={String(heading)}><dt>{heading}</dt><dd>{content || 'Unavailable'}</dd></div>)}</dl>
    <p>The evidence score measures uncalibrated evidence strength. A signal does not submit a broker order.</p>
    <details className="visual-breakdown"><summary>OBSERVED DATA · visible source information</summary><pre className="data-preview">{json(signal.observed_data)}</pre></details>
    <details className="visual-breakdown"><summary>AI INTERPRETATION · analytical findings</summary><pre className="data-preview">{json(signal.ai_interpretation)}</pre></details>
    <details className="visual-breakdown"><summary>SUGGESTED TRADE LEVELS · generated references</summary><p>Entry, stop and targets are analytical references, not vendor-provided prices. Position size is unavailable without verified balance and contract specifications.</p><pre className="data-preview">{json(signal.suggested_trade_levels || { entry: signal.entry, stop: signal.stop, tp1: signal.tp1, tp2: signal.tp2 })}</pre></details>
    <h3>Supporting agents and independent evidence</h3><p>{(signal.supporting_agents || []).map(label).join(' · ') || 'No supporting agents recorded.'}</p><AgentEvidence agents={rows(signal.supporting_evidence)}/>
    <details className="visual-breakdown"><summary>Specialist findings, timeframe context and broker trade references</summary><pre className="data-preview">{json({specialists: signal.specialists, timeframe_agreement: signal.mtf_agreement, opposing_timeframes: signal.mtf_conflicts, broker_references: signal.broker_trade_references, verification: signal.verification_status, confidence_status: signal.confidence_status})}</pre></details>
    <h3>Conflicting evidence</h3><Reasons items={signal.conflicting_evidence} empty="No conflicting evidence recorded."/>
    <h3>Invalidation conditions</h3><Reasons items={signal.invalidation_conditions} empty="No invalidation condition supplied."/>
    <details className="visual-breakdown"><summary>Recorded lifecycle and outcome coverage</summary><pre className="data-preview">{json({ lifecycle: signal.lifecycle, performance: signal.performance })}</pre></details>
  </div>;
}

async function request(path: string, options: RequestInit = {}, instrument?: string) {
  let response: Response;
  try { response = await fetch((instrument ? `/api/v1/institutional/pipelines/${encodeURIComponent(instrument)}/visual/` : '/api/v1/institutional/visual/') + path, { ...options, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', ...options.headers } }); }
  catch { throw new Error('The Windows signal host could not be reached. Check the local host connection and retry.'); }
  let body: Row;
  try { body = await response.json(); } catch { throw new Error(`The visual signal service returned a non-JSON response (HTTP ${response.status}). Check host health and retry.`); }
  if (!response.ok) throw new Error(institutionalRequestError(body.detail, `The visual signal service returned HTTP ${response.status}.`));
  return body;
}

export function InstitutionalVisualSignals({ data, operator, notify, onRefresh, section, instrument }: { data?: Row; operator: boolean; notify: boolean; onRefresh: () => void; section: string; instrument?: string }) {
  const [configuration, setConfiguration] = useState<Row | null>(null), [error, setError] = useState(''), [saved, setSaved] = useState('');
  const [saving, setSaving] = useState(false), [announcement, setAnnouncement] = useState('');
  const [history, setHistory] = useState<Row[] | null>(null), [historyLoading, setHistoryLoading] = useState(false), [historyError, setHistoryError] = useState('');
  const [moreHistory, setMoreHistory] = useState(false);
  const known = useRef(new Set<string>()), initialized = useRef(false), settingsError = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error && configuration) settingsError.current?.focus();
  }, [error, configuration]);
  const sources = rows(data?.sources), agents = rows(data?.agents), observations = rows(data?.observations), notifications = rows(data?.notifications);
  const latest = rows(data?.decisions)[0];
  useEffect(() => {
    if (!data || !notify) setAnnouncement('');
    const fresh = notifications.filter(row => typeof row.id === 'string' && !known.current.has(row.id));
    if (initialized.current && notify && fresh.length) setAnnouncement(fresh[0].message || `${label(fresh[0].type)} · ${website(fresh[0].source || '')}`);
    notifications.forEach(row => { if (typeof row.id === 'string') known.current.add(row.id); });
    if (known.current.size > 5000) known.current = new Set(notifications.map(row => row.id));
    if (data) initialized.current = true;
  }, [data, notify]);
  const save = async () => {
    if (!configuration || !operator) return;
    setSaving(true); setError(''); setSaved('');
    try { await request('config', { method: 'PUT', body: JSON.stringify(configuration) }, instrument); setConfiguration(null); setSaved('Visual analysis settings saved.'); onRefresh(); }
    catch (exception) { setError((exception as Error).message); }
    finally { setSaving(false); }
  };
  const loadHistory = async (reset = true) => {
    setHistoryLoading(true); setHistoryError('');
    try { const response = await request(`history?kind=signals&offset=${reset ? 0 : history?.length || 0}&limit=100`, {}, instrument);
      const page = rows(response.items ?? response.records ?? response);
      setHistory(current => reset ? page : [...(current || []), ...page.filter(record => !current?.some(item => item.id === record.id))]);
      setMoreHistory(page.length === 100);
    }
    catch (exception) { setHistoryError((exception as Error).message); } finally { setHistoryLoading(false); }
  };
  const edit = (key: string, item: unknown) => { setConfiguration(current => current ? { ...current, [key]: item } : null); setError(''); };
  return <section className="panel institutional-visual" aria-label={instrument ? `${instrumentLabel(instrument)} live browser observation intelligence` : 'Live browser observation intelligence'}>
    <div className="panel-head"><div><h2><Eye size={18} aria-hidden="true"/> {instrument ? `${instrumentLabel(instrument)} · Live browser observation intelligence` : 'Live browser observation intelligence'}</h2><p>Existing authenticated sessions · visible evidence is separate from verified numerical market data.</p></div>{operator && <button className="quiet" disabled={!data?.config} onClick={() => { setConfiguration({ ...data?.config }); setError(''); setSaved(''); }}><Settings2 size={16} aria-hidden="true"/> {instrument ? `${instrumentLabel(instrument)} visual analysis settings` : 'Visual analysis settings'}</button>}</div>
    {!data ? <div className="empty"><h3>Browser observation telemetry unavailable</h3><p>The host has not supplied visual observation state. Browser connectivity and agent health are not assumed.</p></div> : <>
      <MarketDecision data={data}/>
      <VisualActivity data={data}/>
      <div className="visual-source-grid">{sources.map(source => <article className="visual-source-card" key={source.source}>
        <div className="visual-card-heading"><h3>{website(source.source)}</h3><span className={'badge ' + (['ERROR', 'DISCONNECTED', 'LOGIN_REQUIRED'].includes(source.status) ? 'red' : source.status === 'READY' ? 'blue' : 'gold')}>{label(source.status)}</span></div>
        <p>{source.error_code || source.reason || 'Status reflects the latest browser observation.'}</p>
        <dl className="visual-facts"><div><dt>Observed instrument / timeframe</dt><dd>{source.instrument || 'Unavailable'} / {source.timeframe || 'Unavailable'}</dd></div><div><dt>Observed displayed price</dt><dd>{num(source.observed_price)}</dd></div><div><dt>Last capture (UTC)</dt><dd>{stamp(source.last_observation_ms)}</dd></div><div><dt>Last market evidence change (UTC)</dt><dd>{stamp(source.last_market_change_ms)}</dd></div><div><dt>Measured capture duration</dt><dd>{num(source.capture_ms)} ms</dd></div><div><dt>Received / processed observations</dt><dd>{num(source.observations_received, 0)} / {num(source.observations_processed, 0)}</dd></div></dl>
        <ObservedIdentity record={source}/>
        <details className="visual-breakdown" open><summary>Browser capture status</summary>
          <dl className="visual-facts" aria-label={`${website(source.source)} capture diagnostics`}>
            <div><dt>DOM / accessibility reader</dt><dd>{source.dom_available === true ? 'Available' : 'Unavailable'}</dd></div>
            <div><dt>Screenshot OCR reader</dt><dd>{label(source.ocr_status)}</dd></div>
            <div><dt>OCR error</dt><dd>{source.ocr_error_code || (source.ocr_status ? 'No reported OCR error' : 'No OCR result received')}</dd></div>
            <div><dt>Rendered browser visible</dt><dd>{source.browser_visible === true ? 'Yes' : source.browser_visible === false ? 'No' : 'Unavailable'}</dd></div>
            <div><dt>Screenshot available</dt><dd>{source.screenshot_available === true ? 'Yes' : 'No'}</dd></div>
            <div><dt>Observation age</dt><dd>{num(source.freshness_ms, 0)} ms</dd></div>
            <div><dt>Price change age</dt><dd>{num(source.market_age_ms, 0)} ms</dd></div>
            <div><dt>Source errors</dt><dd>{num(source.errors, 0)}</dd></div>
          </dl>
        </details>
        <ul className="visual-capabilities" aria-label={`${website(source.source)} separate capabilities`}>{capabilities.map(([key, name]) => <li key={key}><span>{name}</span><strong>{source.capabilities?.[key]?.available === true ? 'Available' : 'Unavailable'}{source.capabilities?.[key]?.status ? ` · ${label(source.capabilities[key].status)}` : ''}</strong></li>)}</ul>
        <Reasons items={source.quality_flags} empty="No additional quality flags supplied."/>
      </article>)}</div>{!sources.length && <p className="settings-content">No browser source capability measurements supplied.</p>}
      <div className="settings-content visual-consensus"><h3>Latest institutional visual decision</h3><p><span className="badge gold">{latest?.action || (latest?.direction === 'WAIT' ? 'HOLD' : latest?.direction) || 'NOT EVALUATED'}</span> {latest?.category || 'Awaiting qualifying observed evidence'} · evidence score {num(latest?.confidence, 1)} / 100</p><Reasons items={latest?.reasons} empty="No decision has been evaluated yet. Missing data does not count as confirmation."/><p>MT5 price validation: {label(data?.broker_validation?.status)}. {instrument === 'BTCUSDT' && 'Tradfye displays BTC/USDT. Broker BTCUSD conversion is unavailable.'}</p><details className="visual-breakdown"><summary>Connected broker quote comparison</summary><pre className="data-preview">{json(data?.broker_validation)}</pre></details><p>Created: {stamp(latest?.created_at_ms)}. Evidence scores are not historical win probabilities.</p>{latest && <details className="visual-breakdown"><summary>Available, missing and conflicting evidence</summary><pre className="data-preview">{json({ available: latest.available_evidence, missing: latest.missing_evidence, conflicting: latest.conflicting_evidence })}</pre><AgentEvidence agents={rows(latest.agent_results)}/></details>}</div>
      <details className="settings-content visual-agent-monitor" open={section === 'agents' || undefined}><summary>Live visual agent status · {agents.length} reported agents</summary>
        <div className="visual-agent-grid">{agents.map(agent => <article className="visual-agent-card" key={agent.key}><div className="visual-card-heading"><div className="agent-identity"><AgentPortrait id={agent.key} name={agent.label||label(agent.key)} department="b" status={agent.status} fresh={agent.available!==false}/><h3>{agent.label || label(agent.key)}</h3></div><span className={'badge ' + (agent.status === 'ERROR' ? 'red' : agent.status === 'RUNNING' ? 'blue' : 'gold')}>{label(agent.status)}</span></div><Reasons items={agent.reasons} empty="No current agent reason supplied."/><dl className="visual-facts"><div><dt>Processed observations</dt><dd>{num(agent.processed, 0)}</dd></div><div><dt>Agent errors</dt><dd>{num(agent.errors, 0)}</dd></div><div><dt>Last successful update (UTC)</dt><dd>{stamp(agent.last_success_ms)}</dd></div><div><dt>Measured processing duration</dt><dd>{num(agent.duration_ms)} ms</dd></div></dl><details className="visual-breakdown"><summary>Analytical evidence and source identities</summary><pre className="data-preview">{json({ details: agent.details, observation_ids: agent.observation_ids, available: agent.available, approved: agent.approved })}</pre></details></article>)}</div>{!agents.length && <p>No agent telemetry supplied. No agent is assumed to be running.</p>}
      </details>
      <details className="settings-content"><summary>Recent actual browser observations · {observations.length} records</summary>{observations.slice(0, 50).map(observation => <details className="visual-breakdown" key={observation.id}><summary>{website(observation.source)} · {observation.instrument || 'Instrument unavailable'} · {observation.timeframe || 'Timeframe unavailable'} · {stamp(observation.observed_at_ms)}</summary><p>OBSERVED DATA · {label(observation.method)} · {label(observation.data_quality)}</p><ObservedIdentity record={observation}/><p>Observed displayed price: {num(observation.observed_price)} · source timestamp: {stamp(observation.source_timestamp_ms)}</p><Reasons items={observation.quality_flags} empty="No extra quality flags supplied."/><pre className="data-preview">{json(observation.fields)}</pre><p>Observation ID: {observation.id} · evidence identity: {observation.evidence_id || 'Unavailable'}</p></details>)}{!observations.length && <p>No live browser observation has been received.</p>}</details>
      <details className="settings-content"><summary><Bell size={15} aria-hidden="true"/> Recent signal and source notifications · {notifications.length} records</summary><p>Workspace announcements follow the notification checkbox above. Notification identities prevent repeated alerts for the same signal.</p>{notifications.slice(0, 30).map(notification => <article className="visual-notification" key={notification.id}><strong>{notification.message || label(notification.type)}</strong><time dateTime={stamp(notification.timestamp_ms)}>{stamp(notification.timestamp_ms)}</time></article>)}{!notifications.length && <p>No signal or source notifications recorded.</p>}</details>
      {section === 'history' && <div className="settings-content"><button className="secondary" disabled={historyLoading} onClick={() => void loadHistory()}>{historyLoading ? 'Loading stored visual history…' : 'Load stored visual signal history'}</button>{historyError && <p className="form-error" role="alert">{historyError}</p>}{history && <div className="visual-history-list"><p>{history.length} stored visual signal records shown.</p>{history.map(signal => <details className="visual-breakdown" key={signal.id}><summary>{signal.category || signal.direction} · {instrumentLabel(signal.instrument)} · {signal.status} · {stamp(signal.created_at_ms)}</summary><VisualSignalDetails signal={signal}/></details>)}{moreHistory && <button className="secondary" disabled={historyLoading} onClick={() => void loadHistory(false)}>Load more stored visual signals</button>}</div>}</div>}
      <details className="settings-content"><summary>Visual signal outcome research · verified subsequent quotes only</summary><p>Visual proximity to a level does not verify a target or stop hit. Confidence and evaluated outcomes are reported separately.</p><dl className="visual-facts">{[['samples', 'Evaluated outcomes'], ['win_rate', 'Observed win rate'], ['average_mfe', 'Average favorable excursion'], ['average_mae', 'Average adverse excursion'], ['average_reward_risk', 'Average reward/risk'], ['profit_factor', 'Simulated profit factor'], ['expectancy', 'Simulated expectancy']].map(([key, name]) => <div key={key}><dt>{name}</dt><dd>{num(data?.performance?.[key])}</dd></div>)}</dl><pre className="data-preview">{json(data.performance)}</pre></details>
    </>}
    <p className="settings-content visual-announcement" aria-live="polite" aria-atomic="true">{announcement}</p>{saved && <p className="settings-content" role="status">{saved}</p>}
    {configuration && <div className="settings-content visual-settings"><h3>Live visual analysis settings</h3><p>Capture and analysis intervals are engineering targets, not guaranteed market-data delivery. Settings apply to the existing browser instances.</p>{error && <div className="form-error" role="alert" tabIndex={-1} ref={settingsError}>{error}</div>}<label className="visual-enabled"><input type="checkbox" checked={configuration.enabled === true} onChange={event => edit('enabled', event.target.checked)}/> Enable live visual observation analysis</label>
      <label className="visual-enabled"><input type="checkbox" checked={configuration.strategy_agents_enabled !== false} onChange={event => edit('strategy_agents_enabled', event.target.checked)}/> Enable nine independent strategy agents</label>
      <div className="form-grid"><label className="field"><span>Session timezone (IANA)</span><input value={configuration.session_timezone ?? 'Europe/London'} onChange={event => edit('session_timezone', event.target.value)}/></label><label className="field"><span>New York timezone (IANA)</span><input value={configuration.new_york_timezone ?? 'America/New_York'} onChange={event => edit('new_york_timezone', event.target.value)}/></label>{[['asian_start_hour', 'Asian session start hour'], ['asian_end_hour', 'Asian session end hour'], ['london_start_hour', 'London opening start hour'], ['london_end_hour', 'London opening end hour'], ['new_york_start_hour', 'New York opening start hour'], ['new_york_end_hour', 'New York opening end hour']].map(([key, name]) => <label className="field" key={key}><span>{name}</span><input type="number" value={configuration[key] ?? ''} onChange={event => edit(key, Number(event.target.value))}/></label>)}</div>
      <div className="form-grid">{[['screenshot_interval_ms', 'Screenshot interval (ms)'], ['early_confidence', 'Early signal evidence threshold'], ['confirmed_confidence', 'Confirmed signal evidence threshold']].map(([key, name]) => <label className="field" key={key}><span>{name}</span><input type="number" value={configuration[key] ?? ''} onChange={event => edit(key, Number(event.target.value))}/></label>)}</div>
      <div className="form-grid">{[['observation_interval_ms', 'Browser observation interval (ms)'], ['analysis_interval_ms', 'Visual analysis interval (ms)'], ['max_age_ms', 'Maximum observation age (ms)'], ['unchanged_stale_ms', 'Unchanged evidence stale threshold (ms)'], ['min_confidence', 'Minimum visual evidence score'], ['minimum_evidence_groups', 'Minimum independent visual evidence groups'], ['minimum_samples', 'Minimum observed price samples'], ['minimum_price_move', 'Minimum observed price move'], ['max_source_deviation', 'Maximum source price difference'], ['max_spread', 'Maximum observed spread'], ['stop_buffer', 'Suggested structural stop buffer'], ['expiry_ms', 'Visual signal expiry (ms)']].map(([key, name]) => <label className="field" key={key}><span>{name}</span><input type="number" step="any" value={configuration[key] ?? ''} onChange={event => edit(key, event.target.value === '' ? '' : Number(event.target.value))}/></label>)}</div>
      <fieldset className="agent-setting-weights"><legend>Independent evidence weights</legend><div className="form-grid">{weightLabels.map(([key, name]) => <label className="field" key={key}><span>{name} weight</span><input type="number" min={0} max={100} value={configuration.weights?.[key] ?? ''} onChange={event => edit('weights', { ...configuration.weights, [key]: event.target.value === '' ? '' : Number(event.target.value) })}/></label>)}</div></fieldset><div className="button-row"><button className="primary" disabled={saving || !operator} onClick={() => void save()}>{saving ? 'Saving visual settings…' : 'Save visual analysis settings'}</button><button className="secondary" disabled={saving} onClick={() => setConfiguration(null)}>Cancel visual settings</button></div>
    </div>}
  </section>;
}
