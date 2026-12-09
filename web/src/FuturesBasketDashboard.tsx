import {useCallback, useEffect, useState, type FormEvent} from 'react';
import {BinanceAccounts} from './BinanceAccounts';
import './futures-basket.css';

type Api = (path: string, options?: RequestInit) => Promise<any>;
type Symbol = 'BTCUSDT' | 'XAUUSDT';
type Department = 'A' | 'B';
type ContractRisk = {max_leverage?:number|null;max_notional_usdt?:string|null;max_quantity?:string|null;
  max_entry_deviation_bps?:string|null;cooldown_seconds?:number;entries?:number|null;
  margin_type?:'ISOLATED'|'CROSSED';entry_style?:'LIMIT_IOC'|'MARKET';
  market_enabled?:boolean|null;pending_limit_enabled?:boolean|null;agent_enabled?:boolean;
  pending_limit_entries?:number;pending_limit_offset_bps?:string;pending_limit_ttl_seconds?:number};
type Risk = {selected:boolean; btc_enabled:boolean; gold_enabled:boolean; mode:'MEDIUM'|'HIGH';
  minimum_entries:number; maximum_entries:number; entries_override:number|null; risk_percent:string;
  max_loss_usdt:string; max_notional_usdt:string; max_leverage:number; minimum_free_usdt:string;
  max_account_notional_usdt?:string|null; max_concurrent_baskets?:number;
  max_daily_loss_usdt?:string|null; max_drawdown_percent?:string|null; max_margin_utilization_percent?:string|null;
  symbols?:Partial<Record<Symbol,ContractRisk>>;
  max_spread_bps:string; max_slippage_bps:string; trailing_enabled:boolean; trailing_callback_percent:string};
export type FuturesAccount = {id:string; name:string; status:string; stale:boolean; risk:Risk;
  environment?:'DEMO'|'LIVE'; enabled?:boolean; synced_at?:string|null; identity_mask?:string|null; funding_issue?:string|null;
  balances?:{asset:string;wallet:string; available:string|null;equity:string;unrealized:string}[]|null;
  permissions?:{key_trade:boolean|null;account_trade:boolean|null;withdrawals_disabled:boolean|null;ip_restricted:boolean|null}|null;
  position_count?:number|null;order_count?:number|null;
  daily_pnl?:{net_usdt:string;symbol_net_usdt:Record<string,string>;as_of:number;has_other_assets:boolean}|null};
type SourceSignal = {id:string; side:string; issued_ms:number; expires_ms:number};
type FinalSignal = SourceSignal & {source_a:string; source_b:string; a_issued_ms:number; b_issued_ms:number;
  confirmed_ms:number; sync_ms:number; anchor:number; stop:number; target:number; targets:number[]; signal_state?:string};
type SignalSettings = {window_seconds:number; expiry_seconds:number; enabled:boolean};
type Markets = Record<Symbol,{status:string|null; contract_type:string|null}>;
type OrderKind = 'MARKET'|'LIMIT_IOC'|'LIMIT_GTD';
type PlannedOrder = {kind:OrderKind;quantity:string;price:string|null};
type Orchestration = {enabled:boolean;market_entries:number;pending_limit_entries:number;executable_depth:string};
const orderLabels: Record<OrderKind,string> = {MARKET:'Market',LIMIT_IOC:'Limit IOC',LIMIT_GTD:'Pending Limit'};
const terminalEntryStates = new Set(['FILLED','EXPIRED','EXPIRED_IN_MATCH','CANCELED','REJECTED']);
type Prepared = {id:string; account_id:string; created:string; signal:{expires_ms:number; source_department?:Department|'AB'};
  plan:{symbol:Symbol; side:string; entry_count:number; quantity_per_entry:string|null; limit:string;
    entry_orders?:PlannedOrder[]; orchestration?:Orchestration;
    stop:string; target:string; notional_usdt:string; estimated_risk_usdt:string; trailing_enabled?:boolean; trailing_callback_percent?:string}};
type ExecutionBasket = {id:string;account_id:string;symbol:Symbol;state:string;message:string|null;
  position_quantity:string;signal:{source_department:Department|'AB';id:string};plan:{side:string;orchestration?:Orchestration};
  entries:{id:string;state:string;filled:string;kind?:OrderKind;quantity?:string;price?:string|null;
    exchange_order_id?:string;rejection_code?:number}[];
  pending_until_ms?:number;
  exchange_position?:{entry_price?:string;mark_price?:string;floating_pnl_usdt?:string;observed_at:string}|null};
