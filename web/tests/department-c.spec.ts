import {test,expect,type Page} from '@playwright/test';
const names=['Synchronization','Regime','Volatility','Structure','Momentum','Liquidity','Breakout','Reversal','Price action','A/B context','Prediction','Validation'];
test('the standalone Order Flow page is absent from the desktop navigation', async({page})=>{
 await host(page);
 await expect(page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Order Flow',exact:true})).toHaveCount(0);
});
function snapshot(stale=false){const now=Date.now();const signal=(department:string,action:string)=>({id:'fixture-'+department,department,source_id:'original-'+department,strategy:'Original '+department,action,status:'LIVE_SIGNALS_AVAILABLE',issued_at_ms:now-1000,expires_at_ms:now+15000,references:{entry:action==='BUY'?2500.1:2499.9,stop:action==='BUY'?2498:2502,targets:action==='BUY'?[2503]:[2497]},reasons:[],execution_status:'EXECUTION_READY'});const a=signal('A','BUY'),b=signal('B','SELL');const live={status:stale?'FEED_STALE':'LIVE_SIGNALS_AVAILABLE',quote:{account_id:'fixture',session_id:'SIMULATED',broker_symbol:'GOLD',bid:2499.9,ask:2500.1,price:2499.9,spread:.2,timestamp_ms:now-(stale?60000:0),quote_valid:true},department_a:[a],department_b:[b],signals:[a,b],history:[a,b],symbol_specification:{digits:2,point:.01},audit:{pending:0,error:''},execution:{account_id:'fixture',mode:'DEMO',status:'EXECUTION_READY',account_authorized:true,trade_permission_verified:true,checked_at_ms:now,auto_enabled:false,reasons:[],risk:{risk_percent:.25,max_positions:2,lot_cap:.1}}};return {status:'RUNNING',active_account:'fixture',live,settings:{account_id:'fixture',max_feed_age_ms:3000,commission_price:null,slippage_price:null,subagent_enabled:Object.fromEntries(Array.from({length:18},(_,i)=>['sub'+i,true])),weights:{department_a:5,department_b:5,technical:30,price_action:30,prediction:20,quality_regime:10}},sources:[{id:'fixture',name:'Isolated broker',broker:'TEST ONLY',mapping:{symbol:'GOLD'}}],latest:{timestamp_ms:now,expires_at_ms:now+15000,decision:'VALID BUY',score:52,mt5:live.quote,references:a.references,agents:names.map((name,i)=>({key:'agent'+i,name,status:'READY',available:true})),subagents:Array.from({length:18},(_,i)=>({key:'sub'+i,name:'Processor '+(i+1),validation:'PASSED'})),forecasts:Object.fromEntries([15,30,60].map(h=>[String(h),{direction:'UP',probabilities:null}]))},training:{status:'MODEL NOT TRAINED'},history:[],performance:{},subagent_registry:Array.from({length:18},(_,i)=>({key:'sub'+i,name:'Processor '+(i+1)}))};}
async function host(page:Page,stale=false,build=()=>snapshot(stale)){const mutations:any[]=[];await page.route('**/api/**',async route=>{const path=new URL(route.request().url()).pathname;let body:any=[];if(route.request().method()==='POST')mutations.push({path,body:route.request().postDataJSON()});if(path.endsWith('/auth/status'))body={authenticated:true,role:'operator',scope:'operator'};else if(path.endsWith('/department-c/live'))body=build().live;else if(path.endsWith('/department-c'))body=build();else if(path.endsWith('/accounts'))body=[{id:'fixture',nickname:'Isolated broker',broker:'TEST ONLY',status:'CONNECTED_READ_ONLY',risk:{}}];else if(path.endsWith('/execute'))body={id:'SIMULATED_COMMAND',state:'QUEUED'};else if(path.endsWith('/department-c/settings'))body=route.request().postDataJSON();else if(path.endsWith('/system/health')||path.endsWith('/risk/summary'))body={};await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});});await page.routeWebSocket('**/api/v1/department-c/stream',socket=>{const timer=setInterval(()=>socket.send(JSON.stringify({event_type:'department_c.live',payload:build().live})),250);socket.onClose(()=>clearInterval(timer));});await page.goto('/');await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();return mutations;}
test('opposing independent signals appear without score gates or automatic orders',async({page})=>{const mutations=await host(page);await expect(page.getByRole('heading',{name:'MASTER INTELLIGENCE — XAUUSD',exact:true})).toBeVisible();await expect(page.getByRole('region',{name:'Department A independent signals'}).getByText('BUY',{exact:true})).toBeVisible();await expect(page.getByRole('region',{name:'Department B independent signals'}).getByText('SELL',{exact:true})).toBeVisible();await expect(page.getByText('Master evidence score',{exact:true})).toHaveCount(0);expect(mutations).toHaveLength(0);});
test('the final feed ignores late startup data and resumes polling a silent socket',async({page})=>{
 const quiet=snapshot().live;
 const stamp=quiet.quote.timestamp_ms;
 const original=quiet.signals[0];
 const previous={...original,status:'INVALID',reasons:['UPSTREAM_SIGNAL_NO_LONGER_VALID'],validated_at_ms:stamp-1500};
 const empty={...quiet,status:'PRICE_SYNCED',snapshot_at_ms:stamp+100,signals:[],history:[previous]};
 const active={...quiet,signals:[original]};
 let deliveredInitial=false, polls=0;
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  let body:unknown=[];
  if(path.endsWith('/auth/status'))body={authenticated:true,role:'operator',scope:'operator'};
  else if(path.endsWith('/department-c')){
   await new Promise(resolve=>setTimeout(resolve,1000));
   body={...snapshot(),live:{...quiet,snapshot_at_ms:stamp,signals:[]}};
   deliveredInitial=true;
  }else if(path.endsWith('/department-c/live')){
   polls++;
   body=polls===1?{...quiet,snapshot_at_ms:stamp,signals:[]}:
    {...empty,snapshot_at_ms:stamp+250,quote:{...empty.quote,timestamp_ms:Date.now()}};
  }else if(path.endsWith('/system/health')||path.endsWith('/risk/summary'))body={};
  await route.fulfill({json:body});
 });
 await page.routeWebSocket('**/api/v1/department-c/stream',socket=>{
  socket.send(JSON.stringify({event_type:'department_c.live',payload:{...empty,snapshot_at_ms:stamp+150}}));
  socket.send(JSON.stringify({event_type:'department_c.live',payload:{...active,snapshot_at_ms:stamp+175,quote:{...active.quote,timestamp_ms:Date.now()}}}));
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 const feed=page.getByRole('region',{name:'Department C final signal feed'});
 const connection=page.getByRole('region',{name:'MT5 live connection'}).getByRole('status');
 await expect(feed.getByText('1 valid signal',{exact:true})).toBeVisible();
 await expect(connection).toContainText('LIVE SIGNALS AVAILABLE · 1 valid');
 await expect(connection).toContainText('XAUUSD · PRICE SYNCED');
 await expect.poll(()=>deliveredInitial).toBe(true);
 await expect(feed.getByText('1 valid signal',{exact:true})).toBeVisible();
 await expect.poll(()=>polls).toBeGreaterThan(1);
 await expect(feed.getByText('0 valid signals',{exact:true})).toBeVisible();
 await expect(connection).toContainText('WAITING FOR VALID M1 SIGNAL');
 await expect(connection).toContainText('XAUUSD · PRICE SYNCED');
 await expect(feed.getByText('Waiting for an approved A+B XAUUSD pair',{exact:false})).toBeVisible();
 const recent=feed.getByRole('region',{name:'Recently validated signals'});
 await expect(recent.getByText('BUY',{exact:true})).toBeVisible();
 await expect(recent.getByRole('button',{name:'Review BUY'})).toHaveCount(0);
});
test('stale quotes block execution and mobile layout remains within the viewport',async({page})=>{await host(page,true);await expect(page.getByRole('button',{name:'Review BUY',exact:true})).toBeDisabled();await expect(page.getByRole('status').filter({hasText:'FEED STALE'})).toBeVisible();await page.setViewportSize({width:375,height:900});await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1)).toBe(true);});

