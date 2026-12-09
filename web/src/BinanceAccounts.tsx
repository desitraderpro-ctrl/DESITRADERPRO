import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { BinanceSpotOrders } from './BinanceSpotOrders';

type Product = 'SPOT' | 'USDM' | 'COINM';
type Environment = 'DEMO' | 'LIVE';
type Amount = string | null;
type Balance = {asset: string; wallet: Amount; available: Amount; equity: Amount; unrealized: Amount; locked?: Amount};
type Measure = 'wallet' | 'available' | 'equity' | 'unrealized';
type Permissions = {account_trade: boolean | null; key_trade: boolean | null; withdrawals_disabled: boolean | null; ip_restricted: boolean | null};
type Account = {
  id: string; name: string; environment: Environment; product: Product; enabled: boolean;
  status: string; stale: boolean; error: string | null; identity_mask: string | null; key_mask: string;
  balances: Balance[] | null; permissions: Permissions | null; position_count: number | null;
  order_count: number | null; synced_at: string | null; next_sync_at: string | null;
};
type Position = {symbol: string; side: string; quantity: string; entry_price: Amount; unrealized: Amount};
type Order = {id: string; symbol: string; side: string; type: string; status: string; quantity: Amount; filled: Amount; price: Amount; conditional: boolean};
type Details = Account & {positions: Position[] | null; orders: Order[] | null};
type Total = {environment: Environment; product: Product; asset: string; measure: Measure; value: string};
type AccountList = {
  capacity: number; accounts: Account[];
  summary: {current: number; configured: number; positions: number; orders: number; totals: Total[]};
};
type Api = (path: string, options?: RequestInit) => Promise<unknown>;
type Dialog = {kind: 'add'} | {kind: 'edit' | 'rotate' | 'remove' | 'details'; account: Account};

const PATH = '/binance/accounts';
const PAGE_SIZE = 10;
const PRODUCTS: Record<Product, string> = {SPOT: 'Spot', USDM: 'USDⓈ-M Futures', COINM: 'COIN-M Futures'};
const ENVIRONMENTS: Record<Environment, string> = {DEMO: 'Testnet / Demo', LIVE: 'Production'};
const STATUSES: Record<string, string> = {
  CONNECTED: 'Connected', SYNC_PENDING: 'Sync pending', DISCONNECTED: 'Disconnected',
  SYNC_ERROR: 'Sync interrupted', CREDENTIALS_REQUIRED: 'Credentials required',
};
const MEASURES: Record<Measure, string> = {
  wallet: 'Wallet', available: 'Available', equity: 'Margin equity', unrealized: 'Unrealized PnL',
};

function amount(value: Amount | undefined) {
  if (value == null) return '—';
  return value.includes('.') ? value.replace(/0+$/, '').replace(/\.$/, '') : value;
}

function dateTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : '—';
}

function balances(account: Account, measure: Measure) {
  const values = account.balances?.filter(row => row[measure] !== null) ?? [];
  return values.length
    ? values.slice(0, 2).map(row => amount(row[measure]) + ' ' + row.asset).join(' · ')
      + (values.length > 2 ? ' +' + (values.length - 2) : '')
    : '—';
}

function permission(value: boolean | null) {
  return value === null ? 'Unavailable' : value ? 'Yes' : 'No';
}

function Modal({title, close, children}: {title: string; close: () => void; children: ReactNode}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return <dialog ref={dialog} className="modal" aria-label={title} onCancel={event => {
    event.preventDefault();
    close();
  }}>
    <div className="modal-head"><h2>{title}</h2><button className="icon-button" type="button" aria-label="Close dialog" onClick={close}>×</button></div>
    {children}
  </dialog>;
}

