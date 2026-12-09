import {memo, useEffect, useMemo, useRef, useState, type CSSProperties} from 'react';
import {
  ArrowUpRight, AudioLines, CandlestickChart, CircuitBoard, Clock, Crosshair,
  Fingerprint, Layers3, Network, Radar, ShieldCheck, Waves, Zap,
} from 'lucide-react';
import strategies from './cinematic-strategies.json';
import media from './cinematic-media.json';

type GraphicsMode = 'ultra' | 'balanced' | 'performance';
const MODES: GraphicsMode[] = ['ultra', 'balanced', 'performance'];
const preferenceKey = 'dtp.graphics-preference';

export function useGraphicsQuality() {
  const [mode, setMode] = useState<GraphicsMode>(() => {
    try {
      const saved = localStorage.getItem(preferenceKey) as GraphicsMode;
      if (MODES.includes(saved)) return saved;
    } catch { /* The visual preference is optional. */ }
    return 'balanced';
  });
  const [reduced, setReduced] = useState(() => matchMedia('(prefers-reduced-motion: reduce)').matches);
  const [hidden, setHidden] = useState(() => document.visibilityState !== 'visible');
  const [pressure, setPressure] = useState(false);
  useEffect(() => {
    try {localStorage.setItem(preferenceKey, mode);} catch { /* Rendering stays available. */ }
  }, [mode]);
  useEffect(() => {
    const query = matchMedia('(prefers-reduced-motion: reduce)');
    const changeMotion = () => setReduced(query.matches);
    const changeVisibility = () => setHidden(document.visibilityState !== 'visible');
    query.addEventListener('change', changeMotion);
    document.addEventListener('visibilitychange', changeVisibility);
    return () => {
      query.removeEventListener('change', changeMotion);
      document.removeEventListener('visibilitychange', changeVisibility);
    };
  }, []);
  useEffect(() => {
    if (mode === 'performance' || reduced || hidden || !window.PerformanceObserver?.supportedEntryTypes.includes('longtask')) return;
    let load = 0;
    let calm = 0;
    const observer = new PerformanceObserver(list => {
      load += list.getEntries().reduce((sum, entry) => sum + entry.duration, 0);
    });
    observer.observe({entryTypes: ['longtask']});
    const timer = window.setInterval(() => {
      calm = load > 500 ? 0 : calm + 1;
      if (load > 500) setPressure(true);
      else if (calm >= 3) setPressure(false);
      load = 0;
    }, 5000);
    return () => {observer.disconnect(); window.clearInterval(timer);};
  }, [mode, reduced, hidden]);
  const deviceLimited = (navigator.hardwareConcurrency || 8) <= 4;
  const effective = reduced || mode === 'performance' || pressure ? 'performance'
    : deviceLimited && mode === 'ultra' ? 'balanced' : mode;
  return {mode, setMode, effective, hidden};
}

export function GraphicsPreferences({mode, setMode, effective}: ReturnType<typeof useGraphicsQuality>) {
  return <section className="panel cinematic-preferences">
    <div className="panel-head"><div><h2>Graphics quality</h2><p>Controls banner animation, background video and visual effects on this device.</p></div></div>
    <div className="settings-content">
      <label className="field">Visual performance mode
        <select value={mode} onChange={event => setMode(event.target.value as GraphicsMode)}>
          <option value="ultra">Ultra</option>
          <option value="balanced">Balanced</option>
          <option value="performance">Performance</option>
        </select>
      </label>
      <p className="muted">Effective mode · {effective.charAt(0).toUpperCase() + effective.slice(1)}</p>
      {!!Object.keys(media).length && <details><summary>Media credits</summary><ul>
        {Object.entries(media as Record<string, {title:string; creator:string; source:string; license:string; licenseUrl:string}>).map(([key, asset]) =>
          <li key={key}><a href={asset.source} target="_blank" rel="noreferrer">{asset.title}</a> · {asset.creator} · <a href={asset.licenseUrl} target="_blank" rel="noreferrer">{asset.license}</a> · optimized for display</li>)}
      </ul></details>}
    </div>
  </section>;
}

const themes: Record<string, 'core' | 'market' | 'vault'> = {
  'Command Center': 'core', 'Institutional AI': 'core', 'Department C': 'vault',
  'Markets': 'market', 'Order Flow': 'market', 'Signals': 'market', 'Strategy Lab': 'market',
  'AI Basket Engine': 'market', 'Positions': 'market', 'Profit Exit Monitor': 'market',
  'Brokers & Accounts': 'vault', 'Live Execution': 'vault', 'Risk Center': 'vault',
  'Compounding': 'vault', 'System Health': 'core', 'Settings & Audit': 'core', 'Support': 'core',
};