test('fresh MT5 quotes show the live connection and enable order review for the matched account', async({page})=>{
 const data=snapshot(), now=data.live.quote.timestamp_ms;
 await page.clock.setFixedTime(now);
 await host(page,false,()=>({...data,live:{...data.live,snapshot_at_ms:now,
  mt5_feed:{status:'LIVE',last_poll_at_ms:now-100,poll_valid_until_ms:now+2200}}}));
 const connection=page.getByRole('region',{name:'MT5 live connection'});
 await expect(connection.getByText('XAUUSD · LIVE',{exact:true})).toBeVisible();
 await expect(page.getByRole('button',{name:'Review BUY',exact:true})).toBeEnabled();
 await expect(connection.getByText('Order validation is waiting for a fresh MT5 quote.')).toHaveCount(0);
});

test('a quiet live MT5 connection keeps the original quote age and becomes stale when poll evidence expires', async({page})=>{
 const data=snapshot(true), now=data.live.execution.checked_at_ms;
 await page.clock.setFixedTime(now);
 await host(page,true,()=>({...data,live:{...data.live,snapshot_at_ms:now,
  quote:{...data.live.quote,timestamp_ms:now-4878},
  mt5_feed:{status:'WAITING_FOR_TICK',last_poll_at_ms:now-100,poll_valid_until_ms:now+2200}}}));
 const connection=page.getByRole('region',{name:'MT5 live connection'});
 await expect(connection.getByText('XAUUSD · LIVE · WAITING FOR TICK',{exact:true})).toBeVisible();
 await expect(connection.getByText('4,878 ms',{exact:true})).toBeVisible();
 await expect(connection.getByText('Order validation is waiting for a fresh MT5 quote.')).toBeVisible();
 await expect(page.getByRole('button',{name:'Review BUY',exact:true})).toBeDisabled();

 await page.clock.setFixedTime(now+2300);
 await expect(connection.getByText('XAUUSD · FEED STALE',{exact:true})).toBeVisible();
 await expect(connection.getByText('7,178 ms',{exact:true})).toBeVisible();
 await expect(page.getByRole('button',{name:'Review BUY',exact:true})).toBeDisabled();
});

