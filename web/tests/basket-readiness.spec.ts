import { test, expect } from '@playwright/test';

test('pending acceptance shows actionable broker checks and blocks premature start', async ({page}, testInfo) => {
 const calls:string[]=[];
 const account={id:'demo',nickname:'XM demo',login:123,server:'Fixture-DEMO',mode:'DEMO',
  status:'CONNECTED_READ_ONLY',symbols:['EURUSD'],snapshot:{account:{currency:'USD'}},
  risk:{max_positions:2,max_per_symbol:1,risk_percent:'0.25'}};
 const data={control:{enabled:false,operational:false,layering_paused:false},acceptance:{passed:false},
  settings:{symbols:['EURUSD'],strategies:[{strategy:'TREND',sizing:'FIXED',lot:0.01,max_layers:2,max_lots:0.02,
   risk_percent:0.25,min_distance_atr:0.5,max_distance_atr:3,stop_atr:2,target_cash:5,max_loss_cash:10,
   trailing_activation:3,trailing_distance:1,break_even_activation:2,max_duration_seconds:14400,
   max_spread_points:30,equity_lots_per_1000:0.001,reversal_exit:true,volatility_exit:true}],
   max_open_baskets:2,max_correlated_risk_percent:0.5,correlation_groups:[],emergency_policy:'CANCEL_PENDING'},
  baskets:[],overview:{active:0,closed:0,winning:0,losing:0,win_rate:null,realized:0,floating:0},analysis:{},
  readiness:{can_test:false,checks:[{id:'bridge',label:'Fresh broker identity and trading permissions',passed:true},
   {id:'positions',label:'Account permits two positions per symbol',passed:false},
   {id:'quotes',label:'Fresh quote within spread limit',passed:false}],
   broker_preflight:{symbols:{EURUSD:{eligible:false,quote_age_ms:20000000,spread_points:16,
    spread_cap_points:30,reasons:['STALE_QUOTE']}}}}};
 await page.route('**/api/v1/**',async route=>{
  const path=new URL(route.request().url()).pathname.replace('/api/v1','');let result:any=[];
  if(path==='/auth/status')result={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')result=[account];
  if(path==='/risk/summary')result={paused:false,default_profile:{}};
  if(path==='/system/health')result={api:'ONLINE',workers:[]};
  if(path.startsWith('/accounts/demo/baskets')){result=data;if(route.request().method()==='POST')calls.push(path);}
  await route.fulfill({json:result});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'AI Basket Engine',exact:true}).click();
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeDisabled();
 await expect(page.getByRole('heading',{name:'Complete demo verification first'})).toBeVisible();
 await expect(page.getByText('Account permits two positions per symbol')).toBeVisible();
 await expect(page.getByText('The broker quote is stale.',{exact:false})).toBeVisible();
 await expect(page.getByText('BASKET_DEMO_ACCEPTANCE_REQUIRED',{exact:true})).toHaveCount(0);
 await page.getByRole('button',{name:'Refresh broker checks'}).click();
 expect(calls).toEqual(['/accounts/demo/baskets/preflight']);
 await page.getByRole('button',{name:'Review demo test setup'}).click();
 await expect(page.locator('#basket-demo-setup')).toBeFocused();
 await expect(page.getByRole('button',{name:'Run demo basket test'})).toBeDisabled();
 for(const width of [375,768,1440]){
  await page.setViewportSize({width,height:950});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)).toBeFalsy();
 }
 await page.evaluate(()=>window.scrollTo(0,0));
 await page.screenshot({path:testInfo.outputPath('basket-readiness.png'),fullPage:true});
});
