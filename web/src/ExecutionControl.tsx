import { useEffect, useRef, useState } from 'react';

type Row = Record<string, any>;
type Api = (path: string, options?: RequestInit) => Promise<any>;

const readable = (value: string) => value.replaceAll('_', ' ');
const key = () => crypto.randomUUID();

const connected = (status: string) => ['CONNECTED_READ_ONLY', 'LIVE_LOCKED'].includes(status);

function verificationMessage(reasons: string[], nickname: string) {
  return reasons.map(reason => {
    switch (reason) {
      case 'MT5_ALGO_TRADING_DISABLED':
        return 'MT5 ALGO TRADING DISABLED. Turn on Algo Trading in the MT5 terminal for ' + nickname + ', then select Verify execution.';
      case 'MT5_EXTERNAL_PYTHON_TRADING_DISABLED':
        return 'MT5 EXTERNAL PYTHON TRADING DISABLED. Check the external Python trading permission in the MT5 Expert Advisors options for ' + nickname + '.';
      case 'BROKER_ACCOUNT_TRADING_DISABLED':
        return 'The broker reports that trading is disabled for ' + nickname + '. Check the account’s trading permissions with the broker.';
      case 'BROKER_DISCONNECTED':
        return 'BROKER DISCONNECTED. Reconnect the MT5 terminal for ' + nickname + ', then select Connect & verify.';
      default: return readable(reason) + '.';
    }
  }).join(' ');
}

function lastPermissionMessage(result: Row, account: Row) {
  const verification = result.verification;
  const identity = verification?.identity;
  if (String(identity?.login) !== String(account.login) ||
      identity?.server !== account.server || identity?.mode !== account.mode) return '';
  const permissions = ['MT5_ALGO_TRADING_DISABLED', 'MT5_EXTERNAL_PYTHON_TRADING_DISABLED',
    'BROKER_ACCOUNT_TRADING_DISABLED', 'BROKER_EXPERT_TRADING_DISABLED'];
  const reasons = (verification.errors || []).filter((code: string) => permissions.includes(code));
  return reasons.length ? verificationMessage(reasons, account.nickname) : '';
}

export function mt5ConnectionLabel(status: string, mode?: string) {
  return status === 'LIVE_LOCKED' || (mode === 'LIVE' && status === 'CONNECTED_READ_ONLY')
    ? 'Connected' : readable(status);
}

export function mt5ConnectionIssueMessage(code?: string) {
  switch (code) {
    case 'MT5_AUTHENTICATION_FAILED':
      return 'MT5 rejected the login (error −6). Check the login ID and exact server with your broker, then use Update broker password in Brokers & Accounts.';
    case 'BROKER_CREDENTIALS_MISSING':
      return 'Saved broker password is missing. Use Update broker password to reconnect.';
    default:
      return '';
  }
}

export function mt5ExecutionLabel(state: string) {
  switch (state) {
    case 'BRIDGE_VERIFICATION_REQUIRED': return 'Broker verification required';
    case 'LIVE_AUTHORIZATION_REQUIRED': return 'Live execution available';
    case 'LIVE_EXECUTION_READY': return 'Live execution enabled';
    case 'LIVE_EXECUTION_ACTIVE': return 'Live Auto Bot active';
    default: return readable(state);
  }
}

