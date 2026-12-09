import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';

type Api = (path: string, options?: RequestInit) => Promise<unknown>;
type Activation = {symbol: string; quote_asset: string; max_order_value: string; max_open_orders: number};
type Order = {
  client_id: string; exchange_order_id: string | null; state: string; symbol: string; side: string;
  price: string; quantity: string; filled_qty: string | null; average_fill_price: string | null;
  error: string | null;
};
type View = {activation: Activation | null; orders: Order[]};

export function BinanceSpotOrders({api, accountId, connected}: {api: Api; accountId: string; connected: boolean}) {
  const path = '/binance/accounts/' + accountId + '/spot';
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [cancel, setCancel] = useState<Order | null>(null);
  const submitting = useRef(false);
  const attempt = useRef<{id: string; params: string} | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const result = await api(path, {signal}) as View;
      if (!signal?.aborted && !submitting.current) setView(result);
    } catch (err) {
      if (!signal?.aborted && !submitting.current) setError((err as Error).message);
    }
  }, [api, path]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    const timer = setInterval(() => {
      if (!submitting.current) void load(controller.signal);
    }, 5000);
    return () => {controller.abort(); clearInterval(timer);};
  }, [load]);

  async function post(suffix: string, body?: object) {
    if (submitting.current) return false;
    submitting.current = true;
    setBusy(true);
    setError('');
    try {
      const result = await api(path + suffix, {method: 'POST', body: body && JSON.stringify(body)}) as View | Order;
      if ('activation' in result) setView(result);
      else {
        setView(current => current && ({
          ...current, orders: [result, ...current.orders.filter(row => row.client_id !== result.client_id)],
        }));
      }
      return true;
    } catch (err) {
      setError((err as Error).message);
      return false;
    } finally {
      submitting.current = false;
      setBusy(false);
      void load();
    }
  }

  function activate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void post('/activate', {symbol: String(form.get('symbol')).trim().toUpperCase(),
      max_order_value: form.get('cap'), max_open_orders: Number(form.get('max_orders')), confirmed: true});
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!view?.activation) return;
    const element = event.currentTarget;
    const form = new FormData(element);
    const values = {symbol: view.activation.symbol, side: form.get('side'), price: form.get('price'),
      quantity: form.get('quantity')};
    const params = JSON.stringify(values);
    if (attempt.current?.params !== params) attempt.current = {id: crypto.randomUUID(), params};
    if (await post('/orders', {...values, confirmed: true, request_id: attempt.current.id})) {
      attempt.current = null;
      element.reset();
    }
  }

  const arm = view?.activation;
  const amountPattern = '[0-9]{1,20}([.][0-9]{1,18})?';
  const blocksNew = view?.orders.some(order => order.state === 'UNKNOWN' || order.state === 'SUBMITTING');
  return <section className="panel">
    <div className="panel-head"><div><h3>Live Spot orders</h3><p>Submitted to Binance production with real funds.</p></div></div>
    {error && <p className="form-error" role="alert">{error}</p>}
    {view && connected && !arm && <form onSubmit={activate}>
      <div className="form-grid">
        <label className="field">Trading symbol<input required pattern="[A-Za-z0-9]{2,30}" placeholder="BTCUSDT" name="symbol"/></label>
        <label className="field">Maximum order value in quote asset<input required name="cap" inputMode="decimal" pattern={amountPattern}/></label>
        <label className="field">Maximum open Spot orders<input required name="max_orders" type="number" min={1} max={100} defaultValue={1}/></label>
      </div>
      <label><input type="checkbox" required/> Enable real trading for this account and symbol</label>
      <div className="button-row"><button className="primary" disabled={busy}>Enable live Spot</button></div>
    </form>}
    {arm && <>
      <div className="button-row"><p>{arm.symbol} · {arm.max_order_value} {arm.quote_asset} per order · {arm.max_open_orders} open orders</p>
        <button type="button" className="secondary" disabled={busy} onClick={() => void post('/deactivate')}>Disable live Spot</button>
      </div>
      <form onSubmit={submit}>
        <div className="form-grid">
          <label className="field">Order side<select name="side" defaultValue="BUY"><option value="BUY">Buy</option><option value="SELL">Sell</option></select></label>
          <label className="field">Limit price in {arm.quote_asset}<input name="price" required inputMode="decimal" pattern={amountPattern}/></label>
          <label className="field">Base asset quantity<input name="quantity" required inputMode="decimal" pattern={amountPattern}/></label>
        </div>
        <label><input type="checkbox" name="confirm" required/> I confirm this live limit order</label>
        <div className="button-row"><button className="primary" disabled={busy || !connected || blocksNew}>Place live limit order</button></div>
      </form>
    </>}
    {blocksNew && <p className="alert info" role="status">Reconcile the unconfirmed order before placing another order.</p>}
    {view && view.orders.length > 0 && <div className="table-wrap"><table aria-label="EA Spot order history">
      <thead><tr><th>Symbol</th><th>Limit order</th><th>Status</th><th>Filled</th><th>Average fill</th><th>Binance order ID</th><th>Actions</th></tr></thead>
      <tbody>{view.orders.map(row => <tr key={row.client_id}>
        <td>{row.symbol}</td><td>{row.side} {row.quantity} @ {row.price}</td>
        <td>{row.state.replaceAll('_', ' ')}{row.error && <p className="muted">{row.error}</p>}</td>
        <td>{row.filled_qty ?? '—'}</td><td>{row.average_fill_price ?? '—'}</td><td>{row.exchange_order_id ?? '—'}</td>
        <td><div className="button-row">
          <button className="quiet" disabled={busy || !connected} onClick={() => void post('/orders/' + row.client_id + '/reconcile')}>Reconcile</button>
          {(row.state === 'NEW' || row.state === 'PARTIALLY_FILLED') &&
            <button className="quiet" disabled={busy || !connected} onClick={() => setCancel(row)}>Cancel order</button>}
        </div></td>
      </tr>)}</tbody>
    </table></div>}
    {cancel && <div className="alert info" role="group" aria-label="Confirm cancellation">
      <p>Cancel the unfilled quantity of {cancel.symbol} order {cancel.exchange_order_id} on Binance?</p>
      <button className="secondary" disabled={busy} onClick={() => setCancel(null)}>Back</button>
      <button className="danger-button" disabled={busy || !connected} onClick={() => void post('/orders/' + cancel.client_id + '/cancel', {confirmed: true}).then(ok => {
        if (ok) setCancel(null);
      })}>Confirm cancellation</button>
    </div>}
  </section>;
}
