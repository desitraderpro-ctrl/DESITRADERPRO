import { useEffect, useRef, useState } from 'react';
import { Layers, Pause, Play, ShieldCheck, X, RotateCcw } from 'lucide-react';

type Row = Record<string, any>;
type Api = (path: string, options?: RequestInit) => Promise<any>;
const readable = (s: string) => s.replaceAll('_', ' ');
const messages: Record<string,string> = {
 BASKET_DEMO_ACCEPTANCE_REQUIRED:'Complete the broker demo basket test before starting the engine.',
 DEMO_TEST_REQUIRES_TWO_POSITION_ACCOUNT_LIMIT:'The demo test needs permission for two positions per symbol. Review this account’s limits in Risk Center.',
 BASKET_BROKER_CHECKS_REQUIRED:'Refresh broker checks before running the demo test.',
 BASKET_DEMO_PREREQUISITES_REQUIRED:'Complete the demo readiness checks before running the test.',
 STALE_QUOTE:'The broker quote is stale. Wait for fresh market quotes before running the demo test.',
 SPREAD_LIMIT:'The broker spread exceeds this account’s limit. The test cannot submit an order.',
 BASKET_SPREAD_LIMIT:'The broker spread exceeds this strategy’s limit. The test cannot submit an order.',
 GLOBAL_PAUSE:'Trading is paused. Resume the account’s Auto Bot in Live Execution.',
 AUTO_TRADING_OFF:'This account’s Auto Bot is OFF. Enable it in Live Execution.',
 ACCOUNT_AUTHORIZATION_REQUIRED:'Account execution is not authorized. Review and authorize this demo account in Live Execution.',
 DEMO_BASKET_TEST_ALREADY_RUNNING:'A demo verification is already running. Follow its progress below.',
 BASKET_DEMO_MARKET_HISTORY_REQUIRED:'Fresh closed M5 candles are required before creating a demo test.',
 BASKET_DEMO_SIGNAL_REQUIRED:'The selected strategy has no valid initial signal. No demo cycle was created.',
 BASKET_DEMO_TWO_LAYER_RISK:'Two protected layers exceed the basket risk budget. No demo cycle was created.',
 BASKET_DEMO_VOLUME_REQUIRED:'Two layers do not fit the broker volume or account lot caps.',
 BASKET_DEMO_MARGIN_REQUIRED:'Available margin cannot support both protected demo layers.',
 BASKET_DEMO_POSITION_CAPACITY:'Existing positions or orders consume the slots needed for two demo layers.',
};
const friendly = (s: string) => messages[s] || s;
const strategies = ['TREND', 'PULLBACK', 'BREAKOUT', 'MEAN_REVERSION', 'HEDGE'];
const defaults: Row = {strategy:'TREND',sizing:'FIXED',lot:0.01,equity_lots_per_1000:0.001,
 max_layers:2,max_lots:0.03,risk_percent:0.25,min_distance_atr:0.5,max_distance_atr:3,stop_atr:2,
 target_cash:5,max_loss_cash:10,trailing_activation:3,trailing_distance:1,break_even_activation:2,
 max_duration_seconds:14400,reversal_exit:true,volatility_exit:true,max_spread_points:30};

