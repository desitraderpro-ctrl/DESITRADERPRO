import {test,expect} from '@playwright/test';

test('analytics label estimates, preserve broker isolation and stay usable on mobile',async({page},info)=>{
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 let stale=false;const posts:string[]=[];
 const accounts=['xm','vantage'].map(id=>({id,nickname:id,login:id==='xm'?123:456,server:'QA Demo',mode:'DEMO',status:'CONNECTED_READ_ONLY',symbols:['BTCUSD'],risk:{},snapshot:{account:{currency:'USD'}}}));
 const profile={available:true,volume:{poc:100,vah:102,val:98},tpo:{poc:100,vah:102,val:98},levels:[{price:100,volume:8,tpo:2}],initial_balance:{},hvn:[100],lvn:[]};
 await page.route('**/api/v1/**',async route=>{
  const url=new URL(route.request().url()),path=url.pathname.replace('/api/v1','');let result:any=[];
  if(route.request().method()!=='GET')posts.push(path);
  if(path==='/auth/status')result={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')result=accounts;
  if(path==='/risk/summary')result={paused:true};
  if(path==='/system/health')result={api:'ONLINE',workers:[]};
  const match=path.match(/^\/accounts\/(xm|vantage)\/analytics\/BTCUSD$/);
  if(match){const id=match[1];const at=Date.now()-(stale?10000:0);result={
   account_id:id,symbol:'BTCUSD',status:stale?'STALE':'ESTIMATED',source:'QA_RECORDED_QUOTE_FIXTURE',
   volume_method:'OBSERVED_QUOTE_COUNT_ESTIMATE',last_ms:at,price:id==='xm'?100.5:200.5,
   configuration:{max_age_ms:2000,anchors:[],footprint_seconds:[60,180],execution_veto:false},
   vwap:{status:'ESTIMATED',windows:{session:{available:true,vwap:100,stddev:1,distance:.5,slope_per_minute:.1,bands:{'-3':97,'-2':98,'-1':99,'1':101,'2':102,'3':103}}}},
   profiles:{status:'ESTIMATED',windows:{session:profile}},book:{status:'UNAVAILABLE',reason:'Broker supplies no DOM',bids:[],asks:[]},
   footprint:{status:'UNAVAILABLE',tape_status:'UNAVAILABLE',trade_count:0},micro_filter:{decision:'DATA UNAVAILABLE',confidence:0,reasons:['MISSING_TRADE_DATA']},health:{latency_ms:{tick_ms:{p50:.01,p95:.02,p99:.04}}}};}
  await route.fulfill({json:result});
 });
 await page.routeWebSocket('**/analytics/stream*',socket=>socket.close());
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
 const dashboard=page.getByLabel('Market microstructure analytics');
 await page.getByLabel('Analytics broker source').selectOption('xm');
 await expect(dashboard.getByText('100.5',{exact:true}).first()).toBeVisible();
 for(const title of ['VWAP + Deviation Bands','Liquidity Heatmap + Tape','Footprint + Delta','Market Profile + Volume Profile'])
  await expect(dashboard.getByRole('heading',{name:title,exact:true})).toBeVisible();
 await expect(dashboard.getByText('LIVE',{exact:true})).toHaveCount(0);
 await expect(dashboard.getByText('ESTIMATED',{exact:true}).first()).toBeVisible();
 await expect(dashboard.getByText('Broker supplies no DOM',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Prefer this source',exact:true}).click();
 await page.getByLabel('Analytics broker source').selectOption('vantage');
 await expect(dashboard.getByText('200.5',{exact:true}).first()).toBeVisible();
 await expect(dashboard.getByText('100.5',{exact:true})).toHaveCount(0);
 await page.getByRole('button',{name:'Use preferred BTCUSD source: xm'}).click();
 await expect(page.getByLabel('Analytics broker source')).toHaveValue('xm');
 stale=true;
 await expect(dashboard.getByText('STALE',{exact:true}).first()).toBeVisible({timeout:10000});
 await page.setViewportSize({width:390,height:844});
 await expect(page.getByLabel('Analytics broker source')).toBeVisible();
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
 await page.screenshot({path:info.outputPath('analytics-mobile.png'),fullPage:true});
 expect(errors).toEqual([]);
 expect(posts.filter(p=>p.includes('execution')||p.includes('baskets'))).toEqual([]);
});
