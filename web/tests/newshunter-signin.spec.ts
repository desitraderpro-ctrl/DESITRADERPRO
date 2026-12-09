import {test,expect} from './support/isolated';

async function openTerminal(page:any, native:boolean, requests:any[]) {
  await page.route('**/api/v1/**', async(route:any)=>{
    const req=route.request(), path=new URL(req.url()).pathname;
    if(path.includes('/browser/')) requests.push({path,body:req.postDataJSON()});
    await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator'}:
      path.endsWith('/risk/summary')?{paused:true}:
      path.endsWith('/institutional/newshunter')?{status:'disabled',browser:{available:native,loading:false},snapshot:{symbols:{}},history:[]}:
      path.includes('/browser/')?{queued:true}:[]});
  });
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
  await page.getByRole('group',{name:'News Hunter FX views'}).getByRole('button',{name:'Terminal',exact:true}).click();
}

test('browser mode offers official sign-in without a broken embedded login',async({page})=>{
  await openTerminal(page,false,[]);
  const login=page.getByRole('link',{name:'Sign in on official website'});
  await expect(login).toHaveAttribute('href','https://newshunterfx.com/#/login');
  await expect(login).toHaveAttribute('rel','noopener noreferrer');
  await expect(page.getByRole('link',{name:'Open official terminal'})).toHaveAttribute('href','https://newshunterfx.com/terminal.html');
  await expect(page.locator('iframe')).toHaveCount(0);
});

test('native terminal sends fixed navigation and geometry, hides behind dialogs and on navigation',async({page})=>{
  const requests:any[]=[];
  await openTerminal(page,true,requests);
  await expect(page.getByLabel('Official News Hunter FX browser')).toBeVisible();
  await expect(page.locator('iframe')).toHaveCount(0);
  await expect.poll(()=>requests.some(r=>r.body.visible&&r.body.width>100&&r.body.height>100)).toBe(true);
  await page.getByRole('button',{name:'Sign in to News Hunter FX',exact:true}).click();
  await expect.poll(()=>requests.filter(r=>r.path.endsWith('/action')).map(r=>r.body)).toEqual([{action:'signin'}]);
  await page.getByLabel('Terminal market').selectOption('XAUUSD');
  await expect.poll(()=>requests.some(r=>r.body.visible&&r.body.symbol==='XAUUSD')).toBe(true);
  await page.getByRole('button',{name:'Add account',exact:true}).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect.poll(()=>requests.filter(r=>r.path.endsWith('/layout')).at(-1)?.body.visible).toBe(false);
  await page.getByRole('button',{name:'Close dialog'}).click();
  await expect.poll(()=>requests.filter(r=>r.path.endsWith('/layout')).at(-1)?.body.visible).toBe(true);
  await page.getByRole('group',{name:'News Hunter FX views'}).getByRole('button',{name:'Live analysis',exact:true}).click();
  await expect.poll(()=>requests.filter(r=>r.path.endsWith('/layout')).at(-1)?.body.visible).toBe(false);
  await expect(page.getByLabel('Official News Hunter FX browser')).toHaveCount(0);
});

test('the monitor identifies a locked Footprint and opens the official Terminal',async({page})=>{
  await page.route('**/api/v1/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path.endsWith('/auth/status'))return route.fulfill({json:{authenticated:true,role:'operator'}});
    if(path.endsWith('/institutional/newshunter'))return route.fulfill({json:{
      status:'running',browser:{available:true},snapshot:{symbols:{
        BTCUSD:{ready:false,quality:{terminal_connected:true,access:{footprint:false},trade_age_ms:-380}},
        XAUUSD:{ready:true,quality:{terminal_connected:true,access:{footprint:true},trade_age_ms:1605,book_age_ms:-2000}},
      }},
    }});
    await route.fulfill({json:[]});
  });
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
  const btc=page.locator('.nh-source-grid article').filter({has:page.getByRole('heading',{name:'BTCUSD',exact:true})});
  const gold=page.locator('.nh-source-grid article').filter({has:page.getByRole('heading',{name:'XAUUSDT',exact:true})});
  await expect(btc.getByText('Connected · Footprint locked')).toBeVisible();
  await expect(btc.getByText('0 ms',{exact:true})).toBeVisible();
  await expect(gold.getByText('Connected · ready')).toBeVisible();
  await expect(gold.getByText('Timestamp ahead')).toBeVisible();
  await page.getByRole('button',{name:'Open News Hunter FX Terminal'}).click();
  await expect(page.getByRole('button',{name:'Sign in to News Hunter FX'})).toBeVisible();
});
