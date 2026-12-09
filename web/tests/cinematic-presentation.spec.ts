import {expect, test, type Page} from '@playwright/test';

const views = [
  ['Brokers & Accounts', 'exchange-bull-bear'], ['Markets', 'candlesticks'],
  ['Institutional AI', 'signal-robot'], ['Department C', 'broker-robot'],
  ['AI Basket Engine', 'basket-bull'], ['Signals', 'candlesticks'], ['Live Execution', 'broker-robot'],
  ['Positions', 'red-market'], ['Profit Exit Monitor', 'candlesticks'], ['Compounding', 'candlesticks'],
  ['Risk Center', 'exchange-bull-bear'], ['Strategy Lab', 'market-clash'],
  ['System Health', 'holographic-terminal'], ['Settings & Audit', 'holographic-terminal'],
];

async function expectBanner(page: Page, file: string, format: 'gif' | 'webp' = 'gif') {
  const artwork = page.locator('.cinematic-backdrop img');
  if (format === 'gif') await artwork.scrollIntoViewIfNeeded();
  const path = '/cinematic/banners/' + file + '.' + format;
  await expect(artwork).toHaveAttribute('src', path, {timeout:15000});
  await expect.poll(() => artwork.evaluate((img: HTMLImageElement, expectedPath) =>
    img.complete && img.naturalWidth > 0 && new URL(img.currentSrc).pathname === expectedPath, path),
    {timeout:15000, message:'Banner loads ' + path}).toBe(true);
}

test('the cinematic shell preserves navigation and makes graphics preferences local', async ({page}, info) => {
  test.slow();
  const mutations: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.stack ?? error.message));
  const now = Date.now();
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() !== 'GET') mutations.push(path);
    const body = path.endsWith('/auth/status') ? {authenticated:true, role:'operator'}
      : path.endsWith('/system/health') ? {api:'ONLINE', workers:[]}
      : path.endsWith('/system/health/binance') ? {accounts:[]}
      : path.endsWith('/binance/accounts') ? {accounts:[], capacity:20, summary:{configured:0,current:0,positions:0,orders:0,totals:[]}}
      : path.endsWith('/basket-engine/futures') ? {accounts:[], signals:{}, preflights:[]}
      : path.endsWith('/basket-engine') ? {accounts:[], global_config:{enabled:false,max_exposure_units:100}, signals:[], status:'LIVE BLOCKED', department_status:'UNAVAILABLE', active_baskets:0, kill:false}
      : path.endsWith('/signals/terminal-scalping') ? {settings:{maxDataAgeMs:10000}, markets:{XAUUSD:{
          ready:false, provenance:{captured_at_ms:now},
          agents:[{key:'strategy_smart_money',label:'Price structure',status:'PROCESSING',available:false},
            {key:'strategy_ema_momentum',label:'EMA momentum',status:'ERROR',available:false}],
        }}}
      : path.endsWith('/risk/summary') ? {}
      : path.endsWith('/department-c/live') ? {sources:[],signals:[],execution:{}} : [];
    await route.fulfill({json:body});
  });
  await page.routeWebSocket('**/api/**', socket=>{socket.onMessage(()=>{});});
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'Command Center',exact:true})).toBeVisible();
  await expectBanner(page, 'charging-bull');
  await expect(page.locator('.app-shell')).toHaveAttribute('data-graphics','balanced');
  await expect(page.locator('.cinematic-backdrop video')).toHaveCount(0);
  await page.screenshot({path:info.outputPath('command-center.png'),animations:'disabled'});
  const banner = page.locator('.cinematic-title');
  const firstFrame = await banner.screenshot();
  await expect.poll(async () => (await banner.screenshot()).equals(firstFrame)).toBe(false);

  const nav = page.getByRole('navigation',{name:'Main navigation'});
  for (const [view, artwork] of views) {
    await nav.getByRole('button',{name:view,exact:true}).click();
    await expect(page.getByRole('heading',{name:view,exact:true,level:1})).toBeVisible();
    await expectBanner(page, artwork);
    if (view === 'Institutional AI' || view === 'Strategy Lab') {
      await page.locator('.cinematic-title').screenshot({path:info.outputPath(artwork + '.png'),animations:'disabled'});
    }
    if (view === 'AI Basket Engine' || view === 'Live Execution') {
      const basket = view === 'AI Basket Engine';
      await page.getByRole('button',{name:basket?'Binance Futures Basket Engine':'Binance Futures',exact:true}).click();
      await expectBanner(page, 'bitcoin');
      if (basket) await page.locator('.cinematic-title').screenshot({path:info.outputPath('binance.png'),animations:'disabled'});
      await page.getByRole('button',{name:basket?'MT5 Basket Engine':'MT5',exact:true}).click();
      await expectBanner(page, artwork);
    }
    if (view === 'Brokers & Accounts') {
      const binanceAccounts = page.getByText('Binance accounts and Spot orders',{exact:true});
      await binanceAccounts.click();
      await expectBanner(page, 'bitcoin');
      await binanceAccounts.click();
      await expectBanner(page, artwork);
    }
    if (view === 'Signals') {
      await expect(page.locator('[data-agent-department="a"][data-agent-state="quiet"]').first()).toBeVisible();
      await expect(page.locator('[data-agent-department="a"][data-agent-state="error"]').first()).toBeVisible();
      await expect(page.locator('[data-agent-state="processing"]')).toHaveCount(0);
    }
  }
  await page.getByLabel('Visual performance mode').selectOption('performance');
  await expectBanner(page, 'holographic-terminal', 'webp');
  await page.reload();
  await nav.getByRole('button',{name:'Settings & Audit',exact:true}).click();
  await expect(page.getByLabel('Visual performance mode')).toHaveValue('performance');
  await expectBanner(page, 'holographic-terminal', 'webp');
  await page.getByLabel('Visual performance mode').selectOption('balanced');
  await page.getByRole('button',{name:'Help & support',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Support',exact:true,level:1})).toBeVisible();
  await expectBanner(page, 'broker-robot');
  await nav.getByRole('button',{name:'Command Center',exact:true}).click();
  await page.setViewportSize({width:375,height:812});
  await expectBanner(page, 'charging-bull');
  await expect(page.getByRole('button',{name:'Add account',exact:true}).first()).toBeVisible();
  await page.locator('.cinematic-title').screenshot({path:info.outputPath('command-center-mobile.png'),animations:'disabled'});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy();
  await page.evaluate(()=>window.scrollTo(0, document.documentElement.scrollHeight));
  await expectBanner(page, 'charging-bull', 'webp');
  await page.evaluate(()=>window.scrollTo(0, 0));
  await expectBanner(page, 'charging-bull');
  await page.setViewportSize({width:812,height:375});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy();
  expect(mutations).toEqual([]);
  expect(errors).toEqual([]);
});


