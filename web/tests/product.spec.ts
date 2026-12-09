import { type Page } from '@playwright/test';
import { test, expect } from './support/isolated';
import { randomBytes } from 'node:crypto';

test('operator journey, all screens, risk calculation and responsive UI',async({page})=>{
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto('/');
 await expect(page.getByText('Make this workspace yours.')).toBeVisible();
 await page.getByLabel('Create operator password').fill(randomBytes(24).toString('hex'));
 await page.getByRole('button',{name:'Create private workspace'}).click();
 await expect(page.getByRole('heading',{name:'Command Center',exact:true})).toBeVisible();
 await page.screenshot({path:test.info().outputPath('preview-desktop.png'),fullPage:true});
 await page.getByRole('button',{name:'Add account',exact:true}).click();
 await expect(page.getByRole('dialog')).toBeVisible();
 await expect(page.getByLabel('Exact MT5 server')).toBeVisible();
 await expect(page.getByLabel('Trading password')).toHaveAttribute('type','password');
 await expect(page.getByRole('option',{name:'Live (real money)',exact:true})).toHaveCount(1);
 await page.keyboard.press('Escape');await expect(page.getByRole('dialog')).not.toBeVisible();
 const pages=['Brokers & Accounts','Markets','Institutional AI','Signals','Live Execution','Positions','Profit Exit Monitor','Compounding','Risk Center','Strategy Lab','System Health','Settings & Audit'];
 for(const name of pages){await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name,exact:true}).click();await expect(page.getByRole('heading',{name,exact:true})).toBeVisible();}
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Risk Center',exact:true}).click();
 await page.getByRole('button',{name:'Activate kill switch'}).click();
 await expect(page.locator('.title-actions').getByText('KILL SWITCH ACTIVE',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Reset lock',exact:true}).click();
 await page.getByRole('button',{name:'Confirm',exact:true}).click();
 await expect(page.getByText('AUTO BOT OFF',{exact:true})).toBeVisible();
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Compounding',exact:true}).click();
 const inputs={'Current equity':'10000','Confirmed balance':'10000','Stop distance (price)':'2.5','Broker tick size':'0.01','Tick value / lot':'1','Commission / lot':'5','Slippage allowance / lot':'5','Broker minimum lot':'0.01','Broker maximum lot':'100','Broker lot step':'0.01','Margin / lot':'2000','Free margin':'1000','Remaining symbol lot cap':'1','Remaining account lot cap':'1','Remaining portfolio lot cap':'1'};
 for(const [label,value] of Object.entries(inputs))await page.getByLabel(label,{exact:true}).fill(value);
 await page.getByRole('button',{name:'Calculate capped volume'}).click();
 await expect(page.getByText('0.09',{exact:false}).first()).toBeVisible();
 for(const width of [375,768,1024,1440]){
   await page.setViewportSize({width,height:950});
   if(width<761){await page.getByRole('navigation',{name:'Mobile navigation'}).getByRole('button',{name:'Home',exact:true}).click();}
   else {await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Command Center',exact:true}).click();}
   await expect(page.getByRole('heading',{name:'Command Center',exact:true})).toBeVisible();
   const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1);expect(overflow,`horizontal page overflow at ${width}`).toBeFalsy();
   if(width===375){await expect(page.locator('.alert.success')).toHaveCount(0,{timeout:8000});await page.screenshot({path:test.info().outputPath('preview-android.png'),fullPage:true});}
 }
 await page.emulateMedia({reducedMotion:'reduce'});
 await page.setViewportSize({width:667,height:375});
 await expect(page.getByRole('navigation',{name:'Mobile navigation'})).toBeVisible();
 expect(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1)).toBeFalsy();
 expect(errors).toEqual([]);
});

function testAccount(id:string,symbols:string[]=[]){return {id,nickname:`Broker ${id}`,broker:'Test broker',server:`Demo-${id}`,login:123,mode:'DEMO',status:'CONNECTED_READ_ONLY',symbols,snapshot:{},risk:{}};}

async function mockMarketHost(page:Page,handle:(path:string,method:string,body:any)=>Promise<any>|any){
 await page.route('**/api/v1/**',async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname.replace('/api/v1','');
  const result=await handle(path,request.method(),request.postDataJSON());
  const fallback=path==='/auth/status'?{authenticated:true,role:'operator',scope:'operator'}:path==='/risk/summary'?{paused:true,live_enabled:false}:path==='/system/health'?{api:'ONLINE',native_bridge:'NOT_CONNECTED',workers:[]}:[];
  await route.fulfill({json:result===undefined?fallback:result});
 });
}

