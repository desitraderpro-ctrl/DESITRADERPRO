import {AgentPortrait} from './CinematicPresentation';
import {instrumentLabel} from './instrumentLabel';
import React, {useEffect, useRef, useState} from 'react';
import {Activity, Download, Globe, RefreshCw, Settings, Radio} from 'lucide-react';
import './news-hunter.css';

type Row = Record<string, any>;
type Request = (path: string, options?: RequestInit) => Promise<any>;
const names: [string, string][] = [
  ['footprint','Advanced Footprint Analysis'], ['bid_ask_imbalance','Bid × Ask Imbalance'],
  ['bar_delta','Bar Delta'], ['rolling_cvd','Rolling Cumulative Volume Delta (CVD)'],
  ['session_cvd','Session CVD'], ['absorption','Absorption Detection'],
  ['exhaustion','Exhaustion Detection'], ['dom','DOM Liquidity Analysis'],
  ['iceberg_replenishment','Iceberg / Liquidity Replenishment Detection'],
  ['volume_profile','Volume Profile'], ['profile_levels','POC / VAH / VAL / HVN / LVN'],
  ['market_structure','Market Structure and Liquidity Sweeps'],
  ['multi_factor_signal','Multi-factor BUY/SELL Signal Generation'],
];
const n = (v: any, digits=3) => typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString(undefined,{maximumFractionDigits:digits}) : '—';
const when = (v: any) => v ? new Date(v).toLocaleString() : '—';
const age = (v: any) => typeof v !== 'number' || !Number.isFinite(v) ? '—' :
  v < -1000 ? 'Timestamp ahead' : n(Math.max(0,v),0)+' ms';
const footprintLocked = (s: Row) =>
  s.quality?.terminal_connected === true && s.quality?.access?.footprint === false;
