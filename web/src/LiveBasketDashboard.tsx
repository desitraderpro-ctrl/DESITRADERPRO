import { useEffect, useState } from 'react';

type Api = (path: string, options?: RequestInit) => Promise<any>;
type Config = Record<string, string | number | boolean | null | (number | null)[]>;
type Account = {
  id: string; login: number; mode: string; nickname: string; broker: string; connected: boolean;
  connection: string; reasons: string[]; balance: number | null; equity: number | null;
  currency: string | null; mapped_symbol?: string; config: Config; server?: string;
  execution_ready?: boolean; free_margin?: number; quote?: {bid: string; ask: string; time_msc: number};
};
type Entry = { id: string; state: string; reason?: string; order?: number; deal?: number; volume?: number;
  leg?: 'MARKET' | 'LIMIT'; filled_volume?: number; position_id?: number;
  price?: number; stop_loss?: number; take_profit?: number; pending_remainder_state?: string };
type CaptureEntry = { id: string; target: number; remaining_volume: number; filled_volume: number;
  closing_status?: string; entry_price?: number; mark?: number; floating_net?: number; executable_net?: number;
  realized_net: number; position_ticket?: number; opening_deals: number[]; closing_deals: number[]; sl?: number };
type CaptureProfit = { entries: CaptureEntry[]; margin_mode: string;
  realized_net: number; floating_net: number | null; net_pnl: number | null };
type Basket = { id: string; account_id: string; symbol: string; state: string; entries: Entry[];
  reason?: string; net_pnl?: number; realized_pnl?: number; execution_mode?: string;
  executed_volume?: number; average_entry?: number; capture_profit?: CaptureProfit; profit_target?: number;
  trailing_enabled?: boolean; close?: {state: string; broker_confirmed: boolean; latency_ms?: number;
    acknowledgement_ms?: number; dispatch_ms?: number; evaluation_ms?: number; reason?: string} };
type Signal = { id: string; symbol: string; side: string; issued_ms: number; baskets: Basket[];
  expires_ms?: number; anchor?: number; stop?: number; target?: number; confidence?: number };
type Position = { account_id: string; basket_id: string; ticket: number; symbol: string; type: number; volume: number;
  price_open: number; profit: number; sl: number; tp: number; time: number; trailing_status: string;
  requested_sl?: number; modification_state?: string };
type PendingLimit = { account_id: string; basket_id: string; ticket: number; symbol: string; type: number;
  price_open: number; volume_current: number; sl: number; tp: number; cancel_state?: string };
type Report = {
  global_config: { enabled: boolean; max_exposure_units: number }; status: string;
  demo_global_config: { enabled: boolean; max_exposure_units: number }; demo_status: string;
  department_status: string; distributor_error?: string; accounts: Account[];
  department_feed?: { status: string; quote_age_ms: number | null; reference_status: string;
    current_matches: number; eligible_signals: number;
    latest_match: {action: string; confirmed_at_ms: number; status: string; blocker?: string} | null };
  distribution_attempt?: {signal_id: string; status: string; reason?: string | null; attempted_at_ms: number} | null;
  active_baskets: number; signals: Signal[]; kill: boolean; positions?: Position[];
  active_profit_baskets?: Basket[]; pending_limits?: PendingLimit[];
};

const readable = (text: string) => text.replaceAll('_', ' ');
const cash = (value?: number | null, currency?: string | null) =>
  value == null ? 'Unavailable' : value.toLocaleString(undefined, {maximumFractionDigits: 2}) + (currency ? ' ' + currency : '');
const presets = {
  MEDIUM: {min_entries: 2, trades_per_signal: 5, entry_interval_ms: 750, individual_lot: 0.01},
  AGGRESSIVE: {min_entries: 2, trades_per_signal: 5, entry_interval_ms: 250, individual_lot: 0.01},
};

function EmptyExecutionMonitor({report}: {report: Report}) {
  const feed = report.department_feed;
  const match = feed?.latest_match;
  const attempt = report.distribution_attempt;
  const newestAttempt = attempt && (!match || attempt.attempted_at_ms >= match.confirmed_at_ms) ? attempt : null;
  let message = 'Waiting for a new matching Department A + Department B XAUUSD signal.';
  if (report.kill) message = 'The emergency stop is active.';
  else if (!report.global_config.enabled && !report.demo_global_config?.enabled) {
    message = 'Global demo and live basket entries are off.';
  } else if (report.distributor_error) {
    message = 'Signal distribution is unavailable. ' + readable(report.distributor_error);
  } else if (feed?.status === 'FEED_STALE') {
    message = 'Waiting for a fresh MT5 quote.';
  } else if (feed?.eligible_signals) {
    message = 'Department C has an approved XAUUSD signal awaiting distribution.';
  } else if (feed?.current_matches) {
    message = 'The current A+B XAUUSD match is awaiting MT5 entry validation.';
  }

  return <>
    <p role="status">{message}</p>
    {newestAttempt ? <p className="muted">Latest distribution attempt · {new Date(newestAttempt.attempted_at_ms).toLocaleTimeString()}
      {' · '}{readable(newestAttempt.status)}{newestAttempt.reason && ` · ${readable(newestAttempt.reason)}`}</p>
      : match && <p className="muted">Latest A+B match {match.action} · {new Date(match.confirmed_at_ms).toLocaleTimeString()}
        {' · '}{readable(match.status)}{match.blocker && ` · ${readable(match.blocker)}`}</p>}
  </>;
}

