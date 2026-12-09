import {useCallback,useEffect,useRef,useState,type ReactNode} from 'react';
import {Activity,ShieldCheck} from 'lucide-react';
import {ExecutionControl} from './ExecutionControl';
import './department-c.css';
type Row=Record<string,any>;
type Api=(path:string,options?:RequestInit)=>Promise<any>;
const numericValue=(v:unknown)=>{
 const numeric=typeof v==='number'?v:typeof v==='string'&&v.trim()!==''?Number(v):NaN;
 return Number.isFinite(numeric)?numeric:null;
};
const value=(v:unknown,d=3)=>numericValue(v)?.toLocaleString(undefined,{maximumFractionDigits:d})??'Unavailable';
const when=(v:any)=>typeof v==='number'&&v>0?new Date(v).toLocaleString():'Unavailable';
const words=(v:any)=>String(v||'UNAVAILABLE').replaceAll('_',' ');
const directionClass=(side:string)=>side==='BUY'?'dc-side-buy':side==='SELL'?'dc-side-sell':undefined;
const alignmentDetail:Record<string,string>={
 BINANCE_REFERENCE_AGE:'The Binance XAUUSDT reference is outside the freshness limit.',
 WAITING_FOR_BINANCE_XAUUSDT:'Waiting for the existing Binance XAUUSDT connection.',
 WAITING_FOR_BINANCE_TRADE:'Waiting for a timestamped Binance XAUUSDT trade.',
 TIMESTAMP_DIFFERENCE:'The latest Binance and MT5 timestamps are too far apart.',
 COLLECTING_ALIGNED_SAMPLES:'Collecting fresh Binance–MT5 samples.',
 LOW_RETURN_CORRELATION:'Binance and MT5 price changes are outside the correlation limit.',
 PRICE_BASIS_OUTLIER:'The Binance–MT5 price difference is outside the alignment limit.',
};
function Fact({name,children}:{name:string,children:React.ReactNode}){return <div className="dc-fact"><dt>{name}</dt><dd>{children}</dd></div>;}

function SourceSignals({department,rows,fresh}:{department:string,rows:Row[],fresh:boolean}){
return <section className="panel dc-panel" aria-label={`Department ${department} independent signals`}>
  <div className="panel-head"><h2>Department {department} · Independent M1 signals</h2></div>
  <div className="dc-body">
   {!rows.length?<p>No source signals recorded yet.</p>:<div className="dc-table"><table>
    <thead><tr><th>Signal</th><th>Source Entry / SL / TP</th><th>MT5 preview</th><th>Pair status</th></tr></thead>
    <tbody>{rows.map(row=>{
     const preview=fresh ? row.mt5_preview : null;
     const inactive=['SIGNAL_EXPIRED','SOURCE_INACTIVE'].includes(row.mt5_preview_status);
     const previewStatus=inactive||fresh ? row.mt5_preview_status : 'WAITING_FOR_FRESH_MT5_QUOTE';
     return <tr key={row.id}>
      <td><strong className={row.action==='BUY'?'dc-side-buy':'dc-side-sell'}>{row.action}</strong>
       <br/>{words(row.strategy)}<br/>{when(row.issued_at_ms)}</td>
      <td>{value(row.original_entry,8)} / {value(row.original_stop,8)}<br/>{row.original_targets?.map((target:number)=>value(target,8)).join(' / ')||'Unavailable'}</td>
      <td>{preview?<>{value(preview.entry)} / {value(preview.stop)}<br/>{preview.targets?.map((target:number)=>value(target)).join(' / ')}
       {previewStatus&&previewStatus!=='PREVIEW_READY'&&<small><br/>{words(previewStatus)}</small>}</>:
       words(previewStatus||'AWAITING_MT5_PREVIEW')}</td>
      <td>{words(row.status)}{row.pair_id&&<><br/><small title={row.pair_id}>{row.pair_id.slice(0,12)}</small></>}</td>
     </tr>;
    })}</tbody>
   </table></div>}
   <p className="dc-note">MT5 Entry / SL / TP previews use a fresh broker quote. Source signals are shown for review.</p>
  </div>
</section>;
}

export function DepartmentCConfirmation({status,action,consensus}:{
 status:string,action?:string,consensus:Row
}){
 return <div className="dc-consensus-summary">
  <strong role="status" className={directionClass(status.startsWith('INVALID')?'SELL':action||'')}>{status}</strong>
  <span>XAUUSD · M1</span>
  <span className={directionClass(consensus.department_a)}>Department A {consensus.department_a||'Waiting'}</span>
  <span className={directionClass(consensus.department_b)}>Department B {consensus.department_b||'Waiting'}</span>
 </div>;
}