export function BasketDashboard({accounts, api, operator, openExecution}: {accounts: Row[], api: Api, operator: boolean, openExecution?:()=>void}) {
 const [aid,setAid]=useState(''),[data,setData]=useState<Row>({}),[busy,setBusy]=useState(false);
 const [error,setError]=useState(''),[notice,setNotice]=useState(''),[selected,setSelected]=useState('');
 const [settings,setSettings]=useState<Row>({symbols:[],strategies:[defaults],max_open_baskets:2,
  max_correlated_risk_percent:0.5,correlation_groups:[],emergency_policy:'CANCEL_PENDING'});
 const [strategy,setStrategy]=useState('TREND'),[symbol,setSymbol]=useState('');
 const [confirmation,setConfirmation]=useState<{action:string,title:string,text:string}|null>(null);
 const dialog=useRef<HTMLDialogElement>(null),initialized=useRef(''),current=useRef(aid);
 current.current=aid;
 useEffect(()=>{if(!aid&&accounts.length)setAid(accounts[0].id);},[accounts,aid]);
 useEffect(()=>{
  if(!aid)return;
  let live=true;const controller=new AbortController();let timer:ReturnType<typeof setTimeout>;
  setData({});setSelected('');setError('');setNotice('');
  const load=async()=>{
   try {const result=await api(`/accounts/${aid}/baskets`,{signal:controller.signal});
    if(live){setData(result);if(initialized.current!==aid&&result.settings){
     setSettings(result.settings);setStrategy(result.settings.strategies[0]?.strategy||'TREND');
     setSymbol(result.settings.symbols[0]||'');initialized.current=aid;
    }}
   }catch(e){if(live)setError((e as Error).message);}finally{if(live)timer=setTimeout(load,2000);}
  };void load();return()=>{live=false;controller.abort();clearTimeout(timer);};
 },[aid,api]);
 useEffect(()=>{if(confirmation)dialog.current?.showModal();else dialog.current?.close();},[confirmation]);
 const account=accounts.find(a=>a.id===aid),currency=account?.snapshot?.account?.currency||'USD';
 const cash=(v:any)=>v==null?'—':new Intl.NumberFormat('en-US',{style:'currency',currency}).format(Number(v));
 const overview=data.overview||{},baskets:Row[]=data.baskets||[],control=data.control||{};
 const currentBasket=baskets.find(b=>b.id===selected),cfg=settings.strategies.find((s:Row)=>s.strategy===strategy)||defaults;
 const ready=data.readiness||{},test=ready.test;
 const setup=ready.setups?.find((s:Row)=>s.symbol===symbol&&s.strategy===strategy);
 const testChecks=setup?.checks||ready.checks||[];
 const testRunning=!!test&&test.state!=='CLOSED';
 const unsaved=!!data.settings&&JSON.stringify(settings)!==JSON.stringify(data.settings);
 const canTest=!!symbol&&!unsaved&&!testRunning&&(ready.setups?!!setup?.can_test:ready.can_test===true);
 const selectedQuote=setup?.quote||ready.broker_preflight?.symbols?.[symbol];
 const entryPlan=setup?.entry_plan;
 const otherEngineBlockers=(ready.engine_checks||[]).filter((c:Row)=>c.id!=='basket_acceptance'&&!c.passed);
 const testBlockers=testChecks.filter((c:Row)=>!c.passed);
 const effectiveSpread=selectedQuote?.effective_spread_cap_points??Math.min(selectedQuote?.spread_cap_points??cfg.max_spread_points,cfg.max_spread_points);
 let verificationStatus='Broker basket verification is required before starting the engine.';
 if(unsaved)verificationStatus='Save the reviewed basket setup before verification. Checks use the saved limits.';
 else if(testRunning)verificationStatus=`Demo verification ${readable(test.state)}: ${test.layers} / 2 confirmed layers. ${test.reasons?.map(readable).join(' · ')||'Following broker execution progress.'}`;
 else if(selectedQuote?.reasons?.includes('STALE_QUOTE'))verificationStatus=`${symbol}: the latest broker quote is ${Math.max(0,selectedQuote.quote_age_ms/1000).toFixed(0)} seconds old; the limit is ${selectedQuote.max_quote_age_ms??500} ms. Verification is waiting for fresh broker quotes.`;
 else if(selectedQuote?.reasons?.some((s:string)=>['SPREAD_LIMIT','BASKET_SPREAD_LIMIT'].includes(s)))verificationStatus=`${symbol}: current spread ${selectedQuote.spread_points} points exceeds the effective ${effectiveSpread}-point limit. Demo verification is blocked by the saved spread limits.`;
 else if(testBlockers.some((c:Row)=>c.id==='market_history'))verificationStatus=`${symbol}: fresh closed M5 history is unavailable. The broker worker must receive current candles before verification.`;
 else if(testBlockers.some((c:Row)=>c.id==='test_risk')&&entryPlan?.two_layer_stop_risk!=null)verificationStatus=`${symbol}: estimated stop risk for two layers is ${cash(entryPlan.two_layer_stop_risk)} against a ${cash(entryPlan.basket_risk_budget)} basket budget. The test cannot open both layers within these limits.`;
 else if(testBlockers.some((c:Row)=>c.id==='strategy_signal'))verificationStatus=`${symbol} / ${readable(strategy)}: no valid initial signal is confirmed${entryPlan?.regime?` (${readable(entryPlan.regime)})`:''}. Verification will become available after the strategy checks pass.`;
 else if(testBlockers.length)verificationStatus=`Verification still requires: ${testBlockers.map((c:Row)=>c.label).join('; ')}.`;
 else if(canTest)verificationStatus='The selected demo setup is eligible. Run demo verification to obtain two broker-confirmed layers and verify their liquidation.';
 const testText=`Use ${symbol} / ${readable(strategy)} on demo account ${account?.login}. The test waits for a valid initial setup and a confirmed favorable layer, then closes its basket. All existing account risk limits apply.`;
 const patch=(key:string,value:any)=>setSettings(s=>({...s,strategies:s.strategies.map((c:Row)=>c.strategy===strategy?{...c,[key]:value}:c)}));
 async function act(action:string,body:Row={},method='POST'){
  const target=aid;setBusy(true);setError('');setNotice('');
  try {await api(`/accounts/${target}/baskets/${action}`,{method,body:JSON.stringify(body)});
   const result=await api(`/accounts/${target}/baskets`);
   if(current.current===target){setData(result);setNotice(action.includes('close')?'Closing requested. Broker verification is pending.':
    action==='demo-test'?'Demo test is analyzing the market. Two confirmed layers and liquidation are required to pass.':
    action==='preflight'?'Broker refresh requested. Readiness will update when the account worker finishes. No order was submitted.':'Basket controls updated.');}
  }catch(e){if(current.current===target)setError(friendly((e as Error).message));}finally{setBusy(false);}
 }
 function confirm(action:string,title:string,text:string){setConfirmation({action,title,text});}
 const fields:[string,string,number][]=[['lot','Fixed lots',0.01],['max_layers','Maximum layers',1],
  ['max_lots','Basket lot cap',0.01],['risk_percent','Basket risk %',0.05],['min_distance_atr','Minimum distance / ATR',0.1],
  ['max_distance_atr','Maximum distance / ATR',0.1],['stop_atr','Protective stop / ATR',0.1],
  ['target_cash',`Target / ${currency}`,1],['max_loss_cash',`Maximum loss / ${currency}`,1],
  ['trailing_activation','Trailing activation',1],['trailing_distance','Trailing distance',0.1],
  ['break_even_activation','Break-even activation',1],['max_duration_seconds','Maximum duration / seconds',60],
  ['max_spread_points','Maximum spread / points',1],['equity_lots_per_1000','Equity lots per 1,000',0.001]];
 return <div className="basket-dashboard">
  <section className="panel basket-command"><div className="basket-heading"><span className="basket-emblem"><Layers aria-hidden="true" size={24}/></span>
   <div><p className="eyebrow">MULTI-POSITION MANAGEMENT</p><h2>AI Basket Engine</h2><p>Confirmed layers. Unified exits. Account-scoped risk.</p></div>
   <span className={'badge '+(control.operational?'blue':'gold')}>{control.operational?'RUNNING':control.enabled?'ENTRIES BLOCKED':'STOPPED'}</span></div>
   <div className="basket-controls"><label className="field"><span>Basket account</span><select aria-label="Basket account" value={aid} onChange={e=>{initialized.current='';setAid(e.target.value);}}>
    <option value="">Select account</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.nickname} · {a.mode} · {a.login}</option>)}</select></label>
    <button className={control.enabled?'secondary':'primary'} disabled={!operator||busy||!aid||(!control.enabled&&(!data.acceptance?.passed||ready.can_start===false))} aria-describedby="basket-start-heading" onClick={()=>act('switch',{enabled:!control.enabled})}>
     {control.enabled?<Pause size={16} aria-hidden="true"/>:<Play size={16} aria-hidden="true"/>}{control.enabled?'Stop engine':'Start engine'}</button>
    <button className="secondary" disabled={!operator||busy||!aid} aria-pressed={!!control.layering_paused} onClick={()=>act('layering',{enabled:!!control.layering_paused})}>{control.layering_paused?'Resume layering':'Pause layering'}</button>
    <button className="danger-button" disabled={!operator||busy||!overview.active} onClick={()=>confirm('close-all','Close account baskets?',`Close only recorded basket positions on ${account?.nickname}. Entries stop immediately; closure requires broker-confirmed transactions.`)}>Close account baskets</button>
   </div>
   <p className="muted"><ShieldCheck size={16} aria-hidden="true"/> {data.acceptance?.passed?'Broker demo basket acceptance verified.':'Broker basket verification is still required.'} {otherEngineBlockers.length?`Activation also requires: ${otherEngineBlockers.map((c:Row)=>c.label).join('; ')}.`:'Account execution controls are ready.'}</p>
   {account&&<div className="basket-readiness" aria-labelledby="basket-start-heading">
    <h3 id="basket-start-heading">Engine activation checks</h3>
    <p>Start requires completed basket verification, account authorization, Auto Bot ON and trading resumed. Saving account risk limits revokes authorization and pauses trading.</p>
    <div className="basket-readiness-checks">{(ready.engine_checks||[]).map((c:Row)=><div key={c.id}><span>{c.label}</span><span className={'badge '+(c.passed?'blue':'gold')}>{c.passed?'READY':'REQUIRED'}</span></div>)}</div>
    {!data.acceptance?.passed&&<div className="alert info" id="basket-verification-status" role="status"><b>Why basket verification is required</b><p>{verificationStatus}</p>
     <div className="button-row"><button className="primary" disabled={!operator||busy||account.mode!=='DEMO'||!canTest} onClick={()=>confirm('demo-test','Run broker demo basket test?',testText)}>Run demo verification</button><button className="secondary" disabled={!operator||busy} onClick={()=>act('preflight')}>Refresh broker checks</button><button className="secondary" disabled={!operator||busy} onClick={()=>{const target=document.getElementById('basket-demo-setup');target?.scrollIntoView({block:'start',behavior:'auto'});target?.focus();}}>Review demo test setup</button></div>
    </div>}
    {openExecution&&<button className="secondary" onClick={openExecution}>Open execution controls</button>}
   </div>}
   {!data.acceptance?.passed&&account&&<div className="basket-readiness" aria-labelledby="basket-acceptance-heading">
    <h3 id="basket-acceptance-heading">Complete demo verification first</h3>
    <p>READY below means the selected test’s prerequisites pass. Verification passes only after two broker-confirmed entry layers and verified liquidation. The test still waits for a valid signal and checks stop risk and margin before each order.</p>
    <div className="form-grid"><label className="field"><span>Verification symbol</span><select aria-label="Verification symbol" value={symbol} disabled={busy||testRunning} onChange={e=>setSymbol(e.target.value)}><option value="">Select configured symbol</option>{(data.settings?.symbols||[]).map((s:string)=><option key={s}>{s}</option>)}</select></label>
     <label className="field"><span>Verification strategy</span><select aria-label="Verification strategy" value={strategy} disabled={busy||testRunning} onChange={e=>setStrategy(e.target.value)}>{(data.settings?.strategies||[]).map((s:Row)=><option key={s.strategy}>{s.strategy}</option>)}</select></label></div>
    <div className="basket-readiness-checks">{testChecks.map((c:Row)=><div key={c.id}><span>{c.label}</span><span className={'badge '+(c.passed?'blue':'gold')}>{c.passed?'READY':'REQUIRED'}</span></div>)}</div>
    {entryPlan?.two_layer_stop_risk!=null&&<p className="muted">Two planned layers: {entryPlan.planned_volume} lots each · Estimated protective stop risk {cash(entryPlan.two_layer_stop_risk)} · Basket risk budget {cash(entryPlan.basket_risk_budget)} · Estimated margin {cash(entryPlan.two_layer_margin)}</p>}
    {selectedQuote&&<p className="muted"><b>{symbol} / {readable(strategy)}</b> · {selectedQuote.quote_age_ms==null?'Quote unavailable':`Quote age at check ${Math.max(0,selectedQuote.quote_age_ms/1000).toFixed(1)}s`} · {selectedQuote.spread_points==null?'Spread unavailable':`Spread ${selectedQuote.spread_points} points · Account cap ${selectedQuote.spread_cap_points} · Strategy cap ${selectedQuote.strategy_spread_cap_points??cfg.max_spread_points} · Effective cap ${selectedQuote.effective_spread_cap_points??Math.min(selectedQuote.spread_cap_points,cfg.max_spread_points)}`}{selectedQuote.reasons?.length?` · ${selectedQuote.reasons.map(friendly).join(' ')}`:''}</p>}
    {unsaved&&<p className="form-error">Save basket configuration before running verification. Checks use the saved limits.</p>}
    {test&&<div className="alert info" role="status"><b>Demo verification: {readable(test.state)}</b><p>{test.layers} / 2 broker-confirmed layers · {test.state==='CLOSED'?'Previous test ended. Acceptance requires two confirmed layers and verified closing deals.':test.reasons?.map(readable).join(' · ')||'Waiting for the account worker'}{test.last_error?` · ${friendly(test.last_error)}`:''}</p>{testRunning&&<button className="secondary" disabled={!operator||busy} onClick={()=>confirm('switch','Stop demo verification?','Stop new test entries and close only its recorded basket positions. Closure requires broker reconciliation.')}>Stop demo verification</button>}</div>}
   </div>}
  </section>
  {error&&<div className="form-error" role="alert">{error}</div>}{notice&&<div className="alert info" role="status">{notice}</div>}
  <div className="metric-grid basket-metrics">{[['Active baskets',overview.active??0],['Closed baskets',overview.closed??0],['Win rate',overview.win_rate==null?'—':overview.win_rate.toFixed(1)+'%'],['Realized P&L',cash(overview.realized)],['Floating P&L',cash(overview.floating)]].map(([label,value])=><div className="metric" key={label as string}><span>{label}</span><strong>{value}</strong><small>{label==='Win rate'?`${overview.winning||0} winning · ${overview.losing||0} losing`:'Selected account'}</small></div>)}</div>
  <section className="panel"><div className="panel-head"><div><h2>Basket cycles</h2><p>Each cycle retains its own execution history and broker identifiers.</p></div><span className="badge">{baskets.length} cycles</span></div>
   {!baskets.length?<div className="empty"><Layers size={32} aria-hidden="true"/><h3>No basket cycles yet</h3><p>Configure broker symbols and a strategy below. Start the demo test to verify entries, layering, and liquidation.</p></div>:
    <div className="basket-grid">{baskets.map(b=>{const p=b.payload,m=p.metrics||{};return <article className={'basket-card '+(selected===b.id?'selected':'')} key={b.id}>
     <div className="basket-card-head"><h3>{b.symbol} <small>{p.side||'Analyzing'}</small></h3><span className={'badge '+(b.state==='CLOSED'?'blue':'gold')}>{readable(b.state)}</span></div>
     <p className="basket-id">{b.id}</p><p>{readable(b.strategy)} · {p.layers} layers · {m.total_lots||0} lots</p>
     <strong className="basket-pnl">{cash(b.state==='CLOSED'?p.realized_pnl:m.net_pnl)}</strong>
     <div className="basket-values"><span>Target <b>{cash(p.config.target_cash)}</b></span><span>Loss cap <b>{cash(p.config.max_loss_cash)}</b></span><span>Weighted entry <b>{m.weighted_entry?.toPrecision(7)||'—'}</b></span><span>Adverse excursion <b>{cash(p.mae)}</b></span></div>
     {p.last_error&&<p className="form-error">{readable(p.last_error)}</p>}
     <p className="muted">{p.last_decision?.reasons?.length?p.last_decision.reasons.map(readable).join(' · '):p.exit_reason?readable(p.exit_reason):'Monitoring market conditions'}</p>
     <div className="button-row"><button className="secondary" onClick={()=>setSelected(b.id)}>Inspect positions</button>{b.state==='RECOVERY_REQUIRED'&&<button className="secondary" disabled={!operator||busy} onClick={()=>act(`${b.id}/reconcile`)}>Reconcile basket</button>}<button className="danger-button" disabled={!operator||busy||b.state==='CLOSED'} onClick={()=>{setSelected(b.id);confirm(`${b.id}/close`,'Close selected basket?',`Close recorded positions in ${b.symbol} basket ${b.id}. The basket stays open until broker reconciliation confirms closure.`);}}>Close basket</button></div>
    </article>;})}</div>}
  </section>
  {currentBasket&&<section className="panel"><div className="panel-head"><div><h2>Basket position detail</h2><p>{currentBasket.id}</p></div></div>
   <div className="table-wrap"><table><thead><tr><th>Ticket / identifier</th><th>Symbol / direction</th><th>Lots</th><th>Entry</th><th>SL / TP</th><th>Floating P&L</th><th>Swap</th></tr></thead><tbody>{(currentBasket.payload.positions||[]).map((p:Row)=><tr key={p.ticket}><td>{p.ticket}<small>{p.identifier}</small></td><td>{p.symbol}<small>{p.type===0?'BUY':'SELL'}</small></td><td>{p.volume}</td><td>{p.price_open}</td><td>{p.sl} / {p.tp}</td><td>{cash(p.profit)}</td><td>{cash(p.swap)}</td></tr>)}</tbody></table></div>
   <p className="muted">Deal tickets: {currentBasket.payload.deal_tickets.join(', ')||'No broker-confirmed deals'} · Pending orders: {currentBasket.payload.pending_orders?.length||0}</p>
  </section>}
  {account&&operator&&<section className="panel"><div className="panel-head"><div><h2>Strategy & exposure configuration</h2><p>Each enabled strategy has its own sizing, layering, and exit settings.</p></div><button className="quiet" disabled={busy} onClick={()=>confirm('reset','Reset basket configuration?','Stop this account’s basket engine and restore default configuration. Existing baskets keep their recorded limits and continue exit monitoring.')}><RotateCcw size={16} aria-hidden="true"/> Reset</button></div>
   <div className="basket-symbols">{account.symbols.map((s:string)=><label key={s}><input type="checkbox" checked={settings.symbols.includes(s)} onChange={e=>setSettings({...settings,symbols:e.target.checked?[...settings.symbols,s]:settings.symbols.filter((v:string)=>v!==s)})}/>{s}</label>)}</div>
   <div className="basket-symbols">{strategies.map(s=><label key={s}><input type="checkbox" checked={settings.strategies.some((v:Row)=>v.strategy===s)} onChange={e=>{const next=e.target.checked?[...settings.strategies,{...defaults,strategy:s}]:settings.strategies.filter((v:Row)=>v.strategy!==s);setSettings({...settings,strategies:next});if(!next.some((v:Row)=>v.strategy===strategy))setStrategy(next[0]?.strategy||'TREND');}}/>{readable(s)}</label>)}</div>
   <form onSubmit={e=>{e.preventDefault();void act('settings',settings,'PUT');}}><div className="form-grid">
    <label className="field"><span>Strategy to configure</span><select value={strategy} onChange={e=>setStrategy(e.target.value)}>{settings.strategies.map((s:Row)=><option key={s.strategy}>{s.strategy}</option>)}</select></label>
    <label className="field"><span>Lot sizing</span><select value={cfg.sizing} onChange={e=>patch('sizing',e.target.value)}>{['FIXED','RISK','EQUITY'].map(s=><option key={s}>{s}</option>)}</select></label>
    {fields.map(([name,label,step])=><label className="field" key={name}><span>{label}</span><input required type="number" min={step} step={step} value={cfg[name]} onChange={e=>patch(name,Number(e.target.value))}/></label>)}
    <label className="field"><span>Maximum open baskets</span><input type="number" min="1" max="25" value={settings.max_open_baskets} onChange={e=>setSettings({...settings,max_open_baskets:Number(e.target.value)})}/></label>
    <label className="field"><span>Correlated stop risk / %</span><input type="number" min="0.01" max="5" step="0.05" value={settings.max_correlated_risk_percent} onChange={e=>setSettings({...settings,max_correlated_risk_percent:Number(e.target.value)})}/></label>
    <label className="field"><span>Emergency policy</span><select value={settings.emergency_policy} onChange={e=>setSettings({...settings,emergency_policy:e.target.value})}><option value="CANCEL_PENDING">Cancel basket pending orders</option><option value="LIQUIDATE">Liquidate basket positions</option></select></label>
    <label className="field"><span>Correlation groups (one group per line)</span><textarea value={settings.correlation_groups.map((g:string[])=>g.join(', ')).join('\n')} onChange={e=>setSettings({...settings,correlation_groups:e.target.value.split('\n').filter(Boolean).map(v=>v.split(',').map(s=>s.trim()).filter(Boolean))})}/></label>
   </div><div className="basket-symbols"><label><input type="checkbox" checked={cfg.reversal_exit} onChange={e=>patch('reversal_exit',e.target.checked)}/>Trend reversal exit</label><label><input type="checkbox" checked={cfg.volatility_exit} onChange={e=>patch('volatility_exit',e.target.checked)}/>Volatility expansion exit</label></div>
   <div className="alert info">Account limits apply first: {account.risk?.max_per_symbol||1} positions per symbol · {account.risk?.max_positions||2} total positions · {account.risk?.risk_percent}% per trade. Multi-position baskets require a broker hedging account.</div>
   <div className="button-row"><button className="primary" disabled={busy}>Save basket configuration</button></div></form>
   <div className="basket-test" id="basket-demo-setup" tabIndex={-1}><label className="field"><span>Demo test symbol</span><select aria-label="Demo test symbol" value={symbol} onChange={e=>setSymbol(e.target.value)}><option value="">Select configured symbol</option>{settings.symbols.map((s:string)=><option key={s}>{s}</option>)}</select></label>
    <button className="secondary" disabled={busy||account.mode!=='DEMO'||!canTest} onClick={()=>confirm('demo-test','Run broker demo basket test?',testText)}>Run demo basket test</button>
   </div>
   {!canTest&&<p className="muted">The test is waiting for the selected readiness checks above. Save your configuration first. Strategy confirmation, margin and stop-risk limits are checked again before each order.</p>}
  </section>}
  {Object.keys(data.analysis||{}).length>0&&<section className="panel"><div className="panel-head"><div><h2>Explainable market analysis</h2><p>Closed M5 candles; deterministic indicators and confirmed structure.</p></div></div><div className="table-wrap"><table><thead><tr><th>Symbol</th><th>Condition</th><th>RSI</th><th>MACD histogram</th><th>ATR</th><th>Volume ratio</th></tr></thead><tbody>{Object.entries(data.analysis).map(([s,m])=>{const v=m as Row;return <tr key={s}><td>{s}</td><td>{readable(v.regime)}</td><td>{v.rsi?.toFixed(1)||'—'}</td><td>{v.macd_histogram?.toPrecision(4)||'—'}</td><td>{v.atr?.toPrecision(4)||'—'}</td><td>{v.volume_ratio?.toFixed(2)||'—'}</td></tr>;})}</tbody></table></div></section>}
  <dialog className="modal" ref={dialog} onCancel={e=>{e.preventDefault();setConfirmation(null);}}>
   {confirmation&&<><div className="modal-head"><h2>{confirmation.title}</h2><button className="icon-button" aria-label="Close confirmation" onClick={()=>setConfirmation(null)}><X size={20}/></button></div><p>{confirmation.text}</p><div className="modal-actions"><button className="secondary" onClick={()=>setConfirmation(null)}>Cancel</button><button className="primary" disabled={confirmation.action==='demo-test'&&!canTest} onClick={()=>{const action=confirmation.action;setConfirmation(null);void act(action,action==='demo-test'?{confirmed:true,symbol,strategy,idempotency_key:crypto.randomUUID()}:action==='switch'?{enabled:false}:{confirmed:true});}}>Confirm</button></div></>}
  </dialog>
 </div>;
}
