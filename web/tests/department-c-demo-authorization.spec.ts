import {test,expect} from '@playwright/test';

test('a demo account only needs identity authorization in Department C execution controls',async({page})=>{
 const writes:{action:string,body:unknown}[]=[];
 const control={state:'CONNECTED_READ_ONLY',authorized:false,auto_enabled:false,verification_fresh:true,
  verification:{operational:true,terminal_permission:true,broker_permission:true,identity:{login:123,server:'FIXTURE_DEMO',mode:'DEMO'}},identity_hash:'FIXTURE_OWNER',
  broker_acceptance:null,commands:[],risk:{risk_percent:'0.25',max_positions:2,lot_cap:'0.10'}};
 const account={id:'demo',nickname:'Isolated test',login:123,server:'FIXTURE_DEMO',mode:'DEMO',broker:'Synthetic only',
  status:'CONNECTED_READ_ONLY',symbols:['XAUUSD'],risk:control.risk,snapshot:{account:{},positions:[],orders:[]},execution:control};
 const live=()=>({status:'PRICE_SYNCED',quote:{account_id:'demo',broker_symbol:'XAUUSD',bid:2500,ask:2500.2,spread:.2,timestamp_ms:Date.now(),quote_valid:true},
  execution:{...control,status:'EXECUTION_READY',checked_at_ms:Date.now()},department_a:[],department_b:[],signals:[],history:[]});
 await page.route('**/api/v1/**',async route=>{
  const url=new URL(route.request().url()),path=url.pathname;let result:any=[];
  if(path.endsWith('/auth/status'))result={authenticated:true,role:'operator',scope:'operator'};
  else if(path.endsWith('/accounts'))result=[account];
  else if(path.endsWith('/department-c/live'))result=live();
  else if(path.endsWith('/department-c'))result={active_account:'demo',settings:{max_feed_age_ms:3000},live:live(),sources:[{id:'demo',name:'Isolated test',broker:'Synthetic only'}]};
  else if(path.endsWith('/accounts/demo/execution'))result=control;
  else if(path.includes('/accounts/demo/execution/')&&route.request().method()==='POST'){
   const action=path.split('/').at(-1)!;
   writes.push({action,body:route.request().postDataJSON()});
   if(action==='authorize')Object.assign(control,{state:'DEMO_EXECUTION_READY',authorized:true});
   if(action==='auto')Object.assign(control,{state:'DEMO_EXECUTION_ACTIVE',auto_enabled:true});
   result=control;
  }
  else if(path.endsWith('/system/health')||path.endsWith('/risk/summary'))result={};
  await route.fulfill({json:result});
 });
 await page.routeWebSocket('**/api/v1/department-c/stream',socket=>{const timer=setInterval(()=>socket.send(JSON.stringify({event_type:'department_c.live',payload:live()})),250);socket.onClose(()=>clearInterval(timer));});
 await page.goto('/');
 const nav=page.getByRole('navigation',{name:'Main navigation'});
 await expect(page.getByRole('heading',{name:'Execution control',exact:true})).toBeVisible();
 await expect(page.getByText('Broker demo acceptance',{exact:true})).toHaveCount(0);
 await nav.getByRole('button',{name:'Live Execution',exact:true}).click();
 const accountCard=page.locator('.account-card').filter({hasText:'Isolated test'});
 await expect(accountCard.getByRole('button',{name:'Authorize demo account'})).toBeVisible();
 await expect(accountCard.getByRole('button',{name:/run .*demo acceptance/i})).toHaveCount(0);
 await nav.getByRole('button',{name:'Department C',exact:true}).click();
 await page.getByRole('button',{name:'Account permissions, risk and order management'}).click();
 const auto=page.getByRole('switch',{name:'Auto trading for Isolated test 123'});
 await expect(auto).toBeDisabled();
 await expect(page.getByRole('button',{name:/run .*demo acceptance/i})).toHaveCount(0);
 await expect(page.getByText('Broker demo acceptance',{exact:true})).toHaveCount(0);
 await page.getByRole('button',{name:'Authorize demo account'}).click();
 const confirm=page.getByRole('button',{name:'Confirm for this account',exact:true});
 await expect(confirm).toBeDisabled();
 await page.getByLabel('Type account number 123 to confirm').fill('123');
 await confirm.click();
 await expect(page.getByText('Authorized for this identity')).toBeVisible();
 await expect(auto).toBeEnabled();
 await expect(auto).toHaveAttribute('aria-checked','false');
 await auto.click();
 await expect(auto).toHaveAttribute('aria-checked','true');
 expect(writes.filter(({action})=>action!=='verify')).toEqual([
   {action:'authorize',body:{confirmed:true,identity_hash:'FIXTURE_OWNER'}},
  {action:'auto',body:{enabled:true}},
 ]);
});
