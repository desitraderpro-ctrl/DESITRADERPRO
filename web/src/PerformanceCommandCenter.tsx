import { useEffect, useRef, useState } from 'react';
import { ColorType, createChart, LineSeries, type BusinessDay } from 'lightweight-charts';

type Api = (path: string, options?: RequestInit) => Promise<any>;
type Cash = number | string | null;
type Trend = {day: string; pnl: Cash; cumulative: Cash; wins: number; closed: number; drawdown: Cash};
type Metrics = {closed:number; wins:number; losses:number; break_even:number; win_rate:number|null;
  profit_factor:Cash; gross_profit:Cash; gross_loss:Cash; net:Cash; profitability:string|null;
  average_win:Cash; average_loss:Cash; largest_win:Cash; largest_loss:Cash; average_trade:Cash;
  average_duration:number|null; max_drawdown:Cash; recovery_factor:Cash; longest_win_streak:number;
  longest_loss_streak:number; commission:Cash; swap:Cash; fees:Cash; history:Trend[]};
type Group = {group:string; closed:number; net:Cash};
type Account = {id:string; name:string; mode:string; connected:boolean; currency:string|null;
  floating:Cash; balance:Cash; equity:Cash; open_positions:number|null; profitable_positions:number|null;
  losing_positions:number|null; snapshot_at?:string; metrics:Metrics; instrument:Group[]; strategy:Group[];
  exits:Group[]; periods:Record<'today'|'week'|'month',Cash>; all_history_net:Cash;
  coverage_since:number|null; coverage_until:number|null;
  micro_profit_enabled:boolean; micro_profit_min_net:number; trailing_enabled:boolean; basket_entries_enabled:boolean};
type Report = {
  accounts: Account[];
  totals: {mode:string;currency:string;metrics:Metrics;ea_metrics?:Metrics;session:Group[]}[];
  binance: {id:string;name:string;mode:string;product:string;connected:boolean;snapshot_at:string|null;
    positions:{symbol:string;side:string;unrealized:string}[]|null;
    balances:{asset:string;wallet:string;equity:Cash}[]|null;
    income:{symbol:string;asset:string;realized:Cash;commission:Cash;funding:Cash;net:Cash;records:number}[];
    income_coverage:{since:number;until:number;complete:boolean}|null}[];
  gold_baskets: {id:string;account_id:string;state:string;broker_symbol:string;positions:number;
    reason:string|null;floating:Cash;realized:Cash;micro_closes:number;close_fills:number;close_failures:number}[];
  accuracy: {cards:{name:string;signals:number|null;executed:number|null;evaluated:number;correct:number;
    incorrect:number;accuracy:number|null;sides:Record<string,{evaluated:number;correct:number}>;
    calibration_samples?:number;brier_score?:number|null}[];
    minimum_sample:number;mapped_sample_limit:number};
  execution: {entry_attempts:number;entry_confirmed:number;entry_filled?:number;
    latency:Record<string,{samples:number;mean_ms:number}>};
};

const rangeLabels = ['Today','Last 7 days','Last 30 days','Last 90 days','All available history','Custom dates'] as const;
type Range = typeof rangeLabels[number];
const chartLabels = ['Cumulative net P&L','Daily P&L','Weekly P&L','Monthly P&L','Win rate','Drawdown'] as const;
type ChartLabel = typeof chartLabels[number];
const decimal = (value:Cash) => value == null ? 'Unavailable' :
  Number(value).toLocaleString(undefined,{maximumFractionDigits:4,minimumFractionDigits:2});
const money = (value:Cash, currency:string|null) => value == null ? 'Unavailable' :
  [decimal(value),currency].filter(Boolean).join(' ');
const pct = (value:number|null) => value == null ? 'Unavailable' : `${value.toFixed(1)}%`;
const count = (value:number|null) => value == null ? 'Unavailable' : value.toLocaleString();
const words = (value:string) => value.replaceAll('_',' ');

function dateRange(range:Range, start:string, end:string) {
  if (range === 'All available history') return {since:0,until:0};
  if (range === 'Custom dates') {
    if (!start || !end || start > end) return null;
    const last = new Date(end+'T00:00:00');
    last.setDate(last.getDate()+1);
    return {since:new Date(start+'T00:00:00').getTime(),until:last.getTime()};
  }
  const first = new Date();
  first.setHours(0,0,0,0);
  const days = {'Today':1,'Last 7 days':7,'Last 30 days':30,'Last 90 days':90}[range];
  first.setDate(first.getDate()-days+1);
  return {since:first.getTime(),until:0};
}