function Action({value}:{value:string}) { return <span className={'nh-action '+value.toLowerCase()}>{value}</span>; }
function Value({label,value}:{label:string,value:React.ReactNode}) { return <div className="nh-value"><span>{label}</span><strong>{value}</strong></div>; }
function Data({value}:{value:any}) {
  if (value == null) return <span className="nh-muted">No observation</span>;
  if (Array.isArray(value)) return value.length ? <div className="nh-data-list">{value.slice(0,12).map((v,i)=><Data key={i} value={v}/>)}</div> : <span className="nh-muted">No candidates observed</span>;
  if (typeof value === 'object') return <dl className="nh-data">{Object.entries(value).filter(([k])=>!['rows','groups','bids','asks','bins','node_method'].includes(k)).map(([k,v])=><div key={k}><dt>{['poc','vah','val','hvn','lvn'].includes(k)?k.toUpperCase():k.replaceAll('_',' ')}</dt><dd>{v==null||typeof v==='object'?<Data value={v}/>:typeof v==='number'?k.endsWith('_ms')&&k!=='age_ms'?when(v):n(v):typeof v==='boolean'?v?'Yes':'No':String(v).replaceAll('_',' ')}</dd></div>)}</dl>;
  return <span>{String(value)}</span>;
}
function explanation(key:string, f:Row) {
  if(!f) return 'Waiting for live observations';
  switch(key) {
    case 'footprint': return n(f.total_rows,0)+' price levels · '+n(f.row_size)+' row size';
    case 'bid_ask_imbalance': return n(f.buy_levels,0)+' buy / '+n(f.sell_levels,0)+' sell · stacked '+n(f.stacked_buy,0)+' / '+n(f.stacked_sell,0);
    case 'bar_delta': return 'M1 delta '+n(f.delta)+' · '+(f.partial_bar?'partial bar':'full bar');
    case 'rolling_cvd': return n(f.delta)+' over '+f.seconds+'s · '+(f.complete_window?'complete window':'partial window');
    case 'session_cvd': return n(f.delta)+' · '+(f.complete?'complete session':'partial session');
    case 'absorption': case 'exhaustion': return f.detected ? 'Inferred candidate · '+(f.direction>0?'buy-side evidence':f.direction<0?'sell-side evidence':'direction unconfirmed') : 'No candidate observed';
    case 'dom': return f.ready ? 'Spread '+n(f.spread_bps)+' bps · imbalance '+n(f.imbalance,1) : 'Book synchronizing';
    case 'iceberg_replenishment': return (f.candidates?.length||0)+' replenishment candidates · inferred';
    case 'volume_profile': return f.available?'Terminal estimate · POC '+n(f.poc,2)+' · '+n(f.rows,0)+' price bins':'Waiting for the Terminal profile · check official account access';
    case 'profile_levels': return 'POC '+n(f.poc,2)+' · VAH '+n(f.vah,2)+' · VAL '+n(f.val,2)+' · HVN '+n(f.hvn,2)+' · LVN '+n(f.lvn,2);
    case 'market_structure': return (f.trend||'warming up').replaceAll('_',' ')+' · '+(f.sweep?'sweep candidate':'no sweep candidate');
    default: return f.action+' · score '+n(f.score,1)+' / threshold '+n(f.threshold,0);
  }
}
function Footprint({f}:{f:Row}) { return <div className="nh-table"><table><caption>Current Terminal M1 footprint · signed notional volume</caption><thead><tr><th>Price</th><th>Bid sells</th><th>Ask buys</th><th>Delta</th><th>Diagonal imbalance</th></tr></thead><tbody>{[...(f?.rows||[])].reverse().map((r:Row)=><tr key={r.price}><td>{n(r.price,2)}</td><td>{n(r.sell)}</td><td>{n(r.buy)}</td><td className={r.delta>=0?'positive':'negative'}>{n(r.delta)}</td><td>{[r.buy_imbalance?'BUY':'',r.sell_imbalance?'SELL':''].filter(Boolean).join(' / ')||'—'}</td></tr>)}</tbody></table>{!f?.rows?.length&&<p className="nh-muted">Collecting executions for this minute.</p>}</div>; }
function Profile({f}:{f:Row}) {
  if(!f?.available) return <p className="nh-muted" role="status">Waiting for the official Terminal to load its Volume Profile. If account access is gated, sign in directly in the Terminal.</p>;
  return <><Data value={f}/><p className="nh-muted">POC, VAH and VAL use the Terminal’s profile calculation. HVN and LVN identify its highest and lowest nonzero-volume price bins. This is a candle-distribution estimate.</p><div className="nh-table"><table><caption>Official Terminal profile · estimated notional volume by price</caption><thead><tr><th>Price</th><th>Estimated volume</th></tr></thead><tbody>{[...(f.bins||[])].reverse().map((b:Row)=><tr key={b.price}><td>{n(b.price,2)}</td><td>{n(b.volume,2)}</td></tr>)}</tbody></table></div></>;
}
function Book({f}:{f:Row}) { return <><p className="nh-muted">{f?.ready?'Terminal L2 book observed':'Book is unavailable'} · displayed sizes can change or be cancelled.</p><div className="nh-book">{['bids','asks'].map(side=><div className="nh-table" key={side}><table><caption>{side==='bids'?'Bid liquidity':'Ask liquidity'}</caption><thead><tr><th>Price</th><th>Quantity</th></tr></thead><tbody>{(f?.[side]||[]).map((r:Row)=><tr key={r.price}><td>{n(r.price,2)}</td><td>{n(r.quantity)}</td></tr>)}</tbody></table></div>)}</div><Data value={{walls:f?.walls,replenishment:f?.replenishment}}/></>; }