test('new quotes keep updating while full signals stall or fail and prevent review on an old account',async({page})=>{
 const data=snapshot(true), now=data.live.execution.checked_at_ms;
 const older={...data.live,snapshot_at_ms:now-1500};
 const quote={snapshot_at_ms:now,quote:{...data.live.quote,account_id:'new-fixture',bid:2498.25,timestamp_ms:now-800},
  quote_age_ms:800,max_feed_age_ms:3000,max_clock_lead_ms:1000,
  mt5_feed:{status:'LIVE',last_poll_at_ms:now-100,poll_valid_until_ms:now+2200}};
 await page.clock.setFixedTime(now);
 let signalReads=0,quoteReads=0,release:()=>void=()=>{};
 const signalGate=new Promise<void>(resolve=>{release=resolve;});
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  if(path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator',scope:'operator'}});
  if(path.endsWith('/department-c/quote')){
   quoteReads++;
   return route.fulfill({json:quote});
  }
  if(path.endsWith('/department-c/live')){
   if(++signalReads>1)return route.fulfill({status:503,json:{detail:'Isolated signal service failure'}});
   await signalGate;
   return route.fulfill({json:older});
  }
  return route.fulfill({json:path.endsWith('/department-c')?{...data,live:older}:[]});
 });
 await page.routeWebSocket('**/api/v1/department-c/stream',()=>{});
 await page.goto('/');
 try{
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
  const connection=page.getByRole('region',{name:'MT5 live connection'});
  await expect.poll(()=>signalReads).toBe(1);
  await expect(connection.getByText('XAUUSD · LIVE',{exact:true})).toBeVisible();
  await expect(connection.getByText('2,498.25',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Review BUY',exact:true})).toBeDisabled();
  await expect.poll(()=>quoteReads).toBeGreaterThan(1);
  release();

  await expect(connection.getByText('SIGNAL STATUS UNAVAILABLE',{exact:true})).toBeVisible();
  await expect(connection.getByText('XAUUSD · LIVE',{exact:true})).toBeVisible();
  await expect(connection.getByText('800 ms',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Review BUY',exact:true})).toBeDisabled();
 }finally{
  release();
 }
});

test('the existing 12 agents and 18 processors remain available',async({page})=>{await host(page);await page.getByRole('button',{name:'12 agents, 18 processors and mapping settings'}).click();await expect(page.locator('.dc-agents>details')).toHaveCount(12);await expect(page.locator('.dc-subagents>details')).toHaveCount(18);await expect(page.getByText('MODEL NOT TRAINED',{exact:true})).toBeVisible();await expect(page.getByText('Master evidence score',{exact:true})).toHaveCount(0);});
test('order review sends no request until explicit confirmation',async({page})=>{const mutations=await host(page);await page.getByRole('button',{name:'Review BUY',exact:true}).click();await expect(page.getByRole('region',{name:'Review Department C order'})).toBeVisible();expect(mutations).toHaveLength(0);await page.getByLabel('Department C order volume').fill('0.01');await page.getByRole('button',{name:'Confirm BUY submission',exact:true}).click();await expect.poll(()=>mutations.length).toBe(1);expect(mutations[0].path).toBe('/api/v1/department-c/signals/fixture-A/execute');expect(mutations[0].body).toEqual({confirmed:true,volume:.01,target_index:0});});
test('analysis settings mutate only the Department C settings route',async({page})=>{const mutations=await host(page);await page.getByRole('button',{name:'12 agents, 18 processors and mapping settings'}).click();await page.getByRole('button',{name:'Department C settings',exact:true}).click();await page.getByLabel('Commission assumption (price units)',{exact:true}).fill('0');await page.getByLabel('Slippage assumption (price units)',{exact:true}).fill('0.1');await page.getByRole('button',{name:'Save Department C settings',exact:true}).click();await expect.poll(()=>mutations.length).toBe(1);expect(mutations[0].path).toBe('/api/v1/department-c/settings');expect(mutations[0].body.slippage_price).toBe(.1);});

test('broker decimal strings display while absent and invalid values remain unavailable',async({page})=>{
 const decimalSnapshot=()=>{const data:any=snapshot();data.live.symbol_specification.point='0.01';data.live.quote.last='not available';data.live.execution.snapshot={account:{balance:'999.38',equity:'1000.02'},positions:[],orders:[]};return data;};
 await host(page);
 await page.route('**/api/v1/department-c',route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(decimalSnapshot())}));
 await page.route('**/api/v1/department-c/live',route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(decimalSnapshot().live)}));
 await page.routeWebSocket('**/api/v1/department-c/stream',socket=>{const timer=setInterval(()=>socket.send(JSON.stringify({event_type:'department_c.live',payload:decimalSnapshot().live})),250);socket.onClose(()=>clearInterval(timer));});
 await page.reload();
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 await expect(page.locator('.dc-fact').filter({has:page.getByText('Symbol digits / point',{exact:true})}).locator('dd')).toHaveText('2 / 0.01');
 await expect(page.locator('.dc-fact').filter({has:page.getByText('Balance / equity',{exact:true})}).locator('dd')).toHaveText('999.38 / 1,000.02');
 await expect(page.locator('.dc-fact').filter({has:page.getByText('Last traded price',{exact:true})}).locator('dd')).toHaveText('Unavailable');
});