type Banner = {file: string; framing?: 'portrait' | 'square' | 'full'; focus?: string};

const banners: Record<string, Banner> = {
  'Command Center': {file:'charging-bull', framing:'portrait', focus:'50% 46%'},
  'Brokers & Accounts': {file:'exchange-bull-bear', focus:'65% 46%'},
  'Markets': {file:'candlesticks'},
  'Institutional AI': {file:'signal-robot', framing:'full'},
  'Department C': {file:'broker-robot', focus:'22% 33%'},
  'Order Flow': {file:'red-market', focus:'38% 56%'},
  'AI Basket Engine': {file:'basket-bull', framing:'square', focus:'60% 48%'},
  'Signals': {file:'candlesticks', focus:'55% 62%'},
  'Live Execution': {file:'broker-robot', focus:'25% 46%'},
  'Positions': {file:'red-market', focus:'60% 60%'},
  'Profit Exit Monitor': {file:'candlesticks', focus:'80% 56%'},
  'Compounding': {file:'candlesticks', focus:'25% 36%'},
  'Risk Center': {file:'exchange-bull-bear', focus:'50% 52%'},
  'Strategy Lab': {file:'market-clash', framing:'full'},
  'System Health': {file:'holographic-terminal', focus:'50% 54%'},
  'Settings & Audit': {file:'holographic-terminal', focus:'23% 29%'},
  'Support': {file:'broker-robot', focus:'26% 42%'},
};
const binanceBanner: Banner = {file:'bitcoin', focus:'54% 56%'};

export function CinematicBackdrop({page, quality, binance}: {
  page:string; quality: ReturnType<typeof useGraphicsQuality>; binance:boolean;
}) {
  const theme = themes[page] ?? 'core';
  const banner = binance ? binanceBanner : banners[page];
  const {effective, hidden} = quality;
  const approved = (media as Record<string, {file:string; kind:'image'|'video'}>)[theme];
  const builtIn = '/cinematic/' + theme + '.webp';
  const fallback = approved?.kind === 'image' ? approved.file : builtIn;
  const artwork = banner && '/cinematic/banners/' + banner.file;
  const still = artwork ? artwork + '.webp' : fallback;
  const videoSource = page === 'Command Center' ? '/cinematic/core-orbit.webm'
    : !banner && approved?.kind === 'video' ? approved.file : undefined;
  const element = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const target = element.current;
    if (!target) return;
    if (!window.IntersectionObserver) {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting));
    observer.observe(target);
    return () => observer.disconnect();
  }, []);
  const image = artwork && visible && !hidden && effective !== 'performance' ? artwork + '.gif' : still;
  const video = visible && !hidden && effective === 'ultra' && videoSource;
  return <div ref={element} className="cinematic-backdrop" aria-hidden="true"
    data-banner={banner?.file} data-framing={banner?.framing}>
    {video && <video src={video} autoPlay muted loop playsInline
      preload="none" onError={event => {event.currentTarget.hidden = true;}}/>}
    <img key={still} src={image} alt="" style={{objectPosition:banner?.focus}}
      decoding="async" loading={page === 'Command Center' ? 'eager' : 'lazy'}
      onError={event => {
        const target = event.currentTarget;
        const failed = target.getAttribute('src');
        if (failed === builtIn) return;
        target.src = failed === fallback ? builtIn : failed === still ? fallback : still;
      }}/>
  </div>;
}

const roles = [
  {pattern: /risk|validat|protect|stop|quality|health|spread|cost|permission|compliance|guard/, asset:'validation', icon:ShieldCheck},
  {pattern: /order|execut|fill|trade manager/, asset:'execution', icon:Zap},
  {pattern: /time|session|sync|alignment|calendar/, asset:'timing', icon:Clock},
  {pattern: /sweep|liquid|volume|vwap|imbalance|order.?flow/, asset:'flow', icon:Waves},
  {pattern: /moment|ema|rsi|volatil|accel|exhaust|bollinger/, asset:'momentum', icon:AudioLines},
  {pattern: /forecast|predict|learn|adapt|outcome|probability/, asset:'forecast', icon:Network},
  {pattern: /candle|price|chart|wick|ohlc/, asset:'structure', icon:CandlestickChart},
  {pattern: /signal|revers|breakout|detect|scan|retest/, asset:'signal', icon:Radar},
  {pattern: /structure|support|resist|trend|range|fvg|fibonacci/, asset:'structure', icon:Layers3},
  {pattern: /research|researcher|news|fundament|sentiment/, asset:'research', icon:Crosshair},
  {pattern: /fusion|context|data|decision|evidence/, asset:'core', icon:CircuitBoard},
];
const fallbackRole = {asset:'core', icon: Fingerprint};