function SourceMonitor({live,openTerminal}:{live:Row,openTerminal:()=>void}) {
  const symbols = ['BTCUSD','XAUUSD'];
  return <section className="panel nh-source-monitor">
    <div className="panel-head"><div><h2>Terminal source monitor</h2><p>News Hunter FX Terminal is the source for these decisions. The MT5 pipeline continues separately.</p></div><span className="badge gold">M1 · TWO OFFICIAL SESSIONS</span></div>
    {symbols.some(symbol=>footprintLocked(live[symbol]||{})) && <div className="nh-terminal-controls">
      <p className="nh-muted">Market prices are updating. Sign in to News Hunter FX and check that your account includes Footprint. Then select Return to terminal to refresh both markets.</p>
      <button className="secondary" onClick={openTerminal}>Open News Hunter FX Terminal</button>
    </div>}
    <div className="nh-source-grid">{symbols.map(symbol=>{
      const s=live[symbol]||{}, q=s.quality||{}, a=q.access||{};
      const status = !q.terminal_connected ? 'Offline / awaiting session' :
        footprintLocked(s) ? 'Connected · Footprint locked' :
        s.ready ? 'Connected · ready' : 'Connected · waiting for data';
      return <article key={symbol}>
        <h3>{instrumentLabel(symbol)}</h3>
        <p>{s.provenance?.market_source?.replaceAll('_',' ')||'Awaiting Terminal connection'} · {s.source_symbol||'Source pending'}</p>
        <div className="nh-quality">
          <Value label="Terminal status" value={status}/>
          <Value label="Last market update" value={when(s.provenance?.market_timestamp_ms)}/>
          <Value label="Last analysis" value={when(q.last_analysis_ms)}/>
          <Value label="Trade freshness" value={age(q.trade_age_ms)}/>
          <Value label="Book freshness" value={age(q.book_age_ms)}/>
          <Value label="Native revision" value={n(s.provenance?.revision,0)}/>
        </div>
        <dl className="nh-data">{[
          ['Footprint',a.footprint&&s.features?.footprint?.available],
          ['Delta',a.footprint&&s.features?.bar_delta?.delta!=null],
          ['CVD',a.footprint&&s.features?.rolling_cvd?.delta!=null],
          ['Imbalance',a.footprint&&s.features?.footprint?.available],
          ['Volume profile',s.features?.volume_profile?.available],
        ].map(([label,available])=><div key={String(label)}><dt>{label}</dt><dd>{available?'Available':'Unavailable / gated'}</dd></div>)}</dl>
        {[...(q.missing_data||s.reasons||[]),...(q.availability_warnings||[])].map((warning:string)=><p className="nh-muted" key={warning}>{warning}</p>)}
      </article>;
    })}</div>
  </section>;
}
function SignalEvidence({signal:s}:{signal:Row}) {
  return <section className="nh-signal-evidence" aria-label="Terminal signal evidence"><div className="nh-quality"><Value label="Terminal entry reference" value={n(s.entry_reference,2)}/><Value label="Calculated confidence" value={n(s.confidence,1)+' / 100'}/><Value label="Generated" value={when(s.generated_at_ms)}/><Value label="Stop-loss reference" value={n(s.stop_loss_reference,2)}/><Value label="Take-profit references" value={(s.take_profit_references||[]).map((x:number)=>n(x,2)).join(' · ')||'—'}/><Value label="Risk / reward references" value={(s.risk_reward_references||[]).map((x:number)=>'1:'+n(x,2)).join(' · ')||'—'}/></div><p className="nh-note">Confidence is calculated evidence strength. It is not a measured historical win probability. Stop and target values are analytical references from Terminal prices.</p><div className="nh-evidence-columns"><div><h3>Bullish evidence</h3><Data value={s.bullish_evidence}/></div><div><h3>Bearish evidence</h3><Data value={s.bearish_evidence}/></div></div><details className="nh-feature"><summary>Supporting factors, classifications, and input trace</summary><div className="nh-feature-content"><Data value={{observed_facts:s.observed_facts,inferred_candidates:s.inferred_candidates,confirmed_conditions:s.confirmed_conditions,supporting_factors:s.supporting_factors,conflicting_factors:s.conflicting_factors,factors:s.factors,provenance:s.provenance,invalidation_conditions:s.invalidation_conditions}}/><a href={'/api/v1/institutional/newshunter/observation/'+encodeURIComponent(s.symbol||'XAUUSD')} target="_blank" rel="noopener noreferrer">Open latest analyzed Terminal observation</a>{s.signal_id&&<a href={'/api/v1/institutional/newshunter/trace/'+encodeURIComponent(s.signal_id)} target="_blank" rel="noopener noreferrer">Open signal generation trace</a>}</div></details></section>;
}