function priceLevels(entryValue:unknown,stopValue:unknown,targetValues:unknown,action:string){
 const entry=numericValue(entryValue), stop=numericValue(stopValue);
 const targets=Array.isArray(targetValues)?targetValues.map(numericValue):[];
 const direction=action==='BUY'?1:action==='SELL'?-1:0;
 if(entry===null||stop===null||entry<=0||stop<=0||!targets[0]||direction*(entry-stop)<=0) return null;
 if(targets.some(target=>target!==null&&(target<=0||direction*(target-entry)<=0))) return null;
 return {entry,stop,targets};
}

function displayedSignalPrices(row:Row,paired:boolean){
 if(!paired) return {levels:row.references,label:null,quoteTime:null};
 const order=row.references?.source==='MT5_BROKER_CONSENSUS'?row.references:row.mt5_order_levels;
 const approved=priceLevels(order?.entry,order?.stop,order?.targets,row.action);
 if(approved) return {levels:approved,label:'MT5 order levels',quoteTime:row.quote_timestamp_ms};

 const preview=row.mt5_price_preview;
 const quoted=priceLevels(preview?.entry,preview?.stop,preview?.targets,row.action);
 if(quoted&&preview.source==='MT5_BROKER_CONSENSUS'&&preview.quote_timestamp_ms>0) {
  return {levels:quoted,label:'MT5 quote preview',quoteTime:preview.quote_timestamp_ms};
 }

 const lineage=row.source_lineage||{};
 const preferred=row.risk_geometry_source??row.selected_source_plan;
 const newest=(lineage.B?.issued_at_ms||0)>(lineage.A?.issued_at_ms||0)?'B':'A';
 const first=preferred==='A'||preferred==='B'?preferred:newest;
 for(const department of [first,first==='A'?'B':'A']){
  const source=lineage[department];
  if(!source||(source.action&&source.action!==row.action)) continue;
  const levels=priceLevels(source.original_entry,source.original_stop,source.original_targets,row.action);
  if(levels) return {levels,label:`Department ${department} source reference`,quoteTime:null};
 }
 return {levels:null,label:null,quoteTime:null};
}

export function DepartmentCSignalTable({signals,clock,renderOrder,showSourceLevels=false}:{
 signals:Row[],clock:number,renderOrder?:(row:Row)=>ReactNode,showSourceLevels?:boolean
}){
 return <div className="dc-table"><table>
  <thead><tr><th>Symbol / timeframe</th><th>Department A</th><th>Department B</th><th>Final C signal</th>
   <th>Entry</th><th>Stop loss</th><th>TP1</th><th>TP2</th><th>TP3</th>
   <th>Consensus status</th><th>MT5 status</th><th>Generated at</th></tr></thead>
  <tbody>{signals.map(row=>{
   const paired=Boolean(row.pair_id||row.confirmed_at_ms);
   const prices=displayedSignalPrices(row,paired);
   const refs=prices.levels;
   const a=row.source_lineage?.A?.action, b=row.source_lineage?.B?.action;
   const mt5Status=row.mt5_status||(row.validated_at_ms?'VALIDATED':'NOT_VALIDATED');
   const reason=row.mt5_execution_reason||row.mt5_validation_reason||row.reasons?.[0];
   return <tr key={row.id}>
    <td>{row.symbol||'XAUUSD'} · {row.timeframe||'M1'}{paired&&<small title={row.id}>{row.id.slice(0,12)}</small>}</td>
    <td className={directionClass(a)} title={row.source_lineage?.A?.source_id}>{a||'—'}</td>
    <td className={directionClass(b)} title={row.source_lineage?.B?.source_id}>{b||'—'}</td>
    <td><strong className={directionClass(row.action)}>{paired?words(row.consensus_status||'FINAL_'+row.action):row.action}</strong>
     {showSourceLevels&&row.source_lineage&&<details><summary>Source levels</summary>
      {Object.entries(row.source_lineage).map(([department,source])=>{
       const levels=source as Row;
       return <small key={department}>{department} · {value(levels.original_entry,8)} / {value(levels.original_stop,8)}
        {levels.original_targets?.length>0&&' / '+levels.original_targets.map((target:number)=>value(target,8)).join(' / ')}
       </small>;
      })}
     </details>}
    </td>
    <td><span>{value(refs?.entry,8)}</span>
     {prices.label&&<small className="dc-price-basis">{prices.label}
      {typeof prices.quoteTime==='number'&&prices.quoteTime>0&&
       <time dateTime={new Date(prices.quoteTime).toISOString()}>{when(prices.quoteTime)}</time>}
     </small>}
    </td><td>{value(refs?.stop,8)}</td>
    {[0,1,2].map(index=><td key={index}>{value(refs?.targets?.[index],8)}</td>)}
    <td>{paired?'CONFIRMED':words(row.status)}{clock>=row.expires_at_ms&&<small>Expired</small>}
     {row.status==='SOURCE_INACTIVE'&&<small>Source inactive</small>}</td>
    <td>{words(mt5Status)}
     {row.mt5_execution_detail&&<small>{words(row.mt5_execution_detail)}</small>}
     {reason&&!['VALIDATED','FINAL_SIGNAL_PUBLISHED','SIGNAL_EXPIRED'].includes(reason)&&<small>{words(reason)}</small>}
     {renderOrder?.(row)}
    </td>
    <td>{when(row.confirmed_at_ms||row.issued_at_ms)}</td>
   </tr>;
  })}</tbody>
 </table>{!signals.length&&<p>No signal events received from this source yet.</p>}</div>;
}

