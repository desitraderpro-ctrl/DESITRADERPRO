import {instrumentLabel} from './instrumentLabel';
import { useEffect, useRef, useState } from 'react';
import { Activity, BarChart3, Layers, Settings2 } from 'lucide-react';
import './microstructure.css';

type Row = Record<string, any>;
const number = (v:any, digits=3) => v == null || !Number.isFinite(Number(v)) ? '—' : Number(v).toLocaleString(undefined,{maximumFractionDigits:digits});
const localInput = (seconds:number) => {const d=new Date(seconds*1000);return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);};
const stamp = (v:any) => v ? new Date(v).toLocaleTimeString() : 'No update';
async function request(path:string, options:RequestInit={}) {
 const response=await fetch('/api/v1'+path,{...options,credentials:'same-origin',headers:{'Content-Type':'application/json',...options.headers}});
 if(!response.ok){const error=await response.json();throw new Error(typeof error.detail==='string'?error.detail:'Invalid analytics configuration');}
 return response.json();
}
function Quality({value}:{value?:string}) {return <span className={'micro-quality '+(value||'UNAVAILABLE').toLowerCase().replaceAll(' ','-')}>{value||'UNAVAILABLE'}</span>;}
function Panel({title,description,status,children}:{title:string,description:string,status?:string,children:React.ReactNode}) {
 return <section className="panel micro-panel"><header><div><h3>{title}</h3><p>{description}</p></div><Quality value={status}/></header>{children}</section>;
}
function Missing({reason}:{reason:string}) {return <div className="micro-missing"><Activity size={22} aria-hidden="true"/><p>{reason}</p></div>;}
function Values({items}:{items:[string,any][]}) {return <dl className="micro-values">{items.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{typeof value==='number'?number(value):value??'—'}</dd></div>)}</dl>;}

function VWAPChart({rows}:{rows:Row[]}) {
 if(!rows.length)return null;
 const low=Math.min(...rows.map(r=>Math.min(r.low,r.price))),high=Math.max(...rows.map(r=>Math.max(r.high,r.price))),span=Math.max(high-low,1e-9);
 const x=(i:number)=>45+i/Math.max(rows.length-1,1)*490,y=(v:number)=>175-(v-low)/span*150;
 const path=(key:string)=>rows.map((r,i)=>`${x(i)},${y(r[key])}`).join(' ');
 return <svg className="micro-vwap-chart" viewBox="0 0 550 210" role="img" aria-label="Observed price, VWAP and three standard-deviation envelope over time">
  {[0,.5,1].map(v=><g key={v}><line x1="45" x2="535" y1={25+150*v} y2={25+150*v} className="micro-gridline"/><text x="0" y={30+150*v}>{number(high-span*v,2)}</text></g>)}
  <polygon points={path('high')+' '+[...rows].reverse().map((r,i)=>`${x(rows.length-1-i)},${y(r.low)}`).join(' ')} className="micro-envelope"/>
  <polyline points={path('vwap')} className="micro-vwap-line"/><polyline points={path('price')} className="micro-price-line"/>
  <text x="45" y="203">{stamp(rows[0].time)}</text><text x="535" y="203" textAnchor="end">{stamp(rows.at(-1)?.time)}</text>
 </svg>;
}

function Heatmap({book}:{book:Row}) {
 const canvas=useRef<HTMLCanvasElement>(null);
 useEffect(()=>{
  const target=canvas.current,ctx=target?.getContext('2d');if(!target||!ctx)return;
  const columns=(book.heatmap||[]).slice(-60);ctx.clearRect(0,0,600,230);
  const prices=Array.from(new Set<number>(columns.flatMap((r:Row)=>r.levels.map((l:Row)=>Number(l.price))))).sort((a,b)=>b-a).slice(0,64);
  const maximum=Math.max(1,...columns.flatMap((r:Row)=>r.levels.map((l:Row)=>Number(l.volume))));
  const palette=getComputedStyle(target),bid=palette.getPropertyValue('--micro-bid').trim(),ask=palette.getPropertyValue('--micro-ask').trim();
  columns.forEach((column:Row,i:number)=>column.levels.forEach((level:Row)=>{const row=prices.indexOf(Number(level.price));if(row<0)return;ctx.globalAlpha=.12+.88*Number(level.volume)/maximum;ctx.fillStyle=level.side==='BID'?bid:ask;ctx.fillRect(i*600/columns.length,row*230/prices.length,600/columns.length,230/prices.length);}));ctx.globalAlpha=1;
 },[book]);
 return <><canvas ref={canvas} width="600" height="230" className="micro-heatmap" role="img" aria-label="Observed broker depth over time; teal bid liquidity and orange ask liquidity"/><p className="micro-legend"><span className="micro-bid">Bid liquidity</span><span className="micro-ask">Ask liquidity</span><span>Brighter = more resting volume · oldest → newest</span></p></>;
}

