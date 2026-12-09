import {useEffect,useState} from 'react';
import {mt5ConnectionLabel} from './ExecutionControl';

type Row=Record<string,any>;
type Api=(path:string,options?:RequestInit)=>Promise<any>;

export function MT5Connection({api,onConnected}:{api:Api,onConnected:(id:string)=>Promise<void>}){
 const [paths,setPaths]=useState<string[]>([]),[path,setPath]=useState(''),[detected,setDetected]=useState<Row|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const scan=async()=>{setBusy(true);setError('');setDetected(null);try{const running:string[]=await api('/system/mt5/running-terminals');setPaths(running);setPath(running[0]||'');if(!running.length)setError('Open MetaTrader 5 and sign in to your broker, then scan again.');}catch(e){setError((e as Error).message);}finally{setBusy(false);}};
 useEffect(()=>{void scan();},[]);
 return <section className="panel"><div className="panel-head"><div><h2>Use logged-in MT5</h2><p>Connect to the account already open in your local terminal.</p></div><button className="secondary" disabled={busy} onClick={()=>void scan()}>Scan running terminals</button></div>
  <div className="settings-content"><p>No broker password is required. Verify trading permissions in Live Execution to enable orders.</p>
   {paths.length>0&&<div className="button-row"><label className="field"><span>Running MT5 terminal</span><select aria-label="Running MT5 terminal" value={path} disabled={busy} onChange={e=>{setPath(e.target.value);setDetected(null);}}>{paths.map(p=><option key={p}>{p}</option>)}</select></label><button className="secondary" disabled={busy||!path} onClick={async()=>{setBusy(true);setError('');setDetected(null);try{setDetected(await api('/system/mt5/detect',{method:'POST',body:JSON.stringify({terminal_path:path})}));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{busy?'Checking terminal…':'Detect logged-in account'}</button></div>}
   {detected&&<><div className="account-stats"><span>Broker <b>{detected.broker}</b></span><span>Account <b>{detected.login}</b></span><span>Server <b>{detected.server}</b></span><span>Currency <b>{detected.currency||'Unavailable'}</b></span><span>Mode <b>{detected.mode}</b></span></div><button className="primary" disabled={busy} onClick={async()=>{setBusy(true);setError('');try{const result=await api('/accounts/attach-mt5',{method:'POST',body:JSON.stringify({detection_id:detected.detection_id})});await onConnected(result.account_id);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>Connect detected account</button></>}
   {error&&<div className="form-error" role="alert">{error}</div>}
  </div>
 </section>;
}

export function MT5DataStatus({api,accountId,mode}:{api:Api,accountId:string,mode?:string}){
 const [status,setStatus]=useState<Row>({}),[error,setError]=useState('');
 useEffect(()=>{if(!accountId){setStatus({});return;}let active=true;const controller=new AbortController();let timer:ReturnType<typeof setTimeout>;
  const load=async()=>{try{const row=await api(`/accounts/${accountId}/market-data`,{signal:controller.signal});if(active){setStatus(row);setError('');}}catch(e){if(active)setError((e as Error).message);}finally{if(active)timer=setTimeout(load,2000);}};
  setStatus({});void load();return()=>{active=false;controller.abort();clearTimeout(timer);};
 },[accountId]);
 if(!accountId)return null;
 return <section className="panel" aria-label="MT5 live market data status"><div className="panel-head"><div><h2>MT5 live market data</h2><p>Account identity, connection and quote freshness.</p></div><span className={'badge '+(status.streaming_status==='STREAMING'?'blue':'gold')}>{status.streaming_status?.replaceAll('_',' ')||'Checking connection'}</span></div>
  <div className="settings-content"><div className="account-stats"><span>Connection <b>{status.connection_status ? mt5ConnectionLabel(status.connection_status, mode) : '—'}</b></span><span>Auto Bot <b>{status.execution_enabled?'ON · Trading enabled':status.auto_enabled?'ON · Entries blocked':'OFF'}</b></span><span>Broker <b>{status.broker||'—'}</b></span><span>Account <b>{status.login||'—'}</b></span><span>Server <b>{status.server||'—'}</b></span><span>Currency <b>{status.currency||'—'}</b></span></div>
   <p>Last quote update (UTC): <time>{status.last_update_utc||'Waiting for ticks'}</time></p>
   <div className="account-stats">{Object.entries(status.symbol_mapping||{}).map(([base,mapping])=><span key={base}>{base} <b>{(mapping as Row).symbol||'Unavailable at this broker'}</b></span>)}</div>
   {error&&<div className="form-error" role="alert">MT5 status: {error}</div>}
  </div>
 </section>;
}
