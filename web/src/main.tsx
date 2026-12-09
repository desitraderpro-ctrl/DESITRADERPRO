import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { createChart, CandlestickSeries, ColorType, type UTCTimestamp } from 'lightweight-charts';
import { Activity, ArrowDownRight, ArrowRight, ArrowUpRight, Bell, BookOpen, Bot, ChartCandlestick, Check, ChevronDown, ChevronRight, CircleHelp, Clock, Cpu, Download, FlaskConical, Gauge, Globe, History, LayoutDashboard, LockKeyhole, LogOut, Menu, Pause, Plus, Radio, RefreshCw, Settings, Shield, ShieldAlert, SlidersHorizontal, Smartphone, Terminal, Wallet, Wifi, X, Zap, Layers, type LucideIcon } from 'lucide-react';
import './style.css';
import './cinematic.css';
import './performance.css';
import {QuoteActivity} from './QuoteActivity';
import {CinematicBackdrop, DepartmentLinks, GraphicsPreferences, useGraphicsQuality} from './CinematicPresentation';
import { MT5Connection, MT5DataStatus } from './MT5Connection';
import { ExecutionControl, mt5ConnectionLabel, mt5ConnectionIssueMessage, mt5ExecutionLabel } from './ExecutionControl';
import { LiveBasketDashboard } from './LiveBasketDashboard';
import { BinanceAccounts } from './BinanceAccounts';
import { FuturesBasketDashboard } from './FuturesBasketDashboard';
import { FuturesAccountControls } from './FuturesAccountControls';
import { BinanceSystemHealth } from './BinanceSystemHealth';
import { MicrostructureDashboard } from './MicrostructureDashboard';
import { UnifiedSignalFeed } from './UnifiedSignalFeed';
import { InstitutionalSignals } from './InstitutionalSignals';
import { PerformanceCommandCenter } from './PerformanceCommandCenter';
const NewsHunterFX = React.lazy(() => import('./NewsHunterFX').then(module => ({default:module.NewsHunterFX})));
const TerminalScalpingSignals = React.lazy(() => import('./TerminalScalpingSignals').then(module => ({default:module.TerminalScalpingSignals})));
const DepartmentC = React.lazy(() => import('./DepartmentC').then(module => ({default:module.DepartmentC})));

type Row = Record<string, any>;
type Page = 'Command Center'|'Brokers & Accounts'|'Markets'|'Institutional AI'|'Department C'|'AI Basket Engine'|'Signals'|'Live Execution'|'Positions'|'Profit Exit Monitor'|'Compounding'|'Risk Center'|'Strategy Lab'|'System Health'|'Settings & Audit'|'Support';
const nav: {label:Page,icon:LucideIcon,group?:string}[] = [
  {label:'Command Center',icon:LayoutDashboard,group:'WORKSPACE'}, {label:'Brokers & Accounts',icon:Wallet}, {label:'Markets',icon:ChartCandlestick},
  {label:'Institutional AI',icon:Bot,group:'INTELLIGENCE'}, {label:'Department C',icon:Cpu}, {label:'AI Basket Engine',icon:Layers}, {label:'Signals',icon:Radio}, {label:'Live Execution',icon:Zap}, {label:'Positions',icon:Activity}, {label:'Profit Exit Monitor',icon:Clock},
  {label:'Compounding',icon:ArrowUpRight,group:'CONTROL'}, {label:'Risk Center',icon:Shield}, {label:'Strategy Lab',icon:FlaskConical}, {label:'System Health',icon:Cpu}, {label:'Settings & Audit',icon:Settings},
];
const money = (value:any,currency='USD') => value == null ? '—' : new Intl.NumberFormat('en-US',{style:'currency',currency,maximumFractionDigits:2}).format(Number(value));
const date = (s:any) => s ? new Date(s).toLocaleString() : '—';
function Icon({as:C,size=18}:{as:LucideIcon,size?:number}){return <C size={size} aria-hidden="true" strokeWidth={1.7}/>;}
function Badge({children,tone='neutral'}:{children:React.ReactNode,tone?:string}){return <span className={'badge '+tone}>{children}</span>;}
function Empty({icon=Radio,title,children,action}:{icon?:LucideIcon,title:string,children:React.ReactNode,action?:React.ReactNode}){return <div className="empty"><span className="empty-icon"><Icon as={icon} size={26}/></span><h3>{title}</h3><p>{children}</p>{action}</div>;}
function Panel({title,subtitle,action,children,className=''}:{title:string,subtitle?:string,action?:React.ReactNode,children:React.ReactNode,className?:string}){return <section className={'panel '+className}><div className="panel-head"><div><h2>{title}</h2>{subtitle&&<p>{subtitle}</p>}</div>{action}</div>{children}</section>;}
function Field({label,children,hint}:{label:string,children:React.ReactNode,hint?:string}){return <label className="field"><span>{label}</span>{children}{hint&&<small>{hint}</small>}</label>;}

async function api(path:string,options:RequestInit={}):Promise<any>{
  const controller=new AbortController();
  let timedOut=false;
  const cancel=()=>controller.abort();
  if(options.signal?.aborted)controller.abort();
  options.signal?.addEventListener('abort',cancel,{once:true});
  const timer=setTimeout(()=>{timedOut=true;controller.abort();},15000);
  try{
    let response:Response;
    try{response=await fetch('/api/v1'+path,{...options,signal:controller.signal,headers:{'Content-Type':'application/json',...options.headers},credentials:'same-origin'});}
    catch{throw new Error(timedOut?'The Windows host request timed out after 15 seconds. Check System Health and retry.':options.signal?.aborted?'The Windows host request was cancelled.':'The Windows host could not be reached. Check that the local application host is running and retry.');}
    if(response.status===204)return null;
    let body:Row;
    try{body=await response.json();}
    catch{throw new Error(timedOut?'The Windows host request timed out after 15 seconds. Check System Health and retry.':options.signal?.aborted?'The Windows host request was cancelled.':`The Windows host returned a non-JSON response (HTTP ${response.status}). Check System Health for the failed service and retry.`);}
    if(!response.ok){
      const detail=Array.isArray(body?.detail)?body.detail.map((entry:Row)=>`${entry.field||entry.loc?.join('.')||'Request'}: ${entry.message||entry.msg||'Invalid value'}`).join(' · '):typeof body?.detail==='string'?body.detail:`The Windows host returned HTTP ${response.status}.`;
      throw new Error(detail);
    }
    // Revoked MT5 records remain available to history, outside active account selectors.
    if(path==='/accounts'&&Array.isArray(body))return body.filter(account=>account.status!=='CREDENTIALS_REVOKED');
    return body;
  }finally{clearTimeout(timer);options.signal?.removeEventListener('abort',cancel);}
}

