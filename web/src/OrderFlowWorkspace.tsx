import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';



import { createChart, createSeriesMarkers, LineSeries, HistogramSeries, CandlestickSeries, ColorType, type ISeriesMarkersPluginApi, type Time, type IChartApi, type ISeriesApi, type UTCTimestamp } from 'lightweight-charts';



import { Activity, Database, Pause, Play, RefreshCw, Settings2, ZoomIn, ZoomOut, ChevronLeft, ChevronRight } from 'lucide-react';



import './orderflow.css';

import { MarketDataPanel } from './MarketDataPanel';







type Row = Record<string, any>;



type Source = { id:string; label:string; broker:string; kind:string; instruments:Row[]; feed?:Row; status?:string; reference_market?:string; instrument_note?:string; mode?:string; execution?:Row; subscribed_symbols?:string[] };



const n = (value:any, digits=3) => value == null || !Number.isFinite(Number(value)) ? '—' : Number(value).toLocaleString(undefined,{maximumFractionDigits:digits});



const clock = (ms:number) => new Date(ms).toISOString().slice(11,19);



async function request(path:string, options:RequestInit={}) {



 const response=await fetch('/api/orderflow'+path,{credentials:'same-origin',...options,headers:{'Content-Type':'application/json',...options.headers}});



 if(!response.ok){const body=await response.json();throw new Error(typeof body.detail==='string'?body.detail:'Order flow request failed');}



 return response.json();



}



const isExchange = (id:string) => id==='exchange:binance:spot'||id==='exchange:binance:spot:paxgusdt';



const marketInstrument = (s:Source,i:Row,market:string) => s.kind==='EXCHANGE' ? s.reference_market===market || (!s.reference_market && market==='BTCUSD' && i.instrument==='BTCUSDT') : i.instrument===market;



function Quality({status}:{status?:string}) {return <span className={'of-quality '+(status==='LIVE'||status==='CONNECTED_EXECUTION_ENABLED'?'of-live':status==='RECORDED_REPLAY'?'of-replay':'of-muted')}>{status||'UNAVAILABLE'}</span>;}



function Missing({children}:{children:React.ReactNode}) {return <div className="of-missing"><Activity aria-hidden="true"/><p>{children}</p></div>;}



const ChartEvidence = createContext<Row>({});

function ChartPanel({title,status,source,detail,children,evidenceField}:{title:string;status?:string;source?:string;detail:string;children:React.ReactNode;evidenceField?:string}) {



 const evidence=useContext(ChartEvidence), depthChart=['DOM Ladder','Liquidity Heatmap','Order Book Imbalance'].includes(title);
 const workspace=evidence.data||{}, field=title==='DOM Ladder'?'dom':title==='Liquidity Heatmap'?'heatmap':title==='Order Book Imbalance'?'imbalance':title==='Volume Profile'?'volume_profile':title.includes('Delta')||title==='Estimated quote direction'?'cvd':title.includes('Absorption')||title==='Potential quote patterns'?'analytics':'footprint';
 const payload=workspace[evidenceField||field]||{}, executedUnavailable=evidenceField?.startsWith('executed_')&&workspace.analytics_mode==='ESTIMATED';
 const timestamp=executedUnavailable?undefined:payload.last_update_ms||(depthChart?evidence.book?.last_ms:workspace.quote_health?.source_timestamp_ms);
 const age=executedUnavailable?undefined:payload.data_age_ms??(timestamp?Math.max(0,Date.now()-timestamp):workspace.quote_age_ms);
 const count=executedUnavailable?0:payload.received_events??(depthChart?undefined:workspace.received_events);
 const connection=evidence.transport==='CONNECTED'?(status==='LIVE'?'LIVE_UPDATING':payload.quote_status||status||'WAITING_FOR_TICKS'):'DISCONNECTED';
 return <section className="of-panel"><header><div><h2>{title}</h2><p>{detail}</p></div><Quality status={evidence.transport==='CONNECTED'||evidence.replay?status:'DISCONNECTED'}/></header><div className="of-source">{source||'Select a source'}</div><p className="of-note">{evidence.replay?'RECORDED_REPLAY':connection} · {payload.data_type||(depthChart?'DEPTH':workspace.analytics_mode==='ESTIMATED'?'ESTIMATED QUOTE ACTIVITY':'EXECUTED TRADE DATA')} · {payload.data_quality||workspace.data_quality||'UNAVAILABLE'} · Last event {timestamp?new Date(timestamp).toISOString():'not received'} · Age {n(age,0)} ms · Events {n(count,0)}</p>{children}</section>;



}



type SeriesDef = {name:string;color:string;type?:'line'|'histogram'|'candles';data:Row[]};



