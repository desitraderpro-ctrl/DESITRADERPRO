import {test,expect} from '@playwright/test';
import fs from 'node:fs';

test('recorded broker observations render with disconnected quality',async({page},testInfo)=>{
 const evidencePath=process.env.DTP_RECORDED_MICROSTRUCTURE_FIXTURE;
 test.skip(!evidencePath, 'Provide a local recorded broker fixture with DTP_RECORDED_MICROSTRUCTURE_FIXTURE.');
 const evidence=JSON.parse(fs.readFileSync(evidencePath!,'utf8'));
 const accounts=evidence.accounts.map((a:any)=>({id:a.snapshot.account_id,nickname:a.server,login:a.login,server:a.server,mode:'DEMO',symbols:['BTCUSD'],risk:{},snapshot:{account:{}}}));
 await page.route('**/api/v1/**',async route=>{
  const path=new URL(route.request().url()).pathname.replace('/api/v1','');let data:any=[];
  if(path==='/auth/status')data={authenticated:true,role:'operator',scope:'operator'};
  if(path==='/accounts')data=accounts;
  if(path==='/risk/summary')data={paused:true};
  if(path==='/system/health')data={api:'ONLINE',workers:[]};
  for(const a of evidence.accounts)if(path===`/accounts/${a.snapshot.account_id}/analytics/BTCUSD`)data={...a.snapshot,source:'RECORDED_NATIVE_BROKER_QUOTES',coverage:'Recorded broker observations; terminals disconnected. Historical estimate shown.'};
  await route.fulfill({json:data});
 });
 await page.routeWebSocket('**/analytics/stream*',socket=>socket.close());
 await page.goto('/');
 await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
 await page.getByLabel('Analytics broker source').selectOption(accounts[0].id);
 await expect(page.getByText('RECORDED_NATIVE_BROKER_QUOTES',{exact:false})).toBeVisible();
 await expect(page.getByLabel('Market microstructure analytics').getByText('LIVE',{exact:true})).toHaveCount(0);
 await page.getByRole('heading',{name:'Market microstructure',exact:true}).scrollIntoViewIfNeeded();
 await page.screenshot({path:testInfo.outputPath('MICROSTRUCTURE-RECORDED-PREVIEW.png'),fullPage:true});
});