test('Ultra plays local media and reduced motion removes the video', async ({page}) => {
  await page.addInitScript(() => {
    localStorage.setItem('dtp.graphics-preference','ultra');
    Object.defineProperty(navigator, 'hardwareConcurrency', {get:() => 8});
  });
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    await route.fulfill({json:path.endsWith('/auth/status') ? {authenticated:true,role:'operator'}
      : path.endsWith('/basket-engine/futures') ? {accounts:[]} : path.endsWith('/risk/summary') ? {} : []});
  });
  await page.routeWebSocket('**/api/**', socket=>{socket.onMessage(()=>{});});
  await page.goto('/');
  await expect(page.locator('.app-shell')).toHaveAttribute('data-graphics','ultra');
  await expectBanner(page, 'charging-bull');
  const media = page.locator('.cinematic-backdrop video');
  await expect(media).toHaveAttribute('src','/cinematic/core-orbit.webm');
  await expect.poll(() => media.evaluate((el: HTMLVideoElement) => el.currentTime > 0 && !el.paused)).toBe(true);
  await page.emulateMedia({reducedMotion:'reduce'});
  await expect(media).toHaveCount(0);
  await expect(page.locator('.app-shell')).toHaveAttribute('data-graphics','performance');
  await expectBanner(page, 'charging-bull', 'webp');
});

test('a missing GIF falls back to its still, then to the built-in artwork', async ({page}) => {
  await page.route('**/api/**', route => route.fulfill({
    json:new URL(route.request().url()).pathname.endsWith('/auth/status') ? {authenticated:true,role:'operator'} : [],
  }));
  await page.routeWebSocket('**/api/**', socket=>{socket.onMessage(()=>{});});
  await page.route('**/cinematic/banners/charging-bull.gif', route => route.abort());
  const failedGif = page.waitForEvent('requestfailed', request => request.url().endsWith('/charging-bull.gif'));
  await page.goto('/');
  await failedGif;
  await expectBanner(page, 'charging-bull', 'webp');
  await page.route('**/cinematic/banners/charging-bull.webp', route => route.abort());
  await page.reload();
  const artwork = page.locator('.cinematic-backdrop img');
  await expect(artwork).toHaveAttribute('src','/cinematic/core.webp');
  await expect.poll(() => artwork.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
});

