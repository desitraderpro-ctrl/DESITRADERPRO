import { test, expect } from '@playwright/test';

test('basket controls isolate accounts, confirm closes, preserve audit and fit mobile', async ({page}, testInfo) => {
 const calls:{aid:string,action:string,body:any}[]=[];
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 const config={strategy:'TREND',sizing:'FIXED',lot:0.01,max_layers:2,max_lots:0.03,risk_percent:0.25,
  min_distance_atr:0.5,max_distance_atr:3,stop_atr:2,target_cash:5,max_loss_cash:10,trailing_activation:3,
  trailing_distance:1,break_even_activation:2,max_duration_seconds:14400,max_spread_points:30,
  equity_lots_per_1000:0.001,reversal_exit:true,volatility_exit:true};
 const accounts=['demo','second'].map(id=>({id,nickname:id==='demo'?'XM demo':'Vantage demo',login:id==='demo'?123:124,
  broker:'Fixture broker',server:'Fixture-DEMO',mode:'DEMO',status:'CONNECTED_READ_ONLY',symbols:['EURUSD'],
  snapshot:{account:{currency:'USD'}},risk:{max_positions:2,max_per_symbol:2,risk_percent:'0.25'}}));
 const data:any={};
 for(const a of accounts)data[a.id]={control:{enabled:false,operational:false,layering_paused:false},
  settings:{symbols:['EURUSD'],strategies:[config],max_open_baskets:2,max_correlated_risk_percent:0.5,
   correlation_groups:[],emergency_policy:'CANCEL_PENDING'},acceptance:{passed:true,fixture_only:true},
  overview:{active:1,closed:0,winning:0,losing:0,win_rate:null,realized:0,floating:2.45},analysis:{},
  baskets:[{id:a.id+'-basket-unique-fixture',symbol:'EURUSD',strategy:'TREND',state:'ACTIVE',payload:{config,
   side:'BUY',layers:2,mae:-1,last_decision:{reasons:[]},position_ids:[11,12],deal_tickets:[101,102],
   metrics:{total_lots:0.02,net_pnl:2.45,weighted_entry:1.1005},positions:[{ticket:11,identifier:11,
    symbol:'EURUSD',type:0,volume:0.01,price_open:1.1,sl:1.099,tp:1.102,profit:2.45,swap:-0.1}]} }]};
 await page.route('**/api/v1/**', async route=>{
  const path=new URL(route.request().url()).pathname.replace('/api/v1','');let result:any=[];
  if(path==='/auth/status')result={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')result=accounts;
  if(path==='/risk/summary')result={paused:false,default_profile:{}};
  if(path==='/system/health')result={api:'ONLINE',workers:[]};
  const match=path.match(/^\/accounts\/([^/]+)\/baskets(?:\/(.*))?$/);
  if(match){const [,aid,action]=match;
   if(action){const body=route.request().postDataJSON();calls.push({aid,action,body});
    if(action==='switch'){data[aid].control.enabled=body.enabled;data[aid].control.operational=body.enabled;}
    if(action.endsWith('/close'))data[aid].baskets[0].state='EXIT_PENDING';
   }result=data[aid];
  }
  await route.fulfill({json:result});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'AI Basket Engine',exact:true}).click();
 await expect(page.getByRole('heading',{name:'AI Basket Engine',level:1})).toBeVisible();
 await expect(page.getByText('demo-basket-unique-fixture',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Start engine',exact:true}).click();
 await expect(page.getByText('RUNNING',{exact:true})).toBeVisible();
 expect(calls[0]).toEqual({aid:'demo',action:'switch',body:{enabled:true}});
 await page.getByLabel('Basket account',{exact:true}).selectOption('second');
 await expect(page.getByText('second-basket-unique-fixture',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Close basket',exact:true}).click();
 await expect(page.getByRole('dialog')).toBeVisible();
 expect(calls.filter(c=>c.action.endsWith('/close'))).toHaveLength(0);
 await page.getByRole('button',{name:'Confirm',exact:true}).click();
 await expect(page.getByText('EXIT PENDING',{exact:true})).toBeVisible();
 expect(calls.find(c=>c.action.endsWith('/close'))).toEqual({aid:'second',action:'second-basket-unique-fixture/close',body:{confirmed:true}});
 await page.getByRole('button',{name:'Inspect positions',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Basket position detail'})).toBeVisible();
 await expect(page.getByText('101, 102',{exact:false})).toBeVisible();
 await page.evaluate(()=>window.scrollTo(0,0));
 await page.screenshot({path:testInfo.outputPath('basket-dashboard.png'),fullPage:false});
 for(const width of [375,768,1024,1440]){
  await page.setViewportSize({width,height:950});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1),`overflow at ${width}`).toBeFalsy();
 }
 await page.emulateMedia({reducedMotion:'reduce'});
 await page.setViewportSize({width:667,height:375});
 expect(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1)).toBeFalsy();
 expect(errors).toEqual([]);
});
