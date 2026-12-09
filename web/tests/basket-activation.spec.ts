import { test, expect } from '@playwright/test';

test('selected strategy spread and execution switches block activation until broker verification completes',async({page},testInfo)=>{
 const cfg={strategy:'TREND',sizing:'FIXED',lot:0.01,max_layers:2,max_lots:0.02,risk_percent:0.25,
  min_distance_atr:0.5,max_distance_atr:3,stop_atr:2,target_cash:5,max_loss_cash:10,trailing_activation:3,
  trailing_distance:1,break_even_activation:2,max_duration_seconds:14400,max_spread_points:30,
  equity_lots_per_1000:0.001,reversal_exit:true,volatility_exit:true};
 const account={id:'demo',nickname:'Vantage demo',login:123,mode:'DEMO',server:'Fixture-DEMO',
  symbols:['BTCUSD','EURUSD'],snapshot:{account:{currency:'USD'}},risk:{max_per_symbol:2,max_positions:2,risk_percent:0.25}};
 const setups=['BTCUSD','EURUSD'].map(symbol=>({symbol,strategy:'TREND',can_test:symbol==='EURUSD',
  checks:[{id:'quotes',label:'Fresh quote within account and strategy spread limits',passed:symbol==='EURUSD'}],
  quote:{eligible:symbol==='EURUSD',quote_age_ms:100,spread_points:symbol==='BTCUSD'?1697:15,
   spread_cap_points:2000,strategy_spread_cap_points:30,effective_spread_cap_points:30,
   reasons:symbol==='BTCUSD'?['BASKET_SPREAD_LIMIT']:[]}}));
 const engineChecks=[{id:'basket_acceptance',label:'Two broker-confirmed layers and liquidation verified',passed:false},
  {id:'auto',label:'Account Auto Bot ON',passed:false},{id:'pause',label:'Global trading resumed',passed:false}];
 const data:any={settings:{symbols:account.symbols,strategies:[cfg],max_open_baskets:2,max_correlated_risk_percent:0.5,
  correlation_groups:[],emergency_policy:'CANCEL_PENDING'},control:{enabled:false,operational:false},
  acceptance:{passed:false},baskets:[],overview:{active:0},readiness:{can_start:false,setups,engine_checks:engineChecks,test:null}};
 const calls:{path:string,body:any}[]=[];
 await page.route('**/api/v1/**',async route=>{
  const path=new URL(route.request().url()).pathname.replace('/api/v1','');let result:any=[];
  if(path==='/auth/status')result={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')result=[account];
  if(path==='/risk/summary')result={paused:true,default_profile:{}};
  if(path==='/system/health')result={api:'ONLINE',workers:[]};
  if(path.startsWith('/accounts/demo/baskets')){
   if(route.request().method()==='POST'){
    const body=route.request().postDataJSON();calls.push({path,body});
    if(path.endsWith('/demo-test'))data.readiness.test={basket_id:'test-fixture',state:'ANALYZING',layers:0,reasons:['NO_TRADE']};
    if(path.endsWith('/switch'))data.control={enabled:body.enabled,operational:body.enabled};
   }result=data;
  }
  await route.fulfill({json:result});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'AI Basket Engine',exact:true}).click();
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeDisabled();
 await expect(page.getByRole('button',{name:'Run demo verification',exact:true})).toBeDisabled();
 await expect(page.getByText('The broker spread exceeds this strategy’s limit.',{exact:false})).toBeVisible();
 await expect(page.getByText('Account Auto Bot ON',{exact:true})).toBeVisible();
 await expect(page.getByText('Global trading resumed',{exact:true})).toBeVisible();
 await page.getByLabel('Verification symbol',{exact:true}).selectOption('EURUSD');
 await expect(page.getByRole('button',{name:'Run demo verification',exact:true})).toBeEnabled();
 await page.getByRole('button',{name:'Run demo verification',exact:true}).click();
 await expect(page.getByRole('dialog')).toContainText('EURUSD / TREND');
 expect(calls).toHaveLength(0);
 await page.getByRole('button',{name:'Confirm',exact:true}).click();
 await expect(page.getByText('Demo verification: ANALYZING')).toBeVisible();
 expect(calls[0].body).toMatchObject({confirmed:true,symbol:'EURUSD',strategy:'TREND'});
 await expect(page.getByRole('button',{name:'Run demo verification',exact:true})).toBeDisabled();
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeDisabled();
 data.acceptance.passed=true;data.readiness.test.state='CLOSED';engineChecks[0].passed=true;
 await page.waitForTimeout(2300);
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeDisabled();
 engineChecks[1].passed=true;engineChecks[2].passed=true;data.readiness.can_start=true;
 await expect(page.getByRole('button',{name:'Start engine',exact:true})).toBeEnabled();
 await page.getByRole('button',{name:'Start engine',exact:true}).click();
 await expect(page.getByText('RUNNING',{exact:true})).toBeVisible();
 expect(calls[1]).toEqual({path:'/accounts/demo/baskets/switch',body:{enabled:true}});
 for(const width of [375,768,1440]){await page.setViewportSize({width,height:1000});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)).toBeFalsy();}
 await page.screenshot({path:testInfo.outputPath('basket-activation.png'),fullPage:true});
});
