import {test,expect} from './support/isolated';

test('Risk Center evaluates live broker evidence per account without changing permissions',async({page})=>{
  const writes:string[]=[];
  const accounts=['XM','Vantage'].map((broker,i)=>{
    const identity={broker,login:100+i,server:broker+'Demo',mode:'DEMO',terminal_data_path:'C:/mt5/'+broker};
    return {...identity,id:broker,nickname:broker,status:'CONNECTED_READ_ONLY',symbols:['BTCUSD'],
      snapshot:{},risk:{},execution:{verification_fresh:true,auto_operational:true,state:'DEMO_EXECUTION_ACTIVE',
        verification:{identity,operational:true}}};
  });
  const risk={paused:false,kill_switch:false,execution_enabled:true};
  const quote={symbol:'BTCUSD',bid:60000,ask:60001,time_msc:Date.now()};
  const quotes=[
    {...quote,account_id:'XM',source:'MT5_PYTHON_COPY_TICKS',age_ms:200},
    {...quote,account_id:'Vantage',source:'MT5_PYTHON_COPY_TICKS',age_ms:6000},
    {...quote,account_id:'Vantage',source:'HISTORICAL_REPLAY',age_ms:100},
  ];
  await page.route('**/api/v1/**',async route=>{
    const request=route.request();
    const path=new URL(request.url()).pathname;
    if(request.method()!=='GET')writes.push(path);
    if(path.endsWith('/auth/status'))return route.fulfill({json:{authenticated:true,role:'operator'}});
    if(path.endsWith('/accounts'))return route.fulfill({json:accounts});
    if(path.endsWith('/risk/summary'))return route.fulfill({json:risk});
    if(path.endsWith('/market/quotes'))return route.fulfill({json:quotes});
    if(path.endsWith('/system/health'))return route.fulfill({json:{
      api:'ONLINE',workers:[{account_id:'XM',alive:true,pid:12},{account_id:'Vantage',alive:true,pid:13}],
    }});
    await route.fulfill({json:[]});
  });
  await page.routeWebSocket('**/api/v1/ws',()=>{});
  const showRiskCenter=async()=>{
    await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Risk Center',exact:true}).click();
  };
  await page.goto('/');
  await showRiskCenter();
  const gates=page.locator('.panel').filter({has:page.getByRole('heading',{name:'Release gates'})});
  const row=(label:string)=>gates.getByText(label,{exact:true}).locator('..');
  await expect(row('Broker identity & feed')).toContainText('Verified · streaming');
  await expect(row('Native execution bridge')).toContainText('Verified');
  await expect(row('Two-broker isolation')).toContainText('Verified · separate terminals');
  await expect(row('Selected account execution')).toContainText('DEMO EXECUTION ACTIVE');
  await expect(row('Global pause')).toContainText('Off');
  await expect(row('Emergency kill switch')).toContainText('Off');
  await expect(gates.getByText('Pending evidence')).toBeVisible();

  await gates.getByLabel('Execution account').selectOption('Vantage');
  await expect(row('Broker identity & feed')).toContainText('Verified · awaiting ticks');

  accounts[1].execution.verification.identity.terminal_data_path='c:\\mt5\\XM\\';
  risk.kill_switch=true;
  await page.reload();
  await showRiskCenter();
  await expect(row('Two-broker isolation')).toContainText('Shared terminal detected');
  await expect(row('Selected account execution')).toContainText('KILL SWITCH ACTIVE');
  expect(writes).toEqual([]);
});
