import {test,expect,type Page} from '@playwright/test';

const control=()=>({state:'VERIFICATION_EXPIRED',authorized:false,auto_enabled:false,verification_fresh:false,
 verification:{operational:true,errors:[],terminal_permission:true,broker_permission:true,identity:{login:123,server:'FIXTURE_DEMO',mode:'DEMO'}},
 identity_hash:'FIXTURE_IDENTITY',broker_acceptance:{id:'OLD_ISOLATED_TEST'},commands:[],risk:{risk_percent:'0.25',max_positions:2,lot_cap:'0.10'}});

async function host(page:Page,status:any,onVerify:()=>void=()=>{},failRefresh=false){
 const mutations:any[]=[];let verificationRequested=false;
 const account={id:'demo',nickname:'Isolated account',login:123,server:'FIXTURE_DEMO',mode:'DEMO',broker:'Synthetic only',
  status:'CONNECTED_READ_ONLY',symbols:['XAUUSD','EURUSD'],risk:status.risk,snapshot:{account:{},positions:[],orders:[]},execution:status};
 const live=()=>({status:'PRICE_SYNCED',quote:{account_id:'demo',broker_symbol:'XAUUSD',bid:2500,ask:2500.2,spread:.2,timestamp_ms:Date.now(),quote_valid:true},
  execution:{...status,status:'EXECUTION_BLOCKED',checked_at_ms:Date.now()},department_a:[],department_b:[],signals:[],history:[]});
 await page.route('**/api/v1/**',async route=>{
  const path=new URL(route.request().url()).pathname;let body:any=[];
  if(route.request().method()==='POST')mutations.push({path,body:route.request().postDataJSON()});
  if(path.endsWith('/auth/status'))body={authenticated:true,role:'operator',scope:'operator'};
  else if(path.endsWith('/accounts'))body=[account];
  else if(path.endsWith('/department-c/live'))body=live();
  else if(path.endsWith('/department-c')){
   if(failRefresh&&verificationRequested){await route.fulfill({status:503,json:{detail:'ISOLATED_REFRESH_FAILURE'}});return;}
   body={active_account:'demo',settings:{max_feed_age_ms:3000},live:live(),sources:[{id:'demo',name:'Isolated account',broker:'Synthetic only'}]};
  }else if(path.endsWith('/accounts/demo/execution'))body=status;
  else if(path.endsWith('/execution/verify')){verificationRequested=true;onVerify();body={verification_requested:true};}
  else if(path.endsWith('/execution/authorize')){status.authorized=true;body={...status,state:'DEMO_EXECUTION_READY'};}
  else if(path.endsWith('/execution/auto')){status.auto_enabled=route.request().postDataJSON().enabled;body=status;}
  else if(path.endsWith('/system/health')||path.endsWith('/risk/summary'))body={};
  await route.fulfill({json:body});
 });
 await page.routeWebSocket('**/api/v1/department-c/stream',socket=>{const timer=setInterval(()=>socket.send(JSON.stringify({event_type:'department_c.live',payload:live()})),250);socket.onClose(()=>clearInterval(timer));});
 await page.goto('/');await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Department C',exact:true}).click();
 await page.getByRole('button',{name:'Account permissions, risk and order management'}).click();
 return mutations;
}

test('expired account verification is refreshed before owner authorization',async({page})=>{
 const status=control();let verifies=0;
 const mutations=await host(page,status,()=>{verifies++;status.verification_fresh=true;});
 await page.getByRole('button',{name:'Authorize demo account',exact:true}).click();
 await page.getByLabel('Type account number 123 to confirm').fill('123');
 await expect(page.getByRole('button',{name:'Confirm for this account',exact:true})).toBeEnabled();
 expect(mutations.filter(m=>m.path.endsWith('/authorize'))).toHaveLength(0);
 await page.getByRole('button',{name:'Confirm for this account',exact:true}).click();
 await expect.poll(()=>mutations.filter(m=>m.path.endsWith('/authorize')).length).toBe(1);
 expect(verifies).toBe(1);
 expect(mutations.find(m=>m.path.endsWith('/authorize')).body.identity_hash).toBe('FIXTURE_IDENTITY');
});

test('a successful verification request remains acknowledged when dashboard refresh fails',async({page})=>{
 const status=control();await host(page,status,()=>{},true);
 await page.getByRole('button',{name:'Verify execution',exact:true}).click();
 await expect(page.getByText('Broker verification requested. Monitoring refresh is delayed.',{exact:true})).toBeVisible();
 await expect(page.getByRole('alert').filter({hasText:'ISOLATED_REFRESH_FAILURE'})).toHaveCount(0);
});