function DetailsView({account}: {account: Details}) {
  const permissions = account.permissions;
  return <>
    <p className="muted">{PRODUCTS[account.product]} · {ENVIRONMENTS[account.environment]} · Last sync {dateTime(account.synced_at)}</p>
    {account.stale && <p className="alert info">Current data is unavailable. Any amounts shown are from the last successful synchronization.</p>}
    {account.error && <p className="alert danger" role="alert">{account.error}</p>}
    {permissions && <dl>
      <dt>Account reports trading allowed</dt><dd>{permission(permissions.account_trade)}</dd>
      <dt>Key trading permission reported by Binance</dt><dd>{permission(permissions.key_trade)}</dd>
      <dt>Key withdrawals disabled</dt><dd>{permission(permissions.withdrawals_disabled)}</dd>
      <dt>Key IP restriction</dt><dd>{permission(permissions.ip_restricted)}</dd>
    </dl>}
    <h3>Balances by asset</h3>
    {account.balances?.length ? <div className="table-wrap"><table>
      <thead><tr><th>Asset</th><th>Wallet</th><th>Available</th><th>Locked</th><th>Margin equity</th><th>Unrealized PnL</th></tr></thead>
      <tbody>{account.balances.map(row => <tr key={row.asset}>
        <td>{row.asset}</td><td>{amount(row.wallet)}</td><td>{amount(row.available)}</td>
        <td>{amount(row.locked)}</td><td>{amount(row.equity)}</td><td>{amount(row.unrealized)}</td>
      </tr>)}</tbody>
    </table></div> : <p className="muted">{account.balances ? 'No non-zero balances reported.' : 'Balance data unavailable.'}</p>}
    {account.product !== 'SPOT' && <>
      <h3>Open futures positions</h3>
      {account.positions?.length ? <div className="table-wrap"><table>
        <thead><tr><th>Symbol</th><th>Position side</th><th>Quantity</th><th>Entry price</th></tr></thead>
        <tbody>{account.positions.map(row => <tr key={row.symbol + row.side}>
          <td>{row.symbol}</td><td>{row.side}</td><td>{row.quantity}</td><td>{amount(row.entry_price)}</td>
        </tr>)}</tbody>
      </table></div> : <p className="muted">{account.positions ? 'No open positions reported.' : 'Position data unavailable.'}</p>}
    </>}
    <h3>Active orders</h3>
    {account.orders?.length ? <div className="table-wrap"><table>
      <thead><tr><th>Symbol</th><th>Side</th><th>Type</th><th>Status</th><th>Quantity</th><th>Filled</th><th>Price</th></tr></thead>
      <tbody>{account.orders.map(row => <tr key={[row.symbol, row.conditional, row.id].join('-')}>
        <td>{row.symbol}</td><td>{row.side}</td><td>{row.type}</td><td>{row.status}</td>
        <td>{amount(row.quantity)}</td><td>{amount(row.filled)}</td><td>{amount(row.price)}</td>
      </tr>)}</tbody>
    </table></div> : <p className="muted">{account.orders ? 'No active orders reported.' : 'Order data unavailable.'}</p>}
    <p className="muted">Next scheduled sync {dateTime(account.next_sync_at)}</p>
  </>;
}