function Chart({history,label}:{history:Trend[];label:ChartLabel}) {
  const container = useRef<HTMLDivElement>(null);
  const chart = useRef<ReturnType<typeof createChart>|null>(null);
  const line = useRef<ReturnType<ReturnType<typeof createChart>['addSeries']>|null>(null);
  const buckets = new Map<string,number>();
  for (const point of history) {
    let key=point.day;
    if (label==='Monthly P&L') key=point.day.slice(0,7)+'-01';
    if (label==='Weekly P&L') {
      const date=new Date(point.day+'T00:00:00Z');
      date.setUTCDate(date.getUTCDate()-(date.getUTCDay()+6)%7);
      key=date.toISOString().slice(0,10);
    }
    const values = {'Cumulative net P&L':point.cumulative,'Daily P&L':point.pnl,'Weekly P&L':point.pnl,
      'Monthly P&L':point.pnl,'Win rate':100*point.wins/point.closed,'Drawdown':point.drawdown};
    buckets.set(key,Number(values[label])+(label==='Weekly P&L'||label==='Monthly P&L' ? buckets.get(key)??0 : 0));
  }
  const points=[...buckets].map(([day,value])=>({time:day as unknown as BusinessDay,value}));
  const hasData=points.length>1;
  useEffect(()=>{
    if(!hasData||!container.current)return;
    const instance=createChart(container.current,{autoSize:true,height:230,
      layout:{background:{type:ColorType.Solid,color:'#101a2b'},textColor:'#c1cde0'},
      grid:{vertLines:{color:'#24334a'},horzLines:{color:'#24334a'}}});
    chart.current=instance;
    line.current=instance.addSeries(LineSeries,{color:'#5cc7f0',lineWidth:2});
    return ()=>{instance.remove();chart.current=null;line.current=null;};
  },[hasData]);
  useEffect(()=>{
    if(line.current){line.current.setData(points);chart.current?.timeScale().fitContent();}
  },[history,label,hasData]);
  return <>
    {hasData&&<div ref={container} className="performance-chart" role="img" aria-label={label}/>}
    {!hasData&&<p className="muted">{points.length ? 'One period available.' : 'No reconciled history in this range.'}</p>}
    {points.length>0&&<details><summary>Chart values</summary><table><thead><tr><th>Period (UTC)</th><th>{label}</th></tr></thead>
      <tbody>{[...buckets].slice(-30).map(([day,value])=><tr key={day}><td>{day}</td><td>{decimal(value)}</td></tr>)}</tbody></table></details>}
  </>;
}