test('Department C keeps recorded sources and historical validation available',async({page})=>{
 const now=Date.now();
 const live={status:'FEED_STALE',consensus_required:true,quote:{timestamp_ms:now-60000,quote_valid:true},
  department_a:[{id:'a',action:'BUY',strategy:'Source A',original_entry:3751.58,original_stop:3745.179,
   original_targets:[3760],issued_at_ms:now-65000,status:'LEVEL_CONFLICT_STOP'}],
  department_b:[{id:'b',action:'BUY',strategy:'Source B',original_entry:3751.76,original_stop:3738.46625,
   original_targets:[3760],issued_at_ms:now-64000,status:'LEVEL_CONFLICT_STOP'}],
  signals:[],confirmed_signals:[],consensus:{status:'WAITING_FOR_A_B'},
  synchronization_monitor:{pairs:[{id:'recorded-pair-123',state:'LEVEL_CONFLICT_STOP',
   stop_a:3745.179,stop_b:3738.46625,expired:true,expiry:now-1000}]}};
 await mockMarketHost(page,path=>{
  if(path==='/department-c/live')return live;
  if(path==='/department-c')return {live,settings:{max_feed_age_ms:3000}};
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 await expect(page.getByRole('region',{name:'Department A independent signals'})).toContainText('3,751.58');
 await expect(page.getByRole('region',{name:'Department B independent signals'})).toContainText('3,751.76');
 const final=page.getByRole('region',{name:'Department C final signal feed'});
 await expect(final).toContainText('0 confirmed · 0 MT5 validated');
 await expect(final.getByRole('status')).toHaveText('WAITING FOR A+B');
 await expect(page.getByRole('region',{name:'MT5 live connection'}).getByRole('status')).toContainText('FEED STALE');
 await final.getByText('Previous A+B pair expired at',{exact:false}).click();
 await expect(final.getByText('Last validation result · LEVEL CONFLICT STOP')).toBeVisible();
 await expect(final.getByText('Stop losses',{exact:false})).toBeVisible();
});

test('Signals displays only Department C agreements with the source lineage and basket status',async({page})=>{
 const now=Date.now();
 const approved={id:'final-identifier',pair_id:'pair-identifier',department:'C',symbol:'XAUUSD',action:'SELL',
  validation:'APPROVED',consensus_status:'FINAL_SELL',mt5_status:'EXECUTED',issued_at_ms:now,expires_at_ms:now+90000,
  references:{entry:3500,stop:3510,targets:[3480],source:'MT5_BROKER_CONSENSUS'},
  source_lineage:{A:{action:'SELL',original_entry:3500,original_stop:3510,original_targets:[3480]}},
  mt5_baskets:[{id:'basket',state:'ACTIVE'}]};
 await mockMarketHost(page,path=>{
  if(path==='/department-c/live')return {confirmed_signals:[approved,{...approved,id:'individual',department:'A'}],
   synchronization_monitor:{pairs:[{id:approved.pair_id,arrival_a:now,arrival_b:now+50,
    arrival_difference_ms:50,state:'FINAL_SIGNAL_PUBLISHED'}]}};
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Signals',exact:true}).click();
 const row=page.getByRole('row').filter({hasText:'FINAL SELL'});
 await expect(row).toHaveCount(1);
 await expect(row).toContainText('EXECUTED');
 await expect(row).toContainText('Basket ACTIVE');
 await page.getByText('Source levels',{exact:true}).click();
 await expect(page.getByText('A · 3,500 / 3,510 / 3,480',{exact:true})).toBeVisible();
 await expect(page.getByText('50 ms',{exact:true})).toBeVisible();
});

test('symbol discovery recovers after an empty response and keeps the chosen chart',async({page})=>{
 const account=testAccount('one');let discovered=false,catalogRequests=0;
 await mockMarketHost(page,(path,method,body)=>{
  if(path==='/accounts')return [account];
  if(path==='/accounts/one/symbols'){
   if(method==='POST'){account.symbols=body.symbols;return {symbols:account.symbols};}
   catalogRequests++;return discovered?[{name:'EURUSD',description:'Euro'},{name:'BTCUSD',description:'Bitcoin'}]:[];
  }
  if(path.endsWith('/bars'))return {bars:[],source:'UNAVAILABLE'};
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Markets',exact:true}).click();
 await expect(page.getByText('Waiting for broker symbol discovery',{exact:true})).toBeVisible();
 discovered=true;
 await expect(page.getByRole('button',{name:'EURUSD Euro + Subscribe',exact:true})).toBeVisible({timeout:8000});
 expect(catalogRequests).toBeGreaterThan(1);
 await page.getByRole('button',{name:'EURUSD Euro + Subscribe',exact:true}).click();
 await expect(page.getByLabel('Chart symbol')).toHaveValue('EURUSD');
 await page.getByRole('button',{name:'BTCUSD Bitcoin + Subscribe',exact:true}).click();
 await expect(page.getByLabel('Chart symbol')).toHaveValue('BTCUSD');
 account.symbols.push('GBPUSD');
 await expect(page.getByLabel('Chart symbol').getByRole('option',{name:'GBPUSD'})).toHaveCount(1,{timeout:8000});
 await expect(page.getByLabel('Chart symbol')).toHaveValue('BTCUSD');
});

test('switching broker discards delayed symbol and chart responses',async({page})=>{
 const one=testAccount('one',['EURUSD']),two=testAccount('two',['BTCUSD']);
 let releaseOld:()=>void=()=>{},oldRequested=false;
 const oldResponse=new Promise<void>(resolve=>{releaseOld=resolve;});
 const bar={time:1700000000,open:'10',high:'12',low:'9',close:'11',tick_volume:1};
 await mockMarketHost(page,async path=>{
  if(path==='/accounts')return [one,two];
  if(path==='/accounts/one/symbols'){oldRequested=true;await oldResponse;return [{name:'EURUSD',description:'Old broker'}];}
  if(path==='/accounts/two/symbols')return [{name:'BTCUSD',description:'Current broker'}];
  if(path==='/market/EURUSD/bars'){await oldResponse;return {bars:[bar],source:'ACTUAL',provenance:'OLD BROKER'};}
  if(path==='/market/BTCUSD/bars')return {bars:[bar,{...bar,time:1700000300}],source:'ACTUAL',provenance:'CURRENT BROKER'};
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Markets',exact:true}).click();
 await expect.poll(()=>oldRequested).toBeTruthy();
 await page.getByLabel('Broker account').selectOption('two');
 await expect(page.getByRole('button',{name:'BTCUSD Current broker Selected',exact:true})).toBeVisible();
 await expect(page.getByRole('img',{name:'Broker candlestick chart with 2 closed bars'})).toBeVisible();
 releaseOld();
 await expect(page.getByLabel('Chart symbol')).toHaveValue('BTCUSD');
 await expect(page.getByText('CURRENT BROKER',{exact:true})).toBeVisible();
 await expect(page.getByText('OLD BROKER',{exact:true})).toHaveCount(0);
 await expect(page.getByRole('button',{name:'EURUSD Old broker Selected',exact:true})).toHaveCount(0);
});

test('system health renders readings while the positions request is stalled',async({page})=>{
 const account=testAccount('one');
 let releasePositions:()=>void=()=>{};
 const pendingPositions=new Promise<void>(resolve=>{releasePositions=resolve;});
 await mockMarketHost(page,async path=>{
  if(path==='/accounts')return [account];
  if(path==='/positions'){await pendingPositions;return [];}
  if(path==='/system/health')return {api:'ONLINE',cpu_percent:12,ram_mb:95,
   native_bridge:'BRIDGE_HEALTHY',workers:[{account_id:'one',pid:42,alive:true,status:'CONNECTED_READ_ONLY',native_bridge:'BRIDGE_HEALTHY'}]};
 });
 try{
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'System Health',exact:true}).click();
  await expect(page.getByText('ONLINE',{exact:true})).toBeVisible();
  await expect(page.getByText('1 / 1',{exact:true})).toBeVisible();
  await expect(page.getByRole('heading',{name:'Broker one'})).toBeVisible();
 } finally {releasePositions();}
});

test('system health shows an unavailable report and recovers on retry',async({page})=>{
 let unavailable=true;
 await mockMarketHost(page,path=>path==='/accounts'?[testAccount('one')]:undefined);
 await page.route('**/api/v1/system/health',route=>unavailable
  ? route.fulfill({status:503,json:{detail:'Health service busy'}})
  : route.fulfill({json:{api:'ONLINE',native_bridge:'BRIDGE_HEALTHY',workers:[]}}));
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'System Health',exact:true}).click();
 await expect(page.getByText(/System Health update failed.*Health service busy/)).toBeVisible();
 await expect(page.getByText('— / 1',{exact:true})).toBeVisible();
 await expect(page.getByText('NOT CONNECTED',{exact:true})).toHaveCount(0);
 unavailable=false;
 await page.getByRole('button',{name:'Retry refresh'}).click();
 await expect(page.getByText('ONLINE',{exact:true})).toBeVisible();
 await expect(page.getByRole('button',{name:'Retry refresh'})).toHaveCount(0);
});

test('health shows the failed worker and sends only a read-only reconnect',async({page})=>{
 const account={...testAccount('one'),status:'DEGRADED'};const posts:string[]=[];
 await mockMarketHost(page,(path,method)=>{
  if(method==='POST'){posts.push(path);return {status:'STARTING_TERMINAL'};}
  if(path==='/accounts')return [account];
  if(path==='/system/health')return {api:'ONLINE',native_bridge:'NOT_CONNECTED',workers:[{account_id:'one',pid:42,alive:false,status:'DEGRADED',native_bridge:'NOT_CONNECTED',heartbeat_age_s:null,last_error:{code:'MT5_AUTHENTICATION_FAILED',retcode:-6,hint:'Check the exact broker server.'}}]};
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'System Health',exact:true}).click();
 await expect(page.getByRole('alert')).toContainText('MT5_AUTHENTICATION_FAILED');
 await expect(page.getByRole('alert')).toContainText('Check the exact broker server.');
 await expect(page.getByText('Not received',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Reconnect read-only',exact:true}).click();
 expect(posts).toEqual(['/accounts/one/connect']);
 await expect(page.getByText('AUTO BOT OFF',{exact:true})).toBeVisible();
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Brokers & Accounts',exact:true}).click();
 await expect(page.getByText('MT5 rejected the login (error −6).',{exact:false})).toBeVisible();
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Live Execution',exact:true}).click();
 await expect(page.getByText('MT5 rejected the login (error −6).',{exact:false})).toBeVisible();
});
 


test('delete account removes only the confirmed MT5 account from the fleet',async({page})=>{
 const saved={...testAccount('saved'),status:'DISCONNECTED'};
 const connected=testAccount('connected');
 const deletions:string[]=[];
 await mockMarketHost(page,(path,method)=>{
  if(path==='/accounts')return [saved,connected];
  if(method==='DELETE'){
   deletions.push(path);
   saved.status='CREDENTIALS_REVOKED';
   return {revoked:true};
  }
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Brokers & Accounts',exact:true}).click();
 const activeCard=page.locator('.account-card').filter({hasText:'Broker connected'});
 const savedCard=page.locator('.account-card').filter({hasText:'Broker saved'});
 await expect(activeCard.getByRole('button',{name:'Delete account'})).toBeDisabled();
 await savedCard.getByRole('button',{name:'Delete account'}).click();
 const dialog=page.getByRole('dialog');
 await expect(dialog).toContainText('Delete Broker saved from the EA?');
 await dialog.getByRole('button',{name:'Cancel',exact:true}).click();
 expect(deletions).toEqual([]);
 await savedCard.getByRole('button',{name:'Delete account'}).click();
 await dialog.getByRole('button',{name:'Delete account',exact:true}).click();
 await expect(savedCard).toHaveCount(0);
 await expect(activeCard).toBeVisible();
 expect(deletions).toEqual(['/accounts/saved/credentials']);
});

test('broker password update stays private and reconnects data',async({page})=>{
 const account={...testAccount('one'),status:'DISCONNECTED'};
 const commands:{path:string,method:string,body:any}[]=[];
 await mockMarketHost(page,(path,method,body)=>{
  if(path==='/accounts')return [account];
  if(method==='PUT'||method==='POST'){commands.push({path,method,body});return {updated:true,status:'STARTING_TERMINAL'};}
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Brokers & Accounts',exact:true}).click();
 await page.getByRole('button',{name:'Update broker password',exact:true}).click();
 await expect(page.getByLabel('New broker password')).toHaveAttribute('type','password');
 await page.getByLabel('New broker password').fill('SYNTHETIC-TEST-SECRET');
 await page.getByRole('button',{name:'Save & reconnect data',exact:true}).click();
 await expect(page.getByRole('dialog')).toHaveCount(0);
 expect(commands.map(({path,method})=>({path,method}))).toEqual([
  {path:'/accounts/one/credentials',method:'PUT'},
  {path:'/accounts/one/connect',method:'POST'}
 ]);
 expect(commands[0].body.password).toBe('SYNTHETIC-TEST-SECRET');
 await expect(page.getByText('SYNTHETIC-TEST-SECRET',{exact:true})).toHaveCount(0);
});
