import {test,expect} from './support/isolated';

test('the Basket Engine keeps MT5 and Binance Futures separate',async({page})=>{
  const pairRequests:string[]=[];
  await page.route('**/api/v1/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    let response:unknown=[];
    if(path.endsWith('/auth/status'))response={authenticated:true,role:'operator'};
    if(path.endsWith('/basket-engine'))response={global_config:{enabled:false,max_exposure_units:100},
      accounts:[],signals:[],status:'LIVE BLOCKED',active_baskets:0,department_status:'UNAVAILABLE',kill:false};
    if(path.endsWith('/basket-engine/futures'))response={entry_state:'PREFLIGHT_ONLY',accounts:[],signals:{},preflights:[]};
    if(path.endsWith('/basket-engine/futures/markets'))response={BTCUSDT:{status:'TRADING'},XAUUSDT:{status:'TRADING'}};
    if(path.endsWith('/binance/accounts'))response={capacity:100,accounts:[],
      summary:{current:0,configured:0,positions:0,orders:0,totals:[]}};
    if(path.includes('/basket-engine/pairs'))pairRequests.push(path);
    await route.fulfill({json:response});
  });
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'AI Basket Engine'}).click();
  const routes=page.getByRole('group',{name:'Basket execution routes'});
  await expect(routes.getByRole('button')).toHaveText(['MT5 Basket Engine','Binance Futures Basket Engine']);
  await expect(page.getByRole('heading',{name:'Global execution'})).toBeVisible();
  await routes.getByRole('button',{name:'Binance Futures Basket Engine',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Binance Futures Basket Engine'})).toBeVisible();
  await expect(page.getByText('Entries off',{exact:true})).toBeVisible();
  await routes.getByRole('button',{name:'MT5 Basket Engine',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Global execution'})).toBeVisible();
  expect(pairRequests).toEqual([]);
});

test('Futures shows opposite source signals and saves symbol and trailing controls',async({page})=>{
  const risk={selected:true,btc_enabled:true,gold_enabled:false,mode:'MEDIUM',
    minimum_entries:2,maximum_entries:5,entries_override:null,risk_percent:'0.25',
    max_loss_usdt:'10',max_notional_usdt:'200',max_leverage:3,minimum_free_usdt:'20',
    max_spread_bps:'8',max_slippage_bps:'10',trailing_enabled:false,trailing_callback_percent:'0.5'};
  const account={id:'desk',name:'Futures account',status:'CONNECTED',stale:false,risk};
  const issued=Date.now(), expires=issued+30000;
  const signals={BTCUSDT:{
    A:[{id:'signal-a',source_department:'A',side:'BUY',confidence:70,issued_ms:issued,expires_ms:expires}],
    B:[{id:'signal-b',source_department:'B',side:'SELL',confidence:32.1,issued_ms:issued,expires_ms:expires}],
  },XAUUSDT:{A:[],B:[]}};
  const recent_signals={XAUUSDT:{B:{side:'BUY',issued_ms:issued-360000}}};
  let saved:typeof risk|undefined;
  const checked:URL[]=[];
  const started:object[]=[];
  const enabled:string[]=[];
  const execution={available:true,enabled_accounts:enabled,messages:{},baskets:[],global_stop:false};

  await page.route('**/api/v1/**',async route=>{
    const request=route.request(), url=new URL(request.url());
    let response:unknown=[];
    if(url.pathname.endsWith('/auth/status')) response={authenticated:true,role:'operator'};
    if(url.pathname.endsWith('/basket-engine')) response={global_config:{enabled:false,max_exposure_units:100},
      accounts:[],signals:[],status:'LIVE BLOCKED',active_baskets:0,department_status:'UNAVAILABLE',kill:false};
    if(url.pathname.endsWith('/basket-engine/futures')) response={accounts:[account],signals,recent_signals,preflights:[],execution};
    if(url.pathname.endsWith('/basket-engine/futures/markets')) response={BTCUSDT:{status:'TRADING'},XAUUSDT:{status:'TRADING'}};
    if(url.pathname.endsWith('/binance/accounts'))response={capacity:100,accounts:[],
      summary:{current:0,configured:0,positions:0,orders:0,totals:[]}};
    if(request.method()==='PUT'&&url.pathname.endsWith('/futures/accounts/desk')){
      saved=request.postDataJSON();Object.assign(risk,saved);response=saved;
    }
    if(request.method()==='POST'&&url.pathname.includes('/preflight/')){checked.push(url);response={state:'PREPARED'};}
    if(url.pathname.endsWith('/execution/start')){started.push(request.postDataJSON());enabled.push('desk');response=execution;}
    if(url.pathname.endsWith('/execution/stop')){enabled.length=0;response=execution;}

    await route.fulfill({json:response});
  });
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'AI Basket Engine'}).click();
  await page.getByRole('group',{name:'Basket execution routes'}).getByRole('button',{name:'Binance Futures Basket Engine'}).click();
  await expect(page.getByText('Department A · BUY',{exact:true})).toBeVisible();
  await expect(page.getByText('Department B · SELL',{exact:true})).toBeVisible();
  await expect(page.getByText(/Last published BUY at/)).toBeVisible();
  await page.getByLabel('Futures account settings').selectOption('desk');
  await page.getByRole('switch',{name:'Trailing stop loss'}).check();
  await page.getByLabel('Trailing callback (%)').fill('0.7');
  await page.getByRole('group',{name:'Enabled contracts'}).getByLabel('XAUUSDT').check();
  await page.getByRole('button',{name:'Save preflight settings'}).click();
  await expect(page.getByText('Account settings saved.')).toBeVisible();
  expect(saved).toMatchObject({gold_enabled:true,trailing_enabled:true,trailing_callback_percent:'0.7'});
  await page.getByLabel('Contract to check').selectOption('XAUUSDT');
  await expect(page.getByRole('button',{name:'Check selected signal'})).toBeDisabled();
  await page.getByLabel('Contract to check').selectOption('BTCUSDT');
  await page.getByLabel('Active source signal').selectOption('signal-b');
  await page.getByRole('button',{name:'Check selected signal'}).click();
  await expect(page.getByText('Preflight recorded.')).toBeVisible();
  expect(checked).toHaveLength(1);
  expect(checked[0].searchParams.get('department')).toBe('B');
  expect(checked[0].searchParams.get('signal_id')).toBe('signal-b');
  const start=page.getByRole('button',{name:'Start Auto Trading'});
  await expect(start).toBeDisabled();
  await page.getByLabel('Type START LIVE FUTURES to confirm real-money orders').fill('START LIVE FUTURES');
  await start.click();
  await expect(page.getByText('Auto trading on',{exact:true})).toBeVisible();
  expect(started).toEqual([{confirmation:'START LIVE FUTURES'}]);
  await page.getByRole('button',{name:'Stop Auto Trading'}).click();
  await expect(page.getByText('Entries off',{exact:true})).toBeVisible();

});
