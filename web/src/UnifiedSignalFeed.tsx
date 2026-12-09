import { useEffect, useState } from 'react';
import { DepartmentCConfirmation, DepartmentCSignalTable } from './DepartmentCLive';
import './department-c.css';

type Row = Record<string, any>;
type Api = (path: string, options?: RequestInit) => Promise<any>;
const timestamp = (ms?: number) => ms ? new Date(ms).toLocaleTimeString() : '—';
const label = (status: string) => status.replaceAll('_', ' ');

export function UnifiedSignalFeed({ api }: {api: Api}) {
  const [live, setLive] = useState<Row>({});
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const options = { signal: controller.signal };
    async function load() {
      try {
        const data = await api('/department-c/live', options);
        if (!controller.signal.aborted) { setLive(data); setError(''); }
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(load, 750);
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [api]);
  const now = Date.now();
  const rows = (live.confirmed_signals || live.signals || []).filter((row: Row) =>
    row.department === 'C' && row.expires_at_ms > now);
  const final = rows[0];
  const consensus = live.consensus || {};
  const status = final ? label(final.consensus_status || 'FINAL_' + final.action)
    : error ? 'SIGNAL STATUS UNAVAILABLE'
    : live.error ? 'SIGNAL INPUT UNAVAILABLE'
    : consensus.status === 'INVALID_DIRECTION_MISMATCH' ? 'INVALID – DIRECTION MISMATCH' : 'WAITING FOR A+B';
  const monitor = live.synchronization_monitor || {};
  return <div className="dc-dashboard">
    <section className="panel dc-panel" aria-label="Department C final signal feed">
      <div className="panel-head"><h2>Department C – Final A+B consensus signals</h2></div>
      <div className="dc-body">
        {error && <p role="alert">{error}</p>}
        <DepartmentCConfirmation status={status} action={final?.action} consensus={consensus}/>
        {rows.length > 0 && <DepartmentCSignalTable signals={rows} clock={now} showSourceLevels renderOrder={row=>
          row.mt5_baskets?.map((basket: Row) => <small key={basket.id} title={basket.id}>
            Basket {label(basket.state)}{basket.reason && ` · ${label(basket.reason)}`}
          </small>)}/>}
      </div>
    </section>
    <section className="panel dc-panel">
      <div className="panel-head"><h2>A+B synchronization monitor</h2></div>
      <div className="dc-table"><table>
        <thead><tr><th>Pair / source</th><th>A arrival</th><th>B arrival</th><th>Difference</th><th>Pair status / MT5 check</th></tr></thead>
        <tbody>{(monitor.pairs || []).map((pair: Row) => <tr key={pair.id}>
          <td title={pair.id}>{pair.id.slice(0, 12)}</td><td>{timestamp(pair.arrival_a)}</td><td>{timestamp(pair.arrival_b)}</td>
          <td>{pair.arrival_difference_ms} ms</td><td>{pair.confirmed ? 'Confirmed · ' : ''}{label(pair.state)}{pair.expired ? ' · Expired' : ''}
            {pair.state==='LEVEL_CONFLICT_ENTRY'&&pair.entry_a!=null&&pair.entry_b!=null&&<div>Entry · A {pair.entry_a} · B {pair.entry_b}</div>}
            {pair.state==='LEVEL_CONFLICT_STOP'&&pair.stop_a!=null&&pair.stop_b!=null&&<div>Stop · A {pair.stop_a} · B {pair.stop_b}</div>}
          </td>
        </tr>)}{(monitor.waiting || []).map((source: Row) => <tr key={source.id}>
          <td>{source.instrument} · {source.side}</td><td>{source.department === 'A' ? timestamp(source.arrival) : '—'}</td>
          <td>{source.department === 'B' ? timestamp(source.arrival) : '—'}</td><td>—</td>
          <td>{label(source.state || 'WAITING_FOR_COUNTERPART')} · {Math.max(0, Math.ceil((source.expiry - now) / 1000))} s left</td>
        </tr>)}</tbody>
      </table></div>
    </section>
  </div>;
}
