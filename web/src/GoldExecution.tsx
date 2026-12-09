import { useCallback, useEffect, useRef, useState } from 'react';
import { ExecutionControl } from './ExecutionControl';

type Row = Record<string, any>;
async function brokerApi(path: string, options: RequestInit = {}) {
  const response = await fetch('/api/v1' + path, { credentials: 'same-origin', ...options,
    headers: { 'Content-Type': 'application/json', ...options.headers } });
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Broker request failed');
  return body;
}

export function GoldExecution({ source, symbol, operator }: {source: string; symbol: string; operator: boolean}) {
  const [accounts, setAccounts] = useState<Row[]>([]);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState(false);
  const currentSource = useRef(source); currentSource.current = source;
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const refresh = useCallback(async () => {
    const rows = await brokerApi('/accounts');
    if (mounted.current && currentSource.current === source) setAccounts(rows.filter((a: Row) => a.id === source));
  }, [source]);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    setAccounts([]); setError('');
    const load = async () => {
      try {
        const rows = await brokerApi('/accounts');
        if (active) { setAccounts(rows.filter((a: Row) => a.id === source)); setError(''); }
      } catch (e) { if (active) { setError((e as Error).message); setAccounts([]); } }
      finally { if (active) timer = setTimeout(load, 3000); }
    };
    if (source && !source.startsWith('exchange:') && !source.startsWith('external:')) void load();
    return () => { active = false; clearTimeout(timer); };
  }, [source]);
  const account = accounts.find(a => a.id === source), execution = account?.execution || {};
  const ready = ['DEMO_EXECUTION_READY', 'DEMO_EXECUTION_ACTIVE', 'LIVE_EXECUTION_READY', 'LIVE_EXECUTION_ACTIVE', 'CONNECTED_EXECUTION_ENABLED'].includes(execution.state);
  const label = !account ? 'SELECT_BROKER_ACCOUNT' : account.mode === 'LIVE'
    ? ready ? 'LIVE_EXECUTION_READY' : 'LIVE_NOT_AUTHORIZED'
    : ready ? 'DEMO_EXECUTION_READY' : 'DEMO_AUTHORIZATION_REQUIRED';
  return <details className="gold-execution" open={expanded} onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary>Broker execution · {label}</summary>
    <p>{account ? `${account.broker} · ${account.nickname} · ${account.mode} · ${symbol}` : 'Select a connected broker account to access its execution controls.'}</p>
    <p>Manual approval and Auto Bot use the selected account’s MT5 adapter and risk checks. Paper orders remain separate below. Auto Bot {execution.auto_enabled ? 'ON' : 'OFF'}.</p>
    {error && <p role="alert">{error}</p>}
    {expanded && account && <ExecutionControl key={source} accounts={accounts} api={brokerApi}
      operator={operator} refresh={refresh} initialAccountId={source} initialSymbol={symbol} />}
  </details>;
}