function App(){
  const graphics=useGraphicsQuality();
  const [auth,setAuth]=useState<Row|null>(null),[page,setPage]=useState<Page>('Command Center'),[accountRows,setAccounts]=useState<Row[]|null>(null),[health,setHealth]=useState<Row>({}),[risk,setRisk]=useState<Row>({}),[quotes,setQuotes]=useState<Row[]>([]),[positions,setPositions]=useState<Row[]>([]);
  const [healthError,setHealthError]=useState(''),[accountsError,setAccountsError]=useState('');
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false),[wizard,setWizard]=useState(false),[menu,setMenu]=useState(false),[selected,setSelected]=useState(''),[connected,setConnected]=useState(true),[confirm,setConfirm]=useState<{title:string,text:string,action:()=>Promise<void>,dangerLabel?:string}|null>(null);
  const [credentials,setCredentials]=useState<Row|null>(null);
  const [wizardInitialMode,setWizardInitialMode]=useState<'DEMO'|'LIVE'>('DEMO');
  const [basketView,setBasketView]=useState<'gold'|'binance'>('gold');
  const [executionView,setExecutionView]=useState<'mt5'|'binance'>('mt5');
  const [futuresAccountId,setFuturesAccountId]=useState('');
  const [showBinanceAccounts,setShowBinanceAccounts]=useState(false);
  const [institutionalWorkspace,setInstitutionalWorkspace]=useState<'analysis'|'signals'|'newshunter'>('newshunter');
  const refreshing=useRef(new Map<string,Promise<void>>());
  const refresh=useCallback(()=>{
    const requests=refreshing.current;
    function load(path:string,apply:(value:any)=>void,failed?:(message:string)=>void){
      const existing=requests.get(path);
      if(existing)return existing;
      const pending=api(path).then(apply).catch((cause:Error)=>{
        if(cause.message.includes('Sign in'))setAuth(null);
        failed?.(cause.message);
      }).finally(()=>requests.delete(path));
      requests.set(path,pending);
      return pending;
    }
    return Promise.all([
      load('/accounts',value=>{setAccounts(value);setAccountsError('');},setAccountsError),
      load('/system/health',value=>{setHealth(value);setHealthError('');setConnected(true);},message=>{
        setHealthError(message);setConnected(false);
      }),
      load('/risk/summary',setRisk),
      load('/market/quotes',setQuotes),
      load('/positions',setPositions),
    ]).then(()=>{});
  },[]);
  const accounts=useMemo(()=>{
    const workers:Row[]=health.workers??[];
    const connectionIssues=new Map(workers.map(worker=>[worker.account_id,worker.last_error?.code]));
    return (accountRows??[]).map(account=>{
      const failed=['DISCONNECTED','DEGRADED','RECONNECTING'].includes(account.status);
      const issue=failed?connectionIssues.get(account.id):undefined;
      return issue?{...account,connection_issue:issue}:account;
    });
  },[accountRows,health.workers]);
  useEffect(()=>{api('/auth/status').then(setAuth).catch(e=>setError(e.message));},[auth===null]);
  useEffect(()=>{if(!auth?.authenticated)return;refresh();let socket:WebSocket|undefined;try{socket=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/api/v1/ws`);socket.onmessage=e=>{try{const event=JSON.parse(e.data);if(event.event_type==='market.quotes')setQuotes(event.payload);}catch{/* polling remains available */}};}catch{/* polling remains available */}const timer=setInterval(refresh,5000);return()=>{clearInterval(timer);socket?.close();};},[auth?.authenticated,refresh]);
  useEffect(()=>{if(!accounts.some(account=>account.id===selected))setSelected(accounts[0]?.id??'');},[accounts,selected]);
  useEffect(()=>{document.title=`${page} · DESITRADERPRO EA`;setMenu(false);},[page]);
  useEffect(()=>{if(!notice)return;const timer=setTimeout(()=>setNotice(''),6000);return()=>clearTimeout(timer);},[notice]);
  const act=async(path:string,body:Row={},success='Saved',method:'POST'|'DELETE'='POST')=>{setBusy(true);setError('');try{await api(path,{method,body:method==='POST'?JSON.stringify(body):undefined});setNotice(success);await refresh();}catch(e){setError((e as Error).message);}finally{setBusy(false);}};
  const operator=auth?.role==='operator';
  const active=accounts.filter(a=>['CONNECTED_READ_ONLY','DEMO_ARMED','LIVE_LOCKED'].includes(a.status));
  const account=accounts.find(a=>a.id===selected),snap=account?.snapshot?.account;
  const goto=(p:Page)=>{setPage(p);window.scrollTo(0,0);};
  const openBinanceExecution=()=>{setExecutionView('binance');goto('Live Execution');};
  const openBinanceSettings=(id:string)=>{setFuturesAccountId(id);setBasketView('binance');goto('AI Basket Engine');};
  if(!auth?.authenticated)return <Auth auth={auth} onAuth={async()=>{setAuth(await api('/auth/status'));}} error={error}/>;
  const sector=['Institutional AI','Department C','Markets','Signals','AI Basket Engine','Positions','Profit Exit Monitor','Strategy Lab'].includes(page)?'market':
    ['Brokers & Accounts','Live Execution','Risk Center','Compounding'].includes(page)?'control':'workspace';
  const binanceBanner=(page==='AI Basket Engine'&&basketView==='binance')||
    (page==='Live Execution'&&executionView==='binance')||
    (page==='Brokers & Accounts'&&operator&&showBinanceAccounts);
  return <div className="app-shell" data-deck={page} data-sector={sector} data-graphics={graphics.effective} data-paused={graphics.hidden}>
    <aside className={'sidebar '+(menu?'open':'')}>
      <a href="#" className="brand" onClick={e=>{e.preventDefault();goto('Command Center');}}><img src="/brand/logo.webp" alt="DESITRADERPRO logo"/><span>DESITRADERPRO <b>EA</b><small>PRECISION. DISCIPLINE. CONTROL.</small></span></a>
      <nav aria-label="Main navigation">{nav.map(item=><React.Fragment key={item.label}>{item.group&&<p className="nav-group">{item.group}</p>}<button className={page===item.label?'nav-item selected':'nav-item'} onClick={()=>goto(item.label)} aria-current={page===item.label?'page':undefined}><Icon as={item.icon}/><span>{item.label}</span>{page===item.label&&<i/>}</button></React.Fragment>)}</nav>
      <div className="sidebar-bottom"><button className="nav-item" onClick={()=>goto('Support')}><Icon as={CircleHelp}/><span>Help & support</span><Icon as={ArrowUpRight} size={14}/></button><div className="host-card"><span className="status-dot"/><div>Private Windows host<small>{connected?'Local services online':'Connection interrupted'}</small></div><Icon as={LockKeyhole} size={14}/></div></div>
    </aside>
    {menu&&<button className="scrim" aria-label="Close navigation" onClick={()=>setMenu(false)}/>}
    <div className="workspace"><header className="topbar"><div className="breadcrumb"><button className="icon-button mobile-menu" aria-label="Open navigation" onClick={()=>setMenu(true)}><Icon as={Menu}/></button><span>Workspace</span><Icon as={ChevronRight} size={14}/><strong>{page}</strong></div><div className="top-actions"><span className="local-tag"><Icon as={LockKeyhole} size={13}/> PRIVATE & LOCAL</span><button className="icon-button" aria-label="View system alerts" onClick={()=>goto('System Health')}><Icon as={Bell}/></button><img className="header-logo" src="/brand/icon-192.png" alt="DESITRADERPRO logo"/><span className="avatar">DP</span></div></header>
    <main id="main-content">
      {!connected&&<div className="alert danger" role="alert"><Icon as={Wifi}/> Host connection lost. Displayed data may be stale. Controls require a connection.</div>}
      {error&&<div className="alert danger" role="alert"><Icon as={ShieldAlert}/><span>{error}</span><button className="icon-button" aria-label="Dismiss error" onClick={()=>setError('')}><Icon as={X}/></button></div>}
      {notice&&<div className="alert success" role="status"><Icon as={Check}/>{notice}</div>}
      <div className="page-title cinematic-title"><CinematicBackdrop key={page} page={page} quality={graphics} binance={binanceBanner}/><div><p className="eyebrow">{page==='Command Center'?'DESITRADERPRO EA':sector==='market'?'Market intelligence':sector==='control'?'Trading operations':'Workspace'}</p><h1>{page}</h1><p>{page==='Command Center'?'A clear view of your accounts, intelligence, and execution.':descriptions[page]}</p></div><div className="title-actions"><Badge tone="gold"><span className="status-dot amber"/> {page==='Department C'?'DEPARTMENT C · BROKER SIGNALS':risk.kill_switch?'KILL SWITCH ACTIVE':risk.live_enabled?'LIVE AUTO BOT ACTIVE':risk.execution_enabled?'DEMO AUTO BOT ACTIVE':'AUTO BOT OFF'}</Badge>{operator&&<button className="primary" onClick={()=>setWizard(true)}><Icon as={Plus}/> Add account</button>}</div></div>
      {operator&&page==='Brokers & Accounts'&&<MT5Connection api={api} onConnected={async id=>{await refresh();setSelected(id);goto('Markets');}}/>}
      {selected&&['Command Center','Markets','System Health'].includes(page)&&<MT5DataStatus api={api} accountId={selected} mode={account?.mode}/>}
      {page==='Command Center'&&<>
        <div className="overview-grid"><section className="balance-panel"><div className="balance-top"><span><Icon as={Wallet}/> ACCOUNT BALANCE</span><Badge tone="gold">{account?.mode||'DEMO FIRST'}</Badge></div><select aria-label="Account for balance" className="account-picker" value={selected} onChange={e=>setSelected(e.target.value)}>{accounts.length?accounts.map(a=><option key={a.id} value={a.id}>{a.nickname} · {a.server}</option>):<option value="">No account connected</option>}</select><div className="balance-value">{money(snap?.balance,snap?.currency)}</div><div className="balance-caption"><span className="tiny-dot"/> {snap?`Last broker snapshot · ${date(account?.snapshot?.as_of)}`:'Waiting for your first verified account'}</div><div className="balance-stats"><div><span>Equity</span><strong>{money(snap?.equity,snap?.currency)}</strong></div><div><span>Free margin</span><strong>{money(snap?.margin_free,snap?.currency)}</strong></div><div><span>Floating P/L</span><strong className={Number(snap?.profit)<0?'negative':'positive'}>{money(snap?.profit,snap?.currency)}</strong></div></div></section>
        <Panel title="Execution control" subtitle="Each account has independent authorization and Auto Bot control." className="control-panel"><div className="bot-control"><div className="bot-symbol"><Icon as={Bot} size={24}/></div><div><h3>Auto Bot <Badge tone="gold">MT5</Badge></h3><p>{account?.execution?.state ? mt5ExecutionLabel(account.execution.state) : 'Connect and verify an account'}</p></div><button role="switch" aria-checked={!!account?.execution?.auto_enabled} aria-label="Enable Auto Bot" className={'toggle '+(account?.execution?.auto_enabled?'on':'')} disabled={busy||!connected||!operator||!account||(!account.execution?.auto_enabled&&(!account.execution?.authorized||account.execution?.acceptance_running))} onClick={()=>account&&act(`/accounts/${account.id}/execution/auto`,{enabled:!account.execution?.auto_enabled},`Auto Bot ${account.execution?.auto_enabled?'OFF':'ON'} for ${account.nickname}`)}><span/></button></div><div className="gate-list"><div><span>Account authorization</span><Badge>{account?.execution?.authorized?'AUTHORIZED':'REQUIRED'}</Badge></div><div><span>Risk per trade</span><strong>{account?.risk?.risk_percent||'0.25'}%</strong></div></div><button className="primary full" onClick={()=>goto('Live Execution')}>Open execution controls</button><button className="secondary full" disabled={busy||!connected} onClick={()=>act('/trading/pause',{},'New entries paused')}><Icon as={Pause}/> Pause new entries</button></Panel></div>
        {operator&&<PerformanceCommandCenter api={api}/>}
        {operator&&<FuturesAccountControls api={api} view="overview" openExecution={openBinanceExecution} openSettings={openBinanceSettings}/>}
        <DepartmentLinks open={department=>{
          if(department==='b')setInstitutionalWorkspace('newshunter');
          if(department==='a')setInstitutionalWorkspace('signals');
          goto(department==='c'?'Department C':'Institutional AI');
        }}/>
        {selected&&<QuoteActivity key={selected} accountId={selected} quotes={quotes}/>}
        <div className="metric-grid"><Metric label="Connected accounts" value={`${active.length} / ${accounts.length}`} detail="Verified broker sessions" icon={Globe}/><Metric label="Open positions" value={String(positions.length)} detail="Last broker reconciliation" icon={Activity}/><Metric label="Risk per trade" value="0.25%" detail="Default demo profile" icon={Shield}/><Metric label="Feed status" value={quotes.length?'Receiving':'No feed'} detail={quotes.length?'Check quote age before use':'Broker data required'} icon={Radio}/></div>
        <div className="content-grid"><Panel title="Market overview" subtitle="Your broker. Your prices. Full provenance." action={<button className="text-button" onClick={()=>goto('Markets')}>Open markets <Icon as={ArrowUpRight} size={16}/></button>}><MarketPreview quotes={quotes} onConnect={()=>setWizard(true)} canConnect={operator}/></Panel><Panel title="Your first connection" subtitle="A controlled start, built into the workflow."><div className="steps">{[['01','Connect your broker','Enter your exact MT5 server and account login.',accounts.length>0],['02','Verify the data','Check account identity, symbols, and feed.',active.length>0],['03','Review your risk','Review account limits before enabling execution.',false]].map(([n,t,d,done])=><div className="step" key={String(n)}><span className={done?'done':''}>{done?<Icon as={Check} size={14}/>:n}</span><div><h3>{t}</h3><p>{d}</p></div></div>)}</div><button className="secondary full" onClick={()=>goto('Brokers & Accounts')}>Manage broker accounts <Icon as={ArrowRight} size={16}/></button></Panel></div>
        <Panel title="Recent execution" subtitle="Intents, acknowledgements, fills, and confirmed closes." action={<button className="text-button" onClick={()=>goto('Live Execution')}>View execution results</button>}><Records collection="orders" limit={50} title="Recent broker activity" empty="Your execution history starts here" detail="Connect and verify an MT5 account to enable execution."/></Panel>
      </>}
      {page==='Brokers & Accounts'&&<Panel title="Broker fleet" subtitle="One isolated Windows terminal for every active account." action={<Badge>{accounts.length} accounts</Badge>}>{!accounts.length?<Empty icon={Wallet} title="Connect your first broker" action={operator?<button className="primary" onClick={()=>setWizard(true)}><Icon as={Plus}/> Add account</button>:undefined}>Use the exact server and login provided by your MT5 broker. Credentials stay encrypted on Windows.</Empty>:<div className="account-list">{accounts.map(a=><article className="account-card" key={a.id}><div className="account-card-title"><span className="account-symbol"><Icon as={Wallet}/></span><div><h3>{a.nickname}</h3><p>{a.broker} · {a.server} · {a.login}</p></div><Badge tone={a.mode==='LIVE'?'red':'gold'}>{a.mode}</Badge></div><div className="account-stats"><span>Status <b>{mt5ConnectionLabel(a.status, a.mode)}</b></span>{a.mode==='LIVE'&&<span>Execution <b>{mt5ExecutionLabel(a.execution?.state||'BRIDGE_VERIFICATION_REQUIRED')}</b></span>}<span>Balance <b>{money(a.snapshot?.account?.balance,a.snapshot?.account?.currency)}</b></span><span>Symbols <b>{a.symbols.join(', ')||'Select after discovery'}</b></span></div>{mt5ConnectionIssueMessage(a.connection_issue)&&<p className="form-error" role="status">{mt5ConnectionIssueMessage(a.connection_issue)}</p>}{operator&&<div className="button-row"><button className="primary" disabled={busy||['STARTING_TERMINAL','AUTHENTICATING','CONNECTED_READ_ONLY','LIVE_LOCKED'].includes(a.status)} onClick={()=>act(`/accounts/${a.id}/connect`,{},'Connection requested')}>Connect terminal <Icon as={ArrowRight} size={16}/></button>{a.mode==='LIVE'&&<button className="secondary" onClick={()=>{setExecutionView('mt5');goto('Live Execution');}}>Open execution controls</button>}<button className="secondary" onClick={()=>{setSelected(a.id);goto('Markets');}}>Symbols & charts</button><button className="secondary" disabled={busy||['STARTING_TERMINAL','AUTHENTICATING','CONNECTED_READ_ONLY','LIVE_LOCKED','RECONNECTING','DISCONNECTING'].includes(a.status)} onClick={()=>setCredentials(a)}>Update broker password</button><button className="quiet" onClick={()=>setConfirm({title:'Disconnect this account?',text:'Monitoring will stop. Existing positions remain open at your broker.',action:()=>act(`/accounts/${a.id}/disconnect`,{confirmed:true},'Disconnect requested')})}>Disconnect</button>
        <button className="danger-button" disabled={busy||!connected||!['DISCONNECTED','CREDENTIALS_STORED'].includes(a.status)}
          title={['DISCONNECTED','CREDENTIALS_STORED'].includes(a.status)?undefined:'Disconnect this account first'}
          onClick={()=>setConfirm({
            title:'Delete '+a.nickname+' from the EA?',
            text:'This removes the saved connection and credentials. Broker positions, pending orders and EA trade history are kept.',
            dangerLabel:'Delete account',
            action:()=>act(`/accounts/${a.id}/credentials`,{},a.nickname+' removed from the EA','DELETE'),
          })}>Delete account</button></div>}</article>)}</div>}</Panel>}
      {page==='Brokers & Accounts'&&operator&&<details className="panel" open={showBinanceAccounts} onToggle={e=>setShowBinanceAccounts(e.currentTarget.open)}><summary>Binance accounts and Spot orders</summary>{showBinanceAccounts&&<BinanceAccounts api={api} operator={operator}/>}</details>}
      {page==='Markets'&&<Markets accounts={accounts} selected={selected} setSelected={setSelected} quotes={quotes} operator={operator} onError={setError} onRefresh={refresh} onConnect={id=>act(`/accounts/${id}/connect`,{},'Read-only connection requested')} connectionBusy={busy||!connected}/>}
      {page==='Institutional AI'&&<>
        <div className="filters"><div className="segments" role="group" aria-label="Institutional AI workspaces">{([['newshunter','News Hunter FX'],['analysis','Analysis'],['signals','Signals']] as const).map(([key,label])=><button key={key} className={institutionalWorkspace===key?'active':''} aria-pressed={institutionalWorkspace===key} onClick={()=>setInstitutionalWorkspace(key)}>{label}</button>)}</div></div>
        {institutionalWorkspace==='newshunter'?<React.Suspense fallback={<p role="status">Loading News Hunter FX…</p>}><NewsHunterFX api={api} operator={operator} blocked={wizard||!!confirm||!!credentials}/></React.Suspense>:institutionalWorkspace==='analysis'?<Intelligence accounts={accounts} selected={selected} setSelected={setSelected}/>:<><React.Suspense fallback={<p role="status">Loading nine-agent scalp signals…</p>}><TerminalScalpingSignals api={api} operator={operator}/></React.Suspense><InstitutionalSignals operator={operator}/></>}
      </>}
      {page==='Signals'&&<UnifiedSignalFeed api={api}/>}
      {page==='Department C'&&<React.Suspense fallback={<p role="status">Loading XAUUSD master intelligence…</p>}><DepartmentC api={api} operator={operator}/></React.Suspense>}
      {page==='Live Execution'&&<>
        {operator&&<div className="button-row" role="group" aria-label="Execution platforms">
          <button className="secondary" aria-pressed={executionView==='mt5'} onClick={()=>setExecutionView('mt5')}>MT5</button>
          <button className="secondary" aria-pressed={executionView==='binance'} onClick={()=>setExecutionView('binance')}>Binance Futures</button>
        </div>}
        {operator&&executionView==='binance'
          ?<FuturesAccountControls api={api} view="execution" openExecution={openBinanceExecution} openSettings={openBinanceSettings}/>
          :<ExecutionControl accounts={accounts} api={api} operator={operator} refresh={refresh}/>}
      </>}
      {page==='Positions'&&<Positions positions={positions} accounts={accounts}/>}
      {page==='Profit Exit Monitor'&&<><div className="alert info"><Icon as={Clock}/> Profit exits require net P/L after costs and broker-confirmed closure. The reference timer is a measured target, not a close guarantee.</div><Positions positions={positions} accounts={accounts}/><Panel title="Exit policy" subtitle="Execution release gate"><Empty icon={LockKeyhole} title="Automatic profit exits are not armed">Native close requests, partial-close handling, and reconciliation must pass broker demo acceptance before this control is enabled.</Empty></Panel></>}
      {page==='Compounding'&&<><div className="alert info"><Icon as={Shield}/> Fixed risk percentage. Broker-confirmed balance. Downward lot-step rounding. Every cap applies.</div><Calculator onError={setError}/><Records collection="lot_calculations" title="Sizing audit" empty="No sizing calculations yet" detail="Use the calculator with actual broker specifications. A calculation never authorizes execution."/></>}
      {page==='Risk Center'&&<><div className="metric-grid"><Metric label="Risk per trade" value="0.25%" detail="Default research profile" icon={Shield}/><Metric label="Daily loss lock" value="1%" detail="New entries blocked at limit" icon={ArrowDownRight}/><Metric label="Drawdown lock" value="5%" detail="Configured reference required" icon={Gauge}/><Metric label="Position limit" value="2" detail="1 position per symbol by default" icon={Activity}/></div><div className="content-grid"><Panel title="Emergency controls" subtitle="Stop new entries immediately."><div className="risk-controls"><div><h3>Global pause</h3><p>Existing broker positions remain open.</p><button className="secondary" disabled={busy||!connected} onClick={()=>act('/trading/pause',{},'New entries paused')}><Icon as={Pause}/> Pause new entries</button></div><div><h3>Emergency kill switch</h3><p>A persistent lock across restarts.</p><button className="danger-button" disabled={busy||!connected} onClick={()=>act('/trading/kill-switch',{},'Kill switch activated. Existing positions remain open.')}><Icon as={ShieldAlert}/> Activate kill switch</button>{risk.kill_switch&&operator&&<button className="quiet" onClick={()=>setConfirm({title:'Reset emergency lock?',text:'New entries will remain paused. This does not arm any account.',action:()=>act('/trading/reset-kill',{confirmed:true},'Lock reset; entries remain paused')})}>Reset lock</button>}</div></div></Panel><RiskReleaseGates accounts={accounts} account={account} workers={health.workers||[]} quotes={quotes} risk={risk} connected={connected} operator={operator} onSelect={setSelected} onExecution={()=>goto('Live Execution')}/></div><RiskEditor accounts={accounts} onError={setError} onSaved={refresh} operator={operator}/></>}
      {page==='AI Basket Engine'&&<>
        <div className="button-row" role="group" aria-label="Basket execution routes">
          <button className="secondary" aria-pressed={basketView==='gold'} onClick={()=>setBasketView('gold')}>MT5 Basket Engine</button>
          <button className="secondary" aria-pressed={basketView==='binance'} onClick={()=>setBasketView('binance')}>Binance Futures Basket Engine</button>
        </div>
        {basketView==='gold'?<LiveBasketDashboard api={api} operator={operator} openExecution={()=>{setExecutionView('mt5');goto('Live Execution');}} openAccounts={()=>goto('Brokers & Accounts')} openLiveAccount={()=>{setWizardInitialMode('LIVE');setWizard(true);}}/>:
          <FuturesBasketDashboard api={api} operator={operator} initialAccountId={futuresAccountId}/>}
      </>}
      {page==='Strategy Lab'&&<ReplayLab onError={setError}/>}
      {page==='System Health'&&<SystemHealth health={health} healthError={healthError} accounts={accounts}
        accountsLoaded={accountRows!==null} accountsError={accountsError} operator={operator} busy={busy||!connected}
        onRefresh={()=>void refresh()} onConnect={id=>act(`/accounts/${id}/connect`,{},'Read-only connection requested')}
        openBinanceAccounts={()=>{setShowBinanceAccounts(true);goto('Brokers & Accounts');}}/>}
      {page==='Settings & Audit'&&<><GraphicsPreferences {...graphics}/><SettingsPanel operator={operator} onError={setError} onNotice={setNotice} onLogout={async()=>{await api('/auth/logout',{method:'POST'});setAuth(await api('/auth/status'));}}/><Records collection="audit_logs" title="Operator audit" empty="No actions recorded" detail="Security and operator commands are recorded with UTC timestamps."/></>}
      {page==='Support'&&<Panel title="DESITRADERPRO support" subtitle="Keep control of your trading workspace."><div className="support"><img src="/brand/logo.webp" alt="DESITRADERPRO logo"/><div><Badge tone="gold">DESITRADERPRO EA · {health.version}</Badge><h2>We're here to help.</h2><p>For setup, account connectivity, or product support, contact:</p><a className="support-email" href="mailto:desitraderpro@gmail.com">desitraderpro@gmail.com <Icon as={ArrowUpRight}/></a><p className="muted">Share error codes and the product version. Keep your broker password private.</p></div></div></Panel>}
      <footer><span>DESITRADERPRO EA <b>v{health.version||'0.1.0'}</b></span><span><Icon as={LockKeyhole} size={12}/> Windows execution · Android companion · VPS ready architecture</span><a href="mailto:desitraderpro@gmail.com">Support <Icon as={ArrowUpRight} size={12}/></a></footer>
    </main></div>
    <nav className="bottom-nav" aria-label="Mobile navigation">{([['Command Center',LayoutDashboard,'Home'],['Institutional AI',Bot,'Bot'],['Positions',Activity,'Trades'],['Compounding',Wallet,'Wallet'],['Settings & Audit',Settings,'Settings']] as [Page,LucideIcon,string][]).map(([p,i,label])=><button key={p} className={page===p?'active':''} onClick={()=>goto(p)}><Icon as={i} size={20}/><span>{label}</span></button>)}</nav>
    {credentials&&<BrokerCredentials account={credentials} onClose={()=>setCredentials(null)} onSaved={async()=>{setCredentials(null);await refresh();setNotice('Broker password updated. Read-only connection requested.');}}/>}
    {wizard&&<AccountWizard initialMode={wizardInitialMode} onClose={()=>{setWizard(false);setWizardInitialMode('DEMO');}} onSaved={async(message)=>{setWizard(false);setWizardInitialMode('DEMO');goto('Brokers & Accounts');await refresh();setNotice(message);}}/>}
    {confirm&&<Modal title={confirm.title} onClose={()=>setConfirm(null)}><p className="modal-copy">{confirm.text}</p><div className="modal-actions"><button className="secondary" onClick={()=>setConfirm(null)}>Cancel</button><button className={confirm.dangerLabel?'danger-button':'primary'} onClick={async()=>{const fn=confirm.action;setConfirm(null);await fn();}}>{confirm.dangerLabel||'Confirm'}</button></div></Modal>}
  </div>;
}

const descriptions:Record<Exclude<Page,'Command Center'>,string>={
 'Department C':'XAUUSD signal pairing, live MT5 quotes and account execution status.','Brokers & Accounts':'Your broker connections, isolated and verified.',Markets:'Source-specific market data and multi-timeframe charts.','Institutional AI':'Transparent price intelligence with explicit data provenance.','AI Basket Engine':'Independent basket cycles, confirmed layers, and unified profit exits.',Signals:'Approved XAUUSD signals and their matched A+B source events.','Live Execution':'Follow every intent through to broker reconciliation.',Positions:'Broker-reported positions, protective levels, and floating P/L.','Profit Exit Monitor':'Follow estimated net profit through confirmed closure.',Compounding:'Capped position sizing with a complete calculation audit.','Risk Center':'Define the boundaries. Keep every account accountable.','Strategy Lab':'Test historical data before putting a strategy into execution.','System Health':'Visibility into your Windows host and broker workers.','Settings & Audit':'Manage access, protect your data, and review operator actions.',Support:'Product help and connection guidance.'};
function Metric({label,value,detail,icon}:{label:string,value:string,detail:string,icon:LucideIcon}){return <div className="metric"><div><span>{label}</span><Icon as={icon}/></div><strong>{value}</strong><p>{detail}</p></div>;}

function Auth({auth,onAuth,error}:{auth:Row|null,onAuth:()=>Promise<void>,error:string}){
 const [password,setPassword]=useState(''),[localError,setError]=useState(''),[busy,setBusy]=useState(false);
 const setup=auth?.setup_required&&auth?.scope==='operator';
 return <div className="auth-screen"><div className="auth-art"><img src="/brand/logo.webp" alt="DESITRADERPRO logo"/><p className="eyebrow">DESITRADERPRO EA</p><h1>Precision.<br/>Discipline.<br/><span>Control.</span></h1><p>Your broker-connected trading workspace.<br/>Private by design. Governed by your rules.</p><div className="auth-platforms"><span><Icon as={Terminal}/> Windows</span><span><Icon as={Smartphone}/> Android companion</span><span><Icon as={Globe}/> Windows VPS</span></div></div><div className="auth-form"><Badge tone="gold"><Icon as={LockKeyhole} size={13}/> PRIVATE WORKSPACE</Badge><h2>{setup?'Make this workspace yours.':'Welcome to your command center.'}</h2><p>{setup?'Create your local operator password to get started. Your broker details are added securely in the next step.':'Sign in to access your accounts, intelligence, and execution controls.'}</p><form onSubmit={async e=>{e.preventDefault();setBusy(true);setError('');try{await api(setup?'/auth/setup':'/auth/login',{method:'POST',body:JSON.stringify({password})});setPassword('');await onAuth();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}><Field label={setup?'Create operator password':'Workspace password'} hint={setup?'At least 12 characters. Use a unique password.':undefined}><input autoComplete={setup?'new-password':'current-password'} type="password" required minLength={setup?12:1} maxLength={256} value={password} onChange={e=>setPassword(e.target.value)}/></Field>{(error||localError)&&<div className="form-error" role="alert">{localError||error}</div>}<button className="primary full" disabled={busy||!auth}>{busy?'Please wait…':setup?'Create private workspace':'Sign in'}<Icon as={ArrowRight}/></button></form><div className="auth-note"><Icon as={Shield} size={20}/><p>Broker passwords are protected by Windows DPAPI.<br/>Live trading is locked until release gates are verified.</p></div><a href="mailto:desitraderpro@gmail.com">Need help? desitraderpro@gmail.com</a></div></div>;
}

function Modal({title,children,onClose}:{title:string,children:React.ReactNode,onClose:()=>void}){
 const ref=useRef<HTMLDialogElement>(null);
 useEffect(()=>{ref.current?.showModal();return()=>ref.current?.close();},[]);
 return <dialog ref={ref} className="modal" onCancel={e=>{e.preventDefault();onClose();}}><div className="modal-head"><div><p className="eyebrow">DESITRADERPRO EA</p><h2>{title}</h2></div><button className="icon-button" aria-label="Close dialog" onClick={onClose}><Icon as={X}/></button></div>{children}</dialog>;
}

function AccountWizard({initialMode,onClose,onSaved}:{initialMode:'DEMO'|'LIVE',onClose:()=>void,onSaved:(message:string)=>Promise<void>}){
 const [form,setForm]=useState<Row>({broker:'',nickname:'',server:'',login:'',password:'',mode:initialMode,terminal_path:'',symbols:[]}),[terminals,setTerminals]=useState<string[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{api('/system/terminals').then(paths=>{setTerminals(paths);if(paths.length===1)setForm(f=>({...f,terminal_path:paths[0]}));}).catch(e=>setError(e.message));},[]);
 const input=(name:string)=>({value:form[name],onChange:(e:React.ChangeEvent<HTMLInputElement|HTMLSelectElement>)=>setForm({...form,[name]:e.target.value})});
 return <Modal title="Connect your broker" onClose={onClose}><div className="wizard-steps"><span className="active">01 Account details</span><Icon as={ChevronRight} size={14}/><span>02 Verify in MT5</span><Icon as={ChevronRight} size={14}/><span>03 Select symbols</span></div><form onSubmit={async e=>{e.preventDefault();setBusy(true);setError('');try{const account=await api('/accounts',{method:'POST',body:JSON.stringify({...form,login:Number(form.login)})});setForm({...form,password:''});let message='Account saved. Starting MT5 connection and broker verification.';try{await api(`/accounts/${account.id}/connect`,{method:'POST',body:'{}'});}catch(connectionError){message='Account saved. '+(connectionError as Error).message+' Use Connect terminal to retry.';}await onSaved(message);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}><div className="form-grid"><Field label="Broker name"><input {...input('broker')} placeholder="Your broker" maxLength={80} required/></Field><Field label="Account nickname"><input {...input('nickname')} placeholder="My MT5 account" maxLength={80} required/></Field><Field label="Exact MT5 server" hint="Copy the server name provided by your broker."><input {...input('server')} placeholder="Broker-Server" required maxLength={100}/></Field><Field label="MT5 login ID"><input {...input('login')} inputMode="numeric" pattern="[0-9]+" required/></Field><Field label="Trading password" hint="Encrypted on this Windows host. Never returned by the API."><input {...input('password')} type="password" autoComplete="off" required/></Field><Field label="Account mode" hint="Live execution can be enabled in Live Execution after MT5 verifies trading permissions."><select {...input('mode')}><option value="DEMO">Demo — recommended first</option><option value="LIVE">Live (real money)</option></select></Field></div><Field label="MT5 terminal location" hint="A separate portable terminal directory will be created for this account."><input {...input('terminal_path')} list="terminals" placeholder="C:\Program Files\MetaTrader 5\terminal64.exe" required/><datalist id="terminals">{terminals.map(p=><option key={p} value={p}/>)}</datalist></Field><div className="alert info"><Icon as={Shield}/> Initial risk profile: 0.25% per trade · 1% daily loss lock · 5% drawdown lock · 2 positions. Review it in Risk Center.</div>{error&&<div className="form-error" role="alert">{error}</div>}<div className="modal-actions"><button type="button" className="secondary" onClick={onClose}>Cancel</button><button className="primary" disabled={busy}>{busy?'Saving account…':'Save and connect'}<Icon as={ArrowRight}/></button></div></form></Modal>;
}

function MarketPreview({quotes,onConnect,canConnect}:{quotes:Row[],onConnect:()=>void,canConnect:boolean}){return quotes.length?<div className="table-wrap"><table><thead><tr><th>Instrument</th><th>Bid</th><th>Ask</th><th>Spread</th><th>Tick / real volume</th><th>Updated (UTC)</th><th>Feed age</th></tr></thead><tbody>{quotes.map(q=><tr key={q.account_id+q.symbol}><td><b>{q.instrument||q.symbol}</b><small>{q.symbol} · {q.source}</small></td><td>{q.bid}</td><td>{q.ask}</td><td>{Number(q.spread??Number(q.ask)-Number(q.bid)).toPrecision(5)}<small>{q.spread_points==null?'':`${Number(q.spread_points).toFixed(1)} points`}</small></td><td>{q.volume??'—'} / {q.volume_real??'Unavailable'}</td><td><time>{q.updated_at_utc||new Date(q.time_msc).toISOString()}</time></td><td><Badge tone={q.age_ms>5000?'gold':'blue'}>{q.age_ms} ms</Badge></td></tr>)}</tbody></table></div>:<Empty icon={ChartCandlestick} title="A real feed starts with a real connection" action={canConnect?<button className="text-button" onClick={onConnect}>Connect your MT5 account <Icon as={ArrowRight} size={16}/></button>:undefined}>XAUUSD, BTCUSD, Forex, and indices appear as your broker makes them available.</Empty>;}

function Chart({bars,quote,timeframe}:{bars:Row[],quote?:Row,timeframe:string}){
 const container=useRef<HTMLDivElement>(null),chartRef=useRef<any>(null),seriesRef=useRef<any>(null),current=useRef<Row|null>(null);
 useEffect(()=>{if(!container.current)return;const chart=createChart(container.current,{layout:{background:{type:ColorType.Solid,color:'#17181e'},textColor:'#a3a5af',attributionLogo:true},grid:{vertLines:{color:'#24262e'},horzLines:{color:'#24262e'}},height:390,timeScale:{timeVisible:true},rightPriceScale:{borderColor:'#30313a'},autoSize:true});chartRef.current=chart;seriesRef.current=chart.addSeries(CandlestickSeries,{upColor:'#65b9ef',downColor:'#ef757e',borderVisible:false,wickUpColor:'#65b9ef',wickDownColor:'#ef757e'});return()=>{chart.remove();chartRef.current=null;seriesRef.current=null;};},[]);
 useEffect(()=>{if(!seriesRef.current||!bars.length)return;const rows=bars.map(b=>({time:b.time as UTCTimestamp,open:Number(b.open),high:Number(b.high),low:Number(b.low),close:Number(b.close)}));seriesRef.current.setData(rows);const first=current.current===null;current.current=rows[rows.length-1];if(first)chartRef.current.timeScale().fitContent();},[bars]);
 useEffect(()=>{if(!seriesRef.current||!current.current||!quote||quote.age_ms>5000)return;const intervals:Row={M1:60,M5:300,M15:900,M30:1800,H1:3600,H4:14400,D1:86400};const anchor=Number(bars[bars.length-1]?.time||0),time=anchor+Math.floor((quote.time_msc/1000-anchor)/intervals[timeframe])*intervals[timeframe],price=Number(quote.bid);if(time<current.current.time)return;const candle=time===current.current.time?{...current.current,high:Math.max(current.current.high,price),low:Math.min(current.current.low,price),close:price}:{time:time as UTCTimestamp,open:price,high:price,low:price,close:price};seriesRef.current.update(candle);current.current=candle;},[quote,timeframe,bars]);
 return <div ref={container} className="chart" role="img" aria-label={bars.some(b=>b.closed===false)?`Live broker candlestick chart with ${bars.length} bars`:`Broker candlestick chart with ${bars.length} closed bars`}/>;
}

function Markets({accounts,selected,setSelected,quotes,operator,onError,onRefresh,onConnect,connectionBusy}:{accounts:Row[],selected:string,setSelected:(s:string)=>void,quotes:Row[],operator:boolean,onError:(s:string)=>void,onRefresh:()=>Promise<void>,onConnect:(id:string)=>Promise<void>,connectionBusy:boolean}){
 const [choice,setChoice]=useState({accountId:'',symbol:''}),[timeframe,setTimeframe]=useState('M5');
 const [catalog,setCatalog]=useState<{accountId:string,rows:Row[]}>({accountId:'',rows:[]}),[history,setHistory]=useState<Row>({key:'',bars:[]});
 const [search,setSearch]=useState(''),[catalogError,setCatalogError]=useState(''),[historyError,setHistoryError]=useState(''),[loading,setLoading]=useState(false),[subscribing,setSubscribing]=useState('');
 const account=accounts.find(a=>a.id===selected),subscriptions:string[]=account?.symbols||[];
 const selectedRef=useRef(selected);selectedRef.current=selected;
 const specs=catalog.accountId===selected?catalog.rows:[];
 const symbol=choice.accountId===selected&&subscriptions.includes(choice.symbol)?choice.symbol:subscriptions[0]||'';
 const dataKey=JSON.stringify([selected,symbol,timeframe]),data=history.key===dataKey?history:{bars:[]};
 const connecting=['STARTING_TERMINAL','AUTHENTICATING','DISCOVERING_SYMBOLS','VERIFYING_IDENTITY'].includes(account?.status);
 const brokerConnected=['CONNECTED_READ_ONLY','DEMO_ARMED','LIVE_LOCKED'].includes(account?.status);
 useEffect(()=>{setSearch('');setSubscribing('');},[selected]);
 useEffect(()=>{
  if(!selected){setLoading(false);return;}
  const controller=new AbortController();let current=true,timer:ReturnType<typeof setTimeout>;
  setLoading(true);setCatalogError('');
  const load=async()=>{
   try{const rows=await api(`/accounts/${selected}/symbols`,{signal:controller.signal});if(current){setCatalog({accountId:selected,rows});setCatalogError('');}}
   catch(e){if(current)setCatalogError((e as Error).message);}
   finally{if(current){setLoading(false);timer=setTimeout(load,5000);}}
  };
  void load();return()=>{current=false;controller.abort();clearTimeout(timer);};
 },[selected,account?.status]);
 useEffect(()=>{
  setHistoryError('');if(!selected||!symbol)return;
  const controller=new AbortController();let current=true,timer:ReturnType<typeof setTimeout>;
  const load=async()=>{
   try{const result=await api(`/market/${encodeURIComponent(symbol)}/bars?account_id=${encodeURIComponent(selected)}&timeframe=${timeframe}`,{signal:controller.signal});if(current){setHistory({key:dataKey,...result});setHistoryError('');}}
   catch(e){if(current)setHistoryError((e as Error).message);}
   finally{if(current)timer=setTimeout(load,2000);}
  };
  void load();return()=>{current=false;controller.abort();clearTimeout(timer);};
 },[selected,symbol,timeframe,account?.status,dataKey]);
 const choose=async(name:string)=>{
  if(!account||subscribing)return;
  const aid=selected;
  if(subscriptions.includes(name)){setChoice({accountId:aid,symbol:name});return;}
  setSubscribing(name);
  try{await api(`/accounts/${aid}/symbols`,{method:'POST',body:JSON.stringify({symbols:[...subscriptions,name]})});await onRefresh();if(selectedRef.current===aid)setChoice({accountId:aid,symbol:name});}
  catch(e){if(selectedRef.current===aid)onError((e as Error).message);}
  finally{if(selectedRef.current===aid)setSubscribing('');}
 };
 const matches=specs.filter(s=>s.name.toLowerCase().includes(search.trim().toLowerCase()));
 return <>
  <div className="filters"><select aria-label="Broker account" value={selected} onChange={e=>setSelected(e.target.value)}><option value="">Select account</option>{accounts.map(a=><option value={a.id} key={a.id}>{a.nickname} · {a.server}</option>)}</select><select aria-label="Chart symbol" value={symbol} onChange={e=>setChoice({accountId:selected,symbol:e.target.value})} disabled={!subscriptions.length}><option value="">Select symbol</option>{subscriptions.map(s=><option key={s}>{s}</option>)}</select><div className="segments">{['M1','M5','M15','M30','H1','H4','D1'].map(tf=><button key={tf} aria-pressed={timeframe===tf} className={timeframe===tf?'active':''} onClick={()=>setTimeframe(tf)}>{tf}</button>)}</div></div>
  {account&&!brokerConnected&&<div className="alert info" role="status"><Icon as={Wifi}/><span>{connecting?'Connecting to your broker. Symbols and history will refresh automatically.':`Account ${account.status.replaceAll('_',' ').toLowerCase()}. Cached data may be stale.`}</span>{operator&&!connecting&&<button className="secondary" disabled={connectionBusy} onClick={()=>onConnect(selected)}>Connect read-only</button>}</div>}
  {historyError&&<div className="form-error" role="alert">Chart data: {historyError}. Retrying automatically.</div>}
  <Panel title={symbol||'Broker market chart'} subtitle={data.source==='ACTUAL'?`Actual broker bars · ${timeframe} · UTC · forming candle included`:`${data.source||'No source connected'} · ${timeframe} · UTC bar boundaries`} action={<Badge tone={data.bars?.length?'blue':'gold'}>{data.provenance||'UNAVAILABLE'}</Badge>}>
   {data.bars?.length?<Chart key={dataKey} bars={data.bars} timeframe={timeframe} quote={quotes.find(q=>q.account_id===selected&&q.symbol===symbol)}/>:<Empty icon={ChartCandlestick} title="Waiting for broker history">{!account?'Select a broker account to load its market data.':!symbol?'Subscribe to a discovered instrument below to load its quotes and closed candles.':data.reason||'The broker history worker is loading candles. This chart refreshes automatically.'}</Empty>}
   <div className="chart-credit">Charts by <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView Lightweight Charts</a> · Market data from your MT5 broker · Forming candle preview updates from bid ticks</div>
  </Panel>
  <Panel title="Quotes" subtitle="Latest available snapshots; freshness is checked separately."><MarketPreview quotes={quotes.filter(q=>q.account_id===selected)} canConnect={false} onConnect={()=>{}}/></Panel>
  {operator&&account&&<Panel title="Symbol discovery" subtitle="Use the broker's exact symbol, including suffixes." action={<Badge>{specs.length} discovered</Badge>}>
   <div aria-busy={loading||Boolean(subscribing)}><input className="symbol-search" aria-label="Find discovered symbol" placeholder="Search discovered symbols…" value={search} onChange={e=>setSearch(e.target.value)}/>
    {catalogError&&<div className="form-error" role="alert">Symbol discovery: {catalogError}. Retrying automatically.</div>}
    {specs.length?(matches.length?<><div className="symbol-list">{matches.slice(0,40).map(s=><button key={s.name} className="symbol-option" disabled={Boolean(subscribing)} onClick={()=>choose(s.name)}><b>{s.name}</b><small>{s.description}</small><span>{subscribing===s.name?'Subscribing…':subscriptions.includes(s.name)?'Selected':'+ Subscribe'}</span></button>)}</div>{matches.length>40&&<p className="muted">Showing 40 of {matches.length} matches. Refine your search to find any broker instrument.</p>}</>:<Empty icon={Globe} title="No matching instruments">Try the broker's symbol name or suffix.</Empty>):<Empty icon={Globe} title={loading?'Loading broker symbols':connecting||brokerConnected?'Waiting for broker symbol discovery':'Connect to discover symbols'}>The list refreshes automatically as the broker connection becomes available.</Empty>}
   </div>
  </Panel>}
 </>;
}

function bridgeStatus(value:any){return typeof value==='string'?value:value?.status||'NOT_CONNECTED';}
function workerError(value:any){return typeof value==='string'?value:value?[value.code||value.error,value.retcode!=null?`MT5 ${value.retcode}`:'',value.hint||value.message].filter(Boolean).join(' · '):'';}
function SystemHealth({health,healthError,accounts,accountsLoaded,accountsError,operator,busy,onRefresh,onConnect,openBinanceAccounts}:{
 health:Row,healthError:string,accounts:Row[],accountsLoaded:boolean,accountsError:string,
 operator:boolean,busy:boolean,onRefresh:()=>void,onConnect:(id:string)=>Promise<void>,openBinanceAccounts:()=>void
}){
 const workers:Row[]=health.workers||[],native=health.native_bridge ? bridgeStatus(health.native_bridge) : '';
 const healthLoaded=Boolean(health.api);
 const metricDetail=healthError&&healthLoaded?'Last received measurement':'Current system measurement';
 const workerCount=Array.isArray(health.workers)?String(workers.filter(w=>w.alive).length):'—';
 const configuredCount=accountsLoaded?String(accounts.length):'—';
 return <>
  {(healthError||accountsError)&&<div className="alert danger" role="status"><Icon as={ShieldAlert}/><span>
    {healthError&&<span>System Health update failed. {healthError}{healthLoaded?' Showing the last received measurements.':''}</span>}
    {accountsError&&<span> Broker account update failed. {accountsLoaded?'Showing the last received accounts.':accountsError}</span>}
  </span><button className="secondary" onClick={onRefresh}>Retry refresh</button></div>}
  <div className="metric-grid"><Metric label="API service" value={healthError?'Unavailable':health.api||'Checking…'} detail="Authenticated local Windows host" icon={Terminal}/><Metric label="Host CPU" value={health.cpu_percent==null?'—':`${health.cpu_percent}%`} detail={metricDetail} icon={Cpu}/><Metric label="Service memory" value={health.ram_mb==null?'—':`${health.ram_mb} MB`} detail={metricDetail} icon={Gauge}/><Metric label="Workers" value={`${workerCount} / ${configuredCount}`} detail={healthError&&healthLoaded?'Last received worker count':'Running account processes'} icon={Globe}/></div>
  <Panel title="Connectivity & data quality" subtitle="Measured broker and MQL5 connection state."><div className="gate-list"><div><span>Native MQL5 bridge</span><Badge tone={['CONNECTED','BRIDGE_HEALTHY'].includes(native)?'blue':'gold'}>{native?native.replaceAll('_',' '):healthError?'Unavailable':'Checking…'}</Badge></div><div><span>Last broker update</span><strong>{date(health.last_broker_update)}</strong></div><div><span>Market data sources</span><strong>MQL5 ticks when connected · broker catalog and history via MT5</strong></div><div><span>Fallback</span><strong>CopyTicks reconciliation for symbols without fresh native ticks</strong></div>{Object.entries(health.tick_counters||{}).map(([k,v])=><div key={k}><span>{k}</span><strong>{String(v)}</strong></div>)}</div></Panel>
  <Panel title="Broker connections" subtitle="Market connections and current account execution permissions.">
   {accounts.length?<div className="account-list">{accounts.map(a=>{
    const w=workers.find(item=>item.account_id===a.id),connection=w?.status||a.status,status=connection,nativeState=healthLoaded?bridgeStatus(w?.native_bridge||w?.bridge):'UNAVAILABLE',failure=workerError(w?.last_error||a.last_error),port=w?.bridge_port||w?.native_bridge?.port||w?.bridge?.port;
    const bridgeError=w?.native_bridge?.last_error;
    const starting=['STARTING_TERMINAL','AUTHENTICATING','DISCOVERING_SYMBOLS','VERIFYING_IDENTITY'].includes(status);
    return <article className="account-card" key={a.id}><div className="account-card-title"><span className="account-symbol"><Icon as={Wallet}/></span><div><h3>{a.nickname}</h3><p>{a.broker} · {a.server}</p></div><Badge tone={w?.alive?'blue':'gold'}>{mt5ConnectionLabel(String(status), a.mode)}</Badge></div>
     <div className="account-stats"><span>Worker <b>{w?.alive?`Running · PID ${w.pid}`:healthLoaded?'Stopped':'Unavailable'}</b></span><span>Auto Bot <b>{a.execution?.auto_operational?'ON · Trading enabled':a.execution?.auto_enabled?'ON · Entries blocked':'OFF'}</b></span><span>Native MQL5 bridge <b>{nativeState.replaceAll('_',' ')}</b></span><span>Worker heartbeat <b>{w?.heartbeat_age_s==null?'Not received':`${w.heartbeat_age_s}s ago`}</b></span></div>
     {port&&<p className="muted">Local bridge listener: 127.0.0.1:{port}</p>}
     {failure&&<div className="form-error" role="alert">{failure}</div>}
     {bridgeError&&<p className="form-error" role="status">Native collector reader · {String(bridgeError).replaceAll('_',' ')}</p>}
     {w?.bridge_hint&&<p>{w.bridge_hint}</p>}
     {!!w?.native_bridge?.evidence_states?.length&&<p className="muted">{w.native_bridge.evidence_states.join(' · ')}</p>}
     {!!w?.native_setup?.preset_path&&<details><summary>Native collector attachment</summary><p>{w.native_setup.detail}</p><p>Chart: {w.native_setup.chart_symbol} · Preset: {w.native_setup.preset_path}</p></details>}
     {w?.native_bridge?.symbols&&<details><summary>Native stream evidence by symbol</summary><div className="gate-list">{Object.entries(w.native_bridge.symbols).map(([symbol,e]:[string,any])=><div key={symbol}><span>{symbol}</span><span>{e.tick_stream_active?'TICK_STREAM_ACTIVE':'WAITING_FOR_TICKS'} · {e.dom_data_received?'DOM_DATA_RECEIVED':e.dom_subscription_active?'WAITING_FOR_DEPTH':'BROKER_DOM_UNAVAILABLE'} · {e.market_session_open===false?'MARKET_CLOSED':'SESSION_STATUS_UNAVAILABLE'}</span></div>)}</div></details>}
     {operator&&!w?.alive&&<div className="button-row"><button className="primary" disabled={busy||starting} onClick={()=>onConnect(a.id)}><Icon as={RefreshCw}/>{starting?'Connecting…':a.mode==='LIVE'?(w?'Reconnect terminal':'Connect terminal'):(w?'Reconnect read-only':'Connect read-only')}</button></div>}
    </article>;
   })}</div>:accountsLoaded?<Empty icon={Globe} title="No broker connections yet">Add your MT5 account to start broker discovery and the native data bridge.</Empty>:<p role="status">{accountsError?'Broker accounts are unavailable.':'Checking broker accounts…'}</p>}
  </Panel>
  {operator&&<BinanceSystemHealth api={api} openAccounts={openBinanceAccounts}/>}
  <Records collection="system_events" title="System event log" empty="No worker events" detail="Terminal state, connection failures, and feed diagnostics appear here."/>
 </>;
}

function Intelligence({accounts,selected,setSelected}:{accounts:Row[],selected:string,setSelected:(s:string)=>void}){const [f,setF]=useState<Row>({status:'UNAVAILABLE'}),[error,setError]=useState('');const a=accounts.find(a=>a.id===selected);useEffect(()=>{setF({status:'UNAVAILABLE'});const symbol=a?.symbols[0];if(symbol)api(`/market/${encodeURIComponent(symbol)}/features?account_id=${selected}`).then(setF).catch(e=>setError(e.message));},[selected,JSON.stringify(a?.symbols)]);return <><div className="filters"><select aria-label="Intelligence account" value={selected} onChange={e=>setSelected(e.target.value)}><option value="">Select account</option>{accounts.map(a=><option value={a.id} key={a.id}>{a.nickname}</option>)}</select><Badge tone="gold">DETERMINISTIC · VERSIONED RULES</Badge></div>{error&&<div role="alert" className="alert danger">{error}</div>}<Panel title="Liquidity → Displacement → Structure → FVG" subtitle="Closed-bar analysis · M5 setup with higher-timeframe context"><div className="feature-grid">{[['Market structure',f.swing_highs?.length?`${f.swing_highs.length} confirmed swing highs`:'Closed bars required'],['Fair value gaps',f.fvg?.length?`${f.fvg.length} detected zones`:'Closed bars required'],['Dealing range',f.zone||'No validated range'],['Regime',f.regime||'No validated regime']].map(([t,d])=><div className="feature" key={t}><Icon as={ChartCandlestick}/><h3>{t}</h3><p>{d}</p><Badge tone={f.status==='DERIVED'?'blue':'neutral'}>{f.status}</Badge></div>)}</div>{f.fvg?.length>0&&<pre className="data-preview">{JSON.stringify(f.fvg,null,2)}</pre>}</Panel><MicrostructureDashboard accounts={accounts} selected={selected} setSelected={setSelected}/><Panel title="Additional research providers" subtitle="Availability follows the configured source."><div className="gate-list">{[['Macro calendar','Requires a configured reliable provider'],['ML ranking','Requires OOS validation and governance'],['TradingAgents / OpenBB research','Optional adapters; providers not configured']].map(([name,detail])=><div key={name}><div><strong>{name}</strong><p>{detail}</p></div><Badge>UNAVAILABLE</Badge></div>)}</div></Panel></>;}

function Records({collection,title,empty,detail,limit}:{collection:string,title:string,empty:string,detail:string,limit?:number}){
 const [rows,setRows]=useState<Row[]>([]),[error,setError]=useState(false),[loaded,setLoaded]=useState(false),[expanded,setExpanded]=useState('');
 useEffect(()=>{
  const controller=new AbortController();
  let timer:ReturnType<typeof setTimeout>;
  async function load(){
   try{
    const result=await api('/records/'+collection+(limit?'?limit='+limit:''),{signal:controller.signal});
    if(!controller.signal.aborted){setRows(result);setLoaded(true);setError(false);}
   }catch{
    if(!controller.signal.aborted)setError(true);
   }finally{
    if(!controller.signal.aborted)timer=setTimeout(load,6000);
   }
  }
  setRows([]);setLoaded(false);setError(false);void load();
  return()=>{controller.abort();clearTimeout(timer);};
 },[collection,limit]);
 return <Panel title={title} action={<Badge>{rows.length} records</Badge>}>{error&&<div role="status" className="muted">{loaded?"Showing the last completed update. Retrying automatically.":"Broker history is temporarily unavailable. Retrying automatically."}</div>}{rows.length?<div className="record-list">{rows.map(r=><div className="record" key={r.id}><button onClick={()=>setExpanded(expanded===r.id?'':r.id)} aria-expanded={expanded===r.id}><span><Icon as={History}/><strong>{r.action||r.state||r.payload?.strategy||'Record'}</strong></span><time>{date(r.created)}</time><Icon as={ChevronDown} size={16}/></button>{expanded===r.id&&<pre className="data-preview">{JSON.stringify(r.payload,null,2)}</pre>}</div>)}</div>:loaded&&!error?<Empty icon={History} title={empty}>{detail}</Empty>:!error&&<p role="status">Loading broker history…</p>}</Panel>;}

function Positions({positions,accounts}:{positions:Row[],accounts:Row[]}){return <Panel title="Open positions" subtitle="Floating profit is an estimate. Realised P/L requires a confirmed close." action={<Badge>{positions.length} positions</Badge>}>{positions.length?<div className="table-wrap"><table><thead><tr>{['Account / symbol','Side','Volume','Entry','Current','SL / TP','Floating P/L'].map(t=><th key={t}>{t}</th>)}</tr></thead><tbody>{positions.map(r=>{const p=r.payload,a=accounts.find(a=>a.id===r.account_id);return <tr key={r.id}><td><b>{p.symbol}</b><small>{a?.nickname}</small></td><td><Badge tone={p.type===0?'blue':'red'}>{p.type===0?'BUY':'SELL'}</Badge></td><td>{p.volume}</td><td>{p.price_open}</td><td>{p.price_current}</td><td>{p.sl} / {p.tp}</td><td className={Number(p.profit)<0?'negative':'positive'}>{money(p.profit,a?.snapshot?.account?.currency)}</td></tr>;})}</tbody></table></div>:<Empty icon={Activity} title="No broker-reported open positions">Connect an account to reconcile its positions. Disconnected snapshots must be treated as stale.</Empty>}</Panel>;}

function Calculator({onError}:{onError:(s:string)=>void}){const [values,setValues]=useState<Row>({}),[result,setResult]=useState<Row|null>(null),[busy,setBusy]=useState(false);const fields=[['equity','Current equity'],['confirmed_balance','Confirmed balance'],['stop_distance','Stop distance (price)'],['tick_size','Broker tick size'],['tick_value','Tick value / lot'],['commission_per_lot','Commission / lot'],['slippage_per_lot','Slippage allowance / lot'],['volume_min','Broker minimum lot'],['volume_max','Broker maximum lot'],['volume_step','Broker lot step'],['margin_per_lot','Margin / lot'],['free_margin','Free margin'],['symbol_remaining_cap','Remaining symbol lot cap'],['account_remaining_cap','Remaining account lot cap'],['portfolio_remaining_cap','Remaining portfolio lot cap']];return <Panel title="Position size calculator" subtitle="Research calculation · costs in account currency · no order is placed"><form className="calculator" onSubmit={async e=>{e.preventDefault();setBusy(true);try{setResult(await api('/risk/calculate',{method:'POST',body:JSON.stringify(values)}));}catch(e){onError((e as Error).message);}finally{setBusy(false);}}}><div className="form-grid three">{fields.map(([k,label])=><Field key={k} label={label}><input type="number" inputMode="decimal" min="0" step="any" required value={values[k]||''} onChange={e=>setValues({...values,[k]:e.target.value})}/></Field>)}</div><button className="primary" disabled={busy}><Icon as={Gauge}/> {busy?'Calculating…':'Calculate capped volume'}</button></form>{result&&<div className="calculation-result"><div><span>Permitted volume</span><strong>{result.volume} <small>lots</small></strong><Badge tone={result.approved?'blue':'red'}>{result.reason}</Badge></div><dl><dt>Risk budget</dt><dd>{result.risk_budget}</dd><dt>Loss per lot</dt><dd>{result.loss_per_lot}</dd><dt>Limiting cap</dt><dd>{result.cap_reason}</dd><dt>Execution authorized</dt><dd>No · calculation only</dd></dl></div>}</Panel>;}

function RiskReleaseGates({accounts,account,workers,quotes,risk,connected,operator,onSelect,onExecution}:{
 accounts:Row[], account?:Row, workers:Row[], quotes:Row[], risk:Row, connected:boolean,
 operator:boolean, onSelect:(id:string)=>void, onExecution:()=>void
}){
 const workerIds = new Map(workers.filter(w=>w.alive && Number.isInteger(w.pid) && w.pid>0)
   .map(w=>[w.account_id,w.pid]));
 const verified = connected ? accounts.flatMap(a=>{
   const execution = a.execution;
   const identity = execution?.verification?.identity;
   const pid = workerIds.get(a.id);
   if (!['CONNECTED_READ_ONLY','LIVE_LOCKED'].includes(a.status) || !execution?.verification_fresh ||
       !pid || !identity || String(identity.login)!==String(a.login) || identity.server!==a.server ||
       identity.mode!==a.mode || !identity.broker?.trim() || !identity.terminal_data_path?.trim()) return [];
   return [{id:a.id, pid, broker:identity.broker.trim().toLowerCase(), operational:execution.verification.operational===true,
     terminal:identity.terminal_data_path.trim().replaceAll('\\','/').replace(/\/+$/,'').toLowerCase()}];
 }) : [];
 const identityVerified = verified.some(row=>row.id===account?.id);
 const freshQuote = identityVerified && quotes.some(q=>
   q.account_id===account?.id && q.source?.startsWith('MT5_') && Number.isFinite(q.age_ms) && q.age_ms>=-1000 && q.age_ms<=5000);
 const bridgeReady = identityVerified && account?.execution?.verification?.operational===true;
 const sharedTerminal = new Set(verified.map(row=>row.terminal)).size<verified.length ||
   new Set(verified.map(row=>row.pid)).size<verified.length;
 const isolated = !sharedTerminal && new Set(verified.filter(row=>row.operational).map(row=>row.broker)).size>=2;
 const execution = account?.execution;
 const executionActive = bridgeReady && execution?.auto_operational===true && risk.paused===false && risk.kill_switch===false;
 const rows:[string,string,boolean][] = [
   ['Local authentication',operator?'Operator signed in':'Read-only session',operator],
   ['Broker identity & feed',!connected?'Host offline':freshQuote?'Verified · streaming':
     identityVerified?'Verified · awaiting ticks':'Verification required',freshQuote],
   ['Native execution bridge',!connected?'Host offline':bridgeReady?'Verified':
     identityVerified?'Trading permission blocked':'Verification required',bridgeReady],
   ['Two-broker isolation',!connected?'Host offline':sharedTerminal?'Shared terminal detected':
     isolated?'Verified · separate terminals':'Awaiting two verified brokers',isolated],
   ['Global pause',!connected?'Host offline':risk.paused===false?'Off':risk.paused===true?'Paused':'Checking',connected&&risk.paused===false],
   ['Emergency kill switch',!connected?'Host offline':risk.kill_switch===false?'Off':risk.kill_switch===true?'Active':'Checking',connected&&risk.kill_switch===false],
   ['Selected account execution',!connected?'Host offline':risk.kill_switch?'KILL SWITCH ACTIVE':
     risk.paused?'GLOBAL PAUSE':execution?.auto_operational&&!executionActive?'Verification required':
     execution?.state?.replaceAll('_',' ')||'Authorization required',executionActive],
 ];
 return <Panel title="Release gates" subtitle="Current execution permissions">
   <div className="gate-list">
     {accounts.length>1&&<Field label="Execution account"><select value={account?.id||''} onChange={e=>onSelect(e.target.value)}>
       {accounts.map(a=><option key={a.id} value={a.id}>{a.nickname} · {a.mode}</option>)}
     </select></Field>}
     {rows.map(([label,value,ready])=><div key={label}><span>{label}</span><Badge tone={ready?'blue':'gold'}>{value}</Badge></div>)}
     <div><button className="text-button" onClick={onExecution}>Open execution controls <Icon as={ArrowRight} size={16}/></button></div>
   </div>
   <div className="gate-list" role="group" aria-label="Strategy validation">
     <div><span>Forward / out-of-sample strategy validation</span><Badge>Pending evidence</Badge></div>
   </div>
 </Panel>;
}

function RiskEditor({accounts,onError,onSaved,operator}:{accounts:Row[],onError:(s:string)=>void,onSaved:()=>Promise<void>,operator:boolean}){const [aid,setAid]=useState(''),[profile,setProfile]=useState<Row>({}),[saved,setSaved]=useState(false);useEffect(()=>{if(accounts.length&&!aid)setAid(accounts[0].id);},[accounts,aid]);useEffect(()=>{setProfile(accounts.find(a=>a.id===aid)?.risk||{});},[aid,JSON.stringify(accounts.map(a=>a.risk))]);return <Panel title="Account risk profiles" subtitle="Changes pause new entries. Review broker contract limits separately.">{accounts.length?<form className="calculator" onSubmit={async e=>{e.preventDefault();try{await api(`/accounts/${aid}/risk`,{method:'PUT',body:JSON.stringify(profile)});setSaved(true);await onSaved();}catch(e){onError((e as Error).message);}}}><select aria-label="Risk account" value={aid} onChange={e=>setAid(e.target.value)}>{accounts.map(a=><option key={a.id} value={a.id}>{a.nickname}</option>)}</select><div className="form-grid three">{Object.entries(profile).map(([k,v])=><Field key={k} label={k.replaceAll('_',' ')}><input type="number" min="0" step="any" required disabled={!operator} value={String(v)} onChange={e=>{setProfile({...profile,[k]:e.target.value});setSaved(false);}}/></Field>)}</div>{operator&&<button className="primary">Save profile & pause</button>}{saved&&<p role="status" className="positive">Profile saved. Entries remain paused.</p>}</form>:<Empty icon={Shield} title="Add an account to configure its limits">Every broker account has an independent risk profile and shared portfolio constraints.</Empty>}</Panel>;}

function ReplayLab({onError}:{onError:(s:string)=>void}){const [file,setFile]=useState<File|null>(null),[values,setValues]=useState({symbol:'',label:'',spread:'',commission:'',slippage:''}),[result,setResult]=useState<Row|null>(null),[busy,setBusy]=useState(false);return <><Panel title="Historical replay" subtitle="Deterministic OHLC research · never connected to order execution"><form className="calculator" onSubmit={async e=>{e.preventDefault();if(!file)return;setBusy(true);try{if(file.size>6_000_000)throw new Error('Use a file below 6 MB.');const bars=JSON.parse(await file.text());setResult(await api('/replay/sessions',{method:'POST',body:JSON.stringify({...values,bars})}));}catch(e){onError((e as Error).message);}finally{setBusy(false);}}}><div className="form-grid"><Field label="Research run name"><input required value={values.label} onChange={e=>setValues({...values,label:e.target.value})}/></Field><Field label="Source symbol"><input required value={values.symbol} onChange={e=>setValues({...values,symbol:e.target.value})}/></Field><Field label="Closed OHLC bars (.json)" hint="Ascending UTC time, open, high, low, close, tick_volume. 30–20,000 bars."><input type="file" accept=".json,application/json" required onChange={e=>setFile(e.target.files?.[0]||null)}/></Field></div><div className="form-grid three">{(['spread','commission','slippage'] as const).map(k=><Field key={k} label={`${k} (price units)`}><input required type="number" step="any" min="0" value={values[k]} onChange={e=>setValues({...values,[k]:e.target.value})}/></Field>)}</div><div className="alert info"><Icon as={BookOpen}/> Research replay uses next-bar entry and conservative stop-first handling. Tick-path fills, latency, swap, and walk-forward validation are separate acceptance work.</div><button className="primary" disabled={busy}><Icon as={FlaskConical}/>{busy?'Running research…':'Run historical replay'}</button></form>{result&&<div className="replay-result"><Badge tone="gold">RESEARCH ONLY</Badge><h3>{result.trade_count} closed trades evaluated</h3><div className="metric-grid"><Metric label="Net price units" value={result.net_price_units} detail="After supplied costs" icon={Gauge}/><Metric label="Profit factor" value={result.profit_factor||'—'} detail="Undefined without losses" icon={ChartCandlestick}/><Metric label="Drawdown" value={result.max_drawdown_price_units} detail="Price units" icon={ArrowDownRight}/></div><p>{result.limitations}</p></div>}</Panel><Records collection="replays" title="Research history" empty="No replay sessions yet" detail="Import actual historical data to start a reproducible research run."/></>;}

function SettingsPanel({operator,onError,onNotice,onLogout}:{operator:boolean,onError:(s:string)=>void,onNotice:(s:string)=>void,onLogout:()=>Promise<void>}){const [password,setPassword]=useState('');return <div className="content-grid"><Panel title="Security & access" subtitle="Separate Windows operator and Android companion roles."><div className="settings-content"><Badge tone="gold">{operator?'WINDOWS OPERATOR':'COMPANION SESSION'}</Badge>{operator&&<form onSubmit={async e=>{e.preventDefault();try{await api('/settings/companion',{method:'POST',body:JSON.stringify({password})});setPassword('');onNotice('Companion password configured. Private HTTPS networking must be set up separately.');}catch(e){onError((e as Error).message);}}}><Field label="Set companion password" hint="At least 12 characters. Companion access permits monitoring, pause and kill only."><input type="password" minLength={12} required autoComplete="new-password" value={password} onChange={e=>setPassword(e.target.value)}/></Field><button className="secondary">Save companion password</button></form>}<button className="quiet" onClick={()=>onLogout().catch(e=>onError(e.message))}><Icon as={LogOut}/> Sign out of this session</button></div></Panel><Panel title="Data & deployment" subtitle="Your Windows host remains the execution environment."><div className="settings-content"><p>Android connects through private HTTPS/VPN to the restricted companion listener. MT5 stays on Windows.</p>{operator&&<button className="secondary" onClick={async()=>{try{const response=await fetch('/api/v1/system/backup',{method:'POST'});if(!response.ok)throw new Error('Backup failed');const url=URL.createObjectURL(await response.blob()),link=document.createElement('a');link.href=url;link.download='DESITRADERPRO-EA-backup.sqlite3';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);onNotice('Database backup exported. It contains no broker passwords.');}catch(e){onError((e as Error).message);}}}><Icon as={Download}/> Export database backup</button>}<p className="muted">Backups contain private account history. DPAPI credentials remain on the Windows host and must be re-entered on a new host.</p><a href="mailto:desitraderpro@gmail.com">desitraderpro@gmail.com <Icon as={ArrowUpRight} size={14}/></a></div></Panel></div>;}

if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});
createRoot(document.getElementById('root')!).render(<App/>);

function BrokerCredentials({account,onClose,onSaved}:{account:Row,onClose:()=>void,onSaved:()=>Promise<void>}){
 const [password,setPassword]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 return <Modal title="Update broker password" onClose={onClose}>
  <p className="modal-copy">{account.nickname} · {account.server} · {account.login}</p>
  <form onSubmit={async e=>{
   e.preventDefault();setBusy(true);setError('');
   try{
    await api(`/accounts/${account.id}/credentials`,{method:'PUT',body:JSON.stringify({password})});
    setPassword('');
    await api(`/accounts/${account.id}/connect`,{method:'POST',body:'{}'});
    await onSaved();
   }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }}>
   <Field label="New broker password" hint="Use the password for this exact MT5 account. It is encrypted on Windows.">
    <input type="password" autoComplete="off" minLength={1} maxLength={256} required value={password} onChange={e=>setPassword(e.target.value)}/>
   </Field>
   <p className="muted">Saving reconnects market data. Live execution remains locked.</p>
   {error&&<div className="form-error" role="alert">{error}</div>}
   <div className="modal-actions"><button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button><button className="primary" disabled={busy}>{busy?'Saving…':'Save & reconnect data'}</button></div>
  </form>
 </Modal>;
}


