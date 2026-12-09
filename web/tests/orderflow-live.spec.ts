import {test,expect} from './support/isolated';
import fs from 'node:fs';
const source='exchange:binance:spot';
const params='?source_id='+encodeURIComponent(source);
test.use({ liveExchange: true });
test.skip(process.env.DTP_LIVE_FEED_TESTS !== '1', 'Requires public exchange connectivity; run explicitly with DTP_LIVE_FEED_TESTS=1.');

test('eight integrated modules receive real Binance data and support chart controls',async({page},testInfo)=>{
 const request=page.request;
 const failures:string[]=[];
 page.on('pageerror',e=>failures.push(e.message));
 const auth=await request.get('/api/v1/auth/status');
 const status=await auth.json();
 const password='OrderflowAcceptanceOnly-2026-Local-QA';
 if(!status.authenticated){
  await request.post(status.setup_required?'/api/v1/auth/setup':'/api/v1/auth/login',{data:{password}});
 }
 // Playwright context shares this QA request cookie; no production account involved.
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Order Flow',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Advanced Footprint',exact:true})).toBeVisible();
 const titles=['Advanced Footprint','Bid × Ask Footprint','Volume Profile','Cumulative Delta','DOM Ladder','Liquidity Heatmap','Order Book Imbalance','Absorption & Exhaustion'];
 for(const title of titles)await expect(page.getByRole('heading',{name:title,exact:true})).toHaveCount(1);
 await expect(page.locator('canvas.of-ladder-canvas')).toHaveCount(5,{timeout:45000});
 await expect(page.locator('.of-time-chart')).toHaveCount(3);
 let before:any;
 await expect.poll(async()=>{before=await (await request.get('/api/orderflow/workspace/BTCUSDT'+params)).json();return before.dom.status;},{timeout:20000}).toBe('LIVE');
 expect(before.dom.status).toBe('LIVE');
 expect(before.footprint.bars.length).toBeGreaterThan(0);
 expect(before.cvd.value).not.toBeNull();
 expect(before.footprint.genuine_trade_side_volume).toBeTruthy();
 await expect.poll(async()=>{const value=await (await request.get('/api/orderflow/workspace/BTCUSDT'+params)).json();return value.footprint.trade_count;},{timeout:25000}).toBeGreaterThan(before.footprint.trade_count);
 for(const label of ['Advanced Footprint','Bid Ask Footprint','Volume Profile','Cumulative Delta','DOM Ladder','Liquidity Heatmap','Order Book Imbalance','Absorption Exhaustion']){
  const button=page.getByRole('button',{name:'Zoom in '+label,exact:true});await button.scrollIntoViewIfNeeded();await button.click();
 }
 const canvas=page.getByRole('img',{name:'Advanced Footprint',exact:true});await canvas.scrollIntoViewIfNeeded();await canvas.focus();await canvas.press('ArrowLeft');await canvas.press('ArrowDown');await canvas.hover({position:{x:160,y:100}});
 await page.getByLabel('Candle timeframe').selectOption('180');
 await expect.poll(async()=>{const value=await (await request.get('/api/orderflow/workspace/BTCUSDT'+params+'&seconds=180')).json();return value.timeframe_seconds;}).toBe(180);
 await page.getByLabel('Depth per side').selectOption('50');
 await page.getByLabel('Profile session').selectOption('weekly');
 await page.getByRole('button',{name:'Pause view',exact:true}).click();await expect(page.getByText('VIEW PAUSED',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Resume view',exact:true}).click();
 await page.getByRole('tab',{name:'Data Sources',exact:true}).click();await expect(page.getByText('Independent feed status',{exact:true})).toBeVisible();
 await page.getByRole('tab',{name:'BTCUSD / BTCUSDT',exact:true}).click();
 await expect(page.locator('canvas.of-ladder-canvas')).toHaveCount(5,{timeout:15000});
 await expect(page.locator('.of-provenance')).toContainText('EXCHANGE_TRADE');
 await page.screenshot({path:testInfo.outputPath('ORDERFLOW-LIVE-WORKSPACE.png'),fullPage:true});
 const after=await (await request.get('/api/orderflow/workspace/BTCUSDT'+params)).json();
 expect(failures).toEqual([]);
 fs.writeFileSync(testInfo.outputPath('ORDERFLOW-BROWSER-ACCEPTANCE.json'),JSON.stringify({charts:titles,browser_errors:failures,before_trade_count:before.footprint.trade_count,after_trade_count:after.footprint.trade_count,source_id:source,actual_data_only:true,controls:'Zoom, keyboard scroll, crosshair, timeframe, depth, weekly profile, pause/resume and source health tested',automatic_execution:after.automatic_execution},null,2));
});

test('mobile order flow layout fits the viewport',async({page})=>{
 const request=page.request;
 const status=await(await request.get('/api/v1/auth/status')).json();
 await request.post(status.setup_required?'/api/v1/auth/setup':'/api/v1/auth/login',{data:{password:'OrderflowAcceptanceOnly-2026-Local-QA'}});
 await page.setViewportSize({width:390,height:844});await page.goto('/');
 await page.getByRole('button',{name:'Open navigation',exact:true}).click();
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Order Flow',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Advanced Footprint',exact:true})).toBeVisible();
 await expect(page.locator('canvas.of-ladder-canvas')).toHaveCount(5,{timeout:15000});
 const widths=await page.evaluate(()=>({scroll:document.documentElement.scrollWidth,width:innerWidth}));
 expect(widths.scroll).toBeLessThanOrEqual(widths.width+2);
 await page.screenshot({path:testInfo.outputPath('ORDERFLOW-MOBILE-WORKSPACE.png'),fullPage:true});
});
