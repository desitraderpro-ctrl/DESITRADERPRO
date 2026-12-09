import {AgentPortrait} from './CinematicPresentation';
import {instrumentLabel} from './instrumentLabel';
import { useRef, useState } from 'react';
import { RefreshCw, Settings2 } from 'lucide-react';
import { institutionalRequestError } from './institutionalRequestError';

type Row = Record<string, any>;
const label = (value: unknown) => String(value ?? 'Unavailable').replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, character => character.toUpperCase());
const rows = (value: unknown): Row[] => Array.isArray(value) ? value : value && typeof value === 'object' ? Object.entries(value).map(([key, row]) => typeof row === 'object' && row ? { key, ...row } : { key, report: row }) : [];
const json = (value: unknown) => JSON.stringify(value ?? null, null, 2);
const num = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString(undefined, { maximumFractionDigits: 2 }) : 'Unavailable';
const stamp = (value: unknown) => typeof value === 'number' && value > 0 ? new Date(value).toISOString() : 'Unavailable';

export function TradingAgentsReport({ review }: { review?: Row }) {
  if (!review) return <p className="muted">No TradingAgents review has been recorded for this candidate.</p>;
  const agents = rows(review.agent_reports ?? review.agents ?? review.reports);
  return <div aria-label="TradingAgents analytical report">
    <p>Review {review.id || review.review_id || 'identity unavailable'} · {label(review.status || review.decision)} · {review.direction || review.action || 'direction unavailable'}</p>
    <p>Candidate {review.candidate_id || review.signal_id || 'Unavailable'} · source event {review.event_id || 'Unavailable'} · completed {stamp(review.completed_at_ms ?? review.finished_ms)}</p>
    <p>{review.reason || review.explanation || ''}</p>
    {review.error && <p className="form-error">{review.error}</p>}
    {agents.map((agent, index) => <details className="record-list" key={agent.id || agent.key || index}>
      <summary>{agent.name || agent.label || label(agent.key || agent.agent)} · {label(agent.status || agent.decision || (agent.approved === true ? 'APPROVED' : agent.approved === false ? 'REJECTED' : 'REPORTED'))}</summary>
      {Array.isArray(agent.reasons) && <ul>{agent.reasons.map((reason: string, item: number) => <li key={item}>{reason}</li>)}</ul>}
      {typeof (agent.report ?? agent.content ?? agent.result) === 'string' ? <p className="agent-report-text">{agent.report ?? agent.content ?? agent.result}</p> : <pre className="data-preview">{json(agent.report ?? agent.content ?? agent.result ?? agent)}</pre>}
      <p>Analysis duration: {num(agent.processing_ms ?? agent.duration_ms ?? agent.latency_ms)} ms</p>
    </details>)}
    <details className="record-list"><summary>Complete original workflow review</summary><pre className="data-preview">{json(review)}</pre></details>
  </div>;
}

async function request(instrument: string, path: string, body?: Row) {
  const response = await fetch(`/api/v1/institutional/pipelines/${encodeURIComponent(instrument)}/review/${path}`, {
    method: path === 'config' ? 'PUT' : 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}),
  });
  let value: Row;
  try { value = await response.json(); } catch { throw new Error(`Review service returned a non-JSON response (HTTP ${response.status}).`); }
  if (!response.ok) throw new Error(institutionalRequestError(value.detail, `Review request failed (HTTP ${response.status}).`));
  return value;
}

