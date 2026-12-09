import {useEffect, useRef, useState} from 'react';

type Quote = {account_id?: string; symbol?: string; time_msc?: number; bid?: number|string; ask?: number|string};
type Sample = {time: number; mid: number};
const formatter = new Intl.NumberFormat(undefined, {maximumFractionDigits: 5});

export function QuoteActivity({quotes, accountId}: {quotes: Quote[]; accountId: string}) {
  const selected = quotes.find(q => q.account_id === accountId && q.symbol === 'GOLD') ??
    quotes.find(q => q.account_id === accountId && q.symbol === 'XAUUSD') ??
    quotes.find(q => q.account_id === accountId);
  const symbol = selected?.symbol;
  const [samples, setSamples] = useState<Sample[]>([]);
  const latestQuote = useRef(selected);
  latestQuote.current = selected;
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    setSamples([]);
    function append() {
      if (document.visibilityState !== 'visible') return;
      const q = latestQuote.current;
      if (!q) return;
      const time = q.time_msc;
      if (typeof time !== 'number' || Date.now() - time > 5000 || time - Date.now() > 1000) return;
      const bid = Number(q.bid), ask = Number(q.ask);
      if (!(bid > 0 && ask >= bid && Number.isFinite(ask))) return;
      setSamples(current => (current.at(-1)?.time ?? 0) >= time ? current : [...current.slice(-31), {time, mid:(bid+ask)/2}]);
    }
    append();
    const timer = window.setInterval(append, 1600);
    return () => window.clearInterval(timer);
  }, [symbol, accountId]);
  useEffect(() => {
    const ctx = canvas.current?.getContext('2d');
    if (!ctx || samples.length < 2) return;
    const width = ctx.canvas.width, height = ctx.canvas.height;
    const pad = 12, first = samples[0], last = samples[samples.length-1];
    const low = Math.min(...samples.map(point=>point.mid)), high=Math.max(...samples.map(point=>point.mid));
    const points = samples.map(point => [
      pad + (width-2*pad)*(point.time-first.time)/Math.max(1,last.time-first.time),
      height-pad-(height-2*pad)*(high===low?.5:(point.mid-low)/(high-low)),
    ]);
    ctx.clearRect(0,0,width,height);
    ctx.beginPath();
    points.forEach(([x,y], i)=>{ if(i)ctx.lineTo(x,y); else ctx.moveTo(x,y); });
    const line=ctx.createLinearGradient(0,0,width,0);
    line.addColorStop(0,'#ae93ff');
    line.addColorStop(1,'#5edbf5');
    ctx.lineWidth=2.5;
    ctx.strokeStyle=line;
    ctx.stroke();
    ctx.lineTo(width-pad,height);
    ctx.lineTo(pad,height);
    const area=ctx.createLinearGradient(0,0,0,height);
    area.addColorStop(0,'#73bef13c');
    area.addColorStop(1,'#73bef100');
    ctx.fillStyle=area;
    ctx.fill();
  }, [samples]);
  const last = samples.at(-1);
  return <section className="panel cinematic-quote" aria-label="Broker quote activity">
    <div className="panel-head"><div><h2>Broker quote activity</h2><p>{symbol ? symbol+' · bid/ask midpoint' : 'Selected MT5 account'}</p></div>
      <strong>{last ? formatter.format(last.mid) : '—'}</strong></div>
    {samples.length < 2 ? <p className="muted">Waiting for fresh broker quotes.</p> :
      <canvas ref={canvas} width={640} height={90} role="img"
        aria-label={symbol+' midpoint history · '+samples.length+' observed quotes'}/>}
  </section>;
}