export function NewsHunterFX({api,operator,blocked=false}:{api:Request,operator:boolean,blocked?:boolean}) {
  const [payload,setPayload]=useState<Row>({}),[error,setError]=useState(''),[symbol,setSymbol]=useState('BTCUSD');
  const [view,setView]=useState<'analysis'|'terminal'|'history'|'settings'>('analysis');
  const [clock,setClock]=useState(Date.now()),[draft,setDraft]=useState<Row|null>(null),[saving,setSaving]=useState(false),[notice,setNotice]=useState('');
  const [terminalSymbol,setTerminalSymbol]=useState('XAUUSD');
  const terminalSurface=useRef<HTMLDivElement>(null);
  const [terminalError,setTerminalError]=useState('');
  const nativeAvailable=payload.browser?.available===true;
  const terminalAction=async(action:string)=>{setTerminalError('');try{await api('/institutional/newshunter/browser/action',{method:'POST',body:JSON.stringify({action})});}catch(e){setTerminalError((e as Error).message);}};
  useEffect(()=>{
    if(!nativeAvailable||view!=='terminal')return;
    let alive=true,busy=false; const controller=new AbortController();
    const report=async()=>{
      const rect=terminalSurface.current?.getBoundingClientRect();if(!rect||busy||!alive)return;
      busy=true;
      try{await api('/institutional/newshunter/browser/layout',{method:'POST',signal:controller.signal,body:JSON.stringify({visible:!blocked,x:rect.x,y:rect.y,width:rect.width,height:rect.height,symbol:terminalSymbol})});}
      catch(e){if(alive)setTerminalError((e as Error).message);}finally{busy=false;}
    };
    const observer=new ResizeObserver(()=>void report());
    if(terminalSurface.current)observer.observe(terminalSurface.current);
    window.addEventListener('scroll',report,true);window.addEventListener('resize',report);
    const timer=setInterval(report,700);void report();
    return()=>{alive=false;controller.abort();observer.disconnect();clearInterval(timer);window.removeEventListener('scroll',report,true);window.removeEventListener('resize',report);void api('/institutional/newshunter/browser/layout',{method:'POST',body:JSON.stringify({visible:false})}).catch(()=>{});};
  },[api,nativeAvailable,view,terminalSymbol,blocked]);
  useEffect(()=>{
    let alive=true,busy=false; const controller=new AbortController();
    const refresh=async()=>{if(busy)return;busy=true;try{const p=await api('/institutional/newshunter',{signal:controller.signal});if(alive){setPayload(p&&typeof p==='object'&&!Array.isArray(p)?p:{});setError('');}}catch(e){if(alive)setError((e as Error).message);}finally{busy=false;}};
    void refresh(); const timer=setInterval(()=>{setClock(Date.now());void refresh();},1000);
    return()=>{alive=false;controller.abort();clearInterval(timer);};
  },[api]);
  const live=payload.snapshot?.symbols||{};
  const effective=(s:Row={})=>!error&&payload.status==='running'&&s.expires_at_ms>clock?s.action||'WAIT':'WAIT';
  const s=live[symbol]||{},features=s.features||{},config=payload.config||{};
  const stale=effective(s)==='WAIT'&&(!s.expires_at_ms||s.expires_at_ms<=clock||!!error||payload.status!=='running');
  const settings: [string,string,number,number,number][]=[
    ['signalThreshold','Directional threshold',5,95,1],['confirmationMs','Confirmation (ms)',0,30000,100],
    ['cooldownMs','Signal cooldown (ms)',1000,300000,1000],['rollingSeconds','Rolling CVD window (seconds)',30,3600,10],
    ['warmupSeconds','Minimum live window (seconds)',10,3600,10],['imbalanceRatio','Diagonal imbalance ratio',1.5,10,.1],
    ['stackedLevels','Minimum stacked levels',2,10,1],['minAgreeingGroups','Agreeing factor groups',2,5,1],['maxConflictRatio','Maximum conflict ratio',0,.8,.05],['stopAtrBuffer','Stop ATR buffer',0,3,.05],
  ];
  const save=async(e:React.FormEvent)=>{e.preventDefault();setSaving(true);setNotice('');try{await api('/institutional/newshunter/settings',{method:'POST',body:JSON.stringify(draft)});setNotice('Settings saved. New Terminal confirmations are being evaluated.');setDraft(null);}catch(e){setNotice((e as Error).message);}finally{setSaving(false);}};
  return <div className="nh-workspace">
    <section className="panel nh-command"><div className="nh-heading"><div className="nh-emblem"><Radio size={25}/></div><div><p className="eyebrow">TERMINAL-NATIVE INTELLIGENCE</p><h2>News Hunter FX</h2><p>Two official market sessions · continuous M1 decisions · traceable Terminal inputs</p></div><span className="badge gold">SIGNALS ONLY</span></div>
      <div className="nh-toolbar"><div className="segments" role="group" aria-label="News Hunter FX views">{(['analysis','terminal','history','settings'] as const).map(v=><button key={v} className={view===v?'selected':''} aria-pressed={view===v} onClick={()=>{setView(v);if(v==='settings')setDraft({...config,weights:{...config.weights}});}}>{v==='analysis'?<Activity size={16}/>:v==='terminal'?<Globe size={16}/>:v==='settings'?<Settings size={16}/>:<Radio size={16}/>} {v==='analysis'?'Live analysis':v==='terminal'?'Terminal':v==='history'?'Signal history':'Settings'}</button>)}</div><a className="secondary nh-export" href="/api/v1/institutional/newshunter/export" download><Download size={16}/> Export data</a></div>
      <p className="nh-status" role="status">{error?'Host connection interrupted':payload.status==='running'?'Official Terminal observation running':payload.status==='disabled'?'Terminal observation is unavailable in this web-only host':'Terminal observer '+(payload.status||'starting')} · latest publication {when(payload.snapshot?.generated_at_ms)}</p>
      {payload.error&&<p className="negative">{payload.error}</p>}
      {error&&<p className="negative" role="alert">{error}</p>}
    </section>
    {view==='analysis'&&<>
      <SourceMonitor live={live} openTerminal={()=>setView('terminal')}/>
      <div className="nh-signals">{['BTCUSD','XAUUSD'].map(sym=>{const x=live[sym]||{},q=x.quality||{};return <button key={sym} className={'panel nh-signal '+(symbol===sym?'selected':'')} aria-pressed={symbol===sym} onClick={()=>setSymbol(sym)}><div className="nh-signal-top"><div><h3>{instrumentLabel(sym)} <small>{sym==='BTCUSD'?'Bitcoin':'Gold'}</small></h3><p>{x.source||'News Hunter FX Terminal'} · {x.source_symbol||'Awaiting official session'}</p></div><Action value={effective(x)}/></div><div className="nh-signal-values"><Value label="Last execution price" value={n(x.price,2)}/><Value label="Directional score" value={n(x.score,1)}/></div><p className="nh-reasons">{effective(x)==='WAIT'&&x.expires_at_ms<=clock?'Awaiting a fresh publication':(x.reasons||['Connecting to public feeds']).join(' · ')}</p><div className="nh-signal-footer"><span>Trades {age(q.trade_age_ms)}</span><span>Book {age(q.book_age_ms)}</span><span>{x.ready?'Data ready':'Warming / blocked'}</span></div></button>;})}</div>
      <section className="panel nh-analysis"><div className="panel-head"><div><h2>{instrumentLabel(symbol)} · 13 automated analyses</h2><p>All inputs come from the official Terminal session. Footprint and delta quantities are notional volume.</p></div><Action value={effective(s)}/></div>
        {stale&&<div className="nh-warning" role="status">These observations are stale or still warming up. The current signal is WAIT.</div>}
        <div className="nh-quality"><Value label="Observed live window" value={n(s.quality?.observed_seconds,1)+'s'}/><Value label="Execution trades" value={n(s.quality?.trade_count,0)}/><Value label="Rolling coverage" value={features.rolling_cvd?.complete_window?'Complete':'Partial'}/><Value label="Session coverage" value={features.session_cvd?.complete?'Complete':'Partial'}/><Value label="Observation revision" value={n(s.provenance?.revision,0)}/><Value label="Market updates observed" value={n(s.quality?.event_count,0)}/></div>
        <div className="nh-factors">{(s.groups||[]).map((g:Row)=><div key={g.name}><div><span>{g.name} · {n(g.weight*100,0)}%</span><strong>{n(g.score,1)}</strong></div><meter min={-100} max={100} value={g.score||0} aria-label={g.name+' directional score'}/></div>)}</div>
        <p className="nh-note">The score measures directional evidence; it is not a probability of profit. Session CVD covers Terminal executions from {when(features.session_cvd?.covered_from_ms)}. Coverage follows data retained by the Terminal. Exchange sequence continuity is not independently established by this observer.</p>
        <SignalEvidence signal={s}/>
        <div className="nh-features">{names.map(([key,label])=><details className="nh-feature" key={key}><summary><AgentPortrait id={key} name={label} department="b" status={features[key]?.status} compact/><span><strong>{label}</strong><small>{explanation(key,features[key])}</small></span></summary><div className="nh-feature-content">{key==='footprint'?<Footprint f={features[key]}/>:key==='dom'?<Book f={features[key]}/>:key==='volume_profile'?<Profile f={features[key]}/>:<Data value={features[key]}/>}</div></details>)}</div>
        <details className="nh-feature"><summary>TPO, whales, and gamma available in this Terminal</summary><div className="nh-feature-content"><Data value={{tpo:features.tpo,gamma:features.gamma,whales:features.whales}}/></div></details><p className="nh-note">Absorption, exhaustion, liquidity sweeps and replenishment are inferred candidates. Aggregated L2 updates cannot confirm a hidden iceberg order. The Terminal may use Binance futures or its Hyperliquid fallback. MT5 has its own active pipeline and does not influence these decisions. Terminal candle-distribution profiles are estimates.</p>
      </section>
    </>}
    {view==='terminal'&&<section className="panel nh-terminal"><div className="panel-head"><div><h2>News Hunter FX terminal</h2><p>{nativeAvailable?'Official News Hunter FX website · your sign-in session stays in its own browser profile.':'Open the official website to sign in to your News Hunter FX account.'}</p></div><div className="nh-terminal-actions">{nativeAvailable?<><button className="primary" onClick={()=>void terminalAction('signin')}>Sign in to News Hunter FX</button><button className="secondary" onClick={()=>void terminalAction('terminal')}>Return to terminal</button><button className="secondary" onClick={()=>void terminalAction('reload')}><RefreshCw size={16}/> Reload</button></>:<><a className="primary nh-export" href="https://newshunterfx.com/#/login" target="_blank" rel="noopener noreferrer">Sign in on official website</a><a className="secondary nh-export" href="https://newshunterfx.com/terminal.html" target="_blank" rel="noopener noreferrer">Open official terminal</a></>}</div></div><div className="nh-terminal-controls"><label>Terminal market<select value={terminalSymbol} onChange={e=>setTerminalSymbol(e.target.value)}><option>BTCUSD</option><option value="XAUUSD">XAUUSDT</option></select></label><p className="nh-muted">{nativeAvailable?'Enter your password directly on the official page below. After signing in, use Return to terminal.':'The two official sessions use the same browser profile. Account sign-in happens on the official website.'}</p></div>{terminalError&&<p className="nh-warning" role="alert">{terminalError}</p>}{payload.browser?.error&&<p className="nh-warning" role="alert">{payload.browser.error}</p>}{nativeAvailable?<div ref={terminalSurface} className="nh-native-terminal" aria-label="Official News Hunter FX browser"><p className="nh-placeholder">{payload.browser?.loading?'Loading official News Hunter FX…':'Official News Hunter FX browser'}</p></div>:<div className="nh-placeholder">Use the official website links above to sign in. Native Terminal observation requires the desktop application.</div>}</section>}
    {view==='history'&&<section className="panel"><div className="panel-head"><div><h2>News Hunter signal history</h2><p>Confirmed BUY / SELL transitions · latest 200 recorded events · archives retained locally</p></div></div><div className="nh-table"><table><thead><tr><th>Issued</th><th>Market</th><th>Source instrument</th><th>Signal</th><th>Price</th><th>Score</th><th>Evidence</th></tr></thead><tbody>{(payload.history||[]).map((h:Row)=><tr key={h.signal_id}><td>{when(h.issued_at_ms)}</td><td>{instrumentLabel(h.symbol)}</td><td>{h.source_symbol}</td><td><Action value={h.action}/></td><td>{n(h.price,2)}</td><td>{n(h.score,1)}</td><td>{h.reasons?.join(' · ')}</td></tr>)}</tbody></table>{!payload.history?.length&&<p className="nh-empty">No confirmed signals recorded yet. Signals appear when live data and directional evidence pass the configured checks.</p>}</div>{!!payload.legacy_history?.length&&<details className="nh-feature"><summary>Preserved independent-feed archive · before Terminal-native integration</summary><div className="nh-feature-content"><Data value={payload.legacy_history}/></div></details>}</section>}
    {view==='settings'&&<section className="panel nh-settings"><div className="panel-head"><div><h2>Live analysis settings</h2><p>Saved locally. Applying changes starts a new Terminal confirmation window.</p></div><span className="badge">{config.mode||'aggressive'}</span></div><form onSubmit={save}><label className="field"><span>Analysis mode</span><select aria-label="Analysis mode" value={draft?.mode??config.mode??'aggressive'} disabled={!operator||saving} onChange={e=>setDraft({...config,...draft,mode:e.target.value,signalThreshold:e.target.value==='conservative'?50:25,confirmationMs:e.target.value==='conservative'?1500:250,minAgreeingGroups:e.target.value==='conservative'?3:2})}><option value="aggressive">Aggressive M1 scalping</option><option value="conservative">Conservative confirmation</option></select></label><div className="nh-settings-grid">{settings.map(([key,label,min,max,step])=><label className="field" key={key}><span>{label}</span><input type="number" required min={min} max={max} step={step} disabled={!operator||saving} value={draft?.[key]??config[key]??''} onChange={e=>setDraft({...draft,[key]:Number(e.target.value)})}/><small>{min}–{max}</small></label>)}</div><fieldset className="nh-factor-weights"><legend>Factor-group weights · must total 1.00</legend>{Object.entries(config.weights||{}).map(([key,value])=><label className="field" key={key}><span>{key.replaceAll('_',' ')}</span><input aria-label={key+' weight'} type="number" min={0} max={1} step={.01} disabled={!operator||saving} value={draft?.weights?.[key]??value as number} onChange={e=>setDraft({...config,...draft,weights:{...config.weights,...draft?.weights,[key]:Number(e.target.value)}})}/></label>)}</fieldset><button className="primary" disabled={!operator||saving||!draft}>{saving?'Applying…':'Save analysis settings'}</button><p className="nh-status" role="status">{notice}</p></form><details className="nh-feature"><summary>Feed and freshness configuration</summary><div className="nh-feature-content"><Data value={config}/></div></details></section>}
  </div>;
}