export function BinanceAccounts({api, operator, usdmOnly=false}: {api: Api; operator: boolean; usdmOnly?: boolean}) {
  const [model, setModel] = useState<AccountList | null>(null);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [details, setDetails] = useState<Details | null>(null);
  const [error, setError] = useState('');
  const [dialogError, setDialogError] = useState('');
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState('');
  const [environment, setEnvironment] = useState('all');
  const [product, setProduct] = useState('all');
  const [status, setStatus] = useState('all');
  const [sort, setSort] = useState('name');
  const [page, setPage] = useState(0);
  const latest = useRef(0);

  const load = useCallback(async (signal?: AbortSignal) => {
    const request = ++latest.current;
    try {
      const next = await api(PATH, {signal}) as AccountList;
      if (request === latest.current && !signal?.aborted) setModel(next);
    } catch (err) {
      if (request === latest.current && !signal?.aborted) setError((err as Error).message);
    }
  }, [api]);

  useEffect(() => {
    if (!operator) return;
    let controller: AbortController | null = null;
    const update = () => {
      controller?.abort();
      controller = new AbortController();
      void load(controller.signal);
    };
    update();
    const timer = setInterval(update, 5000);
    return () => {
      controller?.abort();
      clearInterval(timer);
    };
  }, [load, operator]);

  useEffect(() => {
    if (dialog?.kind !== 'details') return;
    const controller = new AbortController();
    let pending = false;
    const update = async () => {
      if (pending) return;
      pending = true;
      try {
        const snapshot = await api(PATH + '/' + dialog.account.id, {signal: controller.signal}) as Details;
        if (!controller.signal.aborted) {
          setDetails(snapshot);
          setDialogError('');
        }
      } catch (err) {
        if (!controller.signal.aborted) setDialogError((err as Error).message);
      } finally {
        pending = false;
      }
    };
    void update();
    const timer = setInterval(update, 5000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [api, dialog]);

  function open(next: Dialog) {
    setDialogError('');
    setDetails(null);
    setDialog(next);
  }

  async function action(path: string, method: string, body?: object, inDialog = false) {
    setBusy(true);
    const reportError = inDialog ? setDialogError : setError;
    reportError('');
    try {
      await api(path, {method, body: body ? JSON.stringify(body) : undefined});
      if (inDialog) setDialog(null);
      await load();
    } catch (err) {
      reportError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!dialog) return;
    const form = new FormData(event.currentTarget);
    const credentials = {api_key: form.get('api_key'), api_secret: form.get('api_secret')};
    if (dialog.kind === 'add') {
      void action(PATH, 'POST', {...credentials, name: form.get('name'),
        environment: 'LIVE', product: usdmOnly?'USDM':form.get('product')}, true);
    } else if (dialog.kind === 'rotate') {
      void action(PATH + '/' + dialog.account.id + '/credentials', 'PUT', credentials, true);
    } else if (dialog.kind === 'edit') {
      void action(PATH + '/' + dialog.account.id, 'PATCH', {name: form.get('name')}, true);
    }
  }

  if (!operator) return <section className="panel"><h2>Binance Account Center</h2><p>Access Binance accounts from the Windows operator console.</p></section>;

  const visible = model?.accounts.filter(account=>!usdmOnly || account.product==='USDM') ?? [];
  const filtered = visible.filter(account => {
    const match = (account.name + ' ' + (account.identity_mask ?? '')).toLowerCase().includes(query.trim().toLowerCase());
    return match && (environment === 'all' || account.environment === environment)
      && (product === 'all' || account.product === product) && (status === 'all' || account.status === status);
  }).sort((left, right) => sort === 'sync'
    ? (right.synced_at ?? '').localeCompare(left.synced_at ?? '') || left.name.localeCompare(right.name)
    : left.name.localeCompare(right.name));
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const currentPage = Math.min(page, pageCount - 1);
  const displayed = filtered.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);
  const current = visible.filter(account=>!account.stale);
  const summary = usdmOnly && model ? {
    configured: visible.length, current: current.length,
    positions: current.reduce((count,account)=>count+(account.position_count??0),0),
    orders: current.reduce((count,account)=>count+(account.order_count??0),0),
    totals: model.summary.totals.filter(row=>row.product==='USDM'),
  } : model?.summary;
  const formDialog = dialog?.kind === 'add' || dialog?.kind === 'edit' || dialog?.kind === 'rotate';
  return <section className="panel">
    <div className="panel-head">
      <div><h2>Binance Account Center</h2><p>{usdmOnly?'Live USDⓈ-M accounts and exchange snapshots.':'Production account monitoring and live Spot limit orders.'}</p></div>
      <button className="primary" type="button" disabled={busy || model?.accounts.length === model?.capacity}
        onClick={() => open({kind: 'add'})}>Add Binance account</button>
    </div>
    {error && <div className="alert danger" role="alert">{error}<button className="quiet" onClick={() => setError('')}>Dismiss</button></div>}
    {summary && <>
      <div className="metric-grid">
        <div className="metric"><span>Configured</span><strong>{summary.configured} / {model?.capacity}</strong></div>
        <div className="metric"><span>Current snapshots</span><strong>{summary.current}</strong></div>
        <div className="metric"><span>Open futures positions</span><strong>{summary.positions}</strong></div>
        <div className="metric"><span>Active orders</span><strong>{summary.orders}</strong></div>
      </div>
      {summary.totals.length > 0 && <details>
        <summary>Totals by environment, product and asset</summary>
        <div className="table-wrap"><table>
          <thead><tr><th>Environment</th><th>Product</th><th>Asset</th><th>Measure</th><th>Amount</th></tr></thead>
          <tbody>{summary.totals.map(row => <tr key={[row.environment, row.product, row.asset, row.measure].join('-')}>
            <td>{ENVIRONMENTS[row.environment]}</td><td>{PRODUCTS[row.product]}</td><td>{row.asset}</td>
            <td>{MEASURES[row.measure]}</td><td>{amount(row.value)}</td>
          </tr>)}</tbody>
        </table></div>
      </details>}
      <div className="button-row">
        <label className="field">Search accounts<input type="search" value={query} onChange={e => {setQuery(e.target.value); setPage(0);}}/></label>
        <label className="field">Environment<select value={environment} onChange={e => {setEnvironment(e.target.value); setPage(0);}}>
          <option value="all">All environments</option><option value="LIVE">Production</option>
        </select></label>
        {!usdmOnly&&<label className="field">Product<select value={product} onChange={e => {setProduct(e.target.value); setPage(0);}}>
          <option value="all">All products</option>{Object.entries(PRODUCTS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>}
        <label className="field">Connection status<select value={status} onChange={e => {setStatus(e.target.value); setPage(0);}}>
          <option value="all">All statuses</option>{Object.entries(STATUSES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label className="field">Sort by<select value={sort} onChange={e => {setSort(e.target.value); setPage(0);}}>
          <option value="name">Name</option><option value="sync">Last sync</option>
        </select></label>
      </div>
      {displayed.length > 0 ? <div className="table-wrap"><table aria-label="Binance accounts">
        <thead><tr>
          <th>Account name</th><th>Account ID</th><th>Connection</th><th>Trading</th><th>Product</th><th>Available</th>
          <th>Margin equity</th><th>Positions</th><th>Unrealized PnL</th><th>Last sync</th><th>Actions</th>
        </tr></thead>
        <tbody>{displayed.map(account => {
          const accountPath = PATH + '/' + account.id;
          return <tr key={account.id}>
            <td><strong>{account.name}</strong><div className="muted">{ENVIRONMENTS[account.environment]}</div></td>
            <td>{account.identity_mask ?? 'Unavailable'}<div className="muted">Key {account.key_mask}</div></td>
            <td><span className={'badge ' + (account.stale ? 'amber' : 'green')}>{STATUSES[account.status]}</span>
              {account.stale && account.synced_at && <div className="muted">Last known data</div>}
              {account.error && <div className="muted">{account.error}</div>}
            </td>
            <td>{account.environment === 'LIVE' && account.product === 'SPOT' ? 'Live Spot controls' : 'Read only'}</td><td>{PRODUCTS[account.product]}</td><td>{balances(account, 'available')}</td>
            <td>{balances(account, 'equity')}</td><td>{account.position_count ?? '—'}</td>
            <td>{balances(account, 'unrealized')}</td><td>{dateTime(account.synced_at)}</td>
            <td><div className="button-row">
              <button className="quiet" onClick={() => open({kind: 'details', account})}>View details</button>
              <button className="quiet" disabled={busy} onClick={() => void action(accountPath + (account.enabled ? '/disconnect' : '/connect'), 'POST')}>{account.enabled ? 'Disconnect' : 'Connect'}</button>
              {account.enabled && account.status === 'CONNECTED' && <button className="quiet" disabled={busy} onClick={() => void action(accountPath + '/refresh', 'POST')}>Refresh</button>}
              <button className="quiet" disabled={busy} onClick={() => open({kind: 'edit', account})}>Rename</button>
              <button className="quiet" disabled={busy} onClick={() => open({kind: 'rotate', account})}>Rotate keys</button>
              <button className="quiet" disabled={busy} onClick={() => open({kind: 'remove', account})}>Remove</button>
            </div></td>
          </tr>;
        })}</tbody>
      </table></div> : <p className="muted">{summary.configured ? 'No accounts match these filters.' : 'Add an account to synchronize Binance data.'}</p>}
      {pageCount > 1 && <div className="button-row" aria-label="Account pages">
        <button className="secondary" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>Previous</button>
        <span>Page {currentPage + 1} of {pageCount}</span>
        <button className="secondary" disabled={currentPage + 1 === pageCount} onClick={() => setPage(currentPage + 1)}>Next</button>
      </div>}
    </>}
    {!model && !error && <p className="muted" role="status">Loading accounts…</p>}
    {formDialog && dialog && <Modal title={dialog.kind === 'add' ? 'Add Binance account' : dialog.kind === 'edit' ? 'Rename Binance account' : 'Rotate Binance API credentials'} close={() => {if (!busy) setDialog(null);}}>
      <form onSubmit={submit}>
        {dialog.kind !== 'rotate' && <label className="field">Display name<input name="name" defaultValue={dialog.kind === 'edit' ? dialog.account.name : ''} maxLength={80} required/></label>}
        {dialog.kind === 'add' && <div className="form-grid">
          <p className="muted">Environment · Binance production</p>
          {usdmOnly?<p className="muted">USDⓈ-M Futures</p>:<label className="field">Trading product<select name="product" defaultValue="SPOT">
            {Object.entries(PRODUCTS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>}
        </div>}
        {dialog.kind !== 'edit' && <>
          <p className="muted">Use a Binance-generated HMAC key for this environment and product. Disable withdrawals before saving.</p>
          <label className="field">API Key<input type="password" name="api_key" autoComplete="off" minLength={16} maxLength={256} pattern="[A-Za-z0-9]+" required/></label>
          <label className="field">Secret Key<input type="password" name="api_secret" autoComplete="off" minLength={16} maxLength={256} pattern="[A-Za-z0-9]+" required/></label>
        </>}
        {dialogError && <div className="form-error" role="alert">{dialogError}</div>}
        <div className="modal-actions"><button type="button" className="secondary" disabled={busy} onClick={() => setDialog(null)}>Cancel</button>
          <button className="primary" disabled={busy}>{busy ? 'Working…' : dialog.kind === 'edit' ? 'Save name' : 'Verify and save'}</button>
        </div>
      </form>
    </Modal>}
    {dialog?.kind === 'details' && <Modal title={dialog.account.name} close={() => setDialog(null)}>
      {dialogError && <div className="form-error" role="alert">{dialogError}</div>}
      {details ? <><DetailsView account={details}/>{details.product === 'SPOT' && details.environment === 'LIVE' &&
        <BinanceSpotOrders api={api} accountId={details.id} connected={details.enabled}/>}</> : !dialogError && <p role="status">Loading exchange snapshot…</p>}
    </Modal>}
    {dialog?.kind === 'remove' && <Modal title="Remove Binance account?" close={() => {if (!busy) setDialog(null);}}>
      <p>Remove {dialog.account.name} and its saved API credentials from this workspace.</p>
      {dialogError && <div className="form-error" role="alert">{dialogError}</div>}
      <div className="modal-actions"><button className="secondary" disabled={busy} onClick={() => setDialog(null)}>Cancel</button>
        <button className="danger-button" disabled={busy} onClick={() => void action(PATH + '/' + dialog.account.id, 'DELETE', undefined, true)}>Remove account</button>
      </div>
    </Modal>}
  </section>;
}
