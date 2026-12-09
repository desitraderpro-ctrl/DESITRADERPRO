import {useCallback, useEffect, useId, useRef, useState, type FormEvent} from 'react';
import {Bot, Wallet} from 'lucide-react';
import {
  FUTURES_ROOT, futuresConfirmation, type FuturesAccount, type FuturesExecutionState, type FuturesStatus,
} from './FuturesBasketDashboard';

type Api = (path: string, options?: RequestInit) => Promise<any>;
type Action = 'start' | 'stop' | 'verify';

const numberFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 4});

function usdt(value?: string | null) {
  if (value == null || value.trim() === '' || !Number.isFinite(Number(value))) return '—';
  return numberFormat.format(Number(value)) + ' USDT';
}

function checkedPermission(account: FuturesAccount) {
  const flags = account.permissions;
  if (!flags || account.stale) return 'Unverified';
  const required = [flags.key_trade, flags.account_trade, flags.withdrawals_disabled, flags.ip_restricted];
  if (required.every(value => value === true)) return 'Verified';
  return required.includes(false) ? 'Action required' : 'Unverified';
}

function StartFuturesDialog({account, busy, error, close, start}: {
  account: FuturesAccount; busy: boolean; error: string; close: () => void; start: (value: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const label = useId();
  const [value, setValue] = useState('');
  const confirmationText = futuresConfirmation;
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!busy && value === confirmationText) start(value);
  }
  const contracts = [account.risk.btc_enabled ? 'BTCUSDT' : '', account.risk.gold_enabled ? 'XAUUSDT' : '']
    .filter(Boolean).join(', ');
  return <dialog ref={dialog} className="modal" aria-labelledby={label} onCancel={event => {
    event.preventDefault();
    if (!busy) close();
  }}>
    <form onSubmit={submit}>
      <div className="modal-head"><h2 id={label}>Start Binance Futures Auto Bot?</h2></div>
      <p className="modal-copy">{account.name} can place real-money orders for {contracts} using its saved risk limits.</p>
      <label className="field">Type {confirmationText} to authorize live entries
        <input type="text" autoFocus autoComplete="off" value={value} disabled={busy}
          onChange={event => setValue(event.target.value)}/>
      </label>
      {error && <p role="alert" className="form-error">{error}</p>}
      <div className="modal-actions">
        <button type="button" className="secondary" disabled={busy} onClick={close}>Cancel</button>
        <button className="primary" disabled={busy || value !== confirmationText}>
          {busy ? 'Verifying with Binance…' : 'Start Auto Trading'}
        </button>
      </div>
    </form>
  </dialog>;
}

