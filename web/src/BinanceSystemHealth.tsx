import {useEffect, useState} from 'react';
import {RefreshCw, Wallet} from 'lucide-react';

type Account = {
  id: string; name: string; product: 'USDM' | 'COINM' | 'SPOT'; environment: 'LIVE' | 'DEMO';
  enabled: boolean; status: string; stale: boolean; synced_at: string | null;
  last_attempt: string | null; next_sync_at: string | null; error: string | null;
  permissions: {key_trade: boolean | null; account_trade: boolean | null} | null;
  auto_bot_on?: boolean; entry_blocker?: string | null;
};
type Health = {sync_worker_running: boolean; futures_worker_running: boolean; accounts: Account[]};
type Api = (path: string, options?: RequestInit) => Promise<any>;

const productNames = {USDM: 'USDⓈ-M Futures', COINM: 'COIN-M Futures', SPOT: 'Spot'};
const date = (value: string | null) => value ? new Date(value).toLocaleString() : '—';

function tradePermissions(account: Account) {
  if (account.stale || !account.permissions) return 'Not verified';
  const flags = [account.permissions.key_trade, account.permissions.account_trade];
  return flags.every(flag => flag === true) ? 'Allowed'
    : flags.includes(false) ? 'Restricted' : 'Not verified';
}

export function BinanceSystemHealth({api, openAccounts}: {api: Api; openAccounts: () => void}) {
  const [health, setHealth] = useState<Health>();
  const [loadError, setLoadError] = useState('');
  const [refreshing, setRefreshing] = useState('');
  const [feedback, setFeedback] = useState<{id: string; error: boolean; text: string}>();
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await api('/system/health/binance', {signal: controller.signal});
        if (!controller.signal.aborted) {
          setHealth(result);
          setLoadError('');
        }
      } catch (error) {
        if (!controller.signal.aborted) setLoadError((error as Error).message);
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 5000);
    }
    void poll();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [api]);

  async function refresh(account: Account) {
    setRefreshing(account.id);
    setFeedback(undefined);
    try {
      await api('/binance/accounts/' + encodeURIComponent(account.id) + '/refresh', {method: 'POST'});
      setFeedback({id: account.id, error: false, text: 'Refresh requested. Check the next snapshot below.'});
    } catch (error) {
      setFeedback({id: account.id, error: true, text: (error as Error).message});
    } finally {
      setRefreshing('');
    }
  }

  const accounts = health?.accounts ?? [];
  const current = loadError ? 0 : accounts.filter(account => !account.stale).length;
  return <section className="panel" aria-label="Binance connectivity and data quality">
    <div className="panel-head"><div>
      <h2>Binance connectivity &amp; data quality</h2>
      <p>Account health from signed Binance REST snapshots.</p>
    </div><button className="secondary" onClick={openAccounts}>Open Binance accounts</button></div>
    {loadError && <p className="form-error" role="alert">{loadError}</p>}
    {!health && !loadError && <p role="status" className="muted">Loading Binance health…</p>}
    {health && <>
      <div className="gate-list">
        <div><span>Account snapshots current</span><strong>{loadError ? 'Unavailable' : current + ' / ' + accounts.length}</strong></div>
        <div><span>Binance account sync worker</span><strong>{loadError ? 'Unknown' : health.sync_worker_running ? 'Running' : 'Stopped'}</strong></div>
        <div><span>Binance Futures execution worker</span><strong>{loadError ? 'Unknown' : health.futures_worker_running ? 'Running' : 'Stopped'}</strong></div>
      </div>
      {!accounts.length && <p className="muted">No Binance accounts connected to this workspace.</p>}
      <div className="account-list">{accounts.map(account => {
        const fresh = !account.stale && !loadError;
        const status = loadError ? 'STATUS UNAVAILABLE' :
          account.stale && account.status === 'CONNECTED' ? 'STALE SNAPSHOT' : account.status.replaceAll('_', ' ');
        const note = feedback?.id === account.id ? feedback : undefined;
        return <article key={account.id} className="account-card" aria-label={'Binance account ' + account.name}>
          <div className="account-card-title">
            <span className="account-symbol"><Wallet size={18} aria-hidden="true"/></span>
            <div><h3>{account.name}</h3><p>{productNames[account.product]} · {account.environment}</p></div>
            <span className={'badge ' + (fresh ? 'blue' : 'gold')}>{status}</span>
          </div>
          <dl className="execution-facts">
            <div><dt>Last successful sync</dt><dd>{date(account.synced_at)}</dd></div>
            <div><dt>Last sync attempt</dt><dd>{date(account.last_attempt)}</dd></div>
            <div><dt>Next scheduled sync</dt><dd>{date(account.next_sync_at)}</dd></div>
            <div><dt>Exchange trading permissions</dt><dd>{loadError ? 'Unknown' : tradePermissions(account)}</dd></div>
            {account.auto_bot_on !== undefined && <div><dt>Auto Bot</dt>
              <dd>{loadError ? 'Unknown' : account.auto_bot_on ? (account.entry_blocker ? 'ON · Entries blocked' : 'ON') : 'OFF'}</dd>
            </div>}
          </dl>
          {account.error && <p className="form-error" role="alert">{account.error}</p>}
          {account.entry_blocker && <p className="muted">{account.entry_blocker}</p>}
          <div className="button-row"><button className="secondary"
            disabled={!account.enabled || !health.sync_worker_running || !!loadError || !!refreshing}
            onClick={() => void refresh(account)}>
            <RefreshCw size={16} aria-hidden="true"/> {refreshing === account.id ? 'Requesting refresh…' : 'Refresh account data'}
          </button></div>
          {note && <p className={note.error ? 'form-error' : 'muted'} role={note.error ? 'alert' : 'status'}>{note.text}</p>}
        </article>;
      })}</div>
    </>}
  </section>;
}

