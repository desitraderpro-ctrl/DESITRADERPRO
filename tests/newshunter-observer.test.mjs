import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';

const source=readFileSync(new URL('../native/newshunter-observer.js',import.meta.url),'utf8');
function terminal({gated=false,symbol='XAUUSD',pending=false}={}) {
  let now=1795148761000,profileCalls=0,candleCalls=0;
  const intervals=[],timeouts=[],observations=[],listeners={};
  const coin=symbol==='BTCUSD'?'BTC':'xyz:GOLD';
  const socket={readyState:1,addEventListener(k,f){(listeners[k]??=[]).push(f)}};
  const candle={t:Math.floor(now/60000)*60000,o:100,h:103,l:99,c:102,v:30};
  const context={location:{origin:'https://newshunterfx.com',pathname:'/terminal.html'},
    Date:{now:()=>now},setTimeout:f=>timeouts.push(f),setInterval:f=>intervals.push(f),
    S:{coin,tf:'1m',candles:[candle],trades:[],book:{coin,levels:[[],[]]},last:102,
       vper:'1D',view:'footprint',mode:'footprint',o:{},ip:{}},
    FF:{coin,sym:symbol==='BTCUSD'?'BTCUSDT':'XAUUSDT',ws:socket,ready:true,failed:false},
    ws:null,VP:null,qt:{webChannelTransport:{}},
    document:{querySelector:()=>({classList:{contains:()=>gated}}),querySelectorAll:()=>[],getElementById:()=>null},
    QWebChannel:function(_,cb){cb({objects:{terminalObserver:{observe:raw=>observations.push(JSON.parse(raw))}}})},
    loadVP(){profileCalls++;if(!pending)context.VP={per:context.S.vper,st:1,merge:false,L:[candle],
      G:[{poc:101,vah:103.5,val:99.5,ks:[100,101,102,103],B:{100:5,101:40,102:20,103:2},vol:67,i0:0,i1:0}]}},
    loadCandles(){candleCalls++;context.S.candles=[{...candle,t:Math.floor(now/60000)*60000}];return Promise.resolve();}
  };
  vm.runInNewContext(source.replaceAll('__DTP_SYMBOL__',symbol).replaceAll('__DTP_SESSION__','isolated'),context);
  async function tick(ms=0){now+=ms;for(const f of intervals)f();for(let i=0;i<6;i++)await Promise.resolve();while(timeouts.length)timeouts.shift()();}
  return {context,tick,observations,listeners,counts:()=>({profileCalls,candleCalls})};
}
test('loads official VP without selecting its tab and emits all five levels plus input bins',async()=>{
  const t=terminal();await t.tick(100);
  const o=t.observations.at(-1);
  assert.equal(o.visible_view,'footprint');assert.equal(o.profile.poc,101);
  assert.equal(o.profile.vah,103.5);assert.equal(o.profile.val,99.5);
  assert.equal(o.profile.hvn,101);assert.equal(o.profile.lvn,103);
  assert.equal(o.profile.bins.length,4);assert.equal(o.profile.total_volume,67);
  await t.tick(1000);assert.equal(t.counts().profileCalls,1);
  await t.tick(30000);await t.tick(100);assert.equal(t.counts().profileCalls,2);
});
test('does not load or expose a gated profile',async()=>{
  const t=terminal({gated:true});await t.tick(100);await t.tick(30000);
  assert.equal(t.counts().profileCalls,0);assert.equal(t.observations.at(-1).profile,null);
});
test('source changes cannot reuse a profile from the previous connection',async()=>{
  const t=terminal();await t.tick(100);assert.ok(t.observations.at(-1).profile);
  t.context.FF.failed=true;await t.tick(100);
  assert.equal(t.observations.at(-1).profile,null);
});
test('recovers candles through the official loader and bounds refresh frequency',async()=>{
  const t=terminal();await t.tick(9000);assert.equal(t.counts().candleCalls,1);
  await t.tick(60000);assert.equal(t.counts().candleCalls,2);
  const o=t.observations.at(-1);assert.equal(o.candles[0].t,Math.floor(o.captured_at_ms/60000)*60000);
  await t.tick(1000);assert.equal(t.counts().candleCalls,2);
});
test('a healthy kline stream needs no snapshot recovery',async()=>{
  const t=terminal();await t.tick(5000);
  for(const listener of t.listeners.message)listener({data:JSON.stringify({data:{e:'kline',E:1795148766000,k:{s:'XAUUSDT',i:'1m'}}})});
  await t.tick(5000);assert.equal(t.counts().candleCalls,0);
});
test('another selected market is not loaded or exposed as the bound symbol',async()=>{
  const t=terminal({symbol:'BTCUSD'});t.context.S.coin='xyz:GOLD';await t.tick(30000);
  assert.equal(t.observations.at(-1).profile,null);
  assert.equal(t.observations.at(-1).capture_reason,'wrong_market');
});
