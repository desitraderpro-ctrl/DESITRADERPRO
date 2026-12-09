import {test, expect} from '@playwright/test';

test('disabled execution leaves live market connectivity visible and trading controls disabled', async ({page}) => {
  const control = {state:'EXECUTION_DISABLED', authorized:false, auto_enabled:false,
    verification_fresh:true, verification:{operational:false, errors:['MT5_ALGO_TRADING_DISABLED'],
      terminal_permission:false, broker_permission:true}, commands:[]};
  const account = {id:'fixture',nickname:'Data only fixture',mode:'DEMO',login:123,server:'Fixture-Demo',
    broker:'Fixture Broker',status:'CONNECTED_READ_ONLY',symbols:['GOLD'],execution:control,
    risk:{risk_percent:'.25'},snapshot:{positions:[],orders:[]}};
  const posts: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1','');
    if(route.request().method() !== 'GET') posts.push(path);
    let result:any = [];
    if(path === '/auth/status') result = {authenticated:true,role:'operator'};
    if(path === '/accounts') result = [account];
    if(path === '/risk/summary') result = {paused:true};
    if(path === '/system/health') result = {api:'ONLINE',workers:[{account_id:'fixture',alive:true,status:'CONNECTED_READ_ONLY'}]};
    if(path === '/accounts/fixture/market-data') result = {connection_status:'CONNECTED_READ_ONLY',
      execution_status:'VERIFICATION_EXPIRED',streaming_status:'STREAMING',auto_enabled:false};
    if(path === '/accounts/fixture/execution') result = control;
    await route.fulfill({json:result});
  });
  await page.goto('/');
  const nav = page.getByRole('navigation',{name:'Main navigation'});
  await nav.getByRole('button',{name:'System Health',exact:true}).click();
  const market = page.getByRole('region',{name:'MT5 live market data status'});
  await expect(market.getByText('CONNECTED READ ONLY',{exact:true})).toBeVisible();
  await expect(market.getByText('VERIFICATION EXPIRED',{exact:true})).toHaveCount(0);
  await nav.getByRole('button',{name:'Live Execution',exact:true}).click();
  await expect(page.getByText('Checked · execution disabled',{exact:true})).toBeVisible();
  await expect(page.getByText('Market-data monitoring remains available; Auto Bot stays OFF.',{exact:false})).toBeVisible();
  const auto = page.getByRole('switch',{name:'Auto trading for Data only fixture 123'});
  await expect(auto).toBeDisabled();
  await expect(auto).toHaveAttribute('aria-checked','false');
  expect(posts).toEqual([]);
});