function TimeChart({series,label,markers=[],onWindow}:{series:SeriesDef[];label:string;markers?:Row[];onWindow?:(start:number,end:number)=>void}) {



 const host=useRef<HTMLDivElement>(null), chart=useRef<IChartApi|null>(null), handles=useRef<ISeriesApi<any>[]>([]), seen=useRef<Row[][]>([]);



 const [inspect,setInspect]=useState('Move the crosshair to inspect a received observation.');



 const latest=useRef(series);latest.current=series;const markerHandle=useRef<ISeriesMarkersPluginApi<Time>|null>(null),windowCallback=useRef(onWindow);windowCallback.current=onWindow;



 const signature=series.map(s=>s.name+':'+s.type).join('|');



 useEffect(()=>{



  if(!host.current)return;



  const c=createChart(host.current,{autoSize:true,height:245,layout:{background:{type:ColorType.Solid,color:'#0b121d'},textColor:'#b7c4d4',attributionLogo:true},grid:{vertLines:{color:'#172435'},horzLines:{color:'#172435'}},timeScale:{timeVisible:true,secondsVisible:false},rightPriceScale:{borderColor:'#27384e'},crosshair:{mode:0}});



  chart.current=c;seen.current=[];



  handles.current=latest.current.map(s=>s.type==='candles'?c.addSeries(CandlestickSeries,{upColor:'#4ed5bc',downColor:'#f29880',borderVisible:false,wickUpColor:'#4ed5bc',wickDownColor:'#f29880'}):s.type==='histogram'?c.addSeries(HistogramSeries,{color:s.color}):c.addSeries(LineSeries,{color:s.color,lineWidth:2,title:s.name}));



  if(handles.current[0])markerHandle.current=createSeriesMarkers(handles.current[0],[]);



  c.timeScale().subscribeVisibleTimeRangeChange(range=>{if(range&&typeof range.from==='number'&&typeof range.to==='number')windowCallback.current?.(range.from*1000,range.to*1000);});



  c.subscribeCrosshairMove(p=>{



   if(!p.time)return;



   const values=handles.current.map((h,i)=>{const point=p.seriesData.get(h) as Row|undefined;return latest.current[i].name+': '+n(point?.value??point?.close);});



   setInspect(new Date(Number(p.time)*1000).toLocaleString()+' · '+values.join(' · '));



  });



  return ()=>{c.remove();chart.current=null;handles.current=[];};



 },[signature]);



 useEffect(()=>{



  series.forEach((s,i)=>{



   const h=handles.current[i];if(!h)return;



   const rows=s.data.filter(r=>Number.isFinite(r.time)&&Number.isFinite(r.value??r.close)).map(r=>({...r,time:r.time as UTCTimestamp}));



   const previous=seen.current[i]||[];



   if(!previous.length||rows.length<previous.length||rows[0]?.time!==previous[0]?.time||previous.slice(0,-1).some((r,j)=>JSON.stringify(r)!==JSON.stringify(rows[j])))h.setData(rows as any);



   else rows.filter(r=>r.time>=previous[previous.length-1].time).forEach(r=>h.update(r as any));



   seen.current[i]=rows;



  });



  markerHandle.current?.setMarkers(markers.map(m=>{const candidate=series[0]?.data.filter(r=>r.time*1000<=m.timestamp_ms).at(-1);return candidate?{time:candidate.time as UTCTimestamp,position:'aboveBar' as const,shape:'arrowDown' as const,color:m.kind==='ABSORPTION'?'#e7c67b':'#ba9bea',text:m.label}:null;}).filter((m):m is NonNullable<typeof m>=>m!==null).sort((a,b)=>Number(a.time)-Number(b.time)));



 },[series,signature,markers]);



 return <><div className="of-time-chart" ref={host} role="img" aria-label={label}/><div className="of-chart-tools"><button aria-label={'Zoom in '+label} onClick={()=>{const range=chart.current?.timeScale().getVisibleLogicalRange();if(range)chart.current?.timeScale().setVisibleLogicalRange({from:range.from+1,to:range.to-1});}}><ZoomIn size={15}/></button><button aria-label={'Zoom out '+label} onClick={()=>{const range=chart.current?.timeScale().getVisibleLogicalRange();if(range)chart.current?.timeScale().setVisibleLogicalRange({from:range.from-2,to:range.to+2});}}><ZoomOut size={15}/></button><button onClick={()=>chart.current?.timeScale().fitContent()}>Fit recorded window</button><span>Drag to scroll · wheel to zoom</span></div><p className="of-inspection" aria-live="polite">{inspect}</p>{markers.length>0&&<div className="of-marker-list">{markers.map((m,i)=><span key={i}>{clock(m.timestamp_ms)} · {m.label}</span>)}</div>}</>;



}







type CanvasKind='footprint'|'bidask'|'profile'|'dom'|'heatmap';