export type FuturesExecutionState = {available:boolean;enabled_accounts:string[];messages:Record<string,string>;
  baskets:ExecutionBasket[];global_stop:boolean;enabled_contracts?:Record<string,Symbol[]>};
export type FuturesStatus = {execution?:FuturesExecutionState;accounts:FuturesAccount[]; signals:Record<Symbol,Record<Department,SourceSignal[]>>;
  final_signals?:Record<Symbol,{active:FinalSignal[];history:FinalSignal[];confirmation_message?:string}>;
  signal_settings?:SignalSettings;
  recent_signals?:Record<Symbol,Partial<Record<Department,{side:string;issued_ms:number}>>>; preflights:Prepared[]};

export const futuresConfirmation = 'START LIVE FUTURES';

export const FUTURES_ROOT='/basket-engine/futures';
const ROOT=FUTURES_ROOT;
const symbols:Symbol[]=['BTCUSDT','XAUUSDT'];
const departments:Department[]=['A','B'];
const accountCaps = [
  ['max_account_notional_usdt','Combined notional cap (USDT)','10000000','0.01'],
  ['max_daily_loss_usdt','Daily realized loss cap (USDT)','10000000','0.01'],
  ['max_drawdown_percent','Drawdown from observed equity peak (%)','100','0.001'],
  ['max_margin_utilization_percent','Margin utilization cap (%)','100','0.001'],
] as const;
const contractCaps = [
  ['max_leverage','Leverage cap','20','1'],
  ['max_notional_usdt','Notional cap (USDT)','10000000','0.01'],
  ['max_quantity','Maximum combined entry quantity','10000000','0.00000001'],
  ['max_entry_deviation_bps','Maximum entry deviation (bps)','1000','0.001'],
] as const;
const limits = [
  ['risk_percent','Equity risk (%)','0.01','2','0.001'],
  ['max_loss_usdt','Maximum estimated basket risk (USDT)','0.01',undefined,'0.01'],
  ['max_notional_usdt','Maximum basket notional (USDT)','0.01',undefined,'0.01'],
  ['max_leverage','Maximum account leverage','1','20','1'],
  ['minimum_free_usdt','Free margin reserve (USDT)','0',undefined,'0.01'],
  ['max_spread_bps','Maximum spread (bps)','0.001','100','0.001'],
  ['max_slippage_bps','Maximum slippage (bps)','0.001','100','0.001'],
] as const;

function ContractOrderControls({symbol, risk}: {symbol:Symbol;risk?:ContractRisk}) {
  const [explicit,setExplicit]=useState(risk?.market_enabled!=null||risk?.pending_limit_enabled!=null);
  const [market,setMarket]=useState(risk?.market_enabled??(!explicit&&risk?.entry_style==='MARKET'));
  const [pending,setPending]=useState(risk?.pending_limit_enabled===true);
  return <fieldset className="futures-order-controls">
    <legend>{symbol} entry orders</legend>
    <input type="hidden" name={symbol+'_explicit_order_modes'} value={explicit?'yes':'no'}/>
    <input type="hidden" name={symbol+'_entry_style'} value={risk?.entry_style??'LIMIT_IOC'}/>
    <label className="futures-choice"><input type="checkbox" role="switch" name={symbol+'_market_enabled'} checked={market}
      onChange={event=>{setMarket(event.target.checked);setExplicit(true);}}/> Market orders</label>
    <label className="futures-choice"><input type="checkbox" role="switch" name={symbol+'_pending_limit_enabled'} checked={pending}
      onChange={event=>{setPending(event.target.checked);setExplicit(true);}}/> Pending Limit orders</label>
    <label className="futures-choice"><input type="checkbox" role="switch" name={symbol+'_agent_enabled'}
      defaultChecked={risk?.agent_enabled??false}/> Agentic execution</label>
    <p className="muted">The agent uses order-book depth to adjust the split within your entry count and risk limits.</p>
    {!explicit&&!market&&<p className="muted">Existing setting · Limit IOC. Changing either switch replaces it.</p>}
    {explicit&&!market&&!pending&&<p className="muted">New entries are off for this contract.</p>}
    {pending&&<div className="futures-order-fields">
      {market&&<label className="field">Entries allocated to Pending Limit
        <input name={symbol+'_pending_limit_entries'} type="number" min={1} max={4} defaultValue={risk?.pending_limit_entries??1} required/>
      </label>}
      <label className="field">Pending Limit offset (bps)
        <input name={symbol+'_pending_limit_offset_bps'} type="number" min="0.001" max={1000} step="0.001" defaultValue={risk?.pending_limit_offset_bps??'5'} required/>
      </label>
      <label className="field">Cancel unfilled limits after (seconds)
        <input name={symbol+'_pending_limit_ttl_seconds'} type="number" min={5} max={300} defaultValue={risk?.pending_limit_ttl_seconds??30} required/>
      </label>
    </div>}
  </fieldset>;
}

