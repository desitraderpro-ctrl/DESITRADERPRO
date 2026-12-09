import {test,expect} from '@playwright/test';

test('detect current MT5 account and show mapped live chart without credentials',async({page})=>{
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 let attached=false,streaming=true;
 const stamp=Math.floor(Date.now()/1000/60)*60;
 const account={id:'mt5',nickname:'Fixture MT5',broker:'Fixture Broker',login:123,server:'Fixture-Demo',mode:'DEMO',status:'CONNECTED_READ_ONLY',symbols:['GOLD'],snapshot:{account:{currency:'USD'}},risk:{}};
 await page.route('**/api/v1/**',async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname.replace('/api/v1','');let result:any=[];
  if(path==='/auth/status')result={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')result=attached?[account]:[];
  if(path==='/system/health')result={api:'ONLINE',workers:[],native_bridge:'NOT_CONNECTED'};
  if(path==='/risk/summary')result={paused:true};
  if(path==='/system/mt5/running-terminals')result=['C:/Fixture/terminal64.exe'];
  if(path==='/system/mt5/detect'){
   expect(request.postDataJSON()).toEqual({terminal_path:'C:/Fixture/terminal64.exe'});
   result={detection_id:'scan',broker:'Fixture Broker',login:123,server:'Fixture-Demo',currency:'USD',mode:'DEMO'};
  }
  if(path==='/accounts/attach-mt5'){expect(request.postDataJSON()).toEqual({detection_id:'scan'});attached=true;result={account_id:'mt5'};}
  if(path==='/accounts/mt5/symbols')result=[{name:'GOLD',description:'Gold',point:.01}];
  if(path==='/accounts/mt5/market-data')result={connection_status:streaming?'CONNECTED_READ_ONLY':'RECONNECTING',streaming_status:streaming?'STREAMING':'DISCONNECTED',broker:'Fixture Broker',login:123,server:'Fixture-Demo',currency:'USD',last_update_utc:new Date().toISOString(),symbol_mapping:{XAUUSD:{symbol:'GOLD'}}};
  if(path==='/market/quotes'&&attached)result=[{account_id:'mt5',symbol:'GOLD',instrument:'XAUUSD',bid:'100',ask:'100.02',spread:.02,spread_points:2,volume:3,volume_real:null,time_msc:Date.now(),updated_at_utc:new Date().toISOString(),age_ms:0,source:'MT5_PYTHON_COPY_TICKS'}];
  if(path.endsWith('/bars'))result={source:'MT5_BROKER_OHLC',provenance:'ACTUAL',time_basis:'UTC',bars:[{time:stamp-60,open:99,high:101,low:98,close:100,tick_volume:10,real_volume:null,closed:true},{time:stamp,open:100,high:100.02,low:99.99,close:100,tick_volume:3,real_volume:null,closed:false}]};
  await route.fulfill({json:result});
 });
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Brokers & Accounts',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Use logged-in MT5'})).toBeVisible();
 await expect(page.getByLabel('Running MT5 terminal')).toHaveValue('C:/Fixture/terminal64.exe');
 await page.getByRole('button',{name:'Detect logged-in account'}).click();
 await expect(page.getByRole('button',{name:'Connect detected account',exact:true})).toBeVisible();
 await expect(page.getByLabel('Trading password')).toHaveCount(0);
 await page.getByRole('button',{name:'Connect detected account',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Markets',exact:true})).toBeVisible();
 const status=page.getByRole('region',{name:'MT5 live market data status'});
 await expect(status.getByText('STREAMING',{exact:true})).toBeVisible();
 await expect(status.getByText('USD',{exact:true})).toBeVisible();
 await expect(page.getByRole('columnheader',{name:'Spread',exact:true})).toBeVisible();
 await expect(page.getByRole('img',{name:'Live broker candlestick chart with 2 bars'})).toBeVisible();
 streaming=false;
 await expect(status.getByText('DISCONNECTED',{exact:true})).toBeVisible({timeout:5000});
 streaming=true;
 await expect(status.getByText('STREAMING',{exact:true})).toBeVisible({timeout:5000});
 expect(errors).toEqual([]);
});