export function ExecutionControl({ accounts, api, operator, refresh, initialAccountId = '', initialSymbol = '' }: {
  accounts: Row[], api: Api, operator: boolean, refresh: () => Promise<void>, initialAccountId?: string, initialSymbol?: string
}) {
  const [statuses, setStatuses] = useState<Record<string, Row>>({});
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [historyLoading, setHistoryLoading] = useState<Record<string, boolean>>({});
  const [confirmation, setConfirmation] = useState<{ aid: string, action: 'authorize' | 'close-all' } | null>(null);
  const [login, setLogin] = useState('');
  const [aid, setAid] = useState(initialAccountId);
  const [order, setOrder] = useState({ symbol: initialSymbol, side: 'BUY', order_type: 'MARKET',
    volume: '', price: '', stop_loss: '', take_profit: '' });
  const [modification, setModification] = useState<{ aid: string, ticket: number, sl: string, tp: string, kind?: string, price?: string } | null>(null);
  const pendingEntry = useRef<{signature: string; key: string} | null>(null);
  const historyAccounts = useRef(new Set<string>());
  const confirmationAbort = useRef<AbortController|null>(null);
  const [submittingConfirmation,setSubmittingConfirmation]=useState(false);
  useEffect(()=>()=>confirmationAbort.current?.abort(),[]);
  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      const results = await Promise.all(accounts.map(async a => {
        const query = historyAccounts.current.has(a.id) ? '' : '?summary=true';
        try {
          const row = await api(`/accounts/${a.id}/execution${query}`, {signal: controller.signal});
          return [a.id, {error: undefined, ...row}];
        }
        catch (error) { return [a.id, { state: 'STATUS_UNAVAILABLE', error: (error as Error).message, verification_fresh: false }]; }
      }));
      if (alive) {
        setStatuses(previous => Object.fromEntries(results.map(([id, row]) => [id,
          {...previous[id], ...row}])));
        timer = setTimeout(load, 3000);
      }
    };
    void load();
    return () => { alive = false; controller.abort(); clearTimeout(timer); };
  }, [accounts.map(a => a.id).join(','), api]);
  useEffect(() => { if (!aid && accounts.length) setAid(accounts[0].id); }, [accounts, aid]);
  useEffect(() => { if (initialSymbol) setOrder(o => ({ ...o, symbol: initialSymbol })); }, [initialSymbol]);
  const selected = accounts.find(a => a.id === aid);
  const selectedStatus = statuses[aid];
  const confirming = accounts.find(a => a.id === confirmation?.aid);
  const status = confirmation ? statuses[confirmation.aid] : undefined;
  async function action(account: string, name: string, body: Row = {}) {
    setBusy(account); setError(''); setNotice('');
    try {
      const response = await api(`/accounts/${account}/execution/${name}`, { method: 'POST', body: JSON.stringify(body) });
      if (response.id) historyAccounts.current.add(account);
      if (response.state) setStatuses(s => ({ ...s, [account]: { ...s[account], ...response } }));
      setNotice(response.id ? `Request ${response.id.slice(0, 8)} queued. Watch the broker result below.` :
        name === 'verify' ? response.connection_requested ? 'Starting the MT5 terminal for broker verification.' :
          'Broker verification requested. Current status will refresh shortly.' :
        name === 'reconcile' ? 'Broker reconciliation requested. Current status will refresh shortly.' :
        name === 'auto' ? `Auto trading ${body.enabled ? 'ON' : 'OFF'} for this account.` : 'Account control updated.');
      void refresh().catch(()=>setNotice(response.id?`Request ${response.id.slice(0,8)} is already queued. Monitoring refresh is delayed; check the broker result before retrying.`:name==='verify'?'Broker verification requested. Monitoring refresh is delayed.':'Account control updated. Monitoring refresh is delayed.'));
      return response;
    } catch (e) {
      const message=(e as Error).message;
      if ((name==='auto'||name==='authorize') && message.startsWith('The Windows host request timed out')) {
        setNotice('The response was delayed. Checking the saved account state…');
        try {
          const saved=await api(`/accounts/${account}/execution?summary=true`);
          setStatuses(current=>({...current,[account]:{...current[account],...saved}}));
          const applied=name==='auto' ? saved.auto_enabled===body.enabled :
            saved.authorized===true && saved.authorization_identity===body.identity_hash;
          if(applied){
            setNotice(name==='auto'?`Auto trading ${body.enabled?'ON':'OFF'} for this account.`:'Account authorization confirmed.');
            return saved;
          }
        } catch {
          // A missing readback cannot establish whether the control changed.
        }
        setNotice('');
        setError('The Windows host has not confirmed this change. Check the account’s current status before retrying.');
      } else {
        setNotice('');
        setError(message);
      }
    }
    finally { setBusy(''); }
  }
  function confirm(account: string, name: 'authorize' | 'close-all') {
    confirmationAbort.current?.abort();
    setConfirmation({ aid: account, action: name }); setLogin(''); setError('');
  }
  return <div className="execution-control">
    <section className="panel">
      <div className="panel-head"><div><h2>Account execution controls</h2><p>Authorize each verified account, then use its independent Auto Bot switch.</p></div></div>
      {error && <div role="alert" className="form-error">{error}</div>}
      {notice && <p role="status" className="execution-notice">{notice}</p>}
      {!accounts.length && <div className="empty"><h3>Add an MT5 account first</h3><p>Connect its isolated terminal to verify broker identity and execution permissions.</p></div>}
      <div className="account-list">{accounts.map(a => {
        const s = statuses[a.id] || a.execution || {};
        const v = s.verification || {};
        const currentVerification = connected(a.status) && s.state !== 'DISCONNECTED' && s.verification_fresh !== false;
        const verified = v.operational && currentVerification;
        const currentErrors = currentVerification && Array.isArray(v.errors) ? v.errors : [];
        const connectionIssue = mt5ConnectionIssueMessage(a.connection_issue);
        const permissionBlocked = s.state === 'EXECUTION_DISABLED' && currentErrors.length > 0;
        const lastPermissionIssue = currentVerification ? '' : lastPermissionMessage(s, a);
        const checkingBridge = ['STARTING_TERMINAL', 'AUTHENTICATING', 'RECONNECTING'].includes(a.status) ||
          (connected(a.status) && !v.checked_epoch && !v.operational);
        const active = s.auto_operational === true;
        const pending = s.commands?.find((c: Row) => ['QUEUED', 'VALIDATING', 'SUBMITTING'].includes(c.state));
        const latest = s.commands?.[0];
        const failed = s.commands?.find((c: Row) => c.state === 'UNKNOWN') ||
          (latest && ['REJECTED', 'ACCEPTANCE_FAILED'].includes(latest.state) ? latest : undefined);
        return <article className="account-card" key={a.id}>
          <div className="account-card-title"><div><h3>{a.nickname} <span className={'badge '+(a.mode === 'LIVE' ? 'red' : 'gold')}>{a.mode}</span></h3>
            <p>{v.identity?.broker || a.broker} · {a.server} · Account {a.login}</p></div>
            <span className={'badge '+(active ? 'blue' : 'gold')}>{mt5ExecutionLabel(s.state || 'BRIDGE_VERIFICATION_REQUIRED')}</span></div>
          <dl className="execution-facts">
            <div><dt>Market connection</dt><dd>{mt5ConnectionLabel(a.status, a.mode)}</dd></div>
            <div><dt>Execution bridge</dt><dd>{verified ? 'Verified · official MT5' : permissionBlocked ? 'Checked · execution disabled' : checkingBridge ? 'Checking automatically' : s.verification_fresh === false && v.operational ? 'Verification expired · refresh required' : 'Verification required'}</dd></div>
            <div><dt>Terminal / broker permissions</dt><dd>{currentVerification && (v.checked_epoch || v.operational || currentErrors.length) ? `${v.terminal_permission ? 'Allowed' : 'Blocked'} / ${v.broker_permission ? 'Allowed' : 'Blocked'}` : 'Awaiting verification'}</dd></div>
            <div><dt>Account authorization</dt><dd>{s.authorized ? 'Authorized for this identity' : 'Required'}</dd></div>
            <div><dt>Risk per trade</dt><dd>{a.risk?.risk_percent}%</dd></div>
            <div><dt>Positions / pending orders</dt><dd>{a.snapshot?.positions?.length || 0} / {a.snapshot?.orders?.length || 0}</dd></div>
            <div><dt>Last confirmed execution</dt><dd>{s.last_execution_utc ? new Date(s.last_execution_utc).toLocaleString() : 'None'}</dd></div>
          </dl>
          {s.auto_enabled && <div className="gate-list" aria-label={`Strategy monitoring for ${a.nickname}`}>
            <p>Auto Bot evaluates closed M5 candles and enters when a valid setup passes the account risk checks.</p>
            {Object.values(s.strategy_evaluations || {}).length ? Object.values(s.strategy_evaluations).map((e: any) => <div key={e.symbol}><span>{e.symbol} · {e.result === 'NO_SETUP' ? 'Waiting for valid setup' : readable(e.result)}<small> · {e.closed_bars} closed candles</small></span><time>{new Date(e.checked_at_utc).toLocaleString()}</time></div>) : <p>Waiting for the next strategy evaluation.</p>}
          </div>}
          {connectionIssue && <p className="form-error" role="status">{connectionIssue}</p>}
          {lastPermissionIssue && <p className="form-error" role="status">Last MT5 permission check. {lastPermissionIssue}</p>}
          {currentErrors.length > 0 && <p className={permissionBlocked?'muted':'form-error'} role="status">
            {verificationMessage(currentErrors, a.nickname)}{permissionBlocked && ' Market-data monitoring remains available; Auto Bot stays OFF.'}</p>}
          {!!s.risk_status?.reasons?.length && <p className="form-error">Risk: {s.risk_status.reasons.map(readable).join(' · ')}</p>}
          {s.error && <p role="alert" className="form-error">{s.error}</p>}
          {operator && <div className="button-row">
            <button className="secondary" disabled={!!busy} onClick={() => action(a.id, 'verify')}>
              {['CREDENTIALS_STORED','DISCONNECTED','DEGRADED'].includes(a.status)?'Connect & verify':'Verify execution'}
            </button>
            {!s.authorized && <button className="primary" disabled={!!busy || !!s.acceptance_running || s.state === 'KILL_SWITCH_ACTIVE'} onClick={() => confirm(a.id, 'authorize')}>{a.mode === 'LIVE' ? 'Enable live execution' : 'Authorize demo account'}</button>}
            <button className={'secondary '+(s.auto_enabled ? 'auto-on' : '')} role="switch" aria-checked={!!s.auto_enabled}
              aria-label={`Auto trading for ${a.nickname} ${a.login}`} disabled={!!busy || (!s.auto_enabled && (!s.authorized || !verified || s.acceptance_running || s.state === 'KILL_SWITCH_ACTIVE'))}
              onClick={() => action(a.id, 'auto', { enabled: !s.auto_enabled })}>Auto Bot {s.auto_enabled ? 'ON' : 'OFF'}</button>
            {s.authorized && <button className="quiet" disabled={!!busy} onClick={() => action(a.id, 'revoke')}>Revoke authorization</button>}
            <button className="quiet" disabled={!!busy} onClick={() => action(a.id, 'reconcile')}>Reconcile broker</button>
            <button className="danger-button" disabled={!!busy || !v.operational} onClick={() => confirm(a.id, 'close-all')}>Emergency close all</button>
          </div>}
          {pending && <p role="status">{readable(pending.state)} · {pending.action}. Await broker confirmation.</p>}
          {failed && (failed.state==='UNKNOWN'?<p className="form-error">Uncertain broker request: {readable(failed.result?.reason || failed.state)}. Reconcile the broker before retrying.</p>:<details><summary>Previous rejected request · {new Date(failed.created).toLocaleString()}</summary><p>{readable(failed.result?.reason || failed.state)}. This historical rejection remains in the request audit; it is separate from current market-data connectivity.</p></details>)}
        </article>;
      })}</div>
    </section>
    {confirmation && confirming && <section className="panel execution-confirm" role="region" aria-label="Confirm selected account action">
      <div className="panel-head"><div><h2>{confirmation.action === 'close-all' ? 'Confirm emergency close all' : `Authorize ${confirming.mode.toLowerCase()} trading`}</h2>
        <p>{confirming.nickname} · {status?.verification?.identity?.broker || confirming.broker} · {confirming.server} · {confirming.login} · {confirming.mode}</p></div></div>
      <form className="calculator" onSubmit={async e => {
        e.preventDefault();
        if (login !== String(confirming.login)) return;
        const target = confirmation;
        const controller=new AbortController();confirmationAbort.current=controller;
        setBusy(target.aid);setError('');
        try{
          let verifiedStatus:Row=status||{};
          if(target.action!=='close-all'){
            setNotice('Checking current broker identity and trading permissions…');
            const priorCheck = status?.verification?.checked_epoch;
            const requested = await api(`/accounts/${target.aid}/execution/verify`,{method:'POST',body:'{}',signal:controller.signal});
            const starting = requested.connection_requested || !connected(confirming.status);
            if (starting) setNotice('Waiting for ' + confirming.nickname + ' to connect and verify broker permissions…');
            const deadline = Date.now() + (starting ? 55000 : 12000);
            let completed = false;
            do{
              const observed:Row=await api(`/accounts/${target.aid}/execution?summary=true`,{signal:controller.signal});
              verifiedStatus=observed;
              setStatuses(s=>({...s,[target.aid]:{...s[target.aid],...observed}}));
              const checked = observed.verification?.checked_epoch;
              const recent = observed.state !== 'DISCONNECTED' && observed.verification_fresh
                && (priorCheck == null || (typeof checked === 'number' && checked > priorCheck));
              if (recent && observed.verification?.operational) {
                completed = true;
                break;
              }
              if (recent && observed.verification?.errors?.length)
                throw new Error(verificationMessage(observed.verification.errors, confirming.nickname));
              await new Promise(resolve=>setTimeout(resolve,starting ? 1000 : 350));
            }while(!controller.signal.aborted&&Date.now()<deadline);
            if(controller.signal.aborted)return;
            if (!completed) {
              const name = confirming.nickname;
              const lastIssue = lastPermissionMessage(verifiedStatus, confirming);
              throw new Error(verifiedStatus.state === 'DISCONNECTED'
                ? name + ' is still disconnected. Check its MT5 connection in Brokers & Accounts before retrying.'
                : lastIssue
                  ? 'MT5 did not return a fresh result. Last permission check. ' + lastIssue
                  : 'MT5 did not return a fresh permission result for ' + name + '. Check its terminal connection in System Health.');
            }
            const identity=verifiedStatus.verification.identity;
            if(!identity||String(identity.login)!==String(confirming.login)||identity.server!==confirming.server||identity.mode!==confirming.mode)throw new Error('Broker account identity changed. Review the selected account before confirming.');
            if(status?.identity_hash&&verifiedStatus.identity_hash!==status.identity_hash)throw new Error('Broker identity changed during verification. Reopen the confirmation to review it.');
          }
          if(controller.signal.aborted)return;
          setSubmittingConfirmation(true);
          const response=await action(target.aid,target.action,{confirmed:true,
            ...(target.action==='close-all'?{}:{identity_hash:verifiedStatus?.identity_hash})});
          if(response)setConfirmation(null);
        }catch(e){if(!controller.signal.aborted){setNotice('');setError((e as Error).message);}}
        finally{setBusy('');setSubmittingConfirmation(false);if(confirmationAbort.current===controller)confirmationAbort.current=null;}
      }}>
        <p>{confirmation.action === 'close-all' ? 'This disables Auto Bot, requests cancellation of pending orders, and closes all positions on this account. Broker confirmation may take time. Execution results show any failures.' :
          'Authorization enables manual requests for this account. Auto Bot needs its own ON switch. Every request remains subject to broker permissions and account risk checks.'}</p>
        {confirming.mode === 'LIVE' && confirmation.action === 'authorize' && status?.live_disclosure && <p className="alert danger">{status.live_disclosure}</p>}
        <label className="field"><span>Type account number {confirming.login} to confirm</span><input autoFocus required disabled={!!busy} inputMode="numeric" value={login} onChange={e => setLogin(e.target.value)} /></label>
        {confirmation.action !== 'close-all' && <p role="status">Current broker identity and trading permissions are checked automatically before confirmation.</p>}
        <div className="button-row"><button type="submit" className={confirming.mode === 'LIVE' ? 'danger-button' : 'primary'} disabled={!!busy || login !== String(confirming.login)}>Confirm for this account</button>
          <button type="button" className="secondary" disabled={submittingConfirmation} onClick={() => {confirmationAbort.current?.abort();setConfirmation(null);setNotice('');setError('');}}>Cancel</button></div>
      </form>
    </section>}
    {operator && accounts.length > 0 && <section className="panel">
      <div className="panel-head"><div><h2>Authorized order request</h2><p>Blank volume uses the risk-sized lot amount. Each request is checked against current broker specifications.</p></div></div>
      <form className="calculator" onSubmit={async e => {
        e.preventDefault();
        if (!selectedStatus?.authorized || selectedStatus.acceptance_running) return;
        // Explicit form submission is authorization for this fully specified manual request.
        const payload = { ...order, volume: order.volume || null,
          price: order.order_type === 'MARKET' ? null : order.price };
        const signature = JSON.stringify({ aid, ...payload });
        if (pendingEntry.current?.signature !== signature) pendingEntry.current = { signature, key: key() };
        const response = await action(aid, 'orders', { ...payload, idempotency_key: pendingEntry.current.key });
        if (response) pendingEntry.current = null;
      }}>
        <label className="field"><span>Trading account</span><select value={aid} onChange={e => { setAid(e.target.value); setOrder({ ...order, symbol: '' }); }}>{accounts.map(a => <option key={a.id} value={a.id}>{a.nickname} · {a.mode} · {a.login}</option>)}</select></label>
        <div className="form-grid three">
          <label className="field"><span>Broker symbol</span><select required value={order.symbol} onChange={e => setOrder({ ...order, symbol: e.target.value })}><option value="">Select symbol</option>{selected?.symbols.map((s: string) => <option key={s}>{s}</option>)}</select></label>
          <label className="field"><span>Side</span><select value={order.side} onChange={e => setOrder({ ...order, side: e.target.value })}><option>BUY</option><option>SELL</option></select></label>
          <label className="field"><span>Order type</span><select value={order.order_type} onChange={e => setOrder({ ...order, order_type: e.target.value })}><option>MARKET</option><option>LIMIT</option><option>STOP</option></select></label>
          {(['volume', ...(order.order_type !== 'MARKET' ? ['price'] : []), 'stop_loss', 'take_profit'] as (keyof typeof order)[]).map(field => <label className="field" key={field}><span>{readable(field)}</span><input type="number" min="0" step="any" required={field !== 'volume'} value={order[field]} onChange={e => setOrder({ ...order, [field]: e.target.value })} /></label>)}
        </div>
        <p>Selected account: <strong>{selected?.mode} · {selected?.login} · {selected?.server}</strong></p>
        <button className={selected?.mode === 'LIVE' ? 'danger-button' : 'primary'} disabled={!!busy || !selectedStatus?.authorized || selectedStatus.acceptance_running || !selectedStatus?.verification?.operational || selectedStatus?.verification_fresh === false}>Submit {selected?.mode.toLowerCase()} order request</button>
      </form>
    </section>}
    <section className="panel"><div className="panel-head"><div><h2>Broker positions and pending orders</h2><p>Manage current broker tickets for each account. Closing remains available while Auto Bot is OFF.</p></div></div>
      <div className="account-list">{accounts.map(a => <div key={a.id}>
        {(a.snapshot?.positions || []).map((p: Row) => <div className="execution-ticket" key={p.ticket}><span><strong>{a.nickname} · {p.symbol} · #{p.ticket}</strong><small>{p.type === 0 ? 'BUY' : 'SELL'} {p.volume} lots · SL {p.sl} / TP {p.tp}</small></span>{operator && <div className="button-row">
          <button className="secondary" disabled={!!busy} onClick={() => setModification({ aid: a.id, ticket: p.ticket, sl: String(p.sl), tp: String(p.tp) })}>Modify SL / TP</button>
          <button className="danger-button" disabled={!!busy} onClick={() => { if (window.confirm(`Close position ${p.ticket} on ${a.mode} account ${a.login}?`)) void action(a.id, 'close', { ticket: p.ticket, confirmed: true, idempotency_key: key() }); }}>Close position</button></div>}</div>)}
        {(a.snapshot?.orders || []).map((o: Row) => <div className="execution-ticket" key={o.ticket}><span><strong>{a.nickname} · {o.symbol} · Pending #{o.ticket}</strong><small>{o.volume_current} lots at {o.price_open}</small></span>{operator && <button className="secondary" disabled={!!busy} onClick={()=>setModification({aid:a.id,ticket:o.ticket,sl:String(o.sl||""),tp:String(o.tp||""),price:String(o.price_open),kind:"order"})}>Modify pending order</button>}{operator && <button className="secondary" disabled={!!busy} onClick={() => { if (window.confirm(`Cancel pending order ${o.ticket} on ${a.mode} account ${a.login}?`)) void action(a.id, 'cancel', { ticket: o.ticket, confirmed: true, idempotency_key: key() }); }}>Cancel pending order</button>}</div>)}
      </div>)}</div>
      {modification && <form className="calculator" onSubmit={async e => { e.preventDefault(); await action(modification.aid, modification.kind==='order'?'modify-order':'modify', { ticket: modification.ticket, stop_loss: modification.sl, take_profit: modification.tp, ...(modification.kind==='order'?{price:modification.price}:{}), idempotency_key: key() }); setModification(null); }}>
        <p>Modify {modification.kind==="order"?"pending order":"position"} #{modification.ticket}</p>{modification.kind==="order"&&<label className="field"><span>Pending entry price</span><input type="number" min="0" step="any" required value={modification.price} onChange={e=>setModification({...modification,price:e.target.value})}/></label>}<div className="form-grid"><label className="field"><span>Stop loss</span><input type="number" min="0" step="any" required value={modification.sl} onChange={e => setModification({ ...modification, sl: e.target.value })} /></label><label className="field"><span>Take profit</span><input type="number" min="0" step="any" required value={modification.tp} onChange={e => setModification({ ...modification, tp: e.target.value })} /></label></div><div className="button-row"><button className="primary" disabled={!!busy}>Submit modification</button><button type="button" className="secondary" onClick={() => setModification(null)}>Cancel</button></div>
      </form>}
    </section>
    <section className="panel"><div className="panel-head"><div><h2>Execution results and audit</h2><p>FILLED requires a broker history deal. PENDING is an order awaiting execution. UNKNOWN requires reconciliation.</p></div></div>
      <div className="account-list">{accounts.map(a => <div key={a.id}><h3>{a.nickname} · {a.mode} · {a.login}</h3>
        <button className="secondary" disabled={historyLoading[a.id]} onClick={async()=>{
          setHistoryLoading(s=>({...s,[a.id]:true}));
          try{
            const result=await api(`/accounts/${a.id}/execution`);
            historyAccounts.current.add(a.id);
            setStatuses(s=>({...s,[a.id]:{...s[a.id],error:undefined,...result}}));
          }
          catch(e){setError((e as Error).message);}
          finally{setHistoryLoading(s=>({...s,[a.id]:false}));}
        }}>{historyLoading[a.id]?'Loading execution history…':'Load execution history'}</button>
        <p>Audit chain: {statuses[a.id]?.audit_check_status === 'CHECKING' ? 'Checking in background' : statuses[a.id]?.audit_chain_valid === false ? 'Verification failed' : statuses[a.id]?.audit_chain_valid ? 'Verified' : 'Awaiting verification'}</p>
        {statuses[a.id]?.commands?.length ? statuses[a.id].commands.slice(0, 15).map((c: Row) => <details className="execution-result" key={c.id}><summary><span className="badge">{readable(c.state)}</span> {c.action} · {c.payload?.symbol || c.payload?.ticket || ''} · {new Date(c.created).toLocaleString()}</summary><pre className="data-preview">{JSON.stringify(c.result, null, 2)}</pre></details>) : <p className="muted">{statuses[a.id]?.commands?'No execution requests for this account.':'Load history to inspect broker results and audit records.'}</p>}
      </div>)}</div>
    </section>
  </div>;
}
