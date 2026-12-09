import {useEffect, useState} from 'react';

type Row = Record<string, any>;
type Api = (path:string, options?:RequestInit)=>Promise<any>;
const base = '/basket-engine/pairs';
const pairs = ['BTCUSD','BTCUSDT','XAUUSDT'];
const riskFields = [
  ['auto_lot','Automatic lot size','boolean'], ['fixed_lot','Fixed lot','number'],
  ['min_lot','Minimum lot','number'], ['max_lot','Maximum lot','number'],
  ['risk_percent','Risk percent','number'], ['trades_per_signal','Orders per signal','number'],
  ['max_spread_points','Pair spread limit (points)','optional'], ['max_slippage_points','Pair slippage limit (points)','optional'],
  ['custom_stop','Custom protective stop','boolean'], ['stop_value','Custom stop value','number'],
  ['target_rr','Target reward-to-risk','optional'], ['trailing_enabled','Trailing stop','boolean'],
  ['trailing_activation','Trailing activation','number'], ['trailing_distance','Trailing distance','number'],
  ['trailing_min_change','Trailing step','number'], ['trailing_interval_seconds','Trailing interval (seconds)','number'],
  ['break_even_enabled','Break-even','boolean'], ['break_even_activation','Break-even activation','number'],
  ['break_even_offset','Break-even offset','number'], ['profit_target','Basket profit target','number'],
  ['max_loss','Basket loss cap','number'], ['max_holding_seconds','Maximum holding time (seconds)','number'],
  ['max_active_baskets','Maximum active baskets per account and pair','number'],
  ['max_exposure_units','Account-pair exposure cap (base units)','number'],
] as const;
const time = (value?: number)=>value ? new Date(value).toLocaleTimeString() : '—';
const valueText = (value:unknown)=>value == null ? '—' : String(value);

