/* Terminal-state observer. Uses only provider-owned loaders; no independent connections or account access. */
(function () {
  'use strict';
  if (location.origin !== 'https://newshunterfx.com' || location.pathname !== '/terminal.html') return;
  var expectedSymbol = '__DTP_SYMBOL__', expectedCoin = expectedSymbol === 'BTCUSD' ? 'BTC' : 'xyz:GOLD';
  var session = '__DTP_SESSION__' + '-' + Date.now(), revision = 0, events = 0, bridge = null;
  var scheduled = false, reason = 'startup', lastSignature = '', source = '', marketTimes = {};
  var attached = new WeakSet(), seenProfile = null, profileSource = '', seenVP = null, vpSource = '';
  var aggregate = {ref:null, count:0, first:null, total:0, session:0, start:null, day:0};
  var candleRequest = {at:0, busy:false}, profileRequest = {at:0, busy:false, previous:null};
  var profileAt = 0, profileCoin = '', profilePeriod = '', candleSocket = null, candleSocketAt = 0;
  var lastKlineAt = 0;
  var goldSocket = null, goldGeneration = 0, goldTrade = null, goldTimer = null, goldSent = 0;
  function maintain(now, active) {
    if(S.coin!==expectedCoin)return;
    var socket=active==='binance_futures'?FF.ws:typeof ws==='object'?ws:null;
    if(socket!==candleSocket){candleSocket=socket;candleSocketAt=now;}
    if(!socket||socket.readyState!==1)return;
    // Recover a missing kline stream with the Terminal's own chart loader.
    // Keep true market timestamps; loading a snapshot never fabricates a bar.
    if(S.tf==='1m' && typeof loadCandles==='function' && !candleRequest.busy &&
        now-Math.max(lastKlineAt,candleSocketAt)>8000 && now-candleRequest.at>=5000){
      var request=candleRequest, before=S.candles, coin=S.coin, tf=S.tf;
      request.at=now;request.busy=true;
      try{Promise.resolve(loadCandles()).then(function(){
        if(S.coin===coin&&S.tf===tf&&currentSource()===active&&S.candles!==before){
          marketTimes.candle=Date.now();schedule('terminal_candle_refresh');
        }
      }).catch(function(){}).then(function(){request.busy=false;});}catch(_){request.busy=false;}
    }
    // The provider lazily loads VP only when its tab is selected. Load it without
    // changing the user's view, timeframe, range, settings, or account gates.
    if(allowed('vp') && typeof loadVP==='function' && typeof VP==='object' &&
        !profileRequest.busy && now-profileRequest.at>=30000){
      profileRequest={at:now,busy:true,previous:VP,source:active,coin:S.coin,period:S.vper};
      try{loadVP();}catch(_){profileRequest.busy=false;}
    }
    if(profileRequest.busy){
      if(VP && VP!==profileRequest.previous && S.coin===profileRequest.coin &&
          S.vper===profileRequest.period && active===profileRequest.source){
        seenVP=VP;vpSource=active;profileCoin=S.coin;profilePeriod=S.vper;profileAt=now;
        profileRequest.busy=false;schedule('terminal_profile_refresh');
      }else if(now-profileRequest.at>15000)profileRequest.busy=false;
    }
  }
  function providerProfile(now, active) {
    if(!allowed('vp')||!VP||vpSource!==active||profileCoin!==S.coin||profilePeriod!==S.vper||
        now-profileAt>90000||!Array.isArray(VP.G)||!VP.G.length)return null;
    var group=VP.G[VP.G.length-1], profile=boundObject(group,['poc','vah','val']);
    if(!profile||!(VP.st>0)||!Array.isArray(group.ks)||!VP.L)return null;
    var bins=group.ks.slice(0,2000).map(function(k){return {price:k*VP.st,volume:group.B[k]};})
      .filter(function(b){return numeric(b.price)!==null&&b.price>0&&numeric(b.volume)!==null&&b.volume>0;});
    if(!bins.length)return null;
    var ranked=bins.slice().sort(function(a,b){return b.volume-a.volume||a.price-b.price;});
    profile.hvn=ranked[0].price;profile.lvn=ranked[ranked.length-1].price;
    profile.bins=bins;profile.rows=bins.length;profile.total_volume=group.vol;
    profile.row_size=VP.st;profile.period=String(VP.per);profile.merged=!!VP.merge;
    profile.from_ms=VP.L[group.i0].t;profile.to_ms=VP.L[group.i1].t;
    profile.updated_at_ms=profileAt;profile.node_method='highest_and_lowest_positive_terminal_profile_bins';
    profile.classification='terminal_candle_distribution_estimate';return profile;
  }
  function numeric(x) { return typeof x === 'number' && Number.isFinite(x) ? x : null; }
  function allowed(view) {
    var b = document.querySelector('#views button[data-v="' + view + '"]');
    return !!b && !b.classList.contains('lk');
  }
  function boundObject(x, names) {
    if (!x || typeof x !== 'object') return null;
    var o = {}; names.forEach(function(k){var n = numeric(x[k]); if(n !== null)o[k] = n;});
    return Object.keys(o).length ? o : null;
  }
  function schedule(why) {
    reason = why || reason;
    if (scheduled) return;
    scheduled = true;
    setTimeout(function(){scheduled=false; emit();}, 150);
  }
  function currentSource() {
    return typeof FF === 'object' && FF.coin === S.coin && !FF.failed ? 'binance_futures' : 'hyperliquid';
  }
  function sendGoldReference(trade) {
    if(!bridge || typeof bridge.observeGoldReference!=='function')return;
    try{bridge.observeGoldReference(JSON.stringify({
      source_symbol:'XAUUSDT', market_source:'binance_futures', session_id:session+'-'+goldGeneration,
      connected:!!trade, price:trade?trade.price:null, timestamp_ms:trade?trade.stamp:null
    }));}catch(_){}
  }
  function syncGoldSocket(active) {
    if(expectedSymbol!=='XAUUSD')return;
    var socket=active==='binance_futures'&&S.coin===expectedCoin&&FF.sym==='XAUUSDT'&&
      FF.ws&&FF.ws.readyState===1&&allowed('chart')?FF.ws:null;
    if(socket===goldSocket)return;
    goldSocket=socket;goldTrade=null;goldSent=0;goldGeneration++;
    sendGoldReference(null);
  }
  function queueGoldReference(socket, trade) {
    if(expectedSymbol!=='XAUUSD')return;
    if(socket!==goldSocket)syncGoldSocket(currentSource());
    if(socket!==goldSocket)return;
    var stamp=numeric(trade.T), price=Number(trade.p);
    if(!Number.isInteger(stamp)||stamp<=0||!Number.isFinite(price)||price<=0||
        (goldTrade&&stamp<goldTrade.stamp))return;
    goldTrade={stamp:stamp,price:price};
    if(goldTimer!==null)return;
    goldTimer=setTimeout(function(){
      goldTimer=null;
      syncGoldSocket(currentSource());
      if(goldTrade&&goldTrade.stamp>=goldSent){
        sendGoldReference(goldTrade);goldSent=goldTrade.stamp;
      }
    },100);
  }
  function attach(socket, kind) {
    if (!socket || attached.has(socket)) return;
    attached.add(socket);
    socket.addEventListener('message', function(e) {
      if (typeof S !== 'object') return;
      var now=Date.now(), j, d, relevant=false;
      try {j=JSON.parse(e.data); d=j.data;} catch (_) {return;}
      var active = currentSource();
      if (kind==='binance' && typeof FF==='object' && socket===FF.ws && d &&
          (d.s === FF.sym || d.k && d.k.s === FF.sym)) {
        if((d.e==='trade'||d.e==='aggTrade') && (!d.X || d.X==='MARKET')) {
          if(numeric(d.T)>0)marketTimes.trade=Math.max(marketTimes.trade||0,d.T);
          queueGoldReference(socket,d);relevant=true;
        }
        if(d.e==='depthUpdate') {marketTimes.book=numeric(d.T)||numeric(d.E)||now;relevant=true;}
        if(d.e==='kline'&&d.k&&d.k.i===S.tf){lastKlineAt=now;marketTimes.candle=numeric(d.E)||now;relevant=true;}
      } else if(kind==='hyperliquid' && socket===ws && active==='hyperliquid') {
        if(j.channel==='trades'&&Array.isArray(d))d.forEach(function(t){if(t.coin===S.coin){marketTimes.trade=Math.max(marketTimes.trade||0,numeric(t.time)||0);relevant=true;}});
        if(j.channel==='l2Book'&&d&&d.coin===S.coin){marketTimes.book=numeric(d.time)||now;relevant=true;}
        if(j.channel==='candle'&&d&&d.s===S.coin&&d.i===S.tf){lastKlineAt=now;marketTimes.candle=now;relevant=true;}
      }
      if(relevant){events++; schedule('market_update');}
    });
    socket.addEventListener('open',function(){schedule('connection');});
    socket.addEventListener('close',function(){
      if(socket===goldSocket)syncGoldSocket(currentSource());
      schedule('connection');
    });
  }
  function totals(trades, now) {
    var day=Math.floor(now/86400000)*86400000, first=trades.length?trades[0]:null;
    if(aggregate.ref!==trades || aggregate.first!==first || trades.length<aggregate.count || aggregate.day!==day){
      aggregate={ref:trades,first:first,count:0,total:0,session:0,start:null,day:day};
    }
    for(var i=aggregate.count;i<trades.length;i++){
      var t=trades[i];if(!t||numeric(t[1])===null)continue;
      aggregate.total+=t[1];if(t[0]>=day)aggregate.session+=t[1];
      if(aggregate.start===null||t[0]<aggregate.start)aggregate.start=t[0];
    }
    aggregate.count=trades.length;
    return {delta:aggregate.session,terminal_total_delta:aggregate.total,complete:false,
      covered_from_ms:aggregate.start,session_start_ms:day,classification:'terminal_signed_notional',available:true};
  }
  function emit() {
    if(!bridge||typeof S!=='object')return;
    var now=Date.now(), valid=S.coin===expectedCoin, active=currentSource(), changed=active!==source;
    if(changed){source=active;marketTimes={};aggregate.ref=null;profileAt=0;profileCoin='';}
    var use=active==='binance_futures', sock=use&&typeof FF==='object'?FF.ws:typeof ws==='object'?ws:null;
    var access={};['chart','footprint','heat','tape','events','whales','vp','tpo','gamma'].forEach(function(v){access[v]=allowed(v);});
    var flow=valid&&access.footprint, candles=valid&&Array.isArray(S.candles)?S.candles:[], rows=flow&&Array.isArray(S.trades)?S.trades:[];
    var selected=rows.slice(-6000).filter(function(t){return Array.isArray(t)&&numeric(t[0])!==null&&numeric(t[1])!==null;});
    var start=now-3600000, recent=selected.filter(function(t){return t[0]>=start;});
    var cs=candles.slice(-1000).map(function(c){var o={t:c.t,o:+c.o,h:+c.h,l:+c.l,c:+c.c,v:+c.v};
      if(flow&&numeric(c.d)!==null)o.d=c.d;if(numeric(c.q)!==null)o.q=c.q;return o;});
    var levels=valid&&S.book&&S.book.coin===expectedCoin&&Array.isArray(S.book.levels)?S.book.levels:[[],[]];
    var step=null, grid={}, canvas=document.getElementById('cv'), height=canvas&&canvas.parentNode?canvas.parentNode.clientHeight:0;
    if(valid&&height>=50&&candles.length&&typeof nice==='function'){
      var end=Math.max(1,candles.length-(S.off||0)), start=Math.max(0,end-(S.bars||120)), visible=candles.slice(start,end);
      var lo=Math.min.apply(null,visible.map(function(c){return c.l;})), hi=Math.max.apply(null,visible.map(function(c){return c.h;}));
      var pad=(hi-lo)*.08||hi*.001||1;lo-=pad;hi+=pad;
      if((S.ys&&S.ys!==1)||S.yo){var middle=(lo+hi)/2, half=(hi-lo)/2*(S.ys||1), shift=(S.yo||0)*half*2;lo=middle-half+shift;hi=middle+half+shift;}
      var panes=S.view==='chart'&&S.mode!=='footprint'&&S.lps?S.lps.length:1;
      var ph=Math.floor((height-18)*(panes===0?.97:panes===1?.76:panes===2?.64:.54));
      if(hi>lo&&ph>0){step=nice((hi-lo)/Math.max(4,Math.floor(ph/17)))*(S.fpr||1);grid={low:lo,high:hi,height:ph,from_ms:visible[0].t,to_ms:visible[visible.length-1].t,row_multiplier:S.fpr||1};}
    }
    var profile=null;
    if(S.vpr!==seenProfile){seenProfile=S.vpr;profileSource=active;}
    if(valid&&profileSource===active)profile=boundObject(S.vpr,['poc','vah','val']);
    if(typeof VP==='object'&&VP!==seenVP){seenVP=VP;vpSource=active;}
    if(valid&&access.vp&&typeof VP==='object')profile=providerProfile(now,active)||profile;
    var tpo=valid&&access.tpo&&typeof TPO==='object'?boundObject(TPO,['poc','vah','val','n']):null;
    var gamma=valid&&expectedCoin==='BTC'&&access.gamma&&typeof GEX==='object'?boundObject(GEX,['call','put','flip','net','pain','n','at']):null;
    var ev=valid&&access.events&&typeof BE==='object'&&BE&&Array.isArray(BE.ev)?BE.ev.slice(-30).filter(function(e){return now-e.t<60000;}).map(function(e){
      return {timestamp_ms:e.t,type:String(e.k).slice(0,30),side:String(e.side).slice(0,8),price:numeric(e.px),notional:numeric(e.usd),classification:'inferred_candidate'};
    }):[];
    var whales=valid&&access.whales&&Array.isArray(S.whales)?S.whales.slice(-50).map(function(w){
      return {timestamp_ms:w.t,price:numeric(w.px),notional:numeric(w.usd),buy:!!w.buy,source:String(w.src||'Hyperliquid').slice(0,30)};
    }):[];
    var payload={origin:location.origin,symbol:expectedSymbol,coin:expectedCoin,observed_coin:String(S.coin),
      timeframe:String(S.tf),session_id:session,revision:++revision,event_count:events,captured_at_ms:now,
      market_source:valid?active:'unavailable',source_symbol:valid?(use?FF.sym:expectedCoin):'',
      connected:valid&&!!sock&&sock.readyState===1,access:access,last_price:valid&&S.last>0?numeric(S.last):null,
      trade_updated_ms:marketTimes.trade||null,book_updated_ms:marketTimes.book||null,candle_updated_ms:marketTimes.candle||null,
      live_from_ms:S.liveFrom>0?numeric(S.liveFrom):null,candles:cs,trades:recent.map(function(t){return [t[0],t[1],numeric(t[2])];}),
      trade_window_complete:!rows.length||rows.length<=6000||selected[0][0]<=now-180000,
      bids:access.heat?(levels[0]||[]).slice(0,100).map(function(x){return {price:+x.px,quantity:+x.sz};}):[],
      asks:access.heat?(levels[1]||[]).slice(0,100).map(function(x){return {price:+x.px,quantity:+x.sz};}):[],
      book_ready:valid&&(!use||!!FF.ready)&&!!levels[0]&&!!levels[0].length,
      footprint_step:step,footprint_context:grid,cvd:flow?totals(rows,now):{},profile:profile,tpo:tpo,gamma:gamma,
      book_events:ev,whales:whales,indicator_settings:boundObject(S.ip,['e1','e2','rsi'])||{},
      visible_view:String(S.view),capture_reason:valid?reason:'wrong_market'};
    try{bridge.observe(JSON.stringify(payload));}catch(_){}
  }
  function control() {
    if(typeof S!=='object')return;
    var active=currentSource();
    syncGoldSocket(active);
    if(active!==source){source=active;marketTimes={};aggregate.ref=null;profileAt=0;profileCoin='';}
    maintain(Date.now(),active);
    if(typeof ws==='object')attach(ws,'hyperliquid');
    if(typeof FF==='object')attach(FF.ws,'binance');
    var cs=S.candles||[],tr=S.trades||[],last=cs[cs.length-1];
    var signature=[S.coin,S.tf,source,S.last,cs.length,last&&last.c,last&&last.v,tr.length,
      typeof FF==='object'&&FF.ready,document.querySelectorAll('#views button.lk').length].join('|');
    if(signature!==lastSignature){lastSignature=signature;schedule('applied_state');}
  }
  if(typeof qt==='object'&&qt.webChannelTransport&&typeof QWebChannel==='function'){
    new QWebChannel(qt.webChannelTransport,function(channel){bridge=channel.objects.terminalObserver;control();});
    // The control timer discovers reconnects and async REST state changes. Live market analysis is message driven.
    setInterval(control,150);
    setInterval(function(){schedule('health');},1000);
  }
})();