test('cancelling a pending verification prevents account authorization',async({page})=>{
 const mutations=await host(page,control());
 await page.getByRole('button',{name:'Authorize demo account',exact:true}).click();
 await page.getByLabel('Type account number 123 to confirm').fill('123');
 await page.getByRole('button',{name:'Confirm for this account',exact:true}).click();
 await expect(page.getByText('Checking current broker identity and trading permissions…',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Cancel',exact:true}).click();
 await expect(page.getByRole('region',{name:'Confirm selected account action'})).toHaveCount(0);
 await page.waitForTimeout(500);
 expect(mutations.filter(m=>m.path.endsWith('/authorize'))).toHaveLength(0);
});

test('a response-body timeout is reported as a timeout instead of malformed JSON',async({page})=>{
 await page.addInitScript(()=>{
  const originalTimer=window.setTimeout.bind(window);
  window.setTimeout=((handler:any,ms?:number,...args:any[])=>originalTimer(handler,ms===15000?300:ms,...args)) as typeof window.setTimeout;
  const originalFetch=window.fetch.bind(window);
  window.fetch=async(input,init)=>{
   const url=new URL(String(input),window.location.href);
   if(url.pathname.endsWith('/accounts/demo/execution')&&url.searchParams.get('summary')==='true'&&(!init?.method||init.method==='GET')){
    const response=new Response('{}',{status:200});
    Object.defineProperty(response,'json',{value:()=>new Promise((_resolve,reject)=>init?.signal?.addEventListener('abort',()=>reject(new DOMException('Timed out','AbortError')),{once:true}))});
    return response;
   }
   return originalFetch(input,init);
  };
 });
 await host(page,control());
 await expect(page.getByText('The Windows host request timed out after 15 seconds. Check System Health and retry.',{exact:true})).toBeVisible();
 await expect(page.getByText(/returned a non-JSON response/)).toHaveCount(0);
});

test('a timed-out Auto Bot response reads back committed state without resubmitting',async({page})=>{
 await page.addInitScript(()=>{
  const timer=window.setTimeout.bind(window);
  window.setTimeout=((handler:any,ms?:number,...args:any[])=>timer(handler,ms===15000?450:ms,...args)) as typeof window.setTimeout;
  const fetchOnce=window.fetch.bind(window);
  window.fetch=async(input,init)=>{
   const response=await fetchOnce(input,init);
   if(new URL(String(input),location.href).pathname.endsWith('/execution/auto')){
    Object.defineProperty(response,'json',{value:()=>new Promise((_resolve,reject)=>{
     init?.signal?.addEventListener('abort',()=>reject(new DOMException('Timed out','AbortError')),{once:true});
    })});
   }
   return response;
  };
 });
 const mutations=await host(page,{...control(),authorized:true,verification_fresh:true,state:'DEMO_EXECUTION_READY'});
 const toggle=page.getByRole('switch',{name:'Auto trading for Isolated account 123'});
 await toggle.click();
 await expect(page.getByText('Auto trading ON for this account.',{exact:true})).toBeVisible();
 await expect(toggle).toHaveAttribute('aria-checked','true');
 expect(mutations.filter(m=>m.path.endsWith('/execution/auto'))).toHaveLength(1);
});

test('authorization waits for a new MT5 check then names the terminal permission to fix',async({page})=>{
 const status={...control(),state:'CONNECTED_READ_ONLY',verification_fresh:true};
 const verification=Object.assign(status.verification,{checked_epoch:Date.now()/1000});
 const mutations=await host(page,status);
 await page.getByRole('button',{name:'Authorize demo account',exact:true}).click();
 await page.getByLabel('Type account number 123 to confirm').fill('123');
 await page.getByRole('button',{name:'Confirm for this account',exact:true}).click();
 await expect(page.getByText('Checking current broker identity and trading permissions…',{exact:true})).toBeVisible();
 await expect.poll(()=>mutations.filter(m=>m.path.endsWith('/verify')).length).toBe(1);
 expect(mutations.filter(m=>m.path.endsWith('/authorize'))).toHaveLength(0);
 Object.assign(verification,{checked_epoch:verification.checked_epoch+1,operational:false,
   errors:['MT5_ALGO_TRADING_DISABLED'],terminal_permission:false});
 status.state='EXECUTION_DISABLED';
 await expect(page.getByRole('alert').filter({hasText:'Turn on Algo Trading in the MT5 terminal for Isolated account'})).toBeVisible();
 await expect(page.getByText('Checking current broker identity and trading permissions…',{exact:true})).toHaveCount(0);
 expect(mutations.filter(m=>m.path.endsWith('/authorize'))).toHaveLength(0);
});

test('an expired permission result remains visible without authorizing the account',async({page})=>{
 const status=control();
 Object.assign(status.verification,{operational:false,errors:['MT5_ALGO_TRADING_DISABLED'],checked_epoch:Date.now()/1000-20});
 const mutations=await host(page,status);
 await expect(page.getByText(/Last MT5 permission check.*Turn on Algo Trading/)).toBeVisible();
 expect(mutations.filter(m=>m.path.endsWith('/authorize'))).toHaveLength(0);
});

