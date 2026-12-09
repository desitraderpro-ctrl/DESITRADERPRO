import {test,expect} from './support/isolated';

function market(symbol:string,ready=true){return {symbol,ready,action:'BUY',price:symbol==='XAUUSD'?3500.25:62000.5,
  analyzed_at_ms:Date.now(),source_symbol:symbol==='XAUUSD'?'XAUUSDT':'BTCUSDT',reasons:ready?[]:['Terminal executions are stale'],
  provenance:{captured_at_ms:Date.now(),revision:7,origin:'https://newshunterfx.com',session_id:'ISOLATED_UI'},
  agents:Array.from({length:9},(_,i)=>({key:'strategy_'+i,label:'Isolated strategy '+(i+1),action:i===2?'BUY':'WAIT',
    reasons:['Terminal M1 setup'],details:{confidence:72,entry:symbol==='XAUUSD'?3500.25:62000.5,stop:3499,contributing_specialists:['EMA alignment']}}))};}
function signal(symbol:string,id:string,pipeline='terminal_nine_agent_scalping'){return {id,pipeline,symbol,action:'BUY',status:'ACTIVE',
  strategy_name:'EMA Momentum Intelligence',issued_at_ms:Date.now(),expires_at_ms:Date.now()+60000,
  entry:symbol==='XAUUSD'?3500.25:62000.5,stop:3499,targets:[3501,3502,3503],confidence:72};}
async function setup(page:any,get:any,writes:string[]){
  await page.routeWebSocket('**/api/v1/institutional/stream',socket=>socket.send(JSON.stringify({signals:[],sources:[]})));
  await page.route('**/api/v1/**',async(route:any)=>{
    const path=new URL(route.request().url()).pathname;
    if(route.request().method()==='POST')writes.push(path);
    await route.fulfill({json:path.endsWith('/auth/status')?{authenticated:true,role:'operator'}:
      path.endsWith('/signals/terminal-scalping')?get():path.endsWith('/institutional/snapshot')?{signals:[],sources:[]}:
      path.endsWith('/terminal-scalping/settings')?{saved:true}:path.includes('/terminal-scalping/trace/')?{
        signal:{...signal('XAUUSD','gold'),provenance:{origin:'https://newshunterfx.com',session_id:'ISOLATED_UI',revision:7}},
        config:{mode:'aggressive_m1'},input_sha256:'isolated-ui-trace',strategy_evidence:{key:'strategy_ema_momentum'},terminal_input:{symbol:'XAUUSD',coin:'xyz:GOLD',session_id:'ISOLATED_UI'}}:
      path.endsWith('/risk/summary')?{paused:true}:[]});
  });
  await page.goto('/');
  const menu=page.getByRole('button',{name:'Open navigation'});if(await menu.isVisible())await menu.click();
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Signals',exact:true}).click();
}
function snapshot(ready=true){return {pipeline:'terminal_nine_agent_scalping',settings:{maxDataAgeMs:5000,maxHoldSeconds:60,
  confirmationMs:250,cooldownMs:5000,confidenceThreshold:55,maxStopAtr:3,stopLookback:5},
  markets:{XAUUSD:market('XAUUSD',ready),BTCUSD:market('BTCUSD',ready)},
  history:[signal('XAUUSD','gold'),signal('BTCUSD','btc'),signal('XAUUSD','weighted','news_hunter_weighted')]};}

test('nine-agent scalp dashboard keeps markets and other signal families separate',async({page})=>{
  const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));const writes:string[]=[];
  await setup(page,()=>snapshot(),writes);
  await expect(page.getByRole('heading',{name:'Nine-agent M1 scalping signals'})).toBeVisible();
  await expect(page.locator('.scalp-agent')).toHaveCount(9);
  await expect(page.locator('.scalp-table tbody tr')).toHaveCount(1);
  await expect(page.locator('.scalp-table')).toContainText('3,500.25');
  await expect(page.locator('.scalp-table')).not.toContainText('62,000.5');
  await page.getByRole('group',{name:'Nine-agent scalp market'}).getByRole('button',{name:/BTCUSD/}).click();
  await expect(page.getByRole('heading',{name:'BTCUSD · Nine-agent scalp signal history'})).toBeVisible();
  await expect(page.locator('.scalp-table tbody tr')).toHaveCount(1);
  await expect(page.locator('.scalp-table')).toContainText('62,000.5');
  await page.getByRole('group',{name:'Nine-agent scalp market'}).getByRole('button',{name:/XAUUSD/}).click();
  await page.locator('.scalp-table').getByRole('button',{name:'Input trace'}).click();
  await expect(page.getByText('MT5 inputs used: No',{exact:false})).toBeVisible();
  await page.getByText('Original Terminal candles and execution inputs',{exact:true}).click();
  await expect(page.locator('.scalp-input')).toContainText('xyz:GOLD');
  await page.getByRole('button',{name:'Scalp settings'}).click();
  await page.getByLabel('Evidence threshold',{exact:true}).fill('60');
  await page.getByRole('button',{name:'Save nine-agent scalp settings'}).click();
  expect(writes).toEqual(['/api/v1/signals/terminal-scalping/settings']);
  expect(errors).toEqual([]);
});
test('stale Terminal updates show WAIT and the separate panel fits mobile',async({page})=>{
  let ready=true;await setup(page,()=>snapshot(ready),[]);
  await expect(page.locator('.scalp-agents .scalp-action.buy')).toHaveCount(1);
  ready=false;
  await expect(page.locator('.scalp-agents .scalp-action.buy')).toHaveCount(0);
  await expect(page.locator('.scalp-agents .scalp-action.wait')).toHaveCount(9);
  await page.setViewportSize({width:375,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.screenshot({path:'test-results/terminal-nine-scalping-mobile.png',fullPage:true});
  await page.setViewportSize({width:1440,height:1000});
  await page.screenshot({path:'test-results/terminal-nine-scalping-dashboard.png',fullPage:true});
});