export function TradingAgentsReview({ instrument, review, operator, monitoring, onRefresh }: {
  instrument: string; review?: Row; operator: boolean; monitoring: boolean; onRefresh: () => void;
}) {
  const [draft, setDraft] = useState<Row | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState(''), [message, setMessage] = useState('');
  const [health, setHealth] = useState<Row | null>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const agents = rows(review?.agents);
  const availableModels = rows(health?.available_models ?? health?.models ?? review?.available_models);
  const modelNames = (health?.available_models ?? health?.models ?? review?.available_models ?? []).map((item: any) => typeof item === 'string' ? item : item.name || item.model).filter(Boolean);
  const settings = () => {
    const current = review?.config || review || {};
    setDraft({ enabled: current.enabled === true, provider: current.provider || 'ollama',
      quick_model: current.quick_model || '', deep_model: current.deep_model || '',
      backend_url: current.backend_url || 'http://127.0.0.1:11434/v1',
      timeout_seconds: current.timeout_seconds ?? 600, max_tokens: current.max_tokens ?? 128 });
    setError(''); setMessage('');
  };
  const probe = async () => {
    setBusy(true); setError(''); setMessage('');
    try { const result = await request(instrument, 'probe'); setHealth(result); setMessage(result.error || result.reason || `Provider check: ${label(result.provider_status || result.status || (result.available ? 'AVAILABLE' : 'UNAVAILABLE'))}`); onRefresh(); }
    catch (exception) { setError((exception as Error).message); }
    finally { setBusy(false); }
  };
  const save = async () => {
    if (!draft || !operator) return;
    setBusy(true); setError(''); setMessage('');
    try { const payload = { ...draft }; if (!payload.api_key) delete payload.api_key; await request(instrument, 'config', payload); setDraft(null); setHealth(null); setMessage(`${instrumentLabel(instrument)} TradingAgents settings saved.`); onRefresh(); }
    catch (exception) { setError((exception as Error).message); requestAnimationFrame(() => errorRef.current?.focus()); }
    finally { setBusy(false); }
  };
  return <section className="panel tradingagents-review" aria-label={`${instrumentLabel(instrument)} TradingAgents review`}>
    <div className="panel-head"><div><h2>{instrumentLabel(instrument)} · TradingAgents review</h2><p>Original analysts, research debate, Trader and risk team provide optional asynchronous model commentary.</p></div>
      {operator && <button className="quiet" onClick={settings}><Settings2 size={16} aria-hidden="true"/> {instrumentLabel(instrument)} model settings</button>}</div>
    <div className="settings-content"><span className={'badge ' + (['ERROR', 'DISCONNECTED', 'UNAVAILABLE'].includes(review?.status) ? 'red' : review?.status === 'RUNNING' ? 'blue' : 'gold')}>{label(review?.status || 'UNAVAILABLE')}</span>
      <p>Provider: {review?.provider || 'Unavailable'} · quick model: {review?.quick_model || 'Unconfigured'} · deep model: {review?.deep_model || 'Unconfigured'}</p>
      <p>{review?.reason || 'Waiting for qualifying candidates and an available configured provider.'}</p>
      {review?.error && <p className="form-error">{review.error}</p>}
      <p>Deterministic strategy confirmation is the default. Model reviews are advisory by default; source quality and mandatory strategy conditions decide signal eligibility.</p>
      <p>Queued reviews: {num(review?.queue_size)} · measured review latency: {num(typeof review?.latency_ms === 'object' ? review.latency_ms?.last : review?.latency_ms)} ms</p>
      <p>Provider health: {label(review?.provider_status || 'UNCHECKED')} · last checked {stamp(review?.provider_checked_at_ms)} · measured check duration: {num(review?.provider_probe_ms)} ms</p>
      {operator && <button className="secondary" disabled={busy} onClick={() => void probe()}><RefreshCw size={16} aria-hidden="true"/> {busy ? 'Checking provider…' : `Check ${instrumentLabel(instrument)} model provider`}</button>}
      {message && <p role="status">{message}</p>}
      {error && <div className="form-error" role="alert" tabIndex={-1} ref={errorRef}>{error}</div>}
      {health && <details className="record-list"><summary>Provider health and installed models · {modelNames.length || availableModels.length} reported</summary><pre className="data-preview">{json(health)}</pre></details>}
      <details className="record-list" open={monitoring || undefined}><summary>{instrumentLabel(instrument)} original agent status · {agents.length} reported agents</summary>
        <div className="agent-monitor-grid">{agents.map((agent, index) => <article className="agent-monitor-card" key={agent.key || agent.id || index}><div className="agent-monitor-heading"><div className="agent-identity"><AgentPortrait id={String(agent.key||agent.id||index)} name={agent.name||agent.label||label(agent.key||agent.agent)} department="research" status={agent.status} fresh={agent.available!==false}/><h3>{agent.name || agent.label || label(agent.key || agent.agent)}</h3></div><span className={'badge ' + (agent.status === 'ERROR' ? 'red' : agent.status === 'RUNNING' ? 'blue' : 'gold')}>{label(agent.status)}</span></div>
          <p>{agent.reason || 'Awaiting qualifying review input.'}</p>{agent.error && <p className="form-error">{agent.error}</p>}<p>Instrument: {instrumentLabel(instrument)} · completed analyses: {num(agent.completed ?? agent.analysis_completed ?? agent.processed)} · errors: {num(agent.errors)}</p>
          <p>Last update: {stamp(agent.last_success_ms ?? agent.last_update_ms)} · processing: {num(agent.processing_ms ?? agent.duration_ms ?? agent.latency_ms)} ms</p>
          <details><summary>Agent data availability and diagnostics</summary><pre className="data-preview">{json(agent)}</pre></details>
        </article>)}</div>{!agents.length && <p>Original agent telemetry is unavailable. No agent is assumed to be running.</p>}
      </details>
      {review?.last_review && <details className="record-list"><summary>{instrumentLabel(instrument)} latest completed review</summary><TradingAgentsReport review={review.last_review}/></details>}
      {Array.isArray(review?.reviews) && review.reviews.length > 0 && <details className="record-list"><summary>{instrumentLabel(instrument)} recorded TradingAgents reviews · {review.reviews.length}</summary>{review.reviews.map((item: Row, index: number) => <details key={item.id || index}><summary>{item.candidate_id || item.signal_id || item.id} · {label(item.status || item.decision)}</summary><TradingAgentsReport review={item}/></details>)}</details>}
      <details className="record-list"><summary>Installed framework and runtime provenance</summary><pre className="data-preview">{json({ repository: review?.repository, runtime: review?.runtime })}</pre></details>
      {draft && <div className="settings-content" aria-label={`${instrument} TradingAgents settings`}><h3>{instrumentLabel(instrument)} model configuration</h3>
        <p>Ollama runs locally and needs an installed model. Save changes before checking the configured provider.</p>
        <label className="visual-enabled"><input type="checkbox" checked={draft.enabled} onChange={event => setDraft({ ...draft, enabled: event.target.checked })}/> Enable {instrumentLabel(instrument)} original TradingAgents reviews</label>
        <div className="form-grid"><label className="field"><span>LLM provider</span><select aria-label={`${instrument} LLM provider`} value={draft.provider} onChange={event => setDraft({ ...draft, provider: event.target.value, backend_url: event.target.value === 'ollama' ? 'http://127.0.0.1:11434/v1' : '', api_key: '', clear_api_key: false })}><option value="ollama">Ollama</option><option value="openai">OpenAI</option><option value="openai_compatible">OpenAI-compatible server</option><option value="anthropic">Anthropic</option><option value="google">Google</option></select></label>
          <label className="field"><span>Model server URL</span><input aria-label={`${instrument} model server URL`} value={draft.backend_url} onChange={event => setDraft({ ...draft, backend_url: event.target.value })}/></label>
          <label className="field"><span>Quick model</span><input aria-label={`${instrument} quick model`} list={`${instrument}-models`} value={draft.quick_model} onChange={event => setDraft({ ...draft, quick_model: event.target.value })}/></label>
          <label className="field"><span>Deep model</span><input aria-label={`${instrument} deep model`} list={`${instrument}-models`} value={draft.deep_model} onChange={event => setDraft({ ...draft, deep_model: event.target.value })}/></label>
          <label className="field"><span>Review timeout (seconds)</span><input type="number" min={10} aria-label={`${instrument} review timeout`} value={draft.timeout_seconds} onChange={event => setDraft({ ...draft, timeout_seconds: Number(event.target.value) })}/></label>
          <label className="field"><span>Maximum response tokens</span><input type="number" min={128} aria-label={`${instrument} response tokens`} value={draft.max_tokens} onChange={event => setDraft({ ...draft, max_tokens: Number(event.target.value) })}/></label></div>
        {draft.provider !== 'ollama' && <div className="form-grid"><label className="field"><span>Provider API key</span><input type="password" autoComplete="new-password" aria-label={`${instrument} provider API key`} value={draft.api_key || ''} onChange={event => setDraft({ ...draft, api_key: event.target.value })}/><small>{review?.credential_configured ? 'An encrypted credential is configured. Leave blank to retain it.' : 'Enter a key when the selected provider requires it. Local compatible servers may run without a key.'}</small></label>
          <label className="visual-enabled"><input type="checkbox" checked={draft.clear_api_key === true} onChange={event => setDraft({ ...draft, clear_api_key: event.target.checked })}/> Remove {instrumentLabel(instrument)} saved provider credential</label></div>}
        <datalist id={`${instrument}-models`}>{modelNames.map((name: string) => <option key={name} value={name}/>)}</datalist>
        <div className="button-row"><button className="primary" disabled={busy || !operator} onClick={() => void save()}>{busy ? 'Saving model settings…' : `Save ${instrumentLabel(instrument)} model settings`}</button><button className="secondary" disabled={busy} onClick={() => setDraft(null)}>Cancel model settings</button></div>
      </div>}
    </div>
  </section>;
}
