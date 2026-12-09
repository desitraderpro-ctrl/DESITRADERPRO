import { test, expect } from '@playwright/test';

test('remaining acceptance gate explains two-layer risk beside its actions', async ({page})=>{
 const cfg={strategy:'TREND',sizing:'FIXED',lot:0.01,max_layers:2,max_lots:0.02,risk_percent:0.25,
  min_distance_atr:0.5,max_distance_atr:3,stop_atr:2,target_cash:5,max_loss_cash:10,
  trailing_activation:3,trailing_distance:1,break_even_activation:2,max_duration_seconds:14400,
  max_spread_points:1800,equity_lots_per_1000:0.001,reversal_exit:true,volatility_exit:true};
 const account={id:'demo',nickname:'Vantage demo',login:123,mode:'DEMO',symbols:['BTCUSD'],
  snapshot:{account:{currency:'USD'}},risk:{max_per_symbol:2,max_positions:2,risk_percent:0.25}};
 const checks=[{id:'quotes',label:'Fresh quote within account and strategy spread limits',passed:true},
  {id:'strategy_signal',label:'Valid initial strategy signal confirmed',passed:true},
  {id:'test_risk',label:'Two-layer protective stop risk fits the budget',passed:false}];
 const data:any={settings:{symbols:['BTCUSD'],strategies:[cfg],max_open_baskets:2,
  max_correlated_risk_percent:0.5,correlation_groups:[],emergency_policy:'CANCEL_PENDING'},
  control:{enabled:false,operational:false},acceptance:{passed:false},baskets:[],overview:{active:0},
  readiness:{can_start:false,engine_checks:[
   {id:'authorization',label:'Account execution authorized',passed:true},
   {id:'auto',label:'Account Auto Bot ON',passed:true},
   {id:'pause',label:'Global trading resumed',passed:true},
   {id:'basket_acceptance',label:'Two broker-confirmed layers and liquidation verified',passed:false}],
   setups:[{symbol:'BTCUSD',strategy:'TREND',can_test:false,checks,
    quote:{eligible:true,quote_age_ms:100,spread_points:1700,spread_cap_points:1800,
     strategy_spread_cap_points:1800,effective_spread_cap_points:1800,reasons:[]},
    entry_plan:{planned_volume:0.01,two_layer_stop_risk:5.55,basket_risk_budget:2.5,
     two_layer_margin:14,regime:'STRONG_BULLISH'},
   }],test:{state:'CLOSED',layers:0,reasons:[]}}};
 const calls:string[]=[];
 await page.route('**/api/v1/**',async route=>{
  const path=new URL(route.request().url()).pathname.replace('/api/v1','');let result:any=[];
  if(path==='/auth/status')result={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')result=[account];
  if(path==='/risk/summary')result={paused:false,default_profile:{}};
  if(path==='/system/health')result={api:'ONLINE',workers:[]};
  if(path.startsWith('/accounts/demo/baskets')){
   result=data;
   if(route.request().method()==='POST')calls.push(path);
  }
  await route.fulfill({json:result});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'AI Basket Engine',exact:true}).click();
 const status=page.locator('#basket-verification-status');
 await expect(status).toContainText('$5.55 against a $2.50 basket budget');
 await expect(status.getByRole('button',{name:'Run demo verification',exact:true})).toBeDisabled();
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeDisabled();
 await expect(page.getByText('Authorization and Auto Bot must also be ON in Live Execution.',{exact:false})).toHaveCount(0);
 await expect(page.getByText('Previous test ended.',{exact:false})).toBeVisible();
 expect(calls).toHaveLength(0);
 await status.getByRole('button',{name:'Refresh broker checks'}).click();
 expect(calls).toEqual(['/accounts/demo/baskets/preflight']);
 data.readiness.setups[0].entry_plan.two_layer_stop_risk=2;
 checks[2].passed=true;data.readiness.setups[0].can_test=true;
 await expect(status).toContainText('The selected demo setup is eligible');
 await expect(status.getByRole('button',{name:'Run demo verification',exact:true})).toBeEnabled();
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeDisabled();
 for(const width of [375,768,1440]){
  await page.setViewportSize({width,height:1000});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)).toBeFalsy();
 }
});