function hash(value: string) {
  let result = 2166136261;
  for (const character of value) result = Math.imul(result ^ character.charCodeAt(0), 16777619);
  return result >>> 0;
}
const processing = new Set(['PROCESSING', 'ANALYZING', 'EVALUATING', 'VALIDATING', 'EXECUTING', 'GENERATING_SIGNAL']);
const active = new Set(['RUNNING', 'ACTIVE', 'STREAMING', 'MONITORING']);
const failed = new Set(['ERROR', 'FAILED', 'FAILURE', 'FAULT']);
const success = new Set(['APPROVED', 'PASSED', 'CONFIRMED', 'COMPLETED', 'SUCCESS', 'SUCCEEDED', 'VALIDATED']);

export const AgentPortrait = memo(function AgentPortrait({id, name, department, status, fresh = true, compact = false}: {
  id: string; name: string; department: 'a' | 'b' | 'c' | 'research'; status?: string; fresh?: boolean; compact?: boolean;
}) {
  const style = useMemo(() => {
    const seed = hash(department + ':' + id);
    const base = {a:206, b:176, c:271, research:33}[department];
    const role = roles.find(item => item.pattern.test((id + ' ' + name).toLowerCase())) ?? fallbackRole;
    return {role, vars: {
      '--identity-hue': base + (seed % 51) - 25,
      '--portrait-rotate': ((seed >>> 8) % 45 - 22) + 'deg',
      '--portrait-origin': (43 + (seed >>> 16) % 15) + '%',
      '--portrait-seam': (9 + (seed >>> 24) % 54) + 'deg',
      '--portrait-hue': ((seed >>> 12) % 58 - 29) + 'deg',
    } as CSSProperties};
  }, [id, name, department]);
  const current = typeof status === 'string' ? status.toUpperCase() : undefined;
  const state = current && failed.has(current) ? 'error'
    : !fresh || !current ? 'quiet'
    : processing.has(current) ? 'processing'
    : active.has(current) ? 'active'
    : success.has(current) ? 'success' : 'quiet';
  const Symbol = style.role.icon;
  return <span className={'agent-portrait' + (compact ? ' agent-portrait-small' : '')} style={style.vars}
    data-agent-state={state} data-agent-department={department} aria-hidden="true">
    <img src={'/cinematic/' + style.role.asset + '.webp'} alt="" loading="lazy" decoding="async"
      width={64} height={64}/>
    <span className="agent-portrait-symbol"><Symbol size={compact ? 12 : 16}/></span>
    <span className="agent-portrait-activity"/>
  </span>;
});

type Specialist = {key:string; label:string; status?:string; available?:boolean};
export const strategyRegistry: Record<string, Specialist[]> = strategies;

export function AgentSpecialists({agent, specialists, fresh}: {agent:string; specialists?: Specialist[]; fresh:boolean}) {
  const items = specialists?.length ? specialists : strategyRegistry[agent] ?? [];
  return items.length ? <ul className="cinematic-specialists">{items.map(child =>
    <li key={child.key}>
      <AgentPortrait id={child.key} name={child.label} department="a" status={child.status} fresh={fresh && child.available !== false} compact/>
      <span>{child.label}<small>{fresh && child.status ? child.status.replaceAll('_',' ') : 'Waiting for telemetry'}</small></span>
    </li>)}</ul> : null;
}

export function DepartmentLinks({open}: {open: (department: 'a'|'b'|'c') => void}) {
  return <section className="cinematic-departments" aria-label="AI departments">
    {([
      ['a','Strategy intelligence','Terminal scalping and specialist evidence','signal'],
      ['b','Market intelligence','News Hunter FX and market observations','flow'],
      ['c','Broker intelligence','XAUUSD diagnostics and signal validation','forecast'],
    ] as const).map(([department, title, caption, asset]) =>
      <button key={department} type="button" data-department={department} onClick={() => open(department)}>
        <img src={'/cinematic/' + asset + '.webp'} alt="" width={80} height={80} loading="lazy" decoding="async"/>
        <span><small>Department {department.toUpperCase()}</small><strong>{title}</strong><span>{caption}</span></span>
        <ArrowUpRight size={17} aria-hidden="true"/>
      </button>
    )}
  </section>;
}