test('final feed shows both directions, broker prices, and confirmed execution separately', async({page})=>{
 const build = () => {
  const data = snapshot();
  const final = {...data.live.signals[0], id:'fixture-C', department:'C', pair_id:'fixture-pair',
   symbol:'XAUUSD', timeframe:'M1', consensus_status:'FINAL_BUY', mt5_status:'EXECUTED',
   confirmed_at_ms:Date.now(), source_lineage:{A:{action:'BUY',source_id:'a'},B:{action:'BUY',source_id:'b'}},
   references:{entry:2500.12,stop:2498.6,targets:[2503.01,2505.1,2506.2],source:'MT5_BROKER_CONSENSUS'}};
  return {...data,live:{...data.live,confirmed_signals:[final],signals:[final],history:[final],
   consensus:{status:'FINAL_BUY',department_a:'BUY',department_b:'BUY'}}};
 };
 await page.route('**/api/**', async route=>{
  const path=new URL(route.request().url()).pathname;
  await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator',scope:'operator'}:
   path.endsWith('/department-c/live')?build().live:path.endsWith('/department-c')?build():[]});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 const feed=page.getByRole('region',{name:'Department C final signal feed'});
 await expect(feed.getByRole('heading',{name:'Department C – Final A+B consensus signals'})).toBeVisible();
 await expect(feed.getByRole('status')).toHaveText('FINAL BUY');
 const row=feed.getByRole('table').first().getByRole('row').nth(1);
 await expect(row.getByRole('cell').nth(1)).toHaveText('BUY');
 await expect(row.getByRole('cell').nth(2)).toHaveText('BUY');
 await expect(row.getByText('2,500.12',{exact:true})).toBeVisible();
 await expect(row.getByText('2,506.2',{exact:true})).toBeVisible();
 await expect(row.getByText('MT5 order levels',{exact:true})).toBeVisible();
 await expect(row.getByText('CONFIRMED',{exact:true})).toBeVisible();
 await expect(row.getByText('EXECUTED',{exact:true})).toBeVisible();
 await expect(feed.getByText(/Department [AB] plan|Evidence Score|E-Score/)).toHaveCount(0);
});