function Facts({facts}:{facts:[string,string|number][]}) {
  return <dl className="execution-facts">{facts.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}

function Breakdown({label,rows,currency}:{label:string;rows:Group[];currency:string|null}) {
  if (!rows.length) return null;
  return <details><summary>{label}</summary><table><thead><tr><th>Group</th><th>Closed</th><th>Net P&amp;L</th></tr></thead>
    <tbody>{rows.map(row=><tr key={row.group}><td>{words(row.group)}</td><td>{row.closed}</td>
      <td>{money(row.net,currency)}</td></tr>)}</tbody></table></details>;
}

export function PerformanceCommandCenter({api}:{api:Api}) {
  const [range,setRange]=useState<Range>('Last 30 days');
  const [start,setStart]=useState(''),[end,setEnd]=useState('');
  const [horizon,setHorizon]=useState(30),[criterion,setCriterion]=useState('direction');
  const [chart,setChart]=useState<ChartLabel>('Cumulative net P&L');
  const [group,setGroup]=useState('');
  const [result,setResult]=useState<{key:string; data:Report}>(),[error,setError]=useState('');
  const selectedRange=dateRange(range,start,end);
  const key=selectedRange ? new URLSearchParams({...Object.fromEntries(Object.entries(selectedRange).map(([k,v])=>[k,String(v)])),
    horizon:String(horizon),criterion}).toString() : '';
  const data=result?.key===key ? result.data : undefined;
  useEffect(()=>{
    if(!key)return;
    setError('');
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    const load=async()=>{
      let nextPoll=15000;
      try {
        const value:Report | {refreshing:true}=await api('/performance?'+key,{signal:controller.signal});
        if (!controller.signal.aborted) {
          if ('refreshing' in value) {
            setError('');
            nextPoll=2500;
            return;
          }
          if(!Array.isArray(value.accounts)) throw new Error('Performance data is unavailable');
          setResult({key,data:value}); setError('');
        }
      } catch(e) {if(!controller.signal.aborted)setError((e as Error).message);}
      finally {if(!controller.signal.aborted)timer=setTimeout(load,nextPoll);}
    };
    void load();
    return ()=>{controller.abort();clearTimeout(timer);};
  },[api,key]);
  const bucket = data?.totals.find(row=>row.mode+row.currency===group) ?? data?.totals[0];
  const totals = bucket?.metrics;
  const finalSignals = data?.accuracy.cards.find(card=>card.name==='Final Department C signals');
  const accountMap=new Map(data?.accounts.map(account=>[account.id,account]));
  return <section className="panel performance-panel" aria-labelledby="performance-heading">
    <div className="panel-head"><div><h2 id="performance-heading">EA performance</h2>
      <p>Broker-confirmed trades and recorded signal outcomes</p></div></div>
    <div className="filter-row">
      <label className="field"><span>Performance period</span><select value={range} onChange={e=>setRange(e.target.value as Range)}>
        {rangeLabels.map(label=><option key={label}>{label}</option>)}</select></label>
      {range==='Custom dates'&&<>
        <label className="field"><span>Start date</span><input type="date" value={start} onChange={e=>setStart(e.target.value)}/></label>
        <label className="field"><span>End date</span><input type="date" value={end} onChange={e=>setEnd(e.target.value)}/></label>
      </>}
      {data&&<label className="field"><span>MT5 mode and currency</span><select value={bucket ? bucket.mode+bucket.currency : ''}
        onChange={e=>setGroup(e.target.value)}>{!bucket&&<option value="">No currency recorded</option>}
        {data.totals.map(row=><option key={row.mode+row.currency} value={row.mode+row.currency}>{row.mode} · {row.currency}</option>)}
      </select></label>}
    </div>
    {error&&key&&<p role="status" className="form-error">{error}</p>}
    {!key&&<p role="status">Select a valid date range.</p>}
    {key&&!data&&!error&&<p role="status">Loading reconciled performance…</p>}
    {data&&<>
      <section aria-label="Performance overview"><Facts facts={[
        ['Connected accounts',data.accounts.filter(a=>a.connected).length+data.binance.filter(a=>a.connected).length],
        ['MT5 confirmed entry requests',data.execution.entry_confirmed],
        ['MT5 entries with confirmed fills',count(data.execution.entry_filled??null)],
        ['MT5 entry confirmation rate',data.execution.entry_attempts ? pct(100*data.execution.entry_confirmed/data.execution.entry_attempts)+' · '+data.execution.entry_attempts+' requests' : 'Unavailable'],
        [criterion==='direction'?'Final signal direction accuracy':'Final signal target-first rate',
          finalSignals ? pct(finalSignals.accuracy)+' · '+finalSignals.evaluated+' evaluated' : 'Unavailable'],
      ]}/></section>
      {totals&&bucket&&<section aria-label="MT5 realized performance">
        <h3>{bucket.mode} · {bucket.currency}</h3>
        {bucket.ea_metrics&&<Facts facts={[
          ['EA-attributed realized net',money(bucket.ea_metrics.net,bucket.currency)],
          ['EA-attributed win rate',pct(bucket.ea_metrics.win_rate)+' · '+bucket.ea_metrics.closed+' closed'],
        ]}/>}
        <h4>All reconciled broker positions</h4>
        <Facts facts={[
          ['Realized net P&L',money(totals.net,bucket.currency)],['Profitability',totals.profitability??'Unavailable'],
          ['Closed positions',totals.closed],['Winning / losing / break-even',`${totals.wins} / ${totals.losses} / ${totals.break_even}`],
          ['Win rate',pct(totals.win_rate)+' · '+totals.closed+' closed'],
          ['Gross winnings',money(totals.gross_profit,bucket.currency)],['Gross losses',money(totals.gross_loss,bucket.currency)],
          ['Profit factor',totals.profit_factor==null?'Unavailable without gross losses':decimal(totals.profit_factor)],
          ['Maximum realized drawdown',money(totals.max_drawdown,bucket.currency)],
          ['Recovery factor',decimal(totals.recovery_factor)],
          ['Average winning / losing trade',money(totals.average_win,bucket.currency)+' / '+money(totals.average_loss,bucket.currency)],
          ['Largest gain / loss',money(totals.largest_win,bucket.currency)+' / '+money(totals.largest_loss,bucket.currency)],
          ['Average trade',money(totals.average_trade,bucket.currency)],
          ['Average duration',totals.average_duration==null?'Unavailable':totals.average_duration.toFixed(1)+' s'],
          ['Longest win / loss streak',`${totals.longest_win_streak} / ${totals.longest_loss_streak}`],
          ['Commission',money(totals.commission,bucket.currency)],['Swap',money(totals.swap,bucket.currency)],['Fees',money(totals.fees,bucket.currency)],
        ]}/>
        <label className="field"><span>Performance chart</span><select value={chart} onChange={e=>setChart(e.target.value as ChartLabel)}>
          {chartLabels.map(label=><option key={label}>{label}</option>)}</select></label>
        <Chart history={totals.history} label={chart}/>
        <Breakdown label="Trading sessions (UTC)" rows={bucket.session} currency={bucket.currency}/>
      </section>}
      <section aria-label="Live account performance"><h3>Live account performance</h3>
        {!data.accounts.length&&!data.binance.length&&<p className="muted">No broker or exchange accounts available.</p>}
        <div className="content-grid">{data.accounts.map(account=><article className="account-card" key={account.id}>
          <h4>{account.name} · MT5 {account.mode}</h4><Facts facts={[
            ['Connection',account.connected?'Connected':'Disconnected'],['Balance',money(account.balance,account.currency)],
            ['Equity',money(account.equity,account.currency)],['Floating P&L',money(account.floating,account.currency)],
            ['Open / profitable / losing',`${count(account.open_positions)} / ${count(account.profitable_positions)} / ${count(account.losing_positions)}`],
            ['Today · UTC',money(account.periods.today,account.currency)],['This week · UTC',money(account.periods.week,account.currency)],
            ['This month · UTC',money(account.periods.month,account.currency)],['Recorded history',money(account.all_history_net,account.currency)],
            ['Realized in selected range',money(account.metrics.net,account.currency)],
          ]}/>
          <Breakdown label="By instrument" rows={account.instrument} currency={account.currency}/>
          <Breakdown label="By strategy" rows={account.strategy} currency={account.currency}/>
          <Breakdown label="By exit reason" rows={account.exits} currency={account.currency}/>
          {account.coverage_since!=null&&account.coverage_until!=null&&<p className="muted">Broker history requested from
            {' '+new Date(account.coverage_since).toLocaleDateString()} through {new Date(account.coverage_until).toLocaleDateString()}.</p>}
        </article>)}
        {data.binance.map(account=><article className="account-card" key={account.id}><h4>{account.name} · Binance {account.product} {account.mode}</h4>
          <Facts facts={[
            ['Connection',account.connected?'Connected':'Disconnected'],['Exchange snapshot',account.snapshot_at ? new Date(account.snapshot_at).toLocaleString():'Unavailable'],
            ['Open positions',count(account.positions?.length??null)],
            ['Exchange income coverage',account.income_coverage
              ? `${new Date(account.income_coverage.since).toLocaleDateString()} – ${new Date(account.income_coverage.until).toLocaleDateString()}${account.income_coverage.complete?'':' · Partial records'}`
              : account.product==='USDM'?'Awaiting exchange income history':'No reconciled income ledger for this product'],
          ]}/>
          {(account.positions??[]).map(position=><p key={position.symbol+position.side}>{position.symbol} {position.side} · Floating {decimal(position.unrealized)}</p>)}
          {(account.balances??[]).map(balance=><p key={balance.asset}>{balance.asset} · Wallet {decimal(balance.wallet)}{balance.equity!=null ? ' · Equity '+decimal(balance.equity):''}</p>)}
          {!!account.income?.length&&<details><summary>Exchange-posted income by instrument</summary>
            {account.income.map(row=><div key={row.symbol+row.asset}><h5>{row.symbol} · {row.asset}</h5><Facts facts={[
              ['Realized P&L',money(row.realized,row.asset)],['Commission',money(row.commission,row.asset)],
              ['Funding',money(row.funding,row.asset)],['Net posted income',money(row.net,row.asset)],['Ledger records',row.records],
            ]}/></div>)}</details>}
        </article>)}</div>
      </section>
      <section aria-label="AI signal performance"><h3>AI signal performance</h3>
        <div className="filter-row"><label className="field"><span>Evaluation horizon</span>
          <select value={horizon} onChange={e=>setHorizon(Number(e.target.value))}>{[15,30,60].map(n=><option key={n} value={n}>{n} seconds</option>)}</select></label>
          <label className="field"><span>Outcome criteria</span><select value={criterion} onChange={e=>setCriterion(e.target.value)}>
            <option value="direction">Direction at horizon</option><option value="target_first">First target versus stop</option>
          </select></label></div>
        <p className="muted">Accuracy uses forward MT5 quotes and appears after {data.accuracy.minimum_sample} evaluated outcomes.
          Forward-path analysis uses up to {data.accuracy.mapped_sample_limit} mapped signals per report.</p>
        <div className="content-grid">{data.accuracy.cards.map(card=><article key={card.name} className="account-card"><h4>{card.name}</h4>
          <Facts facts={[
            ['Recorded signals',count(card.signals)],['Signals with confirmed fills',count(card.executed)],['Evaluated',card.evaluated],
            ['Signal-to-fill conversion',card.signals&&card.executed!=null ? pct(100*card.executed/card.signals) : 'Unavailable'],
            ['Correct / incorrect',`${card.correct} / ${card.incorrect}`],['Accuracy',pct(card.accuracy)],
            ['BUY correct / evaluated',`${card.sides.BUY.correct} / ${card.sides.BUY.evaluated}`],
            ['SELL correct / evaluated',`${card.sides.SELL.correct} / ${card.sides.SELL.evaluated}`],
            ...(card.calibration_samples!=null ? [['Confidence calibration · Brier score',
              card.brier_score==null?'Unavailable · '+card.calibration_samples+' samples':
              card.brier_score.toFixed(3)+' · '+card.calibration_samples+' samples'] as [string,string]] : []),
          ]}/></article>)}</div>
      </section>
      <section aria-label="MT5 Gold Basket performance"><h3>MT5 Gold Basket performance</h3>
        <div className="content-grid">{data.accounts.map(account=><article key={account.id} className="account-card">
          <h4>{account.name} · {account.mode}</h4><Facts facts={[
            ['Micro-profit auto close',account.micro_profit_enabled?'On':'Off'],
            ['Minimum estimated net',money(account.micro_profit_min_net,account.currency)],
            ['Trailing stop setting',account.trailing_enabled?'On':'Off'],
            ['New basket entries',account.basket_entries_enabled?'Enabled · subject to broker and signal checks':'Off'],
          ]}/></article>)}</div>
        {data.gold_baskets.length?<div className="performance-table" tabIndex={0} aria-label="Basket performance table">
          <table><thead><tr><th>Basket</th><th>Account</th><th>Open</th><th>Floating P&amp;L</th><th>Realized P&amp;L</th><th>Micro closures</th><th>Close fills</th><th>Rejected closes</th></tr></thead>
          <tbody>{data.gold_baskets.map(basket=>{const account=accountMap.get(basket.account_id);return <tr key={basket.id}>
            <td>{basket.broker_symbol} · {basket.id.slice(0,8)}<br/>{words(basket.state)}</td><td>{account?.name??'Unknown'}</td>
            <td>{basket.positions}</td><td>{money(basket.floating,account?.currency??null)}</td><td>{money(basket.realized,account?.currency??null)}</td>
            <td>{basket.micro_closes}</td><td>{basket.close_fills}</td><td>{basket.close_failures}</td></tr>;})}</tbody></table>
        </div>:<p className="muted">No active baskets or micro-profit results in this range.</p>}
      </section>
      <section aria-label="Execution performance"><h3>Measured execution performance</h3>
        {Object.entries(data.execution.latency).length?<Facts facts={Object.entries(data.execution.latency).map(([stage,measurement])=>
          [words(stage.replace(/_ms$/,'')),`${measurement.mean_ms.toFixed(1)} ms · ${measurement.samples} samples`])}/>:
          <p className="muted">No measured execution latencies in this range.</p>}
      </section>
    </>}
  </section>;
}
