import { test, expect } from './support/isolated';

test('expired verification allows a fresh check and preserves demo account authorization controls', async ({page}) => {
  await page.clock.install();
  await page.routeWebSocket('**/api/v1/ws', () => {});
  const account = {id:'fixture',nickname:'Fixture',broker:'SIMULATED',server:'Fixture',login:1,
    mode:'DEMO',status:'CONNECTED_READ_ONLY',symbols:[],snapshot:{},risk:{}};
  let fresh = true, failStatus = false;
  const posts: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname.replace('/api/v1','');
    let result: any = [];
    if(path === '/auth/status') result = {authenticated:true,role:'operator'};
    if(path === '/accounts') result = [account];
    if(path === '/system/health') result = {api:'ONLINE',workers:[]};
    if(path === '/risk/summary') result = {paused:true};
    if(path === '/accounts/fixture/execution') {
      if(failStatus){await route.fulfill({status:503,json:{detail:'Verification service temporarily unavailable'}});return;}
      result = {state:fresh?'CONNECTED_READ_ONLY':'DISCONNECTED',authorized:false,verification_fresh:fresh,
        verification:{operational:true},broker_acceptance:{id:'ISOLATED_SAVED_ACCEPTANCE'},commands:[],audit_chain_valid:true};
    }
    if(request.method()==='POST') {
      posts.push(path);
      if(path.endsWith('/verify')) {fresh=true;failStatus=false;result={verification_requested:true};}
    }
    await route.fulfill({json:result});
  });
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Live Execution',exact:true}).click();
  await page.getByRole('button',{name:'Authorize demo account'}).click();
  const confirmation = page.getByRole('region',{name:'Confirm selected account action'});
  await confirmation.getByRole('textbox').fill('1');
  await expect(confirmation.getByRole('button',{name:'Confirm for this account'})).toBeEnabled();
  fresh=false;
  await page.clock.runFor(3100);
  await expect(confirmation.getByRole('button',{name:'Confirm for this account'})).toBeEnabled();
  expect(posts).not.toContain('/accounts/fixture/execution/authorize');
  await expect(page.getByText('Verification expired · refresh required')).toBeVisible();
  failStatus=true;
  await page.clock.runFor(3100);
  await expect(page.getByText('Verification service temporarily unavailable')).toBeVisible();
  await expect(page.getByText('Broker demo acceptance',{exact:true})).toHaveCount(0);
  await expect(confirmation.getByRole('button',{name:'Confirm for this account'})).toBeEnabled();
  await confirmation.getByRole('button',{name:'Cancel'}).click();
  await page.getByRole('button',{name:'Verify execution',exact:true}).click();
  await page.clock.runFor(3100);
  await expect(page.getByRole('button',{name:'Authorize demo account'})).toBeEnabled();
  await expect(page.getByText('Verification service temporarily unavailable')).toHaveCount(0);
  expect(posts).toEqual(['/accounts/fixture/execution/verify','/accounts/fixture/execution/verify']);
});

test('slow dashboard refreshes and execution polls never overlap', async ({page}) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.install();
  let releaseRefresh!: () => void, releaseExecution!: () => void;
  const refreshGate = new Promise<void>(resolve => {releaseRefresh = resolve;});
  const executionGate = new Promise<void>(resolve => {releaseExecution = resolve;});
  let refreshRequests = 0, executionRequests = 0;
  const account = {id:'fixture',nickname:'Fixture',broker:'SIMULATED',server:'Fixture',login:1,
    mode:'DEMO',status:'CONNECTED_READ_ONLY',symbols:[],snapshot:{},risk:{}};
  await page.routeWebSocket('**/api/v1/ws', () => {});
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1','');
    let result: any = [];
    if(path === '/auth/status') result = {authenticated:true,role:'operator'};
    if(path === '/accounts') {refreshRequests++; await refreshGate; result = [account];}
    if(path === '/system/health') result = {api:'ONLINE',workers:[]};
    if(path === '/risk/summary') result = {paused:true};
    if(path === '/accounts/fixture/execution') {
      executionRequests++;
      await executionGate;
      result = {state:'CONNECTED_READ_ONLY',commands:[],verification:{},audit_chain_valid:true};
    }
    await route.fulfill({json:result});
  });
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'Command Center',exact:true})).toBeVisible();
  await expect.poll(() => refreshRequests).toBe(1);
  await page.clock.runFor(12000);
  expect(refreshRequests).toBe(1);
  releaseRefresh();
  await expect(page.getByRole('region',{name:'MT5 live market data status'})).toBeVisible();
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Live Execution',exact:true}).click();
  await expect.poll(() => executionRequests).toBe(1);
  await page.clock.runFor(9000);
  expect(executionRequests).toBe(1);
  releaseExecution();
  await expect(page.getByText('No execution requests for this account.')).toBeVisible();
  await page.clock.runFor(3000);
  await expect.poll(() => executionRequests).toBe(2);
  expect(errors).toEqual([]);
});