function LadderCanvas({kind,label,bars=[],profile={},book={},history=[],onWindow,markers=[]}:{kind:CanvasKind;label:string;bars?:Row[];profile?:Row;book?:Row;history?:Row[];onWindow?:(start:number,end:number)=>void;markers?:Row[]}) {



 const canvas=useRef<HTMLCanvasElement>(null), [zoom,setZoom]=useState(1),[shift,setShift]=useState(0),[vertical,setVertical]=useState(0),[cross,setCross]=useState<{x:number;y:number}|null>(null),[inspection,setInspection]=useState('Crosshair inspection uses actual received levels only.');



 const drag=useRef<{x:number;y:number}|null>(null);



 const painter=useRef<(width:number,height:number)=>void>(()=>{});const lastWindow=useRef('');



 painter.current=(width,height)=>{



  const ctx=canvas.current?.getContext('2d');if(!ctx)return;



  const dpr=window.devicePixelRatio||1;



  ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,width,height);ctx.fillStyle='#0b121d';ctx.fillRect(0,0,width,height);



  ctx.font='12px ui-monospace,Consolas,monospace';



  const left=82, top=34, bottom=height-32, right=width-10;



  const marks:{x:number;y:number;text:string}[]=[];



  const text=(s:string,x:number,y:number,color='#bdcadb',align:CanvasTextAlign='left')=>{ctx.fillStyle=color;ctx.textAlign=align;ctx.fillText(s,x,y);};



  const line=(x:number,y:number,x2:number,y2:number,color='#213249')=>{ctx.strokeStyle=color;ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x2,y2);ctx.stroke();};



  let rows:Row[]=[];



  if(kind==='profile')rows=[...(profile.levels||[])].sort((a,b)=>b.price-a.price);



  if(kind==='dom')rows=[...(book.asks||[]).map((r:Row)=>({...r,side:'ASK'})),...(book.bids||[]).map((r:Row)=>({...r,side:'BID'}))].sort((a,b)=>b.price-a.price);



  if(kind==='profile'||kind==='dom'){



   const count=Math.max(8,Math.floor(18/zoom)), center=Math.max(0,Math.floor(rows.length/2)-Math.floor(count/2)+Math.round(vertical));



   const shown=rows.slice(center,center+count), rowHeight=(bottom-top)/Math.max(shown.length,1), maximum=Math.max(...rows.map(r=>r.volume),1e-12);



   text(kind==='dom'?'BID QUANTITY':profile.classification==='ESTIMATED'?'ESTIMATED QUOTE COUNT':'ACTUAL OBSERVED VOLUME',left+8,20,'#6fe2cb');if(kind==='dom')text('ASK QUANTITY',right-5,20,'#f7b98c','right');



   shown.forEach((r,i)=>{



    const y=top+i*rowHeight;line(left,y,right,y);



    text(n(r.price,2),left-8,y+rowHeight*.7,'#e0e8f2','right');



    const size=(right-left)*.8*r.volume/maximum, bid=r.side==='BID';



    ctx.fillStyle=kind==='dom'?(bid?'#174c4d':'#594131'):'#1e4c67';



    ctx.fillRect(kind==='dom'&&!bid?right-size:left+3,y+2,size,rowHeight-4);



    text(n(r.volume,5),kind==='dom'&&!bid?right-8:left+8,y+rowHeight*.7,kind==='dom'&&!bid?'#ffd0a8':'#8ff1db',kind==='dom'&&!bid?'right':'left');



    if(kind==='profile'){const tags=[];if(r.price===profile.volume?.poc){line(left,y,right,y,'#e2bb60');tags.push('POC');}if(r.price===profile.volume?.vah)tags.push('VAH');if(r.price===profile.volume?.val)tags.push('VAL');if(tags.length)text(tags.join(' / '),right-5,y+rowHeight*.7,'#f8d77e','right');}



    marks.push({x:(left+right)/2,y:y+rowHeight/2,text:n(r.price,2)+' · '+(r.side?r.side+' resting liquidity':'observed volume')+' '+n(r.volume,6)});



   });



  } else {



   const windowSize=Math.max(1,Math.floor((kind==='heatmap'?80:6)/zoom)), all=kind==='heatmap'?history:bars;



   const end=Math.max(1,all.length-Math.max(0,Math.round(shift))), shown=all.slice(Math.max(0,end-windowSize),end);



   if(kind==='footprint'&&shown.length&&onWindow){const key=shown[0].time+'/'+shown[shown.length-1].time;if(lastWindow.current!==key){lastWindow.current=key;onWindow(shown[0].time*1000,shown[shown.length-1].time*1000);}}



   const prices=[...new Set(shown.flatMap(r=>(r.levels||[]).map((l:Row)=>l.price)))].sort((a:any,b:any)=>Number(b)-Number(a)) as number[];



   const count=Math.max(8,Math.floor(20/zoom)), center=Math.max(0,Math.floor(prices.length/2)-Math.floor(count/2)+Math.round(vertical));



   const visiblePrices=prices.slice(center,center+count), rowHeight=(bottom-top)/Math.max(visiblePrices.length,1), colWidth=(right-left)/Math.max(shown.length,1);



   visiblePrices.forEach((p,i)=>{const y=top+i*rowHeight;line(left,y,right,y);text(n(p,2),left-8,y+rowHeight*.7,'#d7e2f0','right');});



   const maximum=Math.max(...shown.flatMap(r=>(r.levels||[]).map((l:Row)=>kind==='heatmap'?l.volume:l.buy+l.sell+l.unknown)),1e-12);



   shown.forEach((bar,index)=>{



    const x=left+index*colWidth;line(x,top,x,bottom);



    if(index%Math.max(1,Math.ceil(75/colWidth))===0)text(clock(kind==='heatmap'?bar.time_msc:bar.time*1000),x+colWidth/2,height-10,'#aab9cc','center');



    if(kind!=='heatmap')text('Δ '+n(bar.delta,2),x+colWidth/2,20,bar.delta>=0?'#85ecd3':'#f5b298','center');



    (bar.levels||[]).forEach((cell:Row)=>{



     const priceIndex=visiblePrices.indexOf(cell.price);if(priceIndex<0)return;



     const y=top+priceIndex*rowHeight, quantity=kind==='heatmap'?cell.volume:cell.buy+cell.sell+cell.unknown;



     const alpha=.15+.75*Math.sqrt(quantity/maximum);



     ctx.fillStyle=kind==='heatmap'?(cell.side==='BID'?'rgba(55,198,183,'+alpha+')':'rgba(235,166,93,'+alpha+')'):(cell.delta>=0?'rgba(44,154,132,'+alpha+')':'rgba(169,85,70,'+alpha+')');



     ctx.fillRect(x+2,y+1,colWidth-4,rowHeight-2);



     if(kind!=='heatmap'){



      if(colWidth>100){text(n(cell.sell,5),x+8,y+rowHeight*.68,'#ffd5bf');text(n(cell.buy,5),x+colWidth-8,y+rowHeight*.68,'#b6fff0','right');}



      if(kind==='bidask'&&colWidth>150)text(n(cell.price,2),x+colWidth/2,y+rowHeight*.68,'#e9f0fa','center');



      if(cell.diagonal_imbalance){text(cell.diagonal_imbalance==='BUY'?'A↑':cell.diagonal_imbalance==='SELL'?'B↓':'↕',x+colWidth/2,y+rowHeight*.68,'#ffe18d','center');}



      if(cell.price===bar.value_area?.poc){ctx.strokeStyle='#e8c770';ctx.strokeRect(x+2,y+1,colWidth-4,rowHeight-2);}



      if(cell.price===bar.value_area?.vah||cell.price===bar.value_area?.val){line(x+2,y+1,x+colWidth-2,y+1,'#bca2ed');if(rowHeight>25)text(cell.price===bar.value_area?.vah?'VAH':'VAL',x+colWidth/2,y+rowHeight-3,'#d1bcff','center');}



     }



     marks.push({x:x+colWidth/2,y:y+rowHeight/2,text:n(cell.price,2)+' · '+(kind==='heatmap'?cell.side+' resting liquidity '+n(quantity,6):'Bid-aggressor '+n(cell.sell,6)+' × Ask-aggressor '+n(cell.buy,6)+' · Δ '+n(cell.delta,6)+' · '+(cell.diagonal_imbalance||'No diagonal imbalance'))});



    });



   });



  }



  if(cross){



   line(cross.x,top,cross.x,bottom,'#91a1b9');line(left,cross.y,right,cross.y,'#91a1b9');



   const nearest=marks.reduce<{distance:number;text:string}>((best,m)=>{const d=Math.hypot(m.x-cross.x,m.y-cross.y);return d<best.distance?{distance:d,text:m.text}:best;},{distance:Infinity,text:'No received level at this position'});



   if(nearest.text!==inspection)setInspection(nearest.text);



  }



 };



 useEffect(()=>{



  const node=canvas.current;if(!node)return;



  let frame=0;



  const draw=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(()=>{const rect=node.getBoundingClientRect(),dpr=window.devicePixelRatio||1;node.width=Math.round(rect.width*dpr);node.height=Math.round(rect.height*dpr);painter.current(rect.width,rect.height);});};



  const observer=new ResizeObserver(draw);observer.observe(node);draw();



  return ()=>{observer.disconnect();cancelAnimationFrame(frame);};



 },[kind,bars,profile,book,history,zoom,shift,vertical,cross]);



 const reset=()=>{setZoom(1);setShift(0);setVertical(0);};



 return <><canvas className="of-ladder-canvas" ref={canvas} role="img" tabIndex={0} aria-label={label}



  onKeyDown={e=>{if(e.key==='ArrowLeft'){setShift(v=>v+1);e.preventDefault();}if(e.key==='ArrowRight'){setShift(v=>Math.max(0,v-1));e.preventDefault();}if(e.key==='ArrowUp'){setVertical(v=>v-1);e.preventDefault();}if(e.key==='ArrowDown'){setVertical(v=>v+1);e.preventDefault();}if(e.key==='+')setZoom(v=>Math.min(4,v*1.2));if(e.key==='-')setZoom(v=>Math.max(.4,v/1.2));}}



  onWheel={e=>{if(e.shiftKey)setShift(v=>Math.max(0,v+Math.sign(e.deltaY)));else setVertical(v=>v+Math.sign(e.deltaY));}}



  onPointerDown={e=>{drag.current={x:e.clientX,y:e.clientY};e.currentTarget.setPointerCapture(e.pointerId);}}



  onPointerUp={()=>drag.current=null}



  onPointerMove={e=>{const rect=e.currentTarget.getBoundingClientRect();setCross({x:e.clientX-rect.left,y:e.clientY-rect.top});if(drag.current){if(Math.abs(e.clientX-drag.current.x)>30){setShift(v=>Math.max(0,v+Math.sign(e.clientX-drag.current!.x)));drag.current.x=e.clientX;}if(Math.abs(e.clientY-drag.current.y)>20){setVertical(v=>v-Math.sign(e.clientY-drag.current!.y));drag.current.y=e.clientY;}}}}



  onPointerLeave={()=>{setCross(null);drag.current=null;}}/>



  <div className="of-chart-tools"><button aria-label={'Zoom in '+label} onClick={()=>setZoom(v=>Math.min(4,v*1.2))}><ZoomIn size={15}/></button><button aria-label={'Zoom out '+label} onClick={()=>setZoom(v=>Math.max(.4,v/1.2))}><ZoomOut size={15}/></button><button aria-label={'Earlier '+label} onClick={()=>setShift(v=>v+1)}><ChevronLeft size={15}/></button><button aria-label={'Later '+label} onClick={()=>setShift(v=>Math.max(0,v-1))}><ChevronRight size={15}/></button><button onClick={()=>setVertical(v=>v-4)}>Price ↑</button><button onClick={()=>setVertical(v=>v+4)}>Price ↓</button><button onClick={reset}>Reset view</button></div>



  <p className="of-inspection" aria-live="polite">{inspection}</p></>;



}