test('both signal views show a current agreement before MT5 validation', async({page})=>{
 const build=()=>{
  const data=snapshot(true), now=Date.now();
  const row={...data.live.signals[0],id:'current-gold-pair',department:'C',pair_id:'gold-pair',
    symbol:'XAUUSD', timeframe:'M1', source_symbol:'XAUUSDT', status:'A_B_CONFIRMED',
    consensus_status:'FINAL_BUY', mt5_status:'NOT_VALIDATED',
    confirmed_at_ms:now, expires_at_ms:now+15000, reasons:['FEED_STALE'],
    source_lineage:{
      A:{action:'BUY',issued_at_ms:now-800,original_entry:2501,original_stop:2498,original_targets:[2504]},
      B:{action:'BUY',issued_at_ms:now-500,original_entry:2502,original_stop:2500,original_targets:[2505,2507]},
    },references:undefined};
  return {...data,live:{...data.live,signals:[],confirmed_signals:[row],history:[row],
    consensus:{status:'FINAL_BUY',department_a:'BUY',department_b:'BUY'}}};
 };
 await page.route('**/api/**', async route=>{
  const path=new URL(route.request().url()).pathname;
  await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator',scope:'operator'}:
   path.endsWith('/department-c/live')?build().live:path.endsWith('/department-c')?build():[]});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 const feed=page.getByRole('region',{name:'Department C final signal feed'});
 await expect(feed.getByText('1 confirmed · 0 MT5 validated')).toBeVisible();
 const current=feed.getByRole('table').first();
 await expect(current.getByText('FINAL BUY',{exact:true})).toBeVisible();
 await expect(current.getByText('CONFIRMED',{exact:true})).toBeVisible();
 await expect(current.getByText('NOT VALIDATED',{exact:false})).toBeVisible();
 await expect(current.getByText('FEED STALE',{exact:true})).toBeVisible();
 await expect(current.getByText('Department B source reference',{exact:true})).toBeVisible();
 await expect(current.getByText('2,502',{exact:true})).toBeVisible();
 await expect(feed.getByRole('button',{name:'Review BUY'})).toHaveCount(0);
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Signals',exact:true}).click();
 await expect(feed.getByRole('status')).toHaveText('FINAL BUY');
 await expect(feed.getByRole('table').getByText('NOT VALIDATED',{exact:false})).toBeVisible();
 await expect(feed.getByRole('table').getByText('Department B source reference',{exact:true})).toBeVisible();
 await expect(feed.getByRole('table').getByText('2,502',{exact:true})).toBeVisible();
});