export function FuturesAccountControls({api, view, openExecution, openSettings}: {
  api: Api; view: 'overview' | 'execution';
  openExecution: () => void; openSettings: (accountId: string) => void;
}) {
  const [status, setStatus] = useState<FuturesStatus>();
  const [selected, setSelected] = useState('');
  const [confirmId, setConfirmId] = useState('');
  const [busy, setBusy] = useState('');
  const [loadError, setLoadError] = useState('');
  const [feedback, setFeedback] = useState<{id: string; text: string; error: boolean}>();
  const request = useRef(0);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const current = ++request.current;
    try {
      const response = await api(FUTURES_ROOT, {signal}) as FuturesStatus;
      if (!signal?.aborted && current === request.current) {
        setStatus(response);
        setLoadError('');
      }
    } catch (error) {
      if (!signal?.aborted && current === request.current) setLoadError((error as Error).message);
    }
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      await refresh(controller.signal);
      if (!controller.signal.aborted) timer = setTimeout(poll, 3000);
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [refresh]);

  const accounts = Array.isArray(status?.accounts) ? status.accounts : [];
  const account = accounts.find(row => row.id === selected) ?? accounts[0];
  const confirmationAccount = accounts.find(row => row.id === confirmId);
  const execution = status?.execution;
  const title = view === 'overview' ? 'Binance Futures' : 'Binance Futures account execution controls';

  async function act(account: FuturesAccount, action: Action, confirmation?: string) {
    if (busy) return;
    setBusy(account.id);
    setFeedback(undefined);
    try {
      const result = await api(FUTURES_ROOT + '/accounts/' + encodeURIComponent(account.id) + '/execution/' + action,
        action === 'verify' ? undefined : {method: 'POST', body: confirmation && JSON.stringify({confirmation})});
      if (action === 'verify') {
        setFeedback({id: account.id, text: 'Execution checks passed at ' +
          new Date(result.verified_at).toLocaleTimeString() + '.', error: false});
      } else {
        ++request.current;
        setStatus(current => current && {...current, execution: result as FuturesExecutionState});
        setConfirmId('');
        setFeedback({id: account.id, text: action === 'start' ? 'Auto Bot is on.' : 'New entries stopped.', error: false});
        void refresh();
      }
    } catch (error) {
      setFeedback({id: account.id, text: (error as Error).message, error: true});
      void refresh();
    } finally {
      setBusy('');
    }
  }

  function accountState(row: FuturesAccount) {
    const armed = execution?.enabled_accounts.includes(row.id) ?? false;
    const latest = execution?.baskets.find(basket => basket.account_id === row.id);
    const outstanding = execution?.baskets.some(basket =>
      basket.account_id === row.id && !['CLOSED', 'NO_FILL'].includes(basket.state)
    );
    const blocker = !execution?.available ? 'Windows execution worker unavailable.'
      : execution.global_stop ? 'Workspace emergency stop is active.'
      : outstanding ? 'A tracked Futures basket must finish reconciling.'
      : row.stale || row.enabled === false || loadError ? 'Refresh the Binance connection.'
      : !row.risk.selected || !(row.risk.btc_enabled || row.risk.gold_enabled)
        ? 'Save this account and its contracts in Basket settings.'
        : checkedPermission(row) === 'Action required' ? 'Review the Binance account and API key permissions.' : row.funding_issue ?? '';
    const message = feedback?.id === row.id && confirmId !== row.id ? feedback : undefined;
    return {armed, blocker, latest, message};
  }

  function switchControl(row: FuturesAccount) {
    const {armed, blocker} = accountState(row);
    return <button type="button" role="switch" aria-checked={armed} aria-label={'Binance Auto Bot for ' + row.name}
      className={'toggle binance-bot-switch' + (armed ? ' on' : '')} disabled={!!busy || (!armed && !!blocker)}
      onClick={() => {
        setFeedback(undefined);
        if (armed) void act(row, 'stop');
        else setConfirmId(row.id);
      }}><span/></button>;
  }

  function accountFeedback(row: FuturesAccount) {
    const {armed, blocker, message} = accountState(row);
    return <>
      {execution?.messages[row.id] && <p className="form-error" role="status">{execution.messages[row.id]}</p>}
      {blocker && !armed && <p className="muted">{blocker}</p>}
      {armed && row.funding_issue && <p className="muted">{row.funding_issue}</p>}
      {message && <p className={message.error ? 'form-error' : 'muted'}
        role={message.error ? 'alert' : 'status'}>{message.text}</p>}
    </>;
  }

  if (view === 'overview' && !account) return null;
  const balance = account?.balances?.find(row => row.asset === 'USDT');
  const armed = account ? accountState(account).armed : false;
  return <section className="binance-execution-section" aria-label={title}>
    <div className="panel-head"><div><h2>{title}</h2></div></div>
    {loadError && <p role="alert" className="form-error">{loadError}</p>}
    {view === 'overview' && account && <div className="overview-grid">
      <section className="balance-panel" aria-label="Binance Futures account balance">
        <div className="balance-top"><span><Wallet aria-hidden="true" size={18}/> BINANCE FUTURES BALANCE</span>
          <span className={'badge '+(account.environment==='DEMO'?'':'red')}>{account.environment??'LIVE'}</span></div>
        <select className="account-picker" aria-label="Binance account for balance" value={account.id}
          onChange={event => setSelected(event.target.value)}>
          {accounts.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select>
        <div className="balance-value binance-balance-value">{usdt(balance?.wallet)}</div>
        <div className="balance-caption"><span className="tiny-dot"/>
          {account.synced_at ? (account.stale ? 'Stale snapshot · ' : 'Binance snapshot · ') +
            new Date(account.synced_at).toLocaleString() : 'Waiting for a Binance balance snapshot'}
        </div>
        <div className="balance-stats">
          <div><span>Equity</span><strong>{usdt(balance?.equity)}</strong></div>
          <div><span>Free margin</span><strong>{usdt(balance?.available)}</strong></div>
          <div><span>Floating P/L</span><strong className={Number(balance?.unrealized) < 0 ? 'negative' : 'positive'}>
            {usdt(balance?.unrealized)}
          </strong></div>
        </div>
      </section>
      <section className="panel control-panel" aria-label="Binance Futures execution control">
        <div className="panel-head"><div><h2>Execution control</h2></div></div>
        <div className="bot-control">
          <div className="bot-symbol"><Bot size={24} aria-hidden="true"/></div>
          <div><h3>Auto Bot <span className="badge gold">USDⓈ-M</span></h3><p>{armed ? 'ON' : 'OFF'}</p></div>
          {switchControl(account)}
        </div>
        <div className="gate-list">
          <div><span>Auto Bot authorization</span><span className="badge">{armed ? 'AUTHORIZED' : 'REQUIRED'}</span></div>
          <div><span>Risk per basket</span><strong>{account.risk.risk_percent}%</strong></div>
        </div>
        {accountFeedback(account)}
        <button className="primary full" onClick={openExecution}>Open Binance execution controls</button>
      </section>
    </div>}

    {view === 'execution' && <section className="panel">
      {!status && !loadError && <p role="status">Loading Binance Futures accounts…</p>}
      {status && !accounts.length && <p className="muted">Connect a Binance USDⓈ-M account in Brokers &amp; Accounts.</p>}
      <div className="account-list">{accounts.map(row => {
        const {armed, latest} = accountState(row);
        const facts = [
          ['Market connection', row.stale ? row.status.replaceAll('_', ' ') + ' · stale' : row.status.replaceAll('_', ' ')],
          ['Exchange trading permissions', checkedPermission(row)],
          ['Auto Bot authorization', armed ? 'Authorized' : 'Required'],
          ['Risk per basket', row.risk.risk_percent + '%'],
          ['Positions / open orders', (row.position_count ?? '—') + ' / ' + (row.order_count ?? '—')],
          ['Latest basket', latest?.state.replaceAll('_', ' ') ?? 'No recorded basket'],
        ];
        return <article className="account-card" key={row.id} aria-label={'Binance Futures account ' + row.name}>
          <div className="account-card-title"><div>
            <h3>{row.name} <span className={'badge '+(row.environment==='DEMO'?'':'red')}>{row.environment??'LIVE'}</span></h3>
            <p>Binance USDⓈ-M{row.identity_mask && ' · Account ' + row.identity_mask}</p>
          </div></div>
          <dl className="execution-facts">
            {facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
          </dl>
          {accountFeedback(row)}
          <div className="button-row binance-execution-actions">
            <button className="secondary" disabled={!!busy || armed || !execution?.available}
              onClick={() => void act(row, 'verify')}>{busy === row.id ? 'Checking…' : 'Verify execution'}</button>
            <div className="bot-control"><span>Auto Bot {armed ? 'ON' : 'OFF'}</span>{switchControl(row)}</div>
            <button className="secondary" onClick={() => openSettings(row.id)}>Basket settings &amp; reconciliation</button>
          </div>
        </article>;
      })}</div>
    </section>}
    {confirmationAccount && <StartFuturesDialog account={confirmationAccount} busy={busy === confirmId}
      error={feedback?.id === confirmId && feedback.error ? feedback.text : ''}
      close={() => {setConfirmId('');setFeedback(undefined);}}
      start={value => void act(confirmationAccount, 'start', value)}/>}
  </section>;
}