function merge(previous:Row,event:Row):Row {



 if(event.type==='snapshot')return event.data;



 const incoming=event.data, next={...previous,...incoming};



 if(incoming.footprint?.upsert_bars){const bars=new Map((previous.footprint?.bars||[]).map((b:Row)=>[b.time,b]));incoming.footprint.upsert_bars.forEach((b:Row)=>bars.set(b.time,b));next.footprint={...previous.footprint,...incoming.footprint,bars:incoming.footprint.retain_bar_times.map((t:number)=>bars.get(t)).filter(Boolean)};}



 if(incoming.heatmap?.append_snapshots){next.heatmap={...previous.heatmap,...incoming.heatmap,snapshots:[...(previous.heatmap?.snapshots||[]),...incoming.heatmap.append_snapshots].filter((s:Row)=>s.time_msc>=incoming.heatmap.retain_from_ms).slice(-240)};}



 return next;



}







export function OrderFlowWorkspace({operator=false}:{operator?:boolean}) {



 const [visibleRange,setVisibleRange]=useState<{start:number;end:number}|null>(null),[rangeProfile,setRangeProfile]=useState<Row|null>(null),[comparison,setComparison]=useState<Row|null>(null);



 const [sources,setSources]=useState<Source[]>([]),[source,setSource]=useState('exchange:binance:spot'),[symbol,setSymbol]=useState('BTCUSDT'),[tab,setTab]=useState('BTCUSD'),[received,setData]=useState<Row>({}),[seconds,setSeconds]=useState(60),[custom,setCustom]=useState(120),[depth,setDepth]=useState(20),[session,setSession]=useState('session'),[paused,setPaused]=useState(false),[transport,setTransport]=useState('CONNECTING'),[error,setError]=useState(''),[visibility,setVisibility]=useState<string[]>(['Advanced Footprint','Bid × Ask Footprint','Volume Profile','Cumulative Delta','DOM Ladder','Liquidity Heatmap','Order Book Imbalance','Absorption & Exhaustion']),[settings,setSettings]=useState(false),[draft,setDraft]=useState<Row>({}),[busy,setBusy]=useState(false),[revision,setRevision]=useState(0),[replayRange,setReplayRange]=useState({start:'',end:''}),[replay,setReplay]=useState(false);



 const data=received.source_id===source&&received.symbol===symbol?received:{};



 const pausedRef=useRef(paused);pausedRef.current=paused;const replayRef=useRef(replay);replayRef.current=replay;



 useEffect(()=>{setVisibleRange(null);setRangeProfile(null);setComparison(null);},[source,symbol]);



 const selectedSource=sources.find(s=>s.id===source), scope=useRef('');scope.current=source+'/'+symbol;



 const titles=['Advanced Footprint','Bid × Ask Footprint','Volume Profile','Cumulative Delta','DOM Ladder','Liquidity Heatmap','Order Book Imbalance','Absorption & Exhaustion'];



 const query='?source_id='+encodeURIComponent(source)+'&seconds='+seconds+'&depth='+depth+'&session='+encodeURIComponent(session==='visible'?'session':session);



 useEffect(()=>{let active=true;const refresh=()=>request('/sources').then(r=>{if(active)setSources(r.sources);}).catch(e=>{if(active)setError(e.message);});refresh();const timer=setInterval(refresh,3000);return()=>{active=false;clearInterval(timer);};},[]);



 useEffect(()=>{



  if(!source||!symbol)return;

  const identity=source+'/'+symbol;let alive=true,ws:WebSocket|null=null,timer:ReturnType<typeof setTimeout>|undefined,retries=0,lastRevision=0;



  setData({});setError('');setReplay(false);



  const connect=()=>{



   if(!alive)return;setTransport('CONNECTING');



   ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws/orderflow/'+encodeURIComponent(symbol)+query);



   ws.onopen=()=>{if(alive){setTransport('CONNECTED');retries=0;}};



   ws.onmessage=e=>{



    if(!alive||scope.current!==identity)return;



    const event=JSON.parse(e.data);



    if(event.source_id!==source||event.symbol!==symbol)return;



    if(lastRevision&&event.revision!==lastRevision+1){ws?.close();return;}



    lastRevision=event.revision;



    if(!pausedRef.current&&!replayRef.current)setData(previous=>merge(previous,event));



   };



   ws.onerror=()=>{if(alive)setTransport('DISCONNECTED');};



   ws.onclose=()=>{if(alive){setTransport('DISCONNECTED');lastRevision=0;timer=setTimeout(connect,Math.min(10000,1000*2**retries++));}};



  };



  request('/workspace/'+encodeURIComponent(symbol)+query).then(r=>{if(alive&&scope.current===identity&&!lastRevision&&!pausedRef.current&&!replayRef.current)setData(r);}).catch(e=>{if(alive)setError(e.message);});



  connect();



  return()=>{alive=false;if(timer)clearTimeout(timer);ws?.close();};



 },[source,symbol,seconds,depth,session,revision]);



 const ensureSubscription=async(candidate:Source,choice:Row)=>{



  if(candidate.kind!=='BROKER'||choice.subscribed||!operator)return;



  const response=await fetch('/api/v1/accounts/'+encodeURIComponent(candidate.id)+'/symbols',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({symbols:[...new Set([...(candidate.subscribed_symbols||[]),choice.symbol])]})});



  if(!response.ok){const body=await response.json();throw new Error(typeof body.detail==='string'?body.detail:'Broker symbol subscription failed');}



 };



 const changeSource=async(id:string)=>{



  const candidate=sources.find(s=>s.id===id);if(!candidate)return;



  const choice=candidate.instruments.find(i=>marketInstrument(candidate,i,tab==='XAUUSD'?'XAUUSD':'BTCUSD'));



  if(!choice){setError('This source has no discovered instrument for the selected market.');return;}



  setBusy(true);setError('');try{await ensureSubscription(candidate,choice);setSource(candidate.id);setSymbol(choice.symbol);}catch(e){setError((e as Error).message);}finally{setBusy(false);}



 };



 const changeInstrument=async(name:string)=>{



  const candidate=selectedSource,choice=candidate?.instruments.find(i=>i.symbol===name);if(!candidate||!choice)return;



  setBusy(true);setError('');try{await ensureSubscription(candidate,choice);setSymbol(name);}catch(e){setError((e as Error).message);}finally{setBusy(false);}



 };



 const chooseTab=(next:string)=>{



  setTab(next);setReplay(false);



  if(next==='BTCUSD'){setSource('exchange:binance:spot');setSymbol('BTCUSDT');}



  if(next==='XAUUSD'){const xm=sources.find(s=>s.broker.toUpperCase()==='XM'&&s.instruments.some(i=>i.instrument==='XAUUSD'));const gold=xm?.instruments.find(i=>i.instrument==='XAUUSD');setData({});if(xm&&gold){setSource(xm.id);setSymbol(gold.symbol);setError('');void ensureSubscription(xm,gold).catch(e=>setError(e.message));}else{setSource('');setSymbol('');setError('Connect XM and discover its Gold symbol in MT5 Connection.');}}



 };



 const flow=data.footprint||{}, book=data.dom||{}, profile=session==='visible'?(rangeProfile?.source_id===source&&rangeProfile?.symbol===symbol?rangeProfile:{}):(data.volume_profile||{}), cvd=data.cvd||{}, heat=data.heatmap||{}, imbalance=data.imbalance||{}, analytics=data.analytics||{}, bars=flow.bars||[];



 useEffect(()=>{if(session!=='visible'||!visibleRange)return;let active=true;request('/visible-profile/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source)+'&start_ms='+visibleRange.start+'&end_ms='+(visibleRange.end+seconds*1000)).then(r=>{if(active)setRangeProfile(r);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[session,visibleRange,source,symbol,seconds,flow.trade_count]);



 useEffect(()=>{if(isExchange(source)||!symbol.toUpperCase().includes('BTC')){setComparison(null);return;}let active=true;const refresh=()=>request('/comparison/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source)).then(r=>{if(active)setComparison(r);}).catch(()=>{});refresh();const timer=setInterval(refresh,3000);return()=>{active=false;clearInterval(timer);};},[source,symbol]);



 const sourceLabel=(data.source_label||selectedSource?.label||'Waiting for source')+' · '+symbol+' · '+(data.quantity_unit||'Source units');



 const genuine=isExchange(source)||flow.genuine_trade_side_volume||data.data_quality==='EXCHANGE_TRADE';



 const estimated=data.analytics_mode==='ESTIMATED';

 const tradeAvailable=(genuine||estimated)&&bars.length>0&&!['UNAVAILABLE','DISABLED'].includes(flow.status);



 const priceSeries=useMemo(()=>[{name:estimated?'Observed quote midpoint':'Observed executed price',color:'#83baf4',type:'candles' as const,data:bars}], [bars,estimated]);



 const cvdSeries=useMemo(()=>[



  {name:'Cumulative Δ ('+(data.quantity_unit||'source units')+')',color:'#64dec5',data:(cvd.series||[]).filter((r:Row)=>r.cvd!=null).map((r:Row)=>({time:r.time,value:r.cvd}))},



  {name:'Candle Δ',color:'#eab66d',type:'histogram' as const,data:(cvd.series||[]).filter((r:Row)=>r.delta!=null).map((r:Row)=>({time:r.time,value:r.delta,color:r.delta>=0?'#39776e':'#8d5b45'}))}



 ],[cvd.series,data.quantity_unit]);



 const imbalanceSeries=useMemo(()=>[{name:'Resting liquidity imbalance %',color:'#b7a4ed',data:(imbalance.series||[]).filter((r:Row)=>r.imbalance!=null).map((r:Row)=>({time:r.time,value:r.imbalance*100}))}],[imbalance.series]);



 const apply=async()=>{



  setBusy(true);setError('');



  try{await request('/config/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source),{method:'PATCH',body:JSON.stringify({...draft,footprint_seconds:[...new Set([1,60,180,300,900,1800,3600,seconds])].sort((a,b)=>a-b)})});setSettings(false);setRevision(v=>v+1);}catch(e){setError((e as Error).message);}finally{setBusy(false);}



 };



 const applyCustom=async()=>{if(custom<1||custom>86400){setError('Use 10–86400 seconds for a custom candle.');return;}setBusy(true);try{await request('/config/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source),{method:'PATCH',body:JSON.stringify({footprint_seconds:[...new Set([1,60,180,300,900,1800,3600,custom])].sort((a,b)=>a-b)})});setSeconds(custom);setRevision(v=>v+1);}catch(e){setError((e as Error).message);}finally{setBusy(false);}};



 const loadReplay=async()=>{



  setBusy(true);setError('');



  try{const start=new Date(replayRange.start).getTime(),end=new Date(replayRange.end).getTime();if(!Number.isFinite(start)||!Number.isFinite(end)||end<start)throw new Error('Choose a valid recorded start and end time.');setReplay(true);replayRef.current=true;setData(await request('/replay/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source)+'&seconds='+seconds+'&start_ms='+start+'&end_ms='+end));}catch(e){setReplay(false);setError((e as Error).message);}finally{setBusy(false);}



 };



 const toggleConfirmation=async(enabled:boolean)=>{



  setBusy(true);try{await request('/confirmation/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source),{method:'PUT',body:JSON.stringify({enabled,delta:true,imbalance:true,dom:true,absorption:false,exhaustion_warning:true,expiry_ms:750,quality_requirement:'ACTUAL'})});setRevision(v=>v+1);}catch(e){setError((e as Error).message);}finally{setBusy(false);}



 };



 return <div className="orderflow-workspace">



  <div className="of-nav" role="tablist" aria-label="Order flow navigation">{['XAUUSD','BTCUSD','Data Sources','Settings'].map(t=><button key={t} role="tab" aria-selected={tab===t} onClick={()=>{if(t==='Settings'){setSettings(true);setDraft({ticks_per_level:data.configuration?.ticks_per_level||1000,value_area:data.configuration?.value_area||.7,imbalance_ratio:data.configuration?.imbalance_ratio||3,imbalance_min_volume:data.configuration?.imbalance_min_volume||.01,large_trade_volume:data.configuration?.large_trade_volume||1,large_order_volume:data.configuration?.large_order_volume||5,session_start:data.configuration?.session_start||'00:00'});}chooseTab(t);}}>{t==='BTCUSD'?'BTCUSD / BTCUSDT':t==='XAUUSD'?'Gold / XAUUSD':t}</button>)}<div className="of-run-state"><Quality status={replay?'RECORDED_REPLAY':paused?'VIEW PAUSED':transport==='CONNECTED'?data.status:transport}/></div></div>



  <div className="of-context"><div><p className="eyebrow">SOURCE-ATTRIBUTED MARKET MICROSTRUCTURE</p><h2>{isExchange(source)?(symbol==='PAXGUSDT'?'Gold token exchange order flow · PAXGUSDT':'Bitcoin exchange order flow'):symbol+' broker market activity'}</h2><p>Each price, trade and resting order retains its original source. Observed coverage begins when this connection starts.</p></div><dl><div><dt>Price / mid</dt><dd>{n(data.price,2)}</dd></div><div><dt>Bid × Ask</dt><dd>{n(data.quote?.bid,2)} × {n(data.quote?.ask,2)}</dd></div><div><dt>{estimated?'Quote observations':'Executed trades'}</dt><dd>{n(estimated?flow.observed_ticks:flow.trade_count,0)}</dd></div></dl></div>



  <div className="of-toolbar">



   <label>Data source<select value={source} disabled={busy} onChange={e=>void changeSource(e.target.value)}><option value="" disabled>Select a connected source</option>{sources.filter(s=>s.instruments.some(i=>marketInstrument(s,i,tab==='XAUUSD'?'XAUUSD':'BTCUSD'))).map(s=><option key={s.id} value={s.id}>{s.label}</option>)}</select></label>



   <label>Instrument<select value={symbol} disabled={busy} onChange={e=>void changeInstrument(e.target.value)}>{selectedSource?.instruments.filter(i=>marketInstrument(selectedSource,i,tab==='XAUUSD'?'XAUUSD':'BTCUSD')).map(i=><option key={i.symbol} value={i.symbol}>{i.symbol}</option>)}</select></label>



   <label>Candle timeframe<select value={seconds} onChange={e=>setSeconds(Number(e.target.value))}>{[...new Set([1,60,180,300,900,1800,3600,seconds])].sort((a,b)=>a-b).map(s=><option value={s} key={s}>{s<60?s+'s':s<3600?s/60+'m':s/3600+'H'}</option>)}</select></label>



   <label>Depth per side<select value={depth} onChange={e=>setDepth(Number(e.target.value))}>{[5,10,20,50,0].map(d=><option key={d} value={d}>{d||'Maximum known'}</option>)}</select></label>



   <label>Profile session<select value={session} onChange={e=>setSession(e.target.value)}>{['session','daily','weekly','composite','visible'].map(s=><option key={s} value={s}>{s}</option>)}</select></label>



   <button className="secondary" onClick={()=>{if(replay){setReplay(false);setRevision(v=>v+1);}else{setPaused(p=>!p);if(paused)setRevision(v=>v+1);}}}>{paused||replay?<Play size={16}/>:<Pause size={16}/>} {replay?'Return to live':paused?'Resume view':'Pause view'}</button><button className="secondary" onClick={()=>setRevision(v=>v+1)}><RefreshCw size={16}/> Refresh checks</button>



  </div>



  {error&&<div className="of-error" role="alert">{error}</div>}



  <div className="of-provenance"><Database size={16} aria-hidden="true"/><strong>{sourceLabel}</strong><span>{data.data_quality||'UNAVAILABLE'} · {replay?'Original recorded timestamps':isExchange(source)?'Trades: exchange UTC; best quote: local receipt':data.quote?.timestamp_basis||data.provenance?.timestamp_basis||'Waiting for timestamps'}</span><span>{data.served_at_ms?'Last view '+clock(data.served_at_ms):''}</span></div>



  {estimated&&<div className="of-limit"><strong>ESTIMATED ORDER FLOW</strong> · {data.classification_note}</div>}

  {(tab==='XAUUSD'||tab==='Data Sources')&&<MarketDataPanel operator={operator} sources={sources} source={source} symbol={symbol}/>}

  {data.quote&&<p className="of-note">Last provider tick: {new Date(data.quote.time_msc).toISOString()} · age {n(data.quote_age_ms,0)} ms · {data.quote_status||data.status}. Market closure and stale data do not count as a live quote.</p>}

  {selectedSource?.instrument_note&&<div className="of-limit">{selectedSource.instrument_note}</div>}



  {(tab==='Data Sources')&&<section className="of-source-status"><h2>Independent feed status</h2>{sources.map(s=><article key={s.id}><h3>{s.label}</h3><Quality status={s.feed?.status||s.status}/><p>{s.instruments.map(i=>i.symbol).join(', ')||'Broker symbols not discovered'}</p>{s.feed&&<><p>Trade feed: {s.feed.feeds?.trade?.status||'UNAVAILABLE'} · age {n(s.feed.feeds?.trade?.age_ms,0)} ms</p><p>Order book: {s.feed.order_book_synchronized?'SYNCHRONIZED':'INVALID / RECOVERING'} · {s.feed.error||'Public connection'}</p></>}{s.kind==='BROKER'&&<><p>{s.mode} account · Execution: {s.execution?.state||'Not verified'} · Auto Bot {s.execution?.auto_enabled?'ON':'OFF'} · Authorization {s.execution?.authorized?'confirmed':'required'}</p><p>DOM and genuine aggressor volume are measured per instrument.</p>{s.execution?.errors?.length>0&&<p>Trading permission checks: {s.execution?.errors?.join(', ')}</p>}</>}{s.instrument_note&&<p>{s.instrument_note}</p>}</article>)}</section>}



  {data.capabilities?.dom_message&&<div className="of-limit">{data.capabilities.dom_message}{data.capabilities.quote_message?' · '+data.capabilities.quote_message:''}. {!isExchange(source)?'Executed-volume footprint and CVD require true classified trades from this broker.':'Exchange depth will resume only after snapshot and sequence validation.'}</div>}



  <details className="of-visibility"><summary>Chart visibility and recorded history</summary><div className="of-chart-options">{titles.map(t=><label key={t}><input type="checkbox" checked={visibility.includes(t)} onChange={e=>setVisibility(v=>e.target.checked?[...v,t]:v.filter(x=>x!==t))}/>{t}</label>)}</div><div className="of-replay-controls"><label>Recorded start<input type="datetime-local" value={replayRange.start} onChange={e=>setReplayRange(r=>({...r,start:e.target.value}))}/></label><label>Recorded end<input type="datetime-local" value={replayRange.end} onChange={e=>setReplayRange(r=>({...r,end:e.target.value}))}/></label><button className="secondary" disabled={busy} onClick={loadReplay}>Replay actual records</button><a className="of-download" href={'/api/orderflow/export/'+encodeURIComponent(symbol)+'?source_id='+encodeURIComponent(source)}>Export recorded Parquet</a></div><p>Replay reads up to 5,000 actual events in the chosen range. Source, volume and original timestamps are retained; absent depth and trades remain absent.</p></details>



  {comparison?.broker_source_id===source&&<details className="of-source-status"><summary>Separate BTCUSD / BTCUSDT quote comparison</summary><p>{comparison.broker_symbol} broker mid: {n(comparison.broker_mid,2)} · BINANCE BTCUSDT mid: {n(comparison.exchange_mid,2)} · Raw quote basis: {n(comparison.raw_quote_price_basis,2)} · {comparison.status}</p><p>{comparison.time_basis}. {comparison.quote_currency_limitation}. Order books, trades and quantities remain separate.</p></details>}



  {session==='visible'&&<p className="of-note">Visible profile follows the Advanced Footprint candle viewport. {rangeProfile?.range_complete?'Retained observations cover the chosen range.':'Partial coverage: earlier observations may be outside the 20,000-event ring.'}</p>}



  <ChartEvidence.Provider value={{data,book,flow,transport,replay}}><div className="of-grid">



   {visibility.includes('Advanced Footprint')&&<ChartPanel title="Advanced Footprint" source={sourceLabel} status={flow.status} detail={genuine?'Executed price-level volume · POC gold outline · VAH/VAL · diagonal imbalance':'ESTIMATED midpoint tick direction · one quote observation per update'}>{tradeAvailable?<LadderCanvas kind="footprint" label="Advanced Footprint" bars={bars} markers={analytics.events||[]} onWindow={(start,end)=>setVisibleRange(r=>r?.start===start&&r?.end===end?r:{start,end})}/>:data.quote_analysis?.length?<><TimeChart label="Broker tick and quote analysis" onWindow={(start,end)=>setVisibleRange(r=>r?.start===start&&r?.end===end?r:{start,end})} series={[{name:'Broker observed quotes',color:'#6caeec',type:'candles',data:data.quote_analysis}]}/><p className="of-note">This is observed broker quote activity. Bid/ask executed quantities are unavailable.</p></>:<Missing>{flow.reason||'Waiting for actual classified executed trades.'}</Missing>}</ChartPanel>}



   {visibility.includes('Bid × Ask Footprint')&&<ChartPanel title="Bid × Ask Footprint" source={sourceLabel} status={flow.status} detail={estimated?'ESTIMATED down × up quote activity · no executed volume':'Sell taker (bid) × buy taker (ask) · diagonal and stacked imbalances'}>{tradeAvailable?<><LadderCanvas kind="bidask" label="Bid Ask Footprint" bars={bars}/><p className="of-note">{estimated?'Left: estimated sell activity. Right: estimated buy activity. Counts are quote observations, not executed trades.':'Left: bid-aggressor volume. Right: ask-aggressor volume. A↑ / B↓: diagonal imbalance. Every candle contains only observed executions.'}</p></>:<Missing>Actual bid/ask executions with known aggressor side are required. Broker tick counts do not populate this chart.</Missing>}</ChartPanel>}



   {visibility.includes('Volume Profile')&&<ChartPanel title="Volume Profile" source={sourceLabel} status={data.status} detail={isExchange(source)?'Actual executed '+(data.quantity_unit||'source')+' volume · developing POC · 70% value area default':'Observed tick-activity profile · ESTIMATED quote-count weighting'}>{profile.levels?.length?<><LadderCanvas kind="profile" label="Volume Profile" profile={profile}/><div className="of-metric-strip"><span>POC <b>{n(profile.volume?.poc,2)}</b></span><span>VAH <b>{n(profile.volume?.vah,2)}</b></span><span>VAL <b>{n(profile.volume?.val,2)}</b></span><span>Total <b>{n(profile.volume?.total,4)}</b></span></div></>:<Missing>No recorded volume or quote observations in this session.</Missing>}</ChartPanel>}



   {visibility.includes('Cumulative Delta')&&estimated&&<ChartPanel title="Cumulative Delta" evidenceField="executed_cvd" source={sourceLabel} status={data.executed_cvd?.status||'EXECUTED_DELTA_UNAVAILABLE'} detail="Classified executed buy − sell volume"><Missing>EXECUTED DELTA UNAVAILABLE. This source has not supplied genuine classified executed trades.</Missing></ChartPanel>}
   {visibility.includes('Cumulative Delta')&&<ChartPanel title={estimated?'Estimated quote direction':'Cumulative Delta'} source={sourceLabel} status={cvd.status} detail={estimated?'ESTIMATED QUOTE ACTIVITY · quote direction counts · provider timestamps':'Classified executed buy − sell volume · original trade timestamps'}>{tradeAvailable&&cvd.value!=null?<><TimeChart label={estimated?"Estimated quote direction":"Cumulative Delta"} series={cvdSeries}/><div className="of-metric-strip"><span>Buy <b>{n(cvd.buy,4)}</b></span><span>Sell <b>{n(cvd.sell,4)}</b></span><span>Session Δ <b>{n(cvd.session_delta,4)}</b></span></div><p className="of-note">{cvd.divergence||'No current closed-candle delta divergence hypothesis.'}</p></>:<Missing>Genuine CVD is unavailable without classified executed trade quantities.</Missing>}</ChartPanel>}



   {visibility.includes('DOM Ladder')&&<ChartPanel title="DOM Ladder" source={sourceLabel} status={book.status} detail="Source-provided resting liquidity · quantities are not executed volume">{book.bids?.length&&book.asks?.length?<><LadderCanvas kind="dom" label="DOM Ladder" book={book}/><div className="of-metric-strip"><span>Best bid <b>{n(book.bids[0]?.price,2)}</b></span><span>Best ask <b>{n(book.asks[0]?.price,2)}</b></span><span>Spread <b>{n(book.spread,2)}</b></span></div><p className="of-note">Analytics use up to 50 known levels per side. Maximum view uses all known synchronized levels within exchange snapshot coverage.</p></>:<Missing>{book.reason||data.capabilities?.dom_message||'No actual depth levels received.'}</Missing>}</ChartPanel>}



   {visibility.includes('Liquidity Heatmap')&&<ChartPanel title="Liquidity Heatmap" source={sourceLabel} status={heat.status} detail="Timestamped actual book snapshots · bid teal · ask amber">{heat.snapshots?.length?<><LadderCanvas kind="heatmap" label="Liquidity Heatmap" history={heat.snapshots}/><p className="of-note">{heat.scope||'Actual recorded depth only.'} Historical levels remain visible when the source becomes stale.</p></>:<Missing>No historical broker/exchange depth has been received. No synthetic heatmap is generated.</Missing>}</ChartPanel>}



   {visibility.includes('Order Book Imbalance')&&<ChartPanel title="Order Book Imbalance" source={sourceLabel} status={imbalance.status} detail="Resting bid − ask liquidity / total · separate from executed delta">{imbalance.series?.length?<><TimeChart label="Order Book Imbalance" series={imbalanceSeries}/><div className="of-metric-strip"><span>Imbalance <b>{n(imbalance.value==null?null:imbalance.value*100,2)}%</b></span><span>Bid <b>{n(imbalance.bid_liquidity,4)}</b></span><span>Ask <b>{n(imbalance.ask_liquidity,4)}</b></span></div><p className="of-note">{imbalance.scope} · {imbalance.changes?.filter((c:Row)=>c.kind==='STACKING').length||0} recent additions; {imbalance.changes?.filter((c:Row)=>c.kind==='PULLING').length||0} recent removals.</p></>:<Missing>Validated synchronized Level 2 data is required for resting-liquidity imbalance.</Missing>}</ChartPanel>}



   {visibility.includes('Absorption & Exhaustion')&&estimated&&<ChartPanel title="Absorption & Exhaustion" evidenceField="executed_analytics" source={sourceLabel} status="INSUFFICIENT_EXECUTED_VOLUME_DATA" detail="Executed-volume evidence required"><Missing>Quote changes alone cannot confirm absorption or exhaustion.</Missing></ChartPanel>}
   {visibility.includes('Absorption & Exhaustion')&&<ChartPanel title={estimated?'Potential quote patterns':'Absorption & Exhaustion'} source={sourceLabel} status={analytics.status} detail={estimated?'Potential quote-activity proxies · absorption is unconfirmed':'Potential patterns with executed-volume evidence · no uncalibrated confidence'}>{tradeAvailable?<><TimeChart label="Absorption Exhaustion" series={priceSeries} markers={analytics.events||[]}/><div className="of-evidence">{analytics.events?.length?analytics.events.map((e:Row,i:number)=><article key={i}><strong>{e.label}</strong><span>{clock(e.timestamp_ms)} · {e.source}</span><p>{Object.entries(e.evidence).map(([k,v])=>k.replaceAll('_',' ')+': '+(typeof v==='number'?n(v,4):String(v))).join(' · ')}</p></article>):<p>{estimated?'No quote pattern currently meets the enabled signal thresholds. Quote updates cannot confirm absorption or executed trade activity.':'No pattern currently meets the configured evidence thresholds. This panel monitors real trade activity.'}</p>}</div></>:<Missing>Pattern evidence requires actual aggressive executions and observable price progress. DOM replenishment is used only when available.</Missing>}</ChartPanel>}



  </div></ChartEvidence.Provider>



  <details className="of-source-status"><summary>Latency, provenance and optional EA confirmation</summary><div className="of-metric-strip">{Object.entries(data.health?.latency_ms||{}).map(([k,v])=><span key={k}>{k.replaceAll('_',' ')} P95 <b>{n((v as Row).p95,2)} ms</b></span>)}</div><p>Broker execution uses the selected account’s authorization and Auto Bot controls. Independent reference feeds do not submit broker orders.</p>{!isExchange(source)&&<label className="of-confirm"><input type="checkbox" disabled={!operator||busy} checked={!!data.confirmation?.enabled} onChange={e=>toggleConfirmation(e.target.checked)}/>Optional actual broker delta and DOM confirmation (750 ms expiry; missing evidence blocks a new entry)</label>}<p>Binance reference data cannot impersonate the selected broker's liquidity or grant account authorization.</p>{data.provenance&&<pre>{JSON.stringify(data.provenance,null,2)}</pre>}</details>



  {settings&&<section className="of-settings" aria-label="Order flow chart settings"><header><h2><Settings2 size={18}/> Source-specific chart settings</h2><button className="secondary" onClick={()=>setSettings(false)}>Close settings</button></header><p>Applying aggregation settings recalculates retained observations; original history remains in storage.</p><div className="of-settings-grid">{[['ticks_per_level','Price aggregation (ticks)'],['value_area','Value area fraction'],['imbalance_ratio','Imbalance ratio'],['imbalance_min_volume','Minimum imbalance volume'],['large_trade_volume','Pattern aggressive volume threshold'],['large_order_volume','Large resting order threshold']].map(([key,text])=><label key={key}>{text}<input type="number" min={key==='ticks_per_level'?1:.001} step={key==='ticks_per_level'?1:.01} value={draft[key]??''} onChange={e=>setDraft(d=>({...d,[key]:Number(e.target.value)}))}/></label>)}<label>Session reset (UTC)<input type="time" value={draft.session_start||'00:00'} onChange={e=>setDraft(d=>({...d,session_start:e.target.value}))}/></label><label>Custom candle seconds<input type="number" min={10} max={86400} value={custom} onChange={e=>setCustom(Number(e.target.value))}/></label></div><div className="of-chart-tools"><button className="primary" disabled={busy||!operator} onClick={apply}>Apply source settings</button><button className="secondary" disabled={busy||!operator} onClick={applyCustom}>Apply custom timeframe</button></div></section>}



  <p className="of-attribution">Chart times: UTC. Charts use TradingView Lightweight Charts. <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView</a> · Binance public streams are independent of broker CFD feeds.</p>



 </div>;



}