export function LiveBasketDashboard({api, operator, openExecution, openAccounts, openLiveAccount}: {
  api: Api; operator: boolean; openExecution: () => void; openAccounts: () => void; openLiveAccount: () => void;
}) {
  const [report, setReport] = useState<Report>();
  const [refreshError, setRefreshError] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [actionError, setActionError] = useState('');
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<Config>();
  const [editing, setEditing] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      let nextPoll = 3000;
      try {
        const result: Report | {refreshing: true} = await api('/basket-engine', {signal: controller.signal});
        if (controller.signal.aborted) return;
        if ('refreshing' in result) {
          setRefreshing(true);
          setRefreshError('');
          nextPoll = 1000;
          return;
        }
        setReport(result);
        setRefreshing(false);
        setRefreshError('');
      } catch (err) {
        if (!controller.signal.aborted) {
          setRefreshing(false);
          setRefreshError((err as Error).message);
        }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, nextPoll);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [api, refreshVersion]);

  async function mutate(path: string, body: Config, method = 'PUT') {
    setBusy(true);
    setActionError('');
    try {
      await api(path, {method, body: JSON.stringify(body)});
      return true;
    } catch (err) {
      setActionError((err as Error).message);
      return false;
    } finally {
      setRefreshVersion(version => version + 1);
      setBusy(false);
    }
  }

  async function batch(paths: string[], confirmed = true) {
    setBusy(true);
    setActionError('');
    const failures: string[] = [];
    try {
      for (const path of paths) {
        try { await api(path, {method:'POST',body:JSON.stringify({confirmed})}); }
        catch (err) { failures.push((err as Error).message); }
      }
    } finally {
      setActionError(failures.join(' · '));
      setRefreshVersion(version => version + 1);
      setBusy(false);
    }
  }

  const account = report?.accounts.find(row => row.id === editing);
  const hasLiveAccount = report?.accounts.some(row => row.mode === 'LIVE');
  const enabled = report?.accounts.filter(row => row.mode === 'LIVE' && row.config.enabled).length ?? 0;
  const feed = report?.department_feed;
  const latestMatch = feed?.latest_match;
  const accountLabel = (id: string) => report?.accounts.find(row => row.id === id)?.nickname ?? id;
  const accountPath = (row: Account, suffix = '') =>
    '/basket-engine/accounts/'+row.id+suffix+(row.mode === 'DEMO' ? '?mode=DEMO' : '');
  const field = (key: string, label: string, step: number, min: number, max?: number, optional = false,
    placeholder = 'Use Department C') => draft && (
    <label className="field" key={key}><span>{label}</span>
      <input type="number" required={!optional} step={step} min={min} max={max} value={String(draft[key] ?? '')}
        placeholder={optional ? placeholder : undefined}
        onChange={e => setDraft({...draft, [key]:e.target.value === '' ? (optional ? null : '') : Number(e.target.value)})}/>
    </label>
  );
  const savedConfig = (row: Account) => {
    const {revision, changed_ms, route_revision, enrolled_ms, ...config} = row.config;
    return config;
  };
  const entryTargets = Array.isArray(draft?.individual_targets) ? draft.individual_targets : [];
  const entryCount = Math.min(25, Math.max(0, Number(draft?.trades_per_signal) || 0));
  const positionKey = (p: Position) => p.account_id + ':' + p.ticket;
  const positionPath = (p: Position) => '/basket-engine/accounts/'+p.account_id+'/baskets/'+p.basket_id;

  return <>
    {actionError && <p role="alert" className="form-error">{actionError}</p>}
    {refreshError && <p role="alert" className="form-error">Basket status refresh failed. {refreshError} Retrying automatically.</p>}
    {report && refreshing && <p role="status" className="muted">Refreshing basket status. Showing the last completed update.</p>}
    {!report ? !refreshError && <p role="status">Loading basket execution status…</p> : <>
      <section className="panel" aria-labelledby="basket-global">
        <div className="panel-head"><div><h2 id="basket-global">Global execution</h2>
          <p>XAUUSD · M1 · Department C</p></div><strong role="status">{report.status}</strong></div>
        <dl className="execution-facts">
          <div><dt>MT5 quote feed</dt><dd>{feed ? readable(feed.status) : readable(report.department_status)}
            {feed?.quote_age_ms != null && ` · ${Math.max(0, feed.quote_age_ms)} ms old`}</dd></div>
          {feed && <>
            <div><dt>Exchange alignment</dt><dd>{readable(feed.reference_status)}</dd></div>
            <div><dt>Current A+B matches</dt><dd>{feed.current_matches}</dd></div>
            <div><dt>MT5-eligible signals</dt><dd>{feed.eligible_signals}</dd></div>
          </>}
          <div><dt>Configured accounts</dt><dd>{report.accounts.length}</dd></div>
          <div><dt>Enabled live accounts</dt><dd>{enabled}</dd></div>
          <div><dt>Connected accounts</dt><dd>{report.accounts.filter(row => row.connected).length}</dd></div>
          <div><dt>Active baskets</dt><dd>{report.active_baskets}</dd></div>
          <div><dt>Pending execution requests</dt><dd>{report.signals.flatMap(s=>s.baskets).flatMap(b=>b.entries)
            .filter(e=>['QUEUED','VALIDATING','SUBMITTING','PENDING','UNKNOWN'].includes(e.state)).length}</dd></div>
        </dl>
        {latestMatch && <p className="muted">Latest A+B match {latestMatch.action} · {new Date(latestMatch.confirmed_at_ms).toLocaleTimeString()}
          {' · '}{readable(latestMatch.status)}{latestMatch.blocker && ` · ${readable(latestMatch.blocker)}`}</p>}
        {report.kill && <p className="form-error">Emergency stop is active.</p>}
        {report.distributor_error && <p className="form-error">Signal distributor: {report.distributor_error}</p>}
        {!hasLiveAccount && <div className="button-row">
          <p>Connect a real-money MT5 account to route live entries.</p>
          {operator && <button className="secondary" type="button" onClick={openLiveAccount}>Connect a live MT5 account</button>}
        </div>}
        {hasLiveAccount && !enabled && <p>Enable entries on the live account in Accounts to receive new Department C baskets.</p>}
        {report.accounts.some(row=>row.mode === 'DEMO') && report.demo_global_config && <div>
          <div className="panel-head"><h3>MT5 demo execution</h3><strong role="status">{report.demo_status}</strong></div>
          {operator && <form className="calculator" onSubmit={e=>{
            e.preventDefault();
            const next = !report.demo_global_config.enabled;
            if (next && !window.confirm('Start automatic Department C M1 basket entries on enrolled MT5 demo accounts?')) return;
            void mutate('/basket-engine/settings?mode=DEMO', {enabled:next, confirmed:next,
              max_exposure_units:report.demo_global_config.max_exposure_units});
          }}>
            <button className={report.demo_global_config.enabled ? 'danger-button' : 'primary'}
              disabled={busy || (report.kill && !report.demo_global_config.enabled)}>
              {report.demo_global_config.enabled ? 'Stop demo basket entries' : 'Start demo basket entries'}
            </button>
          </form>}
        </div>}
        {operator && (hasLiveAccount || report.global_config.enabled) && <form className="calculator" onSubmit={e => {
          e.preventDefault();
          const next = !report.global_config.enabled;
          void mutate('/basket-engine/settings', {enabled: next, confirmed:next,
            max_exposure_units:report.global_config.max_exposure_units});
        }}>
          <div className="button-row"><button className={report.global_config.enabled ? 'danger-button' : 'primary'}
            disabled={busy || (report.kill && !report.global_config.enabled)}>
            {report.global_config.enabled ? 'Stop new live entries' : 'Start / resume live engine'}
          </button></div>
        </form>}
      </section>
      <section className="panel" aria-labelledby="basket-accounts">
        <div className="panel-head"><h2 id="basket-accounts">Accounts</h2><div className="button-row">
          <button className="secondary" onClick={openAccounts}>Add broker or MT5 account</button>
          <button className="secondary" onClick={openExecution}>Inspect MT5 permissions</button>
          {operator && <button className="secondary" disabled={busy || !report.accounts.some(a=>a.config.enabled && !a.connected)}
            onClick={()=>void batch(report.accounts.filter(a=>a.config.enabled && !a.connected).map(a=>'/accounts/'+a.id+'/connect'))}>
            Connect all selected accounts
          </button>}
        </div></div>
        <div className="account-list">
          {report.accounts.map(row => <article className="account-card" key={row.id}>
            <div className="account-card-title"><div><h3>{row.nickname} · {row.login}</h3>
              <p>{row.broker} · {row.mode}{row.server ? ' · '+row.server : ''}</p></div><strong>{!row.config.enabled ? 'Entries off'
                : !(row.mode === 'DEMO' ? report.demo_global_config?.enabled : report.global_config.enabled)
                  ? row.mode === 'DEMO' ? 'Enrolled · demo entries stopped' : 'Enrolled · live entries stopped'
                : row.reasons.length || report.kill || report.distributor_error || report.department_status !== 'AVAILABLE'
                  ? row.mode === 'DEMO' ? 'Enrolled · demo entries blocked' : 'Enrolled · live entries unavailable'
                  : 'Entries on'}</strong></div>
            <dl className="execution-facts">
              <div><dt>Connection</dt><dd>{row.execution_ready ? 'Execution connected' : row.connected ? 'Execution unavailable' : readable(row.connection)}</dd></div>
              <div><dt>{row.mode === 'DEMO' ? 'Demo permission' : 'Live permission'}</dt><dd>{row.reasons.length ? row.reasons.map(readable).join(' · ') : 'Verified'}</dd></div>
              <div><dt>Balance</dt><dd>{cash(row.balance, row.currency)}</dd></div>
              <div><dt>Equity</dt><dd>{cash(row.equity, row.currency)}</dd></div>
              <div><dt>Free margin</dt><dd>{cash(row.free_margin, row.currency)}</dd></div>
              <div><dt>Broker symbol</dt><dd>{row.mapped_symbol ?? 'Unmapped'}</dd></div>
              <div><dt>Bid / Ask</dt><dd>{row.quote ? row.quote.bid+' / '+row.quote.ask : 'Unavailable'}</dd></div>
              <div><dt>Execution mode</dt><dd>{row.config.execution_mode || 'Select a preset'}</dd></div>
              <div><dt>Micro-profit auto close</dt><dd>{row.config.micro_profit_enabled === false ? 'Off' :
                `On · ${row.config.micro_profit_min_net ?? 0.01} ${row.currency ?? 'deposit currency'} estimated net`}</dd></div>
              {row.config.execution_mode && <div><dt>Basket entries</dt><dd>{row.config.individual_lot} lot · {row.config.min_entries}–{row.config.trades_per_signal} · {row.config.entry_interval_ms} ms</dd></div>}
            </dl>
            {operator && (row.mode === 'LIVE' || row.mode === 'DEMO') && <div className="button-row">
              {(Object.keys(presets) as (keyof typeof presets)[]).map(mode=>
                <button key={mode} className="secondary" type="button" disabled={busy}
                  aria-pressed={row.config.execution_mode===mode} onClick={()=>void mutate(accountPath(row),{
                    ...savedConfig(row),...presets[mode],execution_mode:mode,confirmed:!!row.config.enabled,
                    individual_targets:Array.isArray(row.config.individual_targets)
                      ? row.config.individual_targets.slice(0, presets[mode].trades_per_signal) : [],
                  })}>{mode}</button>)}
              {row.config.execution_mode && <button className="secondary" type="button" role="switch"
                aria-checked={!!row.config.trailing_enabled} disabled={busy}
                onClick={()=>void mutate(accountPath(row),{...savedConfig(row),confirmed:!!row.config.enabled,
                  trailing_enabled:!row.config.trailing_enabled})}>Trailing stop {row.config.trailing_enabled ? 'ON' : 'OFF'}</button>}
              <button className="secondary" type="button" role="switch" aria-label={`Micro-profit auto close for ${row.nickname}`}
                aria-checked={row.config.micro_profit_enabled !== false} disabled={busy}
                onClick={()=>void mutate(accountPath(row),{...savedConfig(row),confirmed:!!row.config.enabled,
                  micro_profit_enabled:row.config.micro_profit_enabled === false, capture_existing:true})}>Micro-profit {row.config.micro_profit_enabled === false ? 'OFF' : 'ON'}</button>
              <button className="secondary" disabled={busy} onClick={()=>{
                const next=!row.config.enabled;
                void mutate(accountPath(row), {...savedConfig(row),enabled:next,confirmed:next});
              }}>{row.config.enabled ? 'Disable new entries' : row.mode === 'DEMO' ? 'Enable demo account entries' : 'Enable account entries'}</button>
              <button className="secondary" disabled={busy} onClick={()=>{
                setDraft(row.config.execution_mode ? savedConfig(row) : {...savedConfig(row),...presets.MEDIUM,execution_mode:'MEDIUM'});
                setEditing(row.id);
              }}>Edit settings</button>
              <button className="secondary" disabled={busy} onClick={()=>{
                if (!row.connected || window.confirm('Disconnect this MT5 account? Broker positions stay open.'))
                  void batch(['/accounts/'+row.id+(row.connected ? '/disconnect' : '/connect')]);
              }}>{row.connected ? 'Disconnect account' : 'Connect account'}</button>
              <button className="danger-button" disabled={busy} onClick={()=>{
                if (window.confirm('Disable new entries and request closure of all managed baskets for this account?'))
                  void mutate(accountPath(row,'/close'), {confirmed:true}, 'POST');
              }}>Close managed baskets</button>
            </div>}
          </article>)}
          {!report.accounts.length && <p>Add a broker account to configure basket execution.</p>}
        </div>
      </section>
      {account && draft && <section className="panel" aria-labelledby="basket-settings">
        <div className="panel-head"><h2 id="basket-settings">Execution settings · {account.nickname}</h2></div>
        <form className="calculator" onSubmit={async e => {
          e.preventDefault();
          if (await mutate(accountPath(account), {...draft, individual_targets: entryTargets.slice(0, entryCount), confirmed:!!draft.enabled})) setEditing('');
        }}>
          <div className="form-grid">
            <label className="field"><span>Broker symbol override</span><input value={String(draft.broker_symbol)}
              placeholder={account.mapped_symbol ?? 'Use verified mapping'} onChange={e=>setDraft({...draft,broker_symbol:e.target.value})}/></label>
            <label className="field"><span>Execution preset</span><select value={String(draft.execution_mode)}
              onChange={e=>{const mode = e.target.value as keyof typeof presets; setDraft({...draft,...presets[mode],execution_mode:mode});}}>
              <option value="MEDIUM">MEDIUM</option><option value="AGGRESSIVE">AGGRESSIVE</option></select></label>
            {field('individual_lot','Individual lot size',0.001,0.001)}
            {field('min_entries','Minimum entries',1,2,25)}
            {field('trades_per_signal','Maximum entries',1,2,25)}
            {field('entry_interval_ms','Entry interval (ms)',1,1,60000)}
            <label className="execution-checkbox"><input type="checkbox" checked={draft.market_enabled !== false}
              onChange={e=>setDraft({...draft,market_enabled:e.target.checked})}/> Market orders</label>
            <label className="execution-checkbox"><input type="checkbox" checked={!!draft.limit_enabled}
              onChange={e=>setDraft({...draft,limit_enabled:e.target.checked})}/> Pending Limit orders</label>
            {draft.market_enabled !== false && field('market_leg_lot','Market lot per entry',0.001,0.001,undefined,true)}
            {draft.limit_enabled && <>
              {draft.market_enabled !== false && field('limit_entry_count','Entries allocated to Limit',1,1,24)}
              {field('limit_leg_lot','Limit lot per entry',0.001,0.001)}
              {field('limit_expiry_seconds','Pending Limit expiry (seconds)',1,1,3600)}
              <p>Limit orders use the approved Department C entry price and require broker-supported expiry.</p>
            </>}
            {field('max_intended_lots','Maximum combined intended lots',0.001,0.001,undefined,true)}
            {field('stop_distance','Stop-loss distance (price)',0.01,0.01,undefined,true)}
            {field('target_distance','Take-profit distance (price)',0.01,0.01,undefined,true)}
            <label className="execution-checkbox"><input type="checkbox" checked={draft.micro_profit_enabled !== false}
              onChange={e=>setDraft({...draft,micro_profit_enabled:e.target.checked})}/> Micro-profit auto close</label>
            <label className="field"><span>Minimum net profit ({account.currency ?? 'deposit currency'})</span>
              <input type="number" min="0.00000001" step="any" max="1000000" required list="micro-profit-thresholds"
                value={String(draft.micro_profit_min_net ?? 0.01)}
                onChange={e=>setDraft({...draft,micro_profit_min_net:e.target.value === '' ? '' : Number(e.target.value)})}/>
              <datalist id="micro-profit-thresholds">{[0.01,0.02,0.05,0.10,0.20].map(value=><option key={value} value={value}/>)}</datalist>
              <small>Uses the account currency, reported swap and fees, and a reserve for closing costs.</small>
            </label>
            {Array.from({length:entryCount}, (_, index)=><label className="field" key={index}>
              <span>Entry {index + 1} net profit target</span>
              <input type="number" min="0.00000001" max="1000000" step="any"
                placeholder="Use minimum net profit" value={entryTargets[index] ?? ''}
                onChange={e=>{
                  const targets = Array.from({length:index + 1}, (_, i)=>entryTargets[i] ?? null);
                  targets[index] = e.target.value === '' ? null : Number(e.target.value);
                  setDraft({...draft,individual_targets:[...targets,...entryTargets.slice(index + 1)]});
                }}/>
            </label>)}
            <label className="execution-checkbox"><input type="checkbox" checked={draft.partial_profit_enabled !== false}
              onChange={e=>setDraft({...draft,partial_profit_enabled:e.target.checked})}/>
              Close independently eligible entries</label>
            <label className="execution-checkbox"><input type="checkbox" checked={draft.basket_profit_enabled !== false}
              onChange={e=>setDraft({...draft,basket_profit_enabled:e.target.checked})}/> Whole-basket profit capture</label>
            {draft.basket_profit_enabled !== false && field('profit_target',
              'Whole-basket net target ('+(account.currency ?? 'deposit currency')+')',0.01,0.01,1000000)}
            <label className="execution-checkbox"><input type="checkbox" checked={!!draft.capture_existing}
              onChange={e=>setDraft({...draft,capture_existing:e.target.checked})}/> Use saved profit settings for active baskets</label>
            <label className="execution-checkbox"><input type="checkbox" checked={!!draft.intelligent_stop}
              onChange={e=>setDraft({...draft,intelligent_stop:e.target.checked})}/> Adaptive M1 protective stop</label>
            {draft.intelligent_stop && <>
              <label className="execution-checkbox"><input type="checkbox" checked={!!draft.tight_stop}
                onChange={e=>setDraft({...draft,tight_stop:e.target.checked})}/> Tight stop</label>
              {field('stop_min_distance','Minimum stop distance (price)',0.01,0.01,10000)}
              {field('stop_max_distance','Maximum stop distance (price)',0.01,0.01,10000)}
            </>}
            <label className="execution-checkbox"><input type="checkbox" checked={!!draft.trailing_enabled}
              onChange={e=>setDraft({...draft,trailing_enabled:e.target.checked})}/> Trailing stops</label>
            {draft.trailing_enabled && <>
              {field('trailing_activation','Trailing activation (price)',0.01,0.01)}
              {field('trailing_activation_net','Trailing activation (estimated net)',0.01,0.01,1000000,true,'Use price activation')}
              {field('trailing_distance','Trailing distance (price)',0.01,0.01)}
              {field('trailing_min_locked_net','Minimum locked profit (estimated net)',0.01,0,1000000)}
              {field('trailing_atr_multiplier','Trailing distance ATR multiplier (0 = off)',0.1,0,10)}
              {field('trailing_min_change','Minimum trailing update (price)',0.01,0)}
              {field('trailing_interval_seconds','Minimum update interval (seconds)',1,1)}
              <label className="execution-checkbox"><input type="checkbox" checked={!!draft.trail_existing}
                onChange={e=>setDraft({...draft,trail_existing:e.target.checked})}/> Apply to existing positions</label>
            </>}
          </div>
          <div className="button-row"><button className="primary" disabled={busy}>Save settings</button>
            <button type="button" className="secondary" onClick={()=>setEditing('')}>Cancel</button></div>
        </form>
      </section>}
      {!!report.active_profit_baskets?.length && <section className="panel" aria-labelledby="basket-profit-monitor">
        <div className="panel-head"><h2 id="basket-profit-monitor">Live basket profit monitor</h2></div>
        {report.active_profit_baskets.map(basket=>{
          const data = basket.capture_profit;
          if (!data) return <p className="form-error" key={basket.id}>
            {accountLabel(basket.account_id)} · {basket.symbol} · {readable(basket.state)}
            {basket.reason ? ' · '+readable(basket.reason) : ''}
          </p>;
          const currency = report.accounts.find(row=>row.id===basket.account_id)?.currency;
          const open = data.entries.filter(entry=>entry.remaining_volume > 0);
          const closed = data.entries.filter(entry=>entry.closing_status === 'CLOSED');
          const profitable = open.filter(entry=>(entry.floating_net ?? 0) > 0);
          return <details className="instrument-row" key={basket.id}>
            <summary>{accountLabel(basket.account_id)} · {basket.symbol} · {readable(basket.state)}
              {' · '}{cash(data.net_pnl,currency)} estimated basket net</summary>
            <p>{basket.id} · {data.margin_mode === 'NETTING' ? 'Netting · shared broker stop' : 'Hedging'}
              {' · '}{data.entries.length} planned · {open.length} open · {closed.length} closed · {profitable.length} profitable</p>
            <p>{cash(data.realized_net,currency)} realized net · {cash(data.floating_net,currency)} estimated floating net
              {' · '}Basket target {basket.profit_target == null ? 'off' : cash(basket.profit_target,currency)}
              {' · '}Trailing {basket.trailing_enabled ? 'on' : 'off'}</p>
            {basket.close && <p>Last close {readable(basket.close.state)}
              {basket.close.broker_confirmed ? ' · Broker confirmed' : ''}
              {basket.close.evaluation_ms != null ? ' · '+basket.close.evaluation_ms.toFixed(1)+' ms evaluation' : ''}
              {basket.close.dispatch_ms != null ? ' · '+basket.close.dispatch_ms.toFixed(1)+' ms to send' : ''}
              {basket.close.acknowledgement_ms != null ? ' · '+basket.close.acknowledgement_ms.toFixed(1)+' ms broker response' : ''}
              {basket.close.latency_ms != null ? ' · '+basket.close.latency_ms.toFixed(1)+' ms from detection to confirmation' : ''}
              {basket.close.reason ? ' · '+readable(basket.close.reason) : ''}</p>}
            {basket.reason && <p>{readable(basket.reason)}</p>}
            <div className="table-wrap"><table>
              <thead><tr><th>Entry</th><th>Ticket</th><th>Filled / remaining lots</th><th>Entry / mark</th><th>SL</th>
                <th>Target</th><th>Estimated net</th><th>Realized net</th><th>Closing status</th></tr></thead>
              <tbody>{data.entries.map((entry,i)=><tr key={entry.id}>
                <td title={entry.id}>{i+1}</td><td>{entry.position_ticket ?? entry.opening_deals[0] ?? '—'}</td>
                <td>{entry.filled_volume.toFixed(3)} / {entry.remaining_volume.toFixed(3)}</td>
                <td>{entry.entry_price ?? '—'} / {entry.mark ?? '—'}</td><td>{entry.sl ?? '—'}</td>
                <td>{cash(entry.target,currency)}</td><td>{cash(entry.floating_net,currency)}</td>
                <td>{cash(entry.realized_net,currency)}</td>
                <td>{entry.closing_status ? readable(entry.closing_status) : 'Awaiting fill'}
                  {entry.closing_deals.length ? ' · '+entry.closing_deals.join(', ') : ''}</td>
              </tr>)}</tbody>
            </table></div>
          </details>;
        })}
      </section>}
      <section className="panel" aria-labelledby="basket-positions">
        <div className="panel-head"><h2 id="basket-positions">MT5 basket positions</h2>
          {operator && <div className="button-row">
            <button className="secondary" disabled={busy || !(report.positions||[]).some(p=>selected.includes(positionKey(p)))}
              onClick={()=>{
                const rows=(report.positions||[]).filter(p=>selected.includes(positionKey(p)));
                if (window.confirm('Close '+rows.length+' selected MT5 positions?'))
                  void batch(rows.map(p=>positionPath(p)+'/positions/'+p.ticket+'/close'));
              }}>Close selected</button>
            {['DEMO','LIVE'].filter(mode=>report.accounts.some(a=>a.mode===mode)).map(mode=>
              <button className="danger-button" key={mode} disabled={busy} onClick={()=>{
                if (window.confirm('Close all Department C XAUUSD baskets on '+mode+' MT5 accounts?'))
                  void mutate('/basket-engine/close-all?mode='+mode,{confirmed:true},'POST');
              }}>Close all {mode.toLowerCase()} XAUUSD</button>)}
          </div>}
        </div>
        {report.positions?.length ? <div className="table-wrap"><table>
          <thead><tr>{['Select','Broker / Account','Ticket','Side','Lot','Entry','P/L','SL','TP','Trailing','Basket'].map(s=><th key={s}>{s}</th>)}</tr></thead>
          <tbody>{report.positions.map(p=>{
            const row=report.accounts.find(a=>a.id===p.account_id);
            const key=positionKey(p);
            return <tr key={key}>
              <td><input type="checkbox" aria-label={'Select MT5 ticket '+p.ticket} disabled={!operator}
                checked={selected.includes(key)} onChange={e=>setSelected(e.target.checked ? [...selected,key] : selected.filter(k=>k!==key))}/></td>
              <td>{row?.broker} · {row?.login} · {row?.mode}</td><td>{p.ticket}</td><td>{p.type===0?'BUY':'SELL'}</td>
              <td>{p.volume}</td><td>{p.price_open}</td><td>{cash(p.profit,row?.currency)}</td>
              <td>{p.sl}</td><td>{p.tp}</td>
              <td>{p.trailing_status}{p.requested_sl!=null && <small>{p.modification_state ? readable(p.modification_state)+' · ' : ''}{p.requested_sl}</small>}</td>
              <td>{operator && <button className="secondary" disabled={busy} onClick={()=>{
                if (window.confirm('Close this basket on '+row?.nickname+'?'))
                  void mutate(positionPath(p)+'/close',{confirmed:true},'POST');
              }}>Close basket</button>}</td>
            </tr>;
          })}</tbody>
        </table></div> : <p>No broker-confirmed open positions.</p>}
      </section>
      <section className="panel" aria-labelledby="basket-pending-limits">
        <div className="panel-head"><h2 id="basket-pending-limits">MT5 pending Limit orders</h2></div>
        {report.pending_limits?.length ? <div className="table-wrap"><table>
          <thead><tr>{['Account','Ticket','Side','Remaining lots','Limit price','SL','TP','Status','Action'].map(label=><th key={label}>{label}</th>)}</tr></thead>
          <tbody>{report.pending_limits.map(order=>{
            const cancelling = !!order.cancel_state && !['REJECTED','EXPIRED'].includes(order.cancel_state);
            return <tr key={order.account_id+':'+order.ticket}>
              <td>{accountLabel(order.account_id)} Â· {order.symbol}</td><td>{order.ticket}</td>
              <td>{order.type===2?'BUY LIMIT':'SELL LIMIT'}</td><td>{order.volume_current}</td>
              <td>{order.price_open}</td><td>{order.sl}</td><td>{order.tp}</td>
              <td>{order.cancel_state ? 'Cancel '+readable(order.cancel_state) : 'Pending at broker'}</td>
              <td>{operator && <button className="secondary" disabled={busy || cancelling} onClick={()=>{
                if (window.confirm('Cancel pending MT5 Limit order '+order.ticket+'?'))
                  void mutate('/basket-engine/accounts/'+order.account_id+'/baskets/'+order.basket_id+
                    '/limits/'+order.ticket+'/cancel',{confirmed:true},'POST');
              }}>Cancel Limit</button>}</td>
            </tr>;
          })}</tbody>
        </table></div> : <p>No broker-confirmed pending Limit orders.</p>}
      </section>
      <section className="panel" aria-labelledby="basket-monitor">
        <div className="panel-head"><h2 id="basket-monitor">Live execution monitor</h2></div>
        {!report.signals.length && <EmptyExecutionMonitor report={report}/>}
        {report.signals.map(s => {
          const entries=s.baskets.flatMap(b=>b.entries);
          return <details className="execution-result" key={s.id}>
            <summary>{s.symbol} {s.side} · {new Date(s.issued_ms).toLocaleString()} · {s.baskets.length} accounts · {entries.length} intended requests</summary>
            <p style={{overflowWrap:'anywhere'}}>Signal ID {s.id}</p>
            {s.anchor!=null && <p>Reference {s.anchor} · SL {s.stop} · TP {s.target}{s.confidence!=null ? ' · Confidence '+s.confidence : ''}</p>}
            <p>{entries.filter(e=>['PENDING','PARTIALLY_FILLED','FILLED','RECONCILED'].includes(e.state)).length} broker accepted · {entries.filter(e=>e.state==='FILLED'||e.state==='RECONCILED').length} filled · {entries.filter(e=>e.state==='PARTIALLY_FILLED').length} partially filled · {entries.filter(e=>e.state==='REJECTED').length} rejected · {entries.filter(e=>['FAILED','UNKNOWN','EXPIRED','CANCELLED'].includes(e.state)).length} failed, cancelled, or uncertain</p>
            {s.baskets.map(b=><details className="execution-result" key={b.id}>
              <summary>{accountLabel(b.account_id)} · {b.symbol} · {readable(b.state)}{b.reason ? ' · '+readable(b.reason) : ''}</summary>
              <p>Net {cash(b.net_pnl)} · Realized {cash(b.realized_pnl)}</p>
              <p>Basket {b.id}{b.execution_mode ? ' · '+b.execution_mode : ''}
                {b.executed_volume!=null ? ' · '+b.executed_volume+' lots executed' : ''}
                {b.average_entry!=null ? ' · Average entry '+b.average_entry : ''}</p>
              <ul>{b.entries.map(e=><li key={e.id}>{e.leg ? e.leg + ' · ' : ''}{readable(e.state)}{e.volume ? ' · '+e.volume+' lots intended' : ''}
                {e.deal ? ' · Deal '+e.deal : e.order ? ' · Order '+e.order : ''}{e.reason ? ' · '+readable(e.reason) : ''}
                {e.filled_volume != null ? ' · '+e.filled_volume+' lots filled' : ''}
                {e.position_id ? ' · Position '+e.position_id : ''}
                {e.price != null ? ' · Price '+e.price+' · SL '+e.stop_loss+' · TP '+e.take_profit : ''}
                {e.pending_remainder_state ? ' · Remainder '+readable(e.pending_remainder_state) : ''}
                {b.capture_profit?.entries.find(slot=>slot.id===e.id)?.closing_status === 'CLOSED' ? ' · Closure confirmed' : ''}</li>)}</ul>
            </details>)}
          </details>;
        })}
      </section>
    </>}
  </>;
}
