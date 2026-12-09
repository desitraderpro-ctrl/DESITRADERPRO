import {test,expect} from './support/isolated';

async function mock(page:any, expired=false, profile=false) {
  await page.route('**/api/v1/**',async(route:any)=>{
    const path=new URL(route.request().url()).pathname;
    const signal={symbol:'BTCUSD',source_symbol:'BTCUSDT',action:'BUY',ready:true,expires_at_ms:expired?1:Date.now()+5000,
      price:100,score:30,reasons:['Executed flow: 70'],quality:{trade_count:60,observed_seconds:35,trade_age_ms:0,book_age_ms:10},
      groups:[{name:'Executed flow',weight:.5,score:70}],features:{rolling_cvd:{delta:30,seconds:180,complete_window:false},
        session_cvd:{delta:30,complete:false,covered_from_ms:Date.now()},footprint:{rows:[{price:100,buy:10,sell:1,delta:9,buy_imbalance:true}],row_size:1,total_rows:1},
        ...(profile?{volume_profile:{available:true,poc:101,vah:103.5,val:99.5,hvn:101,lvn:103,rows:2,total_volume:67,
          period:'1D',classification:'terminal_candle_distribution_estimate',bins:[{price:101,volume:40},{price:103,volume:2}]},
          profile_levels:{poc:101,vah:103.5,val:99.5,hvn:101,lvn:103},dom:{ready:true,bids:[],asks:[]}}:{})}};
    await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator'}:path.endsWith('/risk/summary')?{paused:true}:
      path.endsWith('/institutional/newshunter')?{status:'running',config:{signalThreshold:20,confirmationMs:1000,cooldownMs:10000,rollingSeconds:180,warmupSeconds:30,imbalanceRatio:2.5,stackedLevels:3},snapshot:{generated_at_ms:Date.now(),symbols:{BTCUSD:signal,XAUUSD:{...signal,symbol:'XAUUSD',source_symbol:'XAUUSDT',action:'WAIT'}}},history:[]} : []});
  });
  await page.goto('/');
  await expect(page.getByRole('navigation',{name:'Main navigation'})).toBeAttached();
  const menu=page.getByRole('button',{name:'Open navigation'});
  if(await menu.isVisible()) await menu.click();
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
}
test('News Hunter default workspace exposes all 13 analyses, partial coverage and footprint',async({page})=>{
  const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));await mock(page);
  await expect(page.getByRole('heading',{name:'News Hunter FX',exact:true})).toBeVisible();
  await expect(page.locator('.nh-features > .nh-feature')).toHaveCount(13);
  await expect(page.getByRole('heading',{name:'BTCUSD · 13 automated analyses'})).toBeVisible();
  await page.getByText('Advanced Footprint Analysis',{exact:true}).click();
  await expect(page.getByRole('columnheader',{name:'Bid sells'})).toBeVisible();
  await expect(page.getByText('Session coverage',{exact:true})).toBeVisible();
  await expect(page.getByText('Aggregated L2 updates cannot confirm',{exact:false})).toBeVisible();
  await expect(page.getByRole('link',{name:'Export data'})).toHaveAttribute('href','/api/v1/institutional/newshunter/export');
  await page.getByRole('button',{name:'Signal history',exact:true}).click();
  await expect(page.getByText('No confirmed signals recorded yet.',{exact:false})).toBeVisible();
  await page.getByRole('group',{name:'News Hunter FX views'}).getByRole('button',{name:'Settings',exact:true}).click();
  await expect(page.getByLabel('Directional threshold')).toHaveValue('20');
  expect(errors).toEqual([]);
});
test('expired BUY is displayed as WAIT across both card and analysis',async({page})=>{
  await mock(page,true);await expect(page.locator('.nh-action.buy')).toHaveCount(0);
  await expect(page.getByText('These observations are stale or still warming up.',{exact:false})).toBeVisible();
});
test('mobile workspace wraps controls and preserves access to all analyses',async({page})=>{
  await page.setViewportSize({width:390,height:844});await mock(page);
  await expect(page.locator('.nh-features > .nh-feature')).toHaveCount(13);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
  await page.screenshot({path:'test-results/news-hunter-mobile.png',fullPage:true});
});
test('Terminal profile displays five numeric levels and its estimated volume bins',async({page})=>{
  await mock(page,false,true);
  const profile=page.locator('.nh-features > .nh-feature').nth(9);
  const levels=page.locator('.nh-features > .nh-feature').nth(10);
  await profile.locator('summary').click();await levels.locator('summary').click();
  for(const label of ['POC','VAH','VAL','HVN','LVN'])await expect(levels.locator('dt').filter({hasText:new RegExp('^'+label+'$')})).toBeVisible();
  await expect(levels.locator('dd')).toHaveText(['101','103.5','99.5','101','103']);
  await expect(profile.getByRole('columnheader',{name:'Estimated volume'})).toBeVisible();
  await expect(profile.getByText('highest and lowest nonzero-volume price bins',{exact:false})).toBeVisible();
  await page.locator('.nh-features > .nh-feature').nth(7).locator('summary').click();
  await expect(page.locator('.nh-features')).not.toContainText('undefined');
  await page.screenshot({path:'test-results/terminal-profile-levels.png',fullPage:true});
});