function ProfileChart({profile,tpo}:{profile:Row,tpo:boolean}) {
 const levels=(profile.levels||[]).slice().sort((a:Row,b:Row)=>b.price-a.price);
 const poc=profile[tpo?'tpo':'volume']?.poc,index=Math.max(0,levels.findIndex((l:Row)=>l.price===poc));
 const visible=levels.slice(Math.max(0,index-30),Math.max(0,index-30)+60),maximum=Math.max(1,...visible.map((r:Row)=>r[tpo?'tpo':'volume']));
 return <div className="micro-profile-chart" role="img" aria-label={tpo?'Observed time-price opportunities by price':'Observed volume by price'}>{visible.map((row:Row)=><div key={row.price} className={row.price===poc?'poc':''}><span>{number(row.price,5)}</span><i style={{width:`${row[tpo?'tpo':'volume']/maximum*65}%`}}/><b>{number(row[tpo?'tpo':'volume'],1)}{row.price===poc?' POC':''}</b></div>)}</div>;
}

export function MicrostructureDashboard({accounts,selected,setSelected}:{accounts:Row[],selected:string,setSelected:(s:string)=>void}) {
 const sourceEpoch=useRef('');
 const account=accounts.find(a=>a.id===selected),symbols:string[]=account?.symbols||[];
 const [symbol,setSymbol]=useState(''),[data,setData]=useState<Row>({}),[error,setError]=useState(''),[connection,setConnection]=useState('Connecting');
 const [config,setConfig]=useState<Row|null>(null),[busy,setBusy]=useState(false),[message,setMessage]=useState('');
 const [period,setPeriod]=useState('session'),[profilePeriod,setProfilePeriod]=useState('session'),[footPeriod,setFootPeriod]=useState('60'),[tpo,setTpo]=useState(false),[chartRows,setChartRows]=useState<Row[]>([]);
 const [rangeStart,setRangeStart]=useState(''),[rangeEnd,setRangeEnd]=useState(''),[range,setRange]=useState<Row|null>(null),[history,setHistory]=useState<Row[]>([]);
 sourceEpoch.current=selected+'|'+symbol;
 const scopedRequest=async(path:string,options:RequestInit={})=>{const key=sourceEpoch.current;const value=await request(path,options);if(key!==sourceEpoch.current)throw new Error('Source changed; discarded the previous request.');return value;};
 const [now,setNow]=useState(Date.now()),[visibleCount,setVisibleCount]=useState(120);
 const visibleRows=chartRows.slice(-visibleCount);
 const preferredSource=symbol?localStorage.getItem('dtp.analytics.preferred.'+symbol):null;
 useEffect(()=>{setSymbol(previous=>symbols.includes(previous)?previous:(symbols.includes('BTCUSD')?'BTCUSD':symbols[0]||''));setData({});setConfig(null);setChartRows([]);setRange(null);setHistory([]);},[selected,JSON.stringify(symbols)]);
 useEffect(()=>{const timer=setInterval(()=>setNow(Date.now()),1000);return()=>clearInterval(timer);},[]);
 useEffect(()=>{
  if(!selected||!symbol)return;
  let active=true,socket:WebSocket|null=null,polling=false,lastTelemetry=0,lastReceived=0;
  const controller=new AbortController();setData({});setError('');setChartRows([]);setConfig(null);setConnection('Connecting');
  const receive=(value:Row)=>{if(!active||value.account_id!==selected||value.symbol!==symbol)return;lastReceived=Date.now();setData(value);setError('');
   const at=performance.now();requestAnimationFrame(()=>{if(active&&Date.now()-lastTelemetry>5000){lastTelemetry=Date.now();const elapsed=Math.max(0,Date.now()-(value.sent_at_ms||value.served_at_ms||Date.now()))+(performance.now()-at);request('/analytics/dashboard-timing',{method:'POST',body:JSON.stringify({elapsed_ms:elapsed})}).catch(()=>{});}});
  };
  const poll=async()=>{if(polling||socket?.readyState===WebSocket.OPEN&&Date.now()-lastReceived<2500)return;polling=true;try{receive(await request(`/accounts/${selected}/analytics/${encodeURIComponent(symbol)}`,{signal:controller.signal}));if(active)setConnection('REST refresh');}catch(e){if(active)setError((e as Error).message);}finally{polling=false;}};
  const open=()=>{socket=new WebSocket(`${location.protocol==='https:'?'wss:':'ws:'}//${location.host}/api/v1/analytics/stream?account_id=${encodeURIComponent(selected)}&symbol=${encodeURIComponent(symbol)}`);socket.onopen=()=>{if(active){lastReceived=Date.now();setConnection('Streaming');}};socket.onmessage=e=>{try{receive(JSON.parse(e.data));}catch{if(active)setError('Invalid analytics update');}};socket.onerror=()=>{if(active)setConnection('Reconnecting');};};
  open();void poll();const timer=setInterval(()=>{if(active){if(socket?.readyState===WebSocket.CLOSED)open();void poll();}},1000);
  return()=>{active=false;controller.abort();clearInterval(timer);socket?.close();};
 },[selected,symbol]);
 const observed=data.vwap?.windows?.[period];
 useEffect(()=>{if(!observed?.available||data.price==null)return;const row={time:data.last_ms,price:data.price,vwap:observed.vwap,high:observed.bands['3'],low:observed.bands['-3']};setChartRows(previous=>[...previous.filter(p=>p.time!==row.time),row].slice(-120));},[data.last_ms,period,observed?.vwap]);
 useEffect(()=>{setChartRows([]);},[period]);
 const stale=Boolean(data.last_ms&&now-data.last_ms>(data.configuration?.max_age_ms||2000));
 const quality=['DISCONNECTED','UNAVAILABLE','NOT CONFIGURED'].includes(data.status)?data.status:stale?'STALE':data.status||'NOT CONFIGURED';
 const panelQuality=(value:string)=>['DISCONNECTED','UNAVAILABLE'].includes(data.status)?data.status:stale&&['LIVE','ESTIMATED'].includes(value)?'STALE':value;
 const activeProfile=range||data.profiles?.windows?.[profilePeriod],zones=activeProfile?.[tpo?'tpo':'volume'];
 const footprint=data.footprint||{},book=data.book||{},bars=footprint.periods?.[footPeriod]?.bars||[],latest=bars.at(-1);
 const openConfig=()=>{setConfig(structuredClone(data.configuration||{}));setMessage('');};
 const update=(key:string,value:any)=>setConfig(old=>({...old,[key]:value}));
 return <div className="micro-dashboard" aria-label="Market microstructure analytics">
  <section className="panel micro-toolbar"><div><p className="eyebrow">DATA-DEPENDENT INTELLIGENCE</p><h2>Market microstructure</h2><p>Each view follows one broker feed and its declared volume source.</p></div><Quality value={quality}/>
   <div className="micro-controls"><label>Broker source<select aria-label="Analytics broker source" value={selected} onChange={e=>setSelected(e.target.value)}><option value="">Select account</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.nickname} · {a.mode} · {a.login}</option>)}</select></label>
   <label>Instrument<select aria-label="Analytics instrument" value={symbol} onChange={e=>{setSymbol(e.target.value);setRange(null);setHistory([]);}}>{symbols.map(s=><option key={s} value={s}>{instrumentLabel(s)}</option>)}</select></label>
   <button className="secondary" disabled={!symbol||!data.configuration} onClick={openConfig}><Settings2 size={16} aria-hidden="true"/> Method & settings</button>
   <button className="quiet" disabled={!symbol} onClick={()=>{localStorage.setItem('dtp.analytics.preferred.'+symbol,selected);setMessage(`Preferred ${instrumentLabel(symbol)} source saved for this dashboard.`);}}>Prefer this source</button></div>
   {preferredSource&&<button className="quiet" disabled={!accounts.some(a=>a.id===preferredSource&&(a.symbols||[]).includes(symbol))} onClick={()=>setSelected(preferredSource)}>Use preferred {instrumentLabel(symbol)} source: {accounts.find(a=>a.id===preferredSource)?.nickname||'Unavailable account'}</button>}
   <p className="micro-source">{account?.server||'Choose a broker'} · {data.source||'No feed yet'} · {data.volume_method||'Method pending'} · {connection} · Last update {stamp(data.last_ms)}</p>
   {data.coverage&&<p className="micro-coverage">{data.coverage}</p>}{message&&<p role="status">{message}</p>}{error&&<p className="alert danger" role="alert">{error}</p>}
  </section>
  {config&&<form className="panel micro-settings" onSubmit={async e=>{e.preventDefault();setBusy(true);setError('');try{await scopedRequest(`/accounts/${selected}/analytics/${encodeURIComponent(symbol)}/config`,{method:'PUT',body:JSON.stringify(config)});setMessage('Analytics settings saved. Observation windows restart with the declared method.');setConfig(null);setChartRows([]);setRange(null);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>
   <h3>Calculation method</h3><p>Quote counts produce estimates. Real-trade mode stays unavailable when executed volume is absent. These settings do not change account risk or trading authorization.</p>
   <div className="micro-config-grid">
    <label>Price source<select value={config.price_source} onChange={e=>update('price_source',e.target.value)}>{['BID','ASK','MID','TRADE'].map(v=><option key={v}>{v}</option>)}</select></label>
    <label>Volume source<select value={config.volume_source} onChange={e=>update('volume_source',e.target.value)}><option value="QUOTE_COUNT">Observed quote count · ESTIMATED</option><option value="REAL_TRADES">Executed trade volume</option></select></label>
    <label>Session timezone<input value={config.timezone||'UTC'} onChange={e=>update('timezone',e.target.value)} list="analytics-timezones"/></label><datalist id="analytics-timezones"><option>UTC</option><option>Asia/Kolkata</option><option>America/New_York</option><option>Europe/London</option></datalist>
    <label>Session start<input type="time" required value={config.session_start||'00:00'} onChange={e=>update('session_start',e.target.value)}/></label>
    <label>Custom VWAP anchor<input type="datetime-local" value={config.anchors?.[0]?localInput(config.anchors[0]):''} onChange={e=>update('anchors',e.target.value?[Math.floor(new Date(e.target.value).getTime()/1000)]:[])}/></label>
    {([['ticks_per_level','Ticks per price level',1,100000,1],['value_area','Value area fraction',.01,1,.01],['tpo_minutes','TPO bracket / minutes',1,240,1],['initial_balance_minutes','Initial balance / minutes',1,240,1],['imbalance_ratio','Imbalance ratio',1,100,.1],['large_trade_volume','Large trade volume',.01,1e9,.01],['large_order_volume','Large resting volume',.01,1e9,.01],['max_age_ms','Maximum data age / ms',100,30000,100],['feed_latency_ms','Feed latency alert / ms',1,60000,1],['processing_latency_ms','Processing alert / ms',.01,1000,.01],['analytics_latency_ms','Analytics snapshot alert / ms',1,10000,1],['dashboard_latency_ms','Dashboard alert / ms',1,60000,1],['max_spread_points','Analytics spread limit / points',1,100000,1],['minimum_confidence','Filter confidence',.5,1,.01]] as [string,string,number,number,number][]).map(([key,label,min,max,step])=><label key={key}>{label}<input type="number" min={min} max={max} step={step} required value={config[key]??''} onChange={e=>update(key,Number(e.target.value))}/></label>)}
    <label>Footprint periods / seconds<input value={(config.footprint_seconds||[]).join(',')} onChange={e=>update('footprint_seconds',e.target.value.split(',').map(Number))}/></label>
   </div><label className="micro-check"><input type="checkbox" checked={!!config.infer_trade_side} onChange={e=>update('infer_trade_side',e.target.checked)}/> Allow quote-rule side inference for genuine trades; label it ESTIMATED</label>
   <label className="micro-check"><input type="checkbox" checked={!!config.allow_estimated_filter} onChange={e=>update('allow_estimated_filter',e.target.checked)}/> Allow estimated evidence in the advisory score</label>
   <label className="micro-check"><input type="checkbox" checked={!!config.execution_veto} onChange={e=>update('execution_veto',e.target.checked)}/> Require fresh micro-filter confirmation for new entries on this broker/instrument</label>
   <details><summary>Advisory scoring weights</summary><div className="micro-config-grid">{Object.entries(config.filter_weights||{}).map(([key,value])=><label key={key}>{key.replaceAll('_',' ')}<input type="number" min="0.1" max="100" step="0.1" value={String(value)} onChange={e=>update('filter_weights',{...config.filter_weights,[key]:Number(e.target.value)})}/></label>)}</div></details>
   <div className="button-row"><button className="primary" disabled={busy}>{busy?'Saving…':'Save analytics settings'}</button><button type="button" className="secondary" onClick={()=>setConfig(null)}>Cancel</button></div>
  </form>}
  <div className="micro-grid">
   <Panel title="VWAP + Deviation Bands" description="Incremental weighted mean and population deviation" status={panelQuality(data.vwap?.status)}>
    <label className="micro-selector">VWAP window<select value={period} onChange={e=>setPeriod(e.target.value)}>{['session','daily','weekly','composite',...(data.configuration?.anchors||[]).map((a:number)=>'anchor:'+a)].map(p=><option key={p} value={p}>{p.startsWith('anchor:')?'Anchored '+new Date(Number(p.split(':')[1])*1000).toLocaleString():p}</option>)}</select></label>
    {observed?.available?<><Values items={[["Price",data.price],["VWAP",observed.vwap],["Deviation",observed.stddev],["Distance",observed.distance],["Slope / minute",observed.slope_per_minute],["Cross",observed.cross||'None']]}/><label>Visible observations: {visibleCount}<input aria-label="Visible VWAP observations" type="range" min="10" max="120" step="10" value={visibleCount} onChange={e=>setVisibleCount(Number(e.target.value))}/></label><VWAPChart rows={visibleRows}/><p className="micro-legend"><span className="micro-vwap">VWAP</span><span>Price</span><span>Shading: ±3σ</span></p><div className="micro-bands">{[-3,-2,-1,1,2,3].map(n=><div key={n}><span>{n>0?'+':''}{n}σ</span><b>{number(observed.bands[String(n)],5)}</b></div>)}</div></>:<Missing reason="Waiting for observations matching the selected price and volume sources."/>}
   </Panel>
   <Panel title="Liquidity Heatmap + Tape" description="Broker DOM and genuine executed transactions" status={panelQuality(book.status)}>
    {book.bids?.length||book.asks?.length?<><Heatmap book={book}/><Values items={[["Bid liquidity",book.bid_liquidity],["Ask liquidity",book.ask_liquidity],["Book imbalance",book.imbalance],["Replenishments",book.observed_replenishments]]}/><div className="micro-table"><table><caption>Recent observed liquidity changes</caption><thead><tr><th>Side</th><th>Price</th><th>Change</th><th>Type</th></tr></thead><tbody>{(book.changes||[]).slice(-8).reverse().map((r:Row,i:number)=><tr key={`${r.time_msc}:${r.side}:${r.price}:${i}`}><td>{r.side}</td><td>{number(r.price)}</td><td>{number(r.change)}</td><td>{r.kind}</td></tr>)}</tbody></table></div></>:<Missing reason={book.reason||'No broker DOM observed. A heatmap needs a successful depth subscription and actual book updates.'}/>}
    <p className="micro-note">DOM source: {book.source||'Unavailable'} · Updated {stamp(book.last_ms)}</p><div className="micro-subhead"><h4>Time & sales</h4><Quality value={panelQuality(footprint.tape_status||'UNAVAILABLE')}/></div>
    {footprint.tape?.length?<div className="micro-table"><table><thead><tr><th>Time</th><th>Price</th><th>Volume</th><th>Side / method</th></tr></thead><tbody>{footprint.tape.slice(-10).reverse().map((t:Row,i:number)=><tr key={`${t.time_msc}:${i}`}><td>{stamp(t.time_msc)}</td><td>{number(t.price)}</td><td>{number(t.volume)}</td><td>{t.side} · {t.side_method}</td></tr>)}</tbody></table></div>:<p className="micro-note">The current feed supplies quote updates. Quote changes are not displayed as executed trades.</p>}
   </Panel>
   <Panel title="Footprint + Delta" description="Executed buy/sell volume by time and price level" status={panelQuality(footprint.status)}>
    <label className="micro-selector">Footprint period<select value={footPeriod} onChange={e=>setFootPeriod(e.target.value)}>{(data.configuration?.footprint_seconds||[60,180,300,900]).map((s:number)=><option key={s} value={String(s)}>{s/60} minutes</option>)}</select></label>
    <p className="micro-note">Aggressor-side information: {footprint.aggressor_status||'UNAVAILABLE'} · Updated {stamp(footprint.last_ms)} · Large execution clusters: {footprint.clusters?.length||0}</p>
    {latest?<><Values items={[["Delta",latest.delta],["CVD",footprint.cvd],["Unknown-side volume",footprint.unknown_volume],["Trades / second",footprint.trade_frequency_per_second]]}/><div className="micro-table"><table><thead><tr><th>Price</th><th>Aggressive sell</th><th>Aggressive buy</th><th>Delta</th><th>Imbalance</th></tr></thead><tbody>{latest.levels.slice(-30).reverse().map((r:Row)=><tr key={r.price}><td>{number(r.price,5)}</td><td>{number(r.sell)}</td><td>{number(r.buy)}</td><td>{number(r.delta)}</td><td>{r.imbalance||'—'}</td></tr>)}</tbody></table></div><p className="micro-note">{footprint.absorption||'No absorption hypothesis'} · {footprint.exhaustion||'No exhaustion hypothesis'} · {footprint.periods?.[footPeriod]?.delta_divergence||'No delta divergence'}</p></>:<Missing reason="Executed trade volume is unavailable on this feed. True footprint, delta and CVD cannot be calculated from bid/ask quote changes."/>}
   </Panel>
   <Panel title="Market Profile + Volume Profile" description="Developing profiles from declared observed data" status={range?.status||panelQuality(data.profiles?.status)}>
    <div className="micro-controls"><label>Profile window<select value={profilePeriod} onChange={e=>{setProfilePeriod(e.target.value);setRange(null);}}>{['session','daily','weekly','monthly','composite'].map(p=><option key={p}>{p}</option>)}</select></label><button className="secondary" aria-pressed={tpo} onClick={()=>setTpo(!tpo)}>{tpo?'Show volume':'Show TPO'}</button></div>
    {activeProfile?.available?<><Values items={[["POC",zones?.poc],["VAH",zones?.vah],["VAL",zones?.val],["Initial balance high",activeProfile.initial_balance?.high],["Initial balance low",activeProfile.initial_balance?.low],["Single prints",activeProfile.single_prints?.length]]}/><ProfileChart profile={activeProfile} tpo={tpo}/>{activeProfile.display_scope&&<p className="micro-note">Chart view: up to 128 levels around POC, from {activeProfile.total_levels} aggregated levels.</p>}<p className="micro-note">HVN: {(activeProfile.hvn||[]).slice(0,6).map((x:number)=>number(x)).join(', ')||'None'} · LVN: {(activeProfile.lvn||[]).slice(0,6).map((x:number)=>number(x)).join(', ')||'None'}</p><p className="micro-note">Poor high {activeProfile.poor_high?'observed':'not observed'} · Poor low {activeProfile.poor_low?'observed':'not observed'} · Excess high {activeProfile.excess_high?'observed':'not observed'} · Excess low {activeProfile.excess_low?'observed':'not observed'}</p></>:<Missing reason="Waiting for observations to build a profile. Full historical coverage is not assumed."/>}
    <p className="micro-note">Macro-to-micro location: {['monthly','weekly','daily','session'].map(window=>{const area=data.profiles?.windows?.[window]?.[tpo?'tpo':'volume'];return window+': '+(area?.poc==null||data.price==null?'unavailable':data.price>area.vah?'above value':data.price<area.val?'below value':'within value');}).join(' · ')}</p>
    <button className="secondary" disabled={visibleRows.length<2} onClick={async()=>{try{setRange(await scopedRequest(`/accounts/${selected}/analytics/${encodeURIComponent(symbol)}/range?start_ms=${visibleRows[0].time}&end_ms=${visibleRows.at(-1)?.time}`));}catch(e){setError((e as Error).message);}}}>Profile visible VWAP chart range</button>
    <details><summary>Fixed / visible time range and stored profiles</summary><p>Enter the time range visible on your chart. Calculations use retained observations only.</p><label>Range start<input aria-label="Profile range start" type="datetime-local" value={rangeStart} onChange={e=>setRangeStart(e.target.value)}/></label><label>Range end<input aria-label="Profile range end" type="datetime-local" value={rangeEnd} onChange={e=>setRangeEnd(e.target.value)}/></label><button className="secondary" disabled={!rangeStart||!rangeEnd} onClick={async()=>{try{setRange(await scopedRequest(`/accounts/${selected}/analytics/${encodeURIComponent(symbol)}/range?start_ms=${new Date(rangeStart).getTime()}&end_ms=${new Date(rangeEnd).getTime()}`));}catch(e){setError((e as Error).message);}}}>Calculate range</button><button className="quiet" onClick={async()=>{try{const r=await scopedRequest(`/accounts/${selected}/analytics/${encodeURIComponent(symbol)}/history`);setHistory(r.records);}catch(e){setError((e as Error).message);}}}>Load stored profiles</button>{range&&<p>{range.range_complete?'Range covered by retained observations':'Partial range: observations are missing outside retention'}</p>}<p>{history.length} stored snapshots loaded</p>{history.slice(-5).map((r:Row,i:number)=><p key={`${r.time_msc}:${i}`}>{stamp(r.time_msc)} · {Object.keys(r.payload).join(', ')}</p>)}</details>
   </Panel>
  </div>
  <section className="panel micro-filter"><div><Layers size={20} aria-hidden="true"/><h3>Micro-execution analysis</h3><Quality value={stale?'DATA UNAVAILABLE':data.micro_filter?.decision||'DATA UNAVAILABLE'}/></div><p>{data.configuration?.execution_veto?'Entry veto enabled for this broker/instrument; entries require matching fresh confirmation.':'Advisory mode; this score does not control entries.'} Existing account controls still apply.</p><Values items={[["Confidence",`${number((data.micro_filter?.confidence||0)*100,1)}%`],["Missing evidence",data.micro_filter?.missing?.join(', ')||data.micro_filter?.reasons?.join(', ')||'—']]}/></section>
  <section className="panel micro-performance"><header><BarChart3 size={20} aria-hidden="true"/><h3>Feed & processing measurements</h3></header><Values items={[["Queue",`${data.health?.queue_depth??0} / ${data.health?.queue_capacity??'—'}`],["Dropped events",data.health?.counters?.dropped_events||0],["History drops",data.health?.history_dropped||0],["Host CPU",`${number(data.health?.cpu_percent,1)}%`],["Process memory",`${number(data.health?.memory_mb,1)} MB`],["Last error",data.health?.last_error||'None']]}/><div className="micro-table"><table><thead><tr><th>Measurement / ms</th><th>P50</th><th>P95</th><th>P99</th></tr></thead><tbody>{Object.entries(data.health?.latency_ms||{}).map(([key,value])=><tr key={key}><th>{key.replaceAll('_',' ')}</th>{['p50','p95','p99'].map(p=><td key={p}>{number((value as Row)[p],3)}</td>)}</tr>)}</tbody></table></div><div role="status">{(data.health?.alerts||[]).map((a:Row)=><p key={a.metric} className="alert">{a.metric}: P95 {number(a.p95_ms,2)} ms exceeds {a.threshold_ms} ms threshold.</p>)}</div><p className="micro-note">Percentiles use bounded recent samples across this analytics runtime. Historical retention: {data.health?.history_retention_limit||'—'} events; {data.health?.history_retention_evicted||0} expired by policy. Broker clock lead observations: {data.health?.counters?.broker_clock_lead_observations||0}.</p></section>
 </div>;
}
