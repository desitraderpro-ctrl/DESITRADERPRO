import {randomBytes} from 'node:crypto';
import {test,expect} from './support/isolated';

test('web-only host waits for native Terminal, preserves source separation, and exports',async({page})=>{
  const request=page.request;
  const auth=await request.post('/api/v1/auth/setup',{data:{password:randomBytes(24).toString('hex')}});
  expect(auth.ok()).toBe(true);
  const p=await (await request.get('/api/v1/institutional/newshunter')).json();
  expect(p.analysis_source).toBe('News Hunter FX Terminal');
  expect(p.mt5_pipeline_retained).toBe(true);
  expect(p.independent_analysis_feed).toBe(false);
  for(const symbol of ['BTCUSD','XAUUSD'])expect(p.snapshot.symbols[symbol].action).toBe('WAIT');
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Terminal source monitor'})).toBeVisible();
  await expect(page.locator('.nh-features > .nh-feature')).toHaveCount(13);
  await page.getByRole('group',{name:'News Hunter FX views'}).getByRole('button',{name:'Terminal',exact:true}).click();
  await expect(page.getByRole('link',{name:'Sign in on official website'})).toHaveAttribute('href','https://newshunterfx.com/#/login');
  await expect(page.locator('iframe')).toHaveCount(0);
  expect((await request.get('/api/v1/institutional/newshunter/export')).ok()).toBe(true);
  await test.info().attach('terminal-only-host-snapshot.json',{body:JSON.stringify(p,null,2),contentType:'application/json'});
});