export function FuturesBasketDashboard({api,operator,initialAccountId=''}:{
  api:Api;operator:boolean;initialAccountId?:string
}){
  const [status,setStatus]=useState<FuturesStatus>();
  const [markets,setMarkets]=useState<Markets>();
  const [marketError,setMarketError]=useState('');
  const [pollError,setPollError]=useState('');
  const [actionError,setActionError]=useState('');
  const [notice,setNotice]=useState('');
  const [selected,setSelected]=useState(initialAccountId);
  const [contract,setContract]=useState<Symbol>('BTCUSDT');
  const [signalId,setSignalId]=useState('');
  const [busy,setBusy]=useState(false);
  const [confirmation,setConfirmation]=useState('');
  const [closing,setClosing]=useState<ExecutionBasket>();
  const account=status?.accounts.find(row=>row.id===selected);
  const execution=status?.execution;
  const requiredConfirmation=futuresConfirmation;
  const accountArmed=!!execution?.enabled_accounts.includes(selected);
  const accountBaskets=execution?.baskets.filter(row=>row.account_id===selected)??[];
  const outstanding=accountBaskets.some(row=>!['CLOSED','NO_FILL'].includes(row.state));
  const candidates=status?.final_signals?.[contract]?.active ?? [];
  const currentSignal=candidates.find(row=>row.id===signalId);
  const contractEnabled=contract==='BTCUSDT' ? account?.risk.btc_enabled : account?.risk.gold_enabled;
  const refresh=useCallback(async(signal?:AbortSignal)=>{
    try{
      const report=await api(ROOT,{signal}) as FuturesStatus;
      if(!signal?.aborted){setStatus(report);setPollError('');}
    }catch(err){if(!signal?.aborted)setPollError((err as Error).message);}
  },[api]);
  useEffect(()=>{
    if(!operator)return;
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function poll(){
      await refresh(controller.signal);
      if(!controller.signal.aborted)timer=setTimeout(poll,1000);
    }
    void poll();
    return()=>{controller.abort();clearTimeout(timer);};
  },[operator,refresh]);
  useEffect(()=>{
    if(!operator)return;
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    setMarkets(undefined);setMarketError('');
    async function pollMarkets(){
      try{
        const reply=await api(ROOT+'/markets',{signal:controller.signal});
        if(!controller.signal.aborted){setMarkets(reply as Markets);setMarketError('');}
      }catch(err){
        if(!controller.signal.aborted){setMarkets(undefined);setMarketError((err as Error).message);}
      }
      if(!controller.signal.aborted)timer=setTimeout(pollMarkets,30_000);
    }
    void pollMarkets();
    return()=>{controller.abort();clearTimeout(timer);};
  },[api,operator]);

  async function mutate(path:string,method:string,body?:object,message?:string){
    setBusy(true);setActionError('');setNotice('');
    try{
      await api(path,{method,body:body&&JSON.stringify(body)});
      setNotice(message ?? (method==='PUT'?'Account settings saved.':'Preflight recorded.'));
      await refresh();
    }catch(err){setActionError((err as Error).message);}
    finally{setBusy(false);}
  }

  function save(event:FormEvent<HTMLFormElement>){
    event.preventDefault();
    if(!account)return;
    const data=new FormData(event.currentTarget);
    const values=Object.fromEntries(limits.map(([key])=>[key,data.get(key)]));
    void mutate(ROOT+'/accounts/'+account.id,'PUT',{
      ...values,max_leverage:Number(data.get('max_leverage')),
      ...Object.fromEntries(accountCaps.map(([key])=>[key,data.get(key)||null])),
      symbols:Object.fromEntries(symbols.map(symbol=>[symbol,{
        ...Object.fromEntries(contractCaps.map(([key])=>[key,data.get(symbol+'_'+key)||null])),
        cooldown_seconds:Number(data.get(symbol+'_cooldown_seconds')),
        entries:data.get(symbol+'_entries')?Number(data.get(symbol+'_entries')):null,
        margin_type:data.get(symbol+'_margin_type'),entry_style:data.get(symbol+'_entry_style'),
        market_enabled:data.get(symbol+'_explicit_order_modes')==='yes'?data.has(symbol+'_market_enabled'):null,
        pending_limit_enabled:data.get(symbol+'_explicit_order_modes')==='yes'?data.has(symbol+'_pending_limit_enabled'):null,
        pending_limit_entries:Number(data.get(symbol+'_pending_limit_entries')??account.risk.symbols?.[symbol]?.pending_limit_entries??1),
        pending_limit_offset_bps:data.get(symbol+'_pending_limit_offset_bps')??account.risk.symbols?.[symbol]?.pending_limit_offset_bps??'5',
        pending_limit_ttl_seconds:Number(data.get(symbol+'_pending_limit_ttl_seconds')??account.risk.symbols?.[symbol]?.pending_limit_ttl_seconds??30),
        agent_enabled:data.has(symbol+'_agent_enabled'),
      }])),
      max_concurrent_baskets:Number(data.get('max_concurrent_baskets')),
      selected:data.has('selected'),btc_enabled:data.has('btc_enabled'),gold_enabled:data.has('gold_enabled'),
      mode:data.get('mode'),minimum_entries:Number(data.get('minimum_entries')),
      maximum_entries:Number(data.get('maximum_entries')),
      entries_override:data.get('entries_override')?Number(data.get('entries_override')):null,
      trailing_enabled:data.has('trailing_enabled'),
      trailing_callback_percent:data.get('trailing_callback_percent'),
    });
  }

  if(!operator)return <section className="panel"><h2>Binance Futures Basket Engine</h2><p>Open the Windows operator console to view Futures accounts.</p></section>;
  return <>
    <section className="panel futures-basket-panel">
      <div className="panel-head"><div><h2>Binance Futures Basket Engine</h2>
        <p>USDⓈ-M · Department A + Department B confirmation</p></div>
        <strong>{execution?.enabled_accounts.length ? 'Auto trading on' : 'Entries off'}</strong>
      </div>
      <p className="muted">New signals are eligible only on explicitly started accounts. Binance confirms fills and protection separately.</p>
      {pollError&&<p className="form-error" role="alert">{pollError}</p>}
      {marketError&&<p className="form-error" role="alert">{marketError}</p>}
      <dl className="execution-facts">
        <div><dt>Accounts with current data</dt><dd>{status ? status.accounts.filter(a=>!a.stale).length : '—'}</dd></div>
        <div><dt>Accounts selected for execution</dt><dd>{status ? status.accounts.filter(a=>a.risk.selected).length : '—'}</dd></div>
      </dl>
    </section>
    {symbols.map(symbol=>{
      const sources=status?.signals?.[symbol];
      const latest=status?.final_signals?.[symbol];
      const market=markets?.[symbol];
      const eligible=status?.accounts.filter(row=>row.risk.selected && row.enabled!==false &&
        (symbol==='BTCUSDT' ? row.risk.btc_enabled : row.risk.gold_enabled)) ?? [];
      const baskets=execution?.baskets.filter(row=>row.symbol===symbol) ?? [];
      return <section className="panel futures-symbol-panel" key={symbol} aria-label={symbol+' final signals'}>
        <div className="panel-head"><div><h2>{symbol} final signals</h2>
          <p>LIVE · {market?.status ?? (market ? symbol+' – CONTRACT UNAVAILABLE' : 'Exchange status unavailable')}</p></div>
          <strong>{latest?.active.length ?? 0} confirmed</strong>
        </div>
        <dl className="execution-facts">
        <div><dt>Department confirmation</dt>
          {departments.map(department=>{
            const active=sources?.[department] ?? [];
            const last=status?.recent_signals?.[symbol]?.[department];
            return <dd key={department}>Department {department} · {active.length
              ? active.map(signal=>signal.side).join(', ')
              : status ? 'No active signal' : 'Waiting for status'}
              {!active.length&&last&&<small className="muted"> Last published {last.side} at {new Date(last.issued_ms).toLocaleTimeString()}</small>}
            </dd>;
          })}
        </div>
        <div><dt>Account allocation</dt><dd>{eligible.length ? eligible.map(row=>row.name).join(', ') : 'No accounts configured'}</dd></div>
        </dl>
        {eligible.map(row=>execution?.messages[row.id+':'+symbol] &&
          <p className="form-error" key={row.id}>{row.name} · {execution.messages[row.id+':'+symbol]}</p>)}
        <p className="muted">{latest?.confirmation_message ?? 'Waiting for matching Department A and B signals.'}</p>
        {!!latest?.history.length&&<div className="table-wrap" tabIndex={0} aria-label={symbol+' signal history'}><table>
          <thead><tr>{['ID / Side','Department A','Department B','Sync','Confirmed','Entry','SL','TP1 / TP2 / TP3','R:R','Expires','Signal status','Execution'].map(label=><th key={label}>{label}</th>)}</tr></thead>
          <tbody>{latest.history.map(row=><tr key={row.id}>
            <td><strong>{row.side}</strong> <code title={row.id}>{row.id.slice(0,12)}</code></td>
            <td title={row.source_a}>{new Date(row.a_issued_ms).toLocaleTimeString()}</td>
            <td title={row.source_b}>{new Date(row.b_issued_ms).toLocaleTimeString()}</td>
            <td>{row.sync_ms/1000}s</td><td>{new Date(row.confirmed_ms).toLocaleTimeString()}</td>
            <td>{row.anchor}</td><td>{row.stop}</td><td>{[0,1,2].map(i=>row.targets[i] ?? '—').join(' / ')}</td>
            <td>{(Math.abs(row.target-row.anchor)/Math.abs(row.anchor-row.stop)).toFixed(2)}</td>
            <td>{new Date(row.expires_ms).toLocaleTimeString()}</td><td>{row.signal_state}</td>
            <td>{baskets.filter(basket=>basket.signal.id===row.id).map(basket=>
              <div key={basket.id} title={basket.id}>{status?.accounts.find(a=>a.id===basket.account_id)?.name ?? basket.account_id}
                {' · '}{basket.id.slice(0,10)}{' · '}{basket.state.replaceAll('_',' ')}</div>)}</td>
          </tr>)}</tbody>
        </table></div>}
        {!!baskets.length&&<div className="table-wrap" tabIndex={0} aria-label={symbol+' basket history'}><table>
          <thead><tr><th>Account</th><th>Basket ID</th><th>Side</th><th>Exchange fills</th><th>Position</th><th>Average entry</th><th>Floating P/L (USDT)</th><th>Status</th></tr></thead>
          <tbody>{baskets.map(basket=><tr key={basket.id}>
            <td>{status?.accounts.find(row=>row.id===basket.account_id)?.name ?? basket.account_id}</td>
            <td title={basket.id}>{basket.id.slice(0,12)}</td><td>{basket.plan.side}</td>
            <td>{basket.entries.map(entry=><div key={entry.id} title={entry.exchange_order_id}>
              {entry.kind&&orderLabels[entry.kind]+' · '}{entry.state.replaceAll('_',' ')} · {entry.filled}
              {entry.quantity&&' / '+entry.quantity}{entry.price&&' @ '+entry.price}
              {entry.rejection_code&&' · Binance '+entry.rejection_code}
            </div>)}
              {basket.pending_until_ms&&basket.entries.some(entry=>entry.kind==='LIMIT_GTD'&&!terminalEntryStates.has(entry.state))&&
                <p className="muted">Cancel by {new Date(basket.pending_until_ms).toLocaleTimeString()}</p>}
              {basket.plan.orchestration?.enabled&&<p className="muted">Agent allocation · {basket.plan.orchestration.market_entries} market / {basket.plan.orchestration.pending_limit_entries} pending</p>}
            </td>
            <td>{basket.position_quantity}</td><td>{basket.exchange_position?.entry_price ?? '—'}</td>
            <td title={basket.exchange_position?.observed_at}>{basket.exchange_position?.floating_pnl_usdt ?? '—'}</td>
            <td>{basket.state.replaceAll('_',' ')}
              {basket.message&&<p className="muted">{basket.message}</p>}
              {execution?.available&&!['ARMING_STOP','CANCELING_LIMITS','CLOSED','NO_FILL'].includes(basket.state)&&
                basket.entries.some(entry=>entry.kind==='LIMIT_GTD'&&!terminalEntryStates.has(entry.state))&&
                <button type="button" className="secondary" disabled={busy} onClick={()=>void mutate(
                  ROOT+'/accounts/'+encodeURIComponent(basket.account_id)+'/baskets/'+encodeURIComponent(basket.id)+'/cancel-pending',
                  'POST',undefined,'Pending Limit cancellation requested.')}>Cancel Pending Limits</button>}
              {execution?.available&&['PROTECTED','STOP_PROTECTED','PROTECTED_PENDING_LIMITS'].includes(basket.state)&&
                <button type="button" className="secondary" disabled={busy} onClick={()=>setClosing(basket)}>Close basket</button>}
            </td>
          </tr>)}</tbody>
        </table></div>}
      </section>;
    })}
    <section className="panel futures-basket-panel" aria-label="Binance Futures settings">
      <div className="panel-head"><h2>Binance Futures settings</h2></div>
      {status?.signal_settings&&<form className="form-grid" onSubmit={event=>{
        event.preventDefault();
        const data=new FormData(event.currentTarget);
        void mutate(ROOT+'/settings','PUT',{enabled:data.has('enabled'),
          window_seconds:Number(data.get('window_seconds')),
          expiry_seconds:Number(data.get('expiry_seconds'))},'Signal settings saved. Start accounts again to resume new entries.');
      }}>
        <label className="futures-choice"><input name="enabled" type="checkbox" defaultChecked={status.signal_settings.enabled}/> Enable Binance final signals</label>
        <label className="field">Synchronization window (seconds)<input name="window_seconds" type="number" min={1} max={300} required defaultValue={status.signal_settings.window_seconds}/></label>
        <label className="field">Final signal expiration (seconds)<input name="expiry_seconds" type="number" min={1} max={300} required defaultValue={status.signal_settings.expiry_seconds}/></label>
        <div className="button-row"><button className="secondary" disabled={busy}>Save signal settings</button></div>
      </form>}
      {actionError&&<p role="alert" className="form-error">{actionError}</p>}
      {notice&&<p role="status">{notice}</p>}
      {!!status?.accounts.length&&<div className="calculator">
        <label className="field">Futures account settings
          <select value={selected} onChange={e=>{setSelected(e.target.value);setConfirmation('');setSignalId('');setActionError('');setNotice('');}} disabled={busy}>
            <option value="">Select an account</option>
            {status.accounts.map(row=><option value={row.id} key={row.id}>{row.name} · {row.environment??'LIVE'} · {row.status.replaceAll('_',' ')}</option>)}
          </select>
        </label>
        {account&&<dl className="execution-facts">
          <div><dt>UTC day net realized (USDT)</dt><dd>
            {account.daily_pnl ? account.daily_pnl.net_usdt + (account.daily_pnl.has_other_assets?' · Other fee assets excluded':'') : 'Fresh income snapshot unavailable'}
          </dd></div>
          {account.daily_pnl&&symbols.map(symbol=><div key={symbol}>
            <dt>{symbol} net realized (USDT)</dt><dd>{account.daily_pnl?.symbol_net_usdt[symbol] ?? '0'}</dd>
          </div>)}
        </dl>}
        {account&&execution?.available&&<section aria-label="Binance Futures execution control">
          <h3>Execution control</h3>
          <p className="muted">{accountArmed?'This account is accepting new signals within its saved risk limits.'
            :'Start only after reviewing the enabled contracts and saved risk limits. Use an account and contracts reserved for this EA.'}</p>
          {execution.global_stop&&<p className="form-error">The workspace emergency stop is active.</p>}
          {account.funding_issue&&<p className="form-error" role="status">{account.funding_issue}</p>}
          {execution.messages[account.id]&&<p className="form-error" role="status">{execution.messages[account.id]}</p>}
          {accountArmed?<button type="button" className="secondary" disabled={busy}
            onClick={()=>void mutate(ROOT+'/accounts/'+account.id+'/execution/stop','POST',undefined,'New entries stopped.')}>Stop Auto Trading</button>
            :<form onSubmit={e=>{e.preventDefault();
              void mutate(ROOT+'/accounts/'+account.id+'/execution/start','POST',
                {confirmation},'Futures auto trading started.'); setConfirmation('');
            }}>
              <label className="field">Type {requiredConfirmation} to authorize real-money orders
                <input autoComplete="off" value={confirmation} onChange={e=>setConfirmation(e.target.value)}/>
              </label>
              <button className="primary" disabled={busy||account.stale||!account.risk.selected||outstanding||!(account.risk.btc_enabled||account.risk.gold_enabled)||
                execution.global_stop||!!account.funding_issue||confirmation!==requiredConfirmation}>Start Auto Trading</button>
            </form>}
        </section>}
        {account&&<form key={account.id} onSubmit={save}>
          <fieldset disabled={busy} className="form-grid">
            <legend>Basket risk for {account.name}</legend>
            <label className="futures-choice">
              <input name="selected" type="checkbox" defaultChecked={account.risk.selected}/>
              Include account in preflight
            </label>
            <fieldset className="futures-contracts">
              <legend>Enabled contracts</legend>
              <label className="futures-choice"><input name="btc_enabled" type="checkbox" defaultChecked={account.risk.btc_enabled}/> BTCUSDT</label>
              <label className="futures-choice"><input name="gold_enabled" type="checkbox" defaultChecked={account.risk.gold_enabled}/> XAUUSDT</label>
            </fieldset>
            <label className="futures-choice">
              <input name="trailing_enabled" type="checkbox" role="switch" aria-label="Trailing stop loss" defaultChecked={account.risk.trailing_enabled}/>
              <span>Trailing stop loss</span><span className="futures-switch-state" aria-hidden="true"/>
            </label>
            <label className="field">Trailing callback (%)
              <input name="trailing_callback_percent" type="number" min="0.1" max="10" step="0.1"
                defaultValue={account.risk.trailing_callback_percent} required/>
            </label>
            <label className="field">Risk mode<select name="mode" defaultValue={account.risk.mode}>
              <option value="MEDIUM">Medium</option><option value="HIGH">High</option>
            </select></label>
            {(['minimum_entries','maximum_entries','entries_override'] as const).map((key,index)=>
              <label className="field" key={key}>{['Minimum entries','Maximum entries','Manual entries (optional)'][index]}
                <input name={key} type="number" min={2} max={5} required={index<2} defaultValue={account.risk[key]??''}/>
              </label>)}
            {accountCaps.map(([key,label,max,step])=><label className="field" key={key}>{label}
              <input name={key} type="number" min={step} max={max} step={step} defaultValue={account.risk[key]??''}/>
            </label>)}
            <label className="field">Maximum concurrent baskets
              <input name="max_concurrent_baskets" type="number" min={1} max={2} required defaultValue={account.risk.max_concurrent_baskets??2}/>
            </label>
            {limits.map(([key,label,min,max,step])=><label className="field" key={key}>{label}
              <input name={key} type="number" min={min} max={max} step={step} defaultValue={account.risk[key]} required/>
            </label>)}
          </fieldset>
          {symbols.map(symbol=><fieldset className="form-grid" key={symbol} disabled={busy}>
            <legend>{symbol} limits</legend>
            {contractCaps.map(([key,label,max,step])=><label key={key} className="field">{label}
              <input name={symbol+'_'+key} type="number" min={step} max={max} step={step} defaultValue={account.risk.symbols?.[symbol]?.[key]??''}/>
            </label>)}
            <ContractOrderControls symbol={symbol} risk={account.risk.symbols?.[symbol]}/>
            <label className="field">Required exchange margin mode<select name={symbol+'_margin_type'} defaultValue={account.risk.symbols?.[symbol]?.margin_type??'ISOLATED'}>
              <option value="ISOLATED">Isolated</option><option value="CROSSED">Cross</option>
            </select></label>
            <label className="field">Contract entry count<input name={symbol+'_entries'} type="number"
              min={2} max={5} defaultValue={account.risk.symbols?.[symbol]?.entries??''}/></label>
            <label className="field">Re-entry cooldown (seconds)<input name={symbol+'_cooldown_seconds'} type="number"
              min={0} max={3600} required defaultValue={account.risk.symbols?.[symbol]?.cooldown_seconds??0}/></label>
          </fieldset>)}
          <div className="button-row"><button className="primary" disabled={busy}>Save account and contract settings</button></div>
          <div className="form-grid futures-preflight">
            <label className="field">Contract to check
              <select value={contract} onChange={e=>{setContract(e.target.value as Symbol);setSignalId('');}}>
                {symbols.map(symbol=><option key={symbol} value={symbol}>{symbol}</option>)}
              </select>
            </label>
            <label className="field">Finalized A+B signal
              <select value={currentSignal?.id ?? ''} onChange={e=>setSignalId(e.target.value)}>
                <option value="">{candidates.length ? 'Choose a finalized signal' : 'No active signal on this contract'}</option>
                {candidates.map(row=><option key={row.id} value={row.id}>A+B · {row.side} · {new Date(row.issued_ms).toLocaleTimeString()}</option>)}
              </select>
            </label>
          </div>
          {!contractEnabled&&<p className="muted">Enable {contract} above and save the account settings to check this contract.</p>}
          <div className="button-row"><button className="secondary" type="button"
            disabled={busy||!account.risk.selected||!contractEnabled||!currentSignal}
            onClick={()=>currentSignal&&void mutate(ROOT+'/accounts/'+account.id+'/preflight/'+contract
              +'?'+new URLSearchParams({signal_id:currentSignal.id}),'POST')}>
            Check selected signal
          </button></div>
        </form>}
      </div>}
    </section>
    {!!status?.preflights.length&&<section className="panel">
      <div className="panel-head"><h2>Recent basket preflights</h2></div>
      <div className="table-wrap"><table>
        <thead><tr>{['Account','Contract','Source','Prepared','Entries','Quantity each','Order plan','Stop','Target','Trailing','Est. risk (USDT)','Status'].map(label=><th key={label}>{label}</th>)}</tr></thead>
        <tbody>{status.preflights.map(({id,account_id,created,signal,plan})=><tr key={id}>
          <td>{status.accounts.find(row=>row.id===account_id)?.name ?? 'Removed account'}</td>
          <td>{plan.symbol} {plan.side}</td><td>{signal.source_department==='AB' ? 'Departments A + B' : signal.source_department ? 'Department '+signal.source_department : 'Legacy'}</td><td>{new Date(created).toLocaleString()}</td>
          <td>{plan.entry_count}</td><td>{plan.quantity_per_entry??'Varies by order'}</td>
          <td>{plan.entry_orders ? plan.entry_orders.map((order,index)=><div key={index}>
            {orderLabels[order.kind]} · {order.quantity}{order.price&&' @ '+order.price}
          </div>) : plan.limit}</td><td>{plan.stop}</td>
          <td>{plan.target}</td><td>{plan.trailing_enabled ? plan.trailing_callback_percent+'%' : 'Off'}</td><td>{plan.estimated_risk_usdt}</td><td>{signal.expires_ms<=Date.now()?'Expired':'Prepared'}</td>
        </tr>)}</tbody>
      </table></div>
    </section>}

    {closing&&<div className="panel" role="region" aria-label="Confirm Binance basket closure">
      <h3>Close {closing.symbol} basket?</h3>
      <p>{status?.accounts.find(row=>row.id===closing.account_id)?.name ?? closing.account_id}
        {' · '}{closing.id.slice(0,12)}{' · '}Current exchange position {closing.position_quantity}</p>
      <div className="button-row">
        <button type="button" className="secondary" onClick={()=>setClosing(undefined)}>Cancel</button>
        <button type="button" className="danger-button" disabled={busy} onClick={()=>{
          void mutate(ROOT+'/accounts/'+encodeURIComponent(closing.account_id)+'/baskets/'+encodeURIComponent(closing.id)+'/close',
            'POST',undefined,'Closure requested. Waiting for exchange confirmation.');
          setClosing(undefined);
        }}>Request reduce-only close</button>
      </div>
    </div>}
    <BinanceAccounts api={api} operator={operator} usdmOnly/>
  </>;
}