export function PairBasketDashboard({api,operator,openExecution,openGold}:{
  api:Api, operator:boolean, openExecution:()=>void, openGold:()=>void
}){
  const [data,setData]=useState<Row>(),[draft,setDraft]=useState<Row>(),[error,setError]=useState('');
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState('');
  const [positionDraft,setPositionDraft]=useState<Row>();
  const [scope,setScope]=useState<'global'|'pair'|'account'|'account-pair'>('global');
  const [riskPair,setRiskPair]=useState('BTCUSD'),[riskAccount,setRiskAccount]=useState('');
  useEffect(()=>{
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function poll(){
      try{const next=await api(base,{signal:controller.signal});if(!controller.signal.aborted)setData(next);}
      catch(e){if(!controller.signal.aborted)setError((e as Error).message);}
      finally{if(!controller.signal.aborted)timer=setTimeout(poll,2500);}
    }
    void poll();
    return()=>{controller.abort();clearTimeout(timer);};
  },[api]);
  const config=draft||data?.config;
  if(!config)return <p role="status">{error||'Loading basket pair routing…'}</p>;
  const accounts:Row[]=data?.accounts||[], baskets:Row[]=data?.baskets||[];
  const selectedAccount=riskAccount||config.default_account||accounts[0]?.id||'';
  const modeAccounts=accounts.filter(a=>a.mode===config.mode);
  const live=userMode(config.mode);
  const effective={...config.defaults,...config.account_overrides[selectedAccount],...config.pair_overrides[riskPair],
    ...config.account_pair_overrides[selectedAccount]?.[riskPair]};
  const target=scope==='global'?config.defaults:scope==='pair'?config.pair_overrides[riskPair]||{}:
    scope==='account'?config.account_overrides[selectedAccount]||{}:config.account_pair_overrides[selectedAccount]?.[riskPair]||{};
  const update=(changes:Row)=>setDraft({...config,...changes});
  function changeRisk(key:string,value:unknown,inherit=false){
    const next={...target};
    if(inherit)delete next[key];else next[key]=value;
    if(scope==='global')update({defaults:next});
    else if(scope==='pair')update({pair_overrides:{...config.pair_overrides,[riskPair]:next}});
    else if(scope==='account')update({account_overrides:{...config.account_overrides,[selectedAccount]:next}});
    else update({account_pair_overrides:{...config.account_pair_overrides,[selectedAccount]:
      {...config.account_pair_overrides[selectedAccount],[riskPair]:next}}});
  }
  async function save(enabled:boolean){
    if(enabled&&!window.confirm('Enable automatic '+live+' basket orders on the selected accounts and pairs?'))return;
    const {revision,changed_ms,...body}=config;
    setBusy(true);setError('');setNotice('');
    try{
      setData(await api(base,{method:'PUT',body:JSON.stringify({...body,enabled,confirmed:enabled})}));
      setDraft(undefined);setNotice(enabled?'Basket routing enabled.':'Basket routing saved with entries off.');
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  async function close(request:Row){
    if(!window.confirm('Request broker closure of these managed basket positions?'))return;
    setBusy(true);setError('');setNotice('');
    try{const result=await api(base+'/close',{method:'POST',body:JSON.stringify({...request,confirmed:true})});
      setNotice(result.close_requested?result.close_requested+' basket close requests queued.':'No matching open baskets.');
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  async function stop(){
    setBusy(true);setError('');setNotice('');
    try{setData(await api(base+'/stop',{method:'POST',body:'{}'}));setNotice('New A/B entries stopped.');}
    catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  async function positionAction(b:Row,p:Row,action:string,changes:Row={}){
    if(action==='CLOSE'&&!window.confirm('Request closure of MT5 ticket '+p.ticket+' on '+b.account+'?'))return;
    setBusy(true);setError('');setNotice('');
    try{await api(base+'/position',{method:'POST',body:JSON.stringify({account_id:b.account_id,basket_id:b.id,
      ticket:p.ticket,action,idempotency_key:crypto.randomUUID(),confirmed:true,...changes})});
      setPositionDraft(undefined);setNotice(action==='PROTECTION'?'Position settings saved.':'Broker request queued.');
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  const flip=(rows:string[],v:string)=>rows.includes(v)?rows.filter(x=>x!==v):[...rows,v];
  return <div className="basket-dashboard">
    {error&&<p className="form-error" role="alert">{error.replaceAll('_',' ')}</p>}
    {notice&&<p role="status">{notice}</p>}
    {data?.error&&<p role="alert">A/B signal processing reported {data.error}.</p>}
    <section className="panel" aria-label="A/B routing controls">
      <div className="panel-head"><div><h2>Department A/B basket routing</h2><p>BTC and XAUUSDT signals route to exact MT5 contracts on selected accounts.</p></div>
        <strong>{data?.config?.enabled?data.config.mode+' entries enabled':'Entries off'}</strong></div>
      <div className="calculator">
        <div className="form-grid three">
          <label className="field"><span>Execution mode</span><select value={config.mode} disabled={!operator||busy}
            onChange={e=>update({mode:e.target.value,accounts:[],default_account:''})}><option>DEMO</option><option>LIVE</option></select></label>
          <label className="field"><span>Conflict policy</span><select value={config.policy} disabled={!operator||busy} onChange={e=>update({policy:e.target.value})}>
            <option value="AGREEMENT">Agreement only</option><option value="INDEPENDENT">Independent departments</option>
            <option value="LATEST">Latest valid signal</option><option value="PRIORITY">Department priority</option></select></label>
          <label className="field"><span>Priority department</span><select value={config.priority} disabled={!operator||busy||config.policy!=='PRIORITY'}
            onChange={e=>update({priority:e.target.value})}><option>A</option><option>B</option></select></label>
        </div>
        <div className="button-row" role="group" aria-label="Trading pair selection">
          {pairs.map(pair=><button className="secondary" key={pair} role="switch" aria-checked={config.pairs.includes(pair)}
            disabled={!operator||busy} onClick={()=>update({pairs:flip(config.pairs,pair)})}>{pair}</button>)}
          <button className="secondary" onClick={openGold}>XAUUSD · Department C controls</button>
        </div>
        <div className="button-row">
          <button className="secondary" disabled={!operator||busy} onClick={()=>update({accounts:modeAccounts.map(a=>a.id)})}>Select all {config.mode} accounts</button>
          <button className="secondary" disabled={!operator||busy} onClick={()=>update({accounts:[]})}>Deselect all accounts</button>
          <button className="secondary" onClick={openExecution}>Review account authorization</button>
        </div>
        <label className="field"><span>Default account for settings</span><select value={config.default_account} disabled={!operator||busy}
          onChange={e=>update({default_account:e.target.value})}><option value="">Use first account</option>
          {accounts.map(a=><option key={a.id} value={a.id}>{a.nickname}</option>)}</select></label>
        <div className="button-row">
          {data?.config?.enabled&&<button className="danger-button" disabled={!operator||busy} onClick={()=>void stop()}>Stop new A/B entries</button>}
          <button className="secondary" disabled={!operator||busy} onClick={()=>void save(false)}>Save with entries off</button>
          <button className="primary" disabled={!operator||busy||!config.accounts.length||!config.pairs.length} onClick={()=>void save(true)}>
            {data?.config?.enabled?'Apply and enable selected routes':'Enable selected routes'}</button>
        </div>
      </div>
    </section>
    <section className="panel" aria-label="MT5 account selection">
      <div className="panel-head"><h2>MT5 accounts</h2><strong>{config.accounts.length} selected</strong></div>
      <div className="account-list">{accounts.map(a=><article key={a.id} className="account-card">
        <div className="account-card-title"><div><h3>{a.nickname} · {a.login}</h3><p>{a.broker} · {a.server} · {a.mode}</p></div>
          <button className="secondary" role="switch" aria-label={'Enable '+a.nickname} aria-checked={config.accounts.includes(a.id)}
            disabled={!operator||busy||config.mode!==a.mode} onClick={()=>update({accounts:flip(config.accounts,a.id)})}>
            {config.accounts.includes(a.id)?'Selected':'Off'}</button></div>
        <dl className="execution-facts">{[['Connection',a.status?.replaceAll('_',' ')],['Permission',!a.permission?'MT5 verification required':a.authorized?'Verified and authorized':'Authorize this account in Live Execution'],
          ['Balance',a.balance],['Equity',a.equity],['Free margin',a.margin_free],['Currency',a.currency]].map(([label,v])=>
          <div key={label}><dt>{label}</dt><dd>{valueText(v)}</dd></div>)}</dl>
        {!!a.risk_status?.reasons?.length&&<p className="form-error">Last MT5 risk check: {a.risk_status.reasons
          .map((reason:string)=>reason.replaceAll('_',' ')).join(' · ')}</p>}
        <div className="form-grid three">{pairs.map(pair=>{
          const selected=config.mappings[a.id]?.[pair]||'';
          const options:string[]=a.contract_options?.[pair]||[];
          const invalid=!!selected&&!options.includes(selected);
          const tick=a.pair_quotes?.[pair];
          const preferred=options.includes(pair)?pair:options.length===1?options[0]:null;
          return <label className="field" key={pair}><span>{pair} broker symbol</span>
          <select value={selected} disabled={!operator||busy}
            onChange={e=>{const map={...config.mappings[a.id]};if(e.target.value)map[pair]=e.target.value;else delete map[pair];
              update({mappings:{...config.mappings,[a.id]:map}});}}>
            <option value="">{preferred?'Automatic · '+preferred:options.length?'Choose a verified broker contract':'No verified subscribed contract'}</option>
            {invalid&&<option value={selected} disabled>{selected} · incompatible saved mapping</option>}
            {options.map(symbol=><option key={symbol}>{symbol}</option>)}
          </select>
          {invalid&&<small className="form-error">Choose Automatic or a verified contract to clear the incompatible mapping.</small>}
          {tick&&(!draft||selected===(data?.config?.mappings?.[a.id]?.[pair]||''))&&
            <small className={tick.spread_points>tick.spread_limit?'form-error':'muted'}>
              Last spread {tick.spread_points} pts · limit {tick.spread_limit} pts · {time(tick.at_ms)}
            </small>}
        </label>;})}</div>
        {operator&&baskets.some(b=>b.account_id===a.id&&b.state!=='CLOSED')&&<button className="danger-button" disabled={busy}
          onClick={()=>void close({account_id:a.id})}>Close managed account baskets</button>}
      </article>)}</div>
    </section>
    <section className="panel" aria-label="Pair risk settings">
      <div className="panel-head"><h2>Risk and protection</h2></div>
      <div className="calculator">
        <div className="form-grid three">
          <label className="field"><span>Settings scope</span><select value={scope} onChange={e=>setScope(e.target.value as typeof scope)}>
            <option value="global">Global</option><option value="account">Account</option><option value="pair">Pair</option><option value="account-pair">Account and pair</option>
          </select></label>
          <label className="field"><span>Settings account</span><select value={selectedAccount} onChange={e=>setRiskAccount(e.target.value)}>
            {accounts.map(a=><option key={a.id} value={a.id}>{a.nickname}</option>)}</select></label>
          <label className="field"><span>Settings pair</span><select value={riskPair} onChange={e=>setRiskPair(e.target.value)}>
            {pairs.map(pair=><option key={pair}>{pair}</option>)}</select></label>
        </div>
        <div className="form-grid three">
          {riskFields.map(([key,label,kind])=><label className="field" key={key}><span>{label}</span>
            {kind==='boolean'?<select disabled={!operator||busy} value={target[key]===undefined?'inherit':String(target[key])}
              onChange={e=>changeRisk(key,e.target.value==='true',e.target.value==='inherit')}>
              {scope!=='global'&&<option value="inherit">Inherit · {effective[key]?'On':'Off'}</option>}<option value="true">On</option><option value="false">Off</option>
            </select>:<input type="number" min="0" step="any" disabled={!operator||busy} value={target[key]??''}
              placeholder={valueText(effective[key])} onChange={e=>changeRisk(key,e.target.value===''?null:Number(e.target.value),
                e.target.value===''&&scope!=='global')}/>}</label>)}
          <label className="field"><span>Stop method</span><select disabled={!operator||busy} value={target.stop_mode||'inherit'}
            onChange={e=>changeRisk('stop_mode',e.target.value,e.target.value==='inherit')}>
            {scope!=='global'&&<option value="inherit">Inherit · {effective.stop_mode}</option>}
            <option value="PRICE_DISTANCE">Price distance</option><option value="PERCENT">Percent</option><option value="RISK_BUDGET">Cash risk</option></select></label>
          <label className="field"><span>Lot sizing basis</span><select disabled={!operator||busy} value={target.risk_basis||'inherit'}
            onChange={e=>changeRisk('risk_basis',e.target.value,e.target.value==='inherit')}>
            {scope!=='global'&&<option value="inherit">Inherit · {effective.risk_basis}</option>}
            <option value="EQUITY">Equity</option><option value="BALANCE">Balance</option></select></label>
        </div>
        <p className="muted">With custom stops off, the validated source stop sets the broker protection distance. Pair settings are saved using the routing controls above.</p>
      </div>
    </section>
    <section className="panel" aria-label="Signal filter monitor"><div className="panel-head"><h2>A/B signal filter</h2></div>
      <div className="table-wrap"><table><thead><tr><th>Department</th><th>Source market</th><th>Selected pair</th><th>Side</th><th>Issued</th><th>Decision</th></tr></thead>
        <tbody>{(data?.monitor||[]).map((row:Row,i:number)=><tr key={i}><td>{row.source_department}</td><td>{row.source_symbol}</td>
          <td>{row.pair}</td><td>{row.side}</td><td>{time(row.issued_ms)}</td><td>{row.reason.replaceAll('_',' ')}</td></tr>)}</tbody></table></div>
      {!data?.monitor?.length&&<p className="muted">Waiting for current Department A/B signals.</p>}
    </section>
    <section className="panel" aria-label="Managed Department A/B baskets"><div className="panel-head"><h2>Positions and execution history</h2></div>
      <div className="button-row"><button className="secondary" disabled={!operator||busy}
        onClick={()=>void close({selected_accounts:true})}>Close managed baskets for selected accounts</button>
        {pairs.map(pair=><button className="secondary" key={pair} disabled={!operator||busy}
        onClick={()=>void close({pair})}>Close selected accounts · {pair}</button>)}</div>
      <div className="account-list">{baskets.map(b=><article className="account-card" key={b.id}>
        <div className="account-card-title"><div><h3>{b.account} · {b.symbol} · {b.side}</h3>
          <p>{b.broker} · Department {b.source_department} · {b.source_id}</p></div><strong>{b.state}</strong></div>
        <p>Net P/L {valueText(b.metrics.net_pnl)} · {b.reason?.replaceAll('_',' ')||'Broker reconciliation'}</p>
        {!!b.positions.length&&<div className="table-wrap"><table><thead><tr><th>Ticket</th><th>Entry</th><th>Current</th><th>Lots</th><th>Stop</th><th>Target</th><th>Profit</th><th>Protection</th>{operator&&<th>Actions</th>}</tr></thead>
          <tbody>{b.positions.map((p:Row)=><tr key={p.ticket}><td>{p.ticket}</td><td>{p.price_open}</td><td>{p.price_current}</td><td>{p.volume}</td><td>{p.sl}</td><td>{p.tp||'—'}</td><td>{p.profit}</td>
            <td>Trailing {p.trailing_enabled?'on':'off'} · break-even {p.break_even_enabled?'on':'off'}</td>
            {operator&&<td><div className="button-row">
              <button className="secondary" disabled={busy} onClick={()=>setPositionDraft({basket:b,ticket:p.ticket,
                stop_loss:p.sl||'',take_profit:p.tp||''})}>Edit stop and target</button>
              <button className="secondary" disabled={busy} onClick={()=>void positionAction(b,p,'PROTECTION',
                {trailing_enabled:!p.trailing_enabled})}>{p.trailing_enabled?'Disable':'Enable'} trailing</button>
              <button className="secondary" disabled={busy} onClick={()=>void positionAction(b,p,'PROTECTION',
                {break_even_enabled:!p.break_even_enabled})}>{p.break_even_enabled?'Disable':'Enable'} break-even</button>
              <button className="danger-button" disabled={busy} onClick={()=>void positionAction(b,p,'CLOSE')}>Close ticket</button>
            </div></td>}</tr>)}</tbody></table></div>}
        {operator&&b.state!=='CLOSED'&&<button className="danger-button" disabled={busy} onClick={()=>void close({basket_id:b.id})}>Close managed basket</button>}
        {!!b.commands.length&&<details><summary>Broker requests and results</summary>{b.commands.map((c:Row)=><p key={c.id}>{c.created} · {c.action} · {c.state} · {c.reason}</p>)}</details>}
      </article>)}</div>
      {positionDraft&&<form className="calculator" onSubmit={e=>{e.preventDefault();void positionAction(
        positionDraft.basket,{ticket:positionDraft.ticket},'MODIFY',{
          stop_loss:positionDraft.stop_loss?Number(positionDraft.stop_loss):null,
          take_profit:positionDraft.take_profit?Number(positionDraft.take_profit):null});}}>
        <h3>Edit MT5 ticket {positionDraft.ticket}</h3>
        <div className="form-grid">
          <label className="field"><span>Stop loss</span><input type="number" min="0" step="any" value={positionDraft.stop_loss}
            onChange={e=>setPositionDraft({...positionDraft,stop_loss:e.target.value})}/></label>
          <label className="field"><span>Take profit</span><input type="number" min="0" step="any" value={positionDraft.take_profit}
            onChange={e=>setPositionDraft({...positionDraft,take_profit:e.target.value})}/></label>
        </div>
        <div className="button-row"><button type="submit" className="primary" disabled={busy}>Request broker update</button>
          <button type="button" className="secondary" onClick={()=>setPositionDraft(undefined)}>Cancel</button></div>
      </form>}
    </section>
  </div>;
}

function userMode(mode:string){
  return mode==='LIVE'?'real-money':'demo';
}