export function DepartmentCLive({api,operator,onDiagnostics}:{api:Api,operator:boolean,onDiagnostics:()=>void}){
 const [data,setData]=useState<Row>({}),[live,setLive]=useState<Row>({}),[accounts,setAccounts]=useState<Row[]>([]),[clock,setClock]=useState(Date.now());
 const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false),[review,setReview]=useState<Row|null>(null),[volume,setVolume]=useState(''),[controls,setControls]=useState(false),[emergency,setEmergency]=useState(false);
 const [fastQuote,setFastQuote]=useState<Row|null>(null),[quoteRequestFailed,setQuoteRequestFailed]=useState(false);
 const latestSnapshot=useRef(0);
 const acceptLive=useCallback((payload:Row)=>{
  const stamp=payload.snapshot_at_ms??payload.quote?.timestamp_ms??0;
  if(stamp<latestSnapshot.current)return;
  latestSnapshot.current=stamp;
  setLive(payload);
  setError('');
 },[]);
 useEffect(()=>{const target=review?'dc-order-review':emergency?'dc-emergency-review':null;if(target)document.getElementById(target)?.focus();},[review,emergency]);
 useEffect(()=>{let alive=true,socket:WebSocket|undefined,lastStreamUpdate=-Infinity;const abort=new AbortController();let timer:ReturnType<typeof setTimeout>,reconnect:ReturnType<typeof setTimeout>;
  const streamCurrent=()=>performance.now()-lastStreamUpdate<2000;
  const initial=async()=>{try{const [snapshot,list]=await Promise.all([api('/department-c',{signal:abort.signal}),api('/accounts',{signal:abort.signal})]);if(alive){setData(snapshot);acceptLive(snapshot.live||{});setAccounts(list);}}catch(e){if(alive&&!latestSnapshot.current)setError((e as Error).message);}};
  void initial();
  const connect=()=>{
   if(!alive)return;
   try{
    const stream=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/api/v1/department-c/stream`);socket=stream;
    stream.onmessage=e=>{try{const event=JSON.parse(e.data);if(alive&&event.event_type==='department_c.live'){lastStreamUpdate=performance.now();acceptLive(event.payload);}}catch{lastStreamUpdate=-Infinity;}};
    stream.onerror=()=>stream.close();
    stream.onclose=()=>{lastStreamUpdate=-Infinity;if(alive)reconnect=setTimeout(connect,1500);};
   }catch{lastStreamUpdate=-Infinity;reconnect=setTimeout(connect,1500);}
  };
  connect();
  const fallback=async()=>{try{if(!streamCurrent()){const payload=await api('/department-c/live',{signal:abort.signal});if(alive)acceptLive(payload);}}catch(e){if(alive&&!streamCurrent())setError((e as Error).message);}finally{if(alive)timer=setTimeout(fallback,500);}};void fallback();
  const tick=setInterval(()=>setClock(Date.now()),250);return()=>{alive=false;abort.abort();socket?.close();clearTimeout(timer);clearTimeout(reconnect);clearInterval(tick);};
 },[api,acceptLive]);
 useEffect(()=>{
  const abort=new AbortController();
  let timer:ReturnType<typeof setTimeout>;
  const poll=async()=>{
   try{
    const snapshot=await api('/department-c/quote',{signal:abort.signal});
    if(!abort.signal.aborted&&Number.isFinite(snapshot?.snapshot_at_ms)&&snapshot?.quote&&
     typeof snapshot.quote==='object'&&!Array.isArray(snapshot.quote)){
     setFastQuote(previous=>!previous||snapshot.snapshot_at_ms>=previous.snapshot_at_ms?snapshot:previous);
     setQuoteRequestFailed(false);
    }
   }catch{
    if(!abort.signal.aborted)setQuoteRequestFailed(true);
   }finally{
    if(!abort.signal.aborted)timer=setTimeout(poll,500);
   }
  };
  void poll();
  return()=>{abort.abort();clearTimeout(timer);};
 },[api]);
 const priceSnapshot=fastQuote&&fastQuote.snapshot_at_ms>=(live.snapshot_at_ms??live.quote?.timestamp_ms??0)?fastQuote:live;
 const quoteHostUnavailable=Boolean(error)&&(!fastQuote||quoteRequestFailed);
 const quote=priceSnapshot.quote||{},execution=live.execution||{},config=data.settings||{},source=(data.sources||[]).find((s:Row)=>s.id===quote.account_id)||{};
 const age=quote.timestamp_ms?clock-quote.timestamp_ms:null;
 const maxClockLead=Number(priceSnapshot.max_clock_lead_ms??config.max_clock_lead_ms??1000);
 const fresh=!quoteHostUnavailable&&quote.quote_valid===true&&age!==null&&age<=Number(priceSnapshot.max_feed_age_ms??config.max_feed_age_ms??3000)&&age>=-maxClockLead;
 const currentSignals=(live.signals||[]) as Row[];
 const isCurrent=(row:Row)=>!error&&fresh&&(!row.account_id||row.account_id===quote.account_id)&&row.status==='LIVE_SIGNALS_AVAILABLE'&&clock<row.expires_at_ms;
 const activeSignals=currentSignals.filter(isCurrent);
 const activeIds=new Set(activeSignals.map(row=>row.id));
 const confirmationFeed=Array.isArray(live.confirmed_signals);
 const activeConfirmations=confirmationFeed?(live.confirmed_signals as Row[]).filter(row=>clock<row.expires_at_ms):activeSignals;
 const finalRows=confirmationFeed?activeConfirmations:currentSignals;
 const listedIds=new Set(finalRows.map(row=>row.id));
 const recentConfirmed=((confirmationFeed?live.history:live.recent_validated||live.history)||[] as Row[])
  .filter((row:Row)=>(row.confirmed_at_ms||row.validated_at_ms)&&!listedIds.has(row.id))
  .sort((a:Row,b:Row)=>(b.confirmed_at_ms||b.validated_at_ms)-(a.confirmed_at_ms||a.validated_at_ms)).slice(0,10) as Row[];
 const latestPair=live.synchronization_monitor?.pairs?.[0];
 const expiredPair=latestPair&&(latestPair.expired||clock>=latestPair.expiry);
 const sync=live.price_synchronization||{};
 const mt5Feed=priceSnapshot.mt5_feed;
 const lastPoll=numericValue(mt5Feed?.last_poll_at_ms);
 const pollValidUntil=numericValue(mt5Feed?.poll_valid_until_ms);
 const waitingForTick=mt5Feed?.status==='WAITING_FOR_TICK'&&quote.quote_valid===true&&age!==null&&age>=-maxClockLead&&
  lastPoll!==null&&lastPoll>0&&lastPoll<=clock+maxClockLead&&pollValidUntil!==null&&pollValidUntil>Math.max(clock,lastPoll);
 let priceStatus=fresh?'PRICE SYNCED':quote.timestamp_ms?'FEED STALE':'CONNECTING';
 if(quoteHostUnavailable) priceStatus='HOST UNAVAILABLE';
 else if(mt5Feed){
  if(fresh&&mt5Feed.status==='LIVE') priceStatus='LIVE';
  else if(waitingForTick) priceStatus='LIVE · WAITING FOR TICK';
  else priceStatus=mt5Feed.status==='CONNECTING'?'CONNECTING':'FEED STALE';
 }
 const consensus=live.consensus||{};
 const currentFinal=activeConfirmations[0];
 const mismatch=consensus.status==='INVALID_DIRECTION_MISMATCH';
 const previousPair=latestPair&&(expiredPair||(confirmationFeed&&latestPair.id!==currentFinal?.pair_id));
 const signalStatus=currentFinal?.consensus_status?words(currentFinal.consensus_status):
  error?'SIGNAL STATUS UNAVAILABLE':live.error?'SIGNAL INPUT UNAVAILABLE':
  mismatch?'INVALID – DIRECTION MISMATCH':
  activeConfirmations.length?(confirmationFeed?'A+B CONFIRMED':'LIVE SIGNALS AVAILABLE'):
  confirmationFeed?'WAITING FOR A+B':!fresh?'WAITING FOR MT5 QUOTE':'WAITING FOR VALID M1 SIGNAL';
 const ready=!error&&fresh&&Boolean(quote.account_id)&&execution.account_id===quote.account_id&&
  execution.status==='EXECUTION_READY'&&clock-(execution.checked_at_ms||0)<10000;
 const refresh=async()=>{const payload=await api('/department-c');setData(payload);acceptLive(payload.live||{});setAccounts(await api('/accounts'));};
 const execute=async()=>{if(!review)return;setBusy(true);setNotice('');try{const command=await api('/department-c/signals/'+review.id+'/execute',{method:'POST',body:JSON.stringify({confirmed:true,volume:volume===''?null:Number(volume),target_index:0})});setNotice(`${review.department} ${review.action}: ${words(command.state)} · command ${command.id}. Waiting for broker confirmation.`);setReview(null);await refresh();}catch(e){setNotice((e as Error).message);}finally{setBusy(false);}};
 const toggleAuto=async()=>{setBusy(true);try{await api('/department-c/execution/auto',{method:'POST',body:JSON.stringify({enabled:!execution.department_c_auto_enabled,confirmed:true,identity_hash:execution.identity_hash})});setNotice(execution.department_c_auto_enabled?'Department C automatic submission is off.':'Department C automatic submission enabled for the authorized selected account.');await refresh();}catch(e){setNotice((e as Error).message);}finally{setBusy(false);}};
 const stop=async(closePositions:boolean)=>{setBusy(true);try{await api('/trading/kill-switch',{method:'POST',body:'{}'});if(closePositions&&quote.account_id){const result=await api(`/accounts/${quote.account_id}/execution/close-all`,{method:'POST',body:JSON.stringify({confirmed:true})});setNotice(`Emergency stop active; ${result.commands?.length||0} protection commands queued. Position closures require broker confirmation.`);}else setNotice('Emergency stop active. New orders blocked; existing positions retained.');setEmergency(false);await refresh();}catch(e){setNotice((e as Error).message);}finally{setBusy(false);}};
 const rows=(department:string)=>(live[department==='A'?'department_a':'department_b']||[]) as Row[];
 return <div className="dc-dashboard">
  <section className="panel dc-heading"><div><p className="eyebrow">DEPARTMENT C · ACTUAL BROKER MARKET</p><h2>MASTER INTELLIGENCE — XAUUSD</h2><p>A+B paired signals · Actual MT5 Bid/Ask · M1 scalping · 12 agents and 18 processors retained</p></div><span className="badge gold"><ShieldCheck size={15} aria-hidden="true"/>{words(execution.status||'EXECUTION_BLOCKED')}</span></section>
  {error&&<p role="alert" className="dc-alert">{error}</p>}{notice&&<p role="status" className="dc-alert">{notice}</p>}
  <section className="panel dc-panel" aria-label="MT5 live connection"><div className="panel-head"><h2>MT5 live connection</h2>
   <div className="dc-live-status" role="status" aria-atomic="true">
    <strong className={directionClass(mismatch?'SELL':currentFinal?.action)}>{signalStatus}{activeConfirmations.length>0&&
      ` · ${activeConfirmations.length} ${confirmationFeed?'current':'valid'}`}</strong>
    <span>XAUUSD · {priceStatus}</span>
   </div>
  </div><div className="dc-body"><dl className="dc-grid">
   <Fact name="Broker / account">{[source.broker,source.name,execution.mode].filter(Boolean).join(' · ')||'Connecting'}</Fact><Fact name="Broker instrument">{quote.broker_symbol||source.mapping?.symbol||'Unavailable'}</Fact><Fact name="Trade permissions">{execution.trade_permission_verified?'VERIFIED':'NOT VERIFIED'}</Fact>
   <Fact name="Actual MT5 Bid">{value(quote.bid)}</Fact><Fact name="Actual MT5 Ask">{value(quote.ask)}</Fact><Fact name="Actual spread">{value(quote.spread)}</Fact><Fact name="Symbol digits / point">{value(live.symbol_specification?.digits,0)} / {value(live.symbol_specification?.point,6)}</Fact><Fact name="Last traded price">{value(quote.last)}</Fact><Fact name="Last broker tick">{when(quote.timestamp_ms)}</Fact><Fact name="Quote age">{age===null?'Unavailable':value(age,0)+' ms'}</Fact>
   <Fact name="MT5 quote source">{quote.transport==='NATIVE_CAPTURE'?'Native MT5 collector':quote.transport==='MT5_WORKER'?'Connected MT5 account worker':words(quote.source)}</Fact><Fact name="Account authorization">{execution.account_authorized?'AUTHORIZED':'REQUIRED'}</Fact>
   <Fact name="Binance XAUUSDT reference">{value(sync.binance_price)}</Fact><Fact name="Binance reference age">{sync.binance_age_ms==null?'Unavailable':value(sync.binance_age_ms+Math.max(0,clock-(sync.observed_at_ms||clock)),0)+' ms'}</Fact><Fact name="Binance–MT5 alignment">{sync.fresh?'VERIFIED':words(sync.reason|| (sync.available?'SYNCHRONIZATION_STALE':sync.status))}</Fact><Fact name="Market timestamp difference">{sync.synchronization_delay_ms==null?'Unavailable':value(sync.synchronization_delay_ms,0)+' ms'}</Fact>
   <Fact name="Balance / equity">{value(execution.snapshot?.account?.balance,2)} / {value(execution.snapshot?.account?.equity,2)}</Fact><Fact name="Open positions / pending orders">{execution.snapshot?.positions?.length??'Unavailable'} / {execution.snapshot?.orders?.length??'Unavailable'}</Fact><Fact name="Risk limits">{execution.risk?`${execution.risk.risk_percent}% per trade · ${execution.risk.max_positions} positions · ${execution.risk.lot_cap} lot cap`:'Awaiting account limits'}</Fact>
  </dl>
  {mt5Feed&&age!==null&&!fresh&&!quoteHostUnavailable&&<p className="dc-note">Order validation is waiting for a fresh MT5 quote.</p>}
  <p>{execution.reasons?.length?execution.reasons.map(words).join(' · '):'Basket A receives the approved Department C signal. The broker revalidates permissions, margin, exposure, protective levels and price drift at submission.'}</p>
  <div className="dc-controls"><button className="secondary" onClick={()=>setControls(!controls)} aria-expanded={controls}>Account permissions, risk and order management</button><button className="secondary" onClick={onDiagnostics}>12 agents, 18 processors and mapping settings</button>{operator&&<>{!live.consensus_required&&<button className="secondary" disabled={busy||(!execution.department_c_auto_enabled&&(!ready||!execution.auto_enabled))} onClick={()=>void toggleAuto()}>{execution.department_c_auto_enabled?'Disable':'Enable'} Department C automatic submission</button>}<button className="secondary" disabled={busy} onClick={()=>setEmergency(true)}>Emergency stop</button></>}</div>
  <p className="dc-note"><Activity size={15} aria-hidden="true"/>Department C confirms A+B direction. Current broker prices and account permissions determine MT5 order readiness.</p>
  {confirmationFeed&&sync.observed_at_ms&&!sync.fresh&&alignmentDetail[sync.reason]&&<p>{alignmentDetail[sync.reason]}</p>}
  {controls&&<ExecutionControl accounts={accounts} api={api} operator={operator} refresh={refresh} initialAccountId={quote.account_id||data.active_account} initialSymbol={quote.broker_symbol}/>}</div></section>
  <div className="dc-columns">{['A','B'].map(department=><SourceSignals key={department} department={department} rows={rows(department)} fresh={fresh}/>)}</div>
  <section className="panel dc-panel" aria-label="Department C final signal feed">
   <div className="panel-head"><h2>Department C – Final A+B consensus signals</h2>
    <span>{confirmationFeed?`${activeConfirmations.length} confirmed · ${activeSignals.length} MT5 validated`:
      `${activeSignals.length} valid ${activeSignals.length===1?'signal':'signals'}`}</span></div>
   <div className="dc-body">
    {confirmationFeed&&<DepartmentCConfirmation status={signalStatus} action={currentFinal?.action} consensus={consensus}/>}
    {finalRows.length>0&&<DepartmentCSignalTable signals={finalRows} clock={clock} renderOrder={s=>!s.pair_id&&
     <button className="secondary" disabled={!operator||busy||!isCurrent(s)||!ready||!!s.execution_command_id}
      onClick={()=>{setReview(s);setVolume('');}}>Review {s.action}</button>}/>}
    {!activeConfirmations.length&&<p>{error?'Waiting for the Windows host to respond.':live.error?'Department C signal input is unavailable.':
      mismatch?'The current Department A and B directions disagree.':
      confirmationFeed?'Waiting for a new matching XAUUSD M1 signal from both departments.':
      !fresh?'Waiting for a fresh MT5 quote.':sync.observed_at_ms&&!sync.fresh?alignmentDetail[sync.reason]||'Waiting for verified Binance–MT5 alignment.':'Waiting for an approved A+B XAUUSD pair.'}</p>}
    {latestPair&&<details key={latestPair.id} className="dc-note" open={!previousPair}>
     <summary>{expiredPair?`Previous A+B pair expired at ${when(latestPair.expiry)}`:previousPair?'Previous A+B pair':
       `Current A+B ${latestPair.direction||''} pair · ${latestPair.confirmed?'Confirmed':words(latestPair.state)}`}</summary>
     {(previousPair||latestPair.confirmed)&&<p>Last validation result · {words(latestPair.state)}</p>}
     {latestPair.state==='LEVEL_CONFLICT_STOP'&&<p>Stop losses · A {value(latestPair.stop_a,8)} · B {value(latestPair.stop_b,8)}</p>}
    </details>}
    {recentConfirmed.length>0&&<div aria-label={confirmationFeed?'Recently confirmed signals':'Recently validated signals'} role="region">
     <h3>{confirmationFeed?'Recently confirmed signals':'Recently validated signals'}</h3><DepartmentCSignalTable signals={recentConfirmed} clock={clock}/>
    </div>}
    <details><summary>Unified signal history and processing health</summary><DepartmentCSignalTable signals={live.history||[]} clock={clock}/><pre className="dc-json">{JSON.stringify({quote_arrival_monotonic_ns:quote.arrival_monotonic_ns,audit:live.audit,source_error:live.error},null,2)}</pre></details>
   </div>
  </section>
  {review&&<section id="dc-order-review" tabIndex={-1} className="panel dc-panel dc-review" role="region" aria-label="Review Department C order"><div className="panel-head"><h2>Confirm Department {review.department} {review.action}</h2></div><div className="dc-body"><p>{source.name} · {source.broker} · {execution.mode} · {quote.broker_symbol}. The current executable price is {value(review.action==='BUY'?quote.ask:quote.bid)}; SL {value(review.references?.stop)}; TP1 {value(review.references?.targets?.[0])}; expires {when(review.expires_at_ms)}.</p><label>Volume (leave blank for existing risk-based sizing)<input aria-label="Department C order volume" type="number" min="0.001" step="0.001" value={volume} onChange={e=>setVolume(e.target.value)}/></label><div className="dc-controls"><button className="primary" disabled={busy||!ready||!activeIds.has(review.id)} onClick={()=>void execute()}>Confirm {review.action} submission</button><button className="secondary" disabled={busy} onClick={()=>setReview(null)}>Cancel</button></div><p>Submission is not a fill. Actual broker confirmations, partial fills and rejection reasons appear in order management.</p></div></section>}
  {emergency&&<section className="panel dc-panel" id="dc-emergency-review" tabIndex={-1} role="region" aria-label="Emergency protection"><div className="panel-head"><h2>Emergency protection</h2></div><div className="dc-body"><p>Block new entries across the application. Choose whether to retain positions or queue cancellation and closure commands for the selected broker account.</p><div className="dc-controls"><button className="primary" disabled={busy} onClick={()=>void stop(false)}>Block new orders; retain positions</button><button className="secondary" disabled={busy||!quote.account_id} onClick={()=>void stop(true)}>Block orders and close selected account positions</button><button className="secondary" onClick={()=>setEmergency(false)}>Cancel</button></div></div></section>}
 </div>;
}