test('expired confirmations show their saved MT5 preview or one original source plan', async({page})=>{
 const now=Date.now(), quoteStamp=now-130000;
 const archived={
  id:'archived-source',department:'C',pair_id:'pair-source',symbol:'XAUUSD',timeframe:'M1',action:'SELL',
  confirmed_at_ms:now-120000,expires_at_ms:now-110000,selected_source_plan:'A',mt5_status:'NOT_VALIDATED',
  references:{entry:3495,stop:3510,targets:[3490,3485,3480],source:'INHERITED_A_B_LEVELS'},
  source_lineage:{
   A:{action:'SELL',issued_at_ms:now-121000,original_entry:'3495',original_stop:'3510',original_targets:[3490,3485,3480]},
   B:{action:'SELL',issued_at_ms:now-120000,original_entry:3395,original_stop:3410,original_targets:[3390,3385]},
  },
 };
 const quoted={
  ...archived,id:'archived-quote',pair_id:'pair-quote',mt5_status:'EXECUTION_REJECTED',
  mt5_price_preview:{entry:3496,stop:3511,targets:[3491,3486,3481],source:'MT5_BROKER_CONSENSUS',quote_timestamp_ms:quoteStamp},
 };
 const fallback={
  ...archived,id:'archived-incomplete',pair_id:'pair-incomplete',
  source_lineage:{...archived.source_lineage,A:{...archived.source_lineage.A,original_stop:null}},
 };
 const build=()=>{
  const data=snapshot(true);
  return {...data,live:{...data.live,signals:[],confirmed_signals:[],history:[archived,quoted,fallback],
    consensus:{status:'WAITING_FOR_A_B'}}};
 };
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator',scope:'operator'}:
   path.endsWith('/department-c/live')?build().live:path.endsWith('/department-c')?build():[]});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 const history=page.getByRole('region',{name:'Recently confirmed signals'});
 const source=history.getByRole('row').filter({hasText:'Department A source reference'});
 for(const price of ['3,495','3,510','3,490','3,485','3,480']){
  await expect(source.getByText(price,{exact:true})).toBeVisible();
 }
 await expect(source.getByText('Expired',{exact:true})).toBeVisible();
 await expect(source.getByText('3,395',{exact:true})).toHaveCount(0);
 const preview=history.getByRole('row').filter({hasText:'MT5 quote preview'});
 for(const price of ['3,496','3,511','3,491','3,486','3,481']){
  await expect(preview.getByText(price,{exact:true})).toBeVisible();
 }
 await expect(preview.locator('time')).toHaveAttribute('datetime',new Date(quoteStamp).toISOString());
 await expect(preview.getByText('EXECUTION REJECTED',{exact:true})).toBeVisible();
 const originalB=history.getByRole('row').filter({hasText:'Department B source reference'});
 await expect(originalB.getByText('3,395',{exact:true})).toBeVisible();
 await expect(originalB.getByText('Unavailable',{exact:true})).toHaveCount(1);
 await expect(originalB.getByText('3,480',{exact:true})).toHaveCount(0);
 await expect(history.getByRole('button',{name:'Review SELL'})).toHaveCount(0);
});

test('a historical stale pair is collapsed while the current feed reconnects', async({page})=>{
 const build=()=>{
  const data=snapshot(), now=Date.now();
  return {...data,live:{...data.live,snapshot_at_ms:now,signals:[],history:[],
   confirmed_signals:[],consensus:{status:'WAITING_FOR_A_B'},
   price_synchronization:{observed_at_ms:now,fresh:false,reason:'BINANCE_REFERENCE_AGE',binance_age_ms:4300},
   synchronization_monitor:{pairs:[{id:'old-pair',state:'FEED_STALE',expired:true,expiry:now-10000}]}}};
 };
 await page.route('**/api/**', async route=>{
  const path=new URL(route.request().url()).pathname;
  await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator',scope:'operator'}:
   path.endsWith('/department-c/live')?build().live:path.endsWith('/department-c')?build():[]});
 });
 let connections=0;
 await page.routeWebSocket('**/api/v1/department-c/stream',socket=>{
  connections++;
  if(connections===1)socket.close();
  else socket.send(JSON.stringify({event_type:'department_c.live',payload:build().live}));
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 const connection=page.getByRole('region',{name:'MT5 live connection'});
 const feed=page.getByRole('region',{name:'Department C final signal feed'});
 await expect.poll(()=>connections).toBeGreaterThan(1);
 await expect(connection.getByRole('status')).toContainText('XAUUSD · PRICE SYNCED');
 await expect(connection.getByText('The Binance XAUUSDT reference is outside the freshness limit.')).toBeVisible();
 const previous=feed.getByText('Previous A+B pair expired at',{exact:false});
 await expect(previous).toBeVisible();
 await expect(feed.getByText('Last validation result · FEED STALE')).toBeHidden();
 await previous.click();
 await expect(feed.getByText('Last validation result · FEED STALE')).toBeVisible();
});
