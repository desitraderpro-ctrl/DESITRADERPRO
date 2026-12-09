import { type Page, type WebSocketRoute } from '@playwright/test';
import { test, expect } from './support/isolated';

// Mocked presentation records remain isolated from every live ingestion endpoint.
const when = 1794894600000;
const agentNames = ['Data Capture', 'Footprint', 'Delta & CVD', 'Absorption', 'DOM Intelligence',
  'Volume Profile', 'Market Structure', 'Data Validation', 'Signal Filtering', 'Final Decision'];
const ids = ['capture', 'footprint', 'delta', 'absorption', 'dom', 'profile', 'structure', 'validation', 'filtering', 'decision'];
function observation(id: string, tier: string, status: string, direction: string | null = 'BUY') {
  return { id, source: 'heatcharting', symbol: 'XAUUSD', bias: direction || 'BUY', tier, status, direction,
    timeframe: 'M1', entry: 2400.2, stop: 2399, targets: [{ price: 2402, basis: 'TEST_ONLY_PROFILE' }],
    risk_reward: [1.5], confidence: 80, timestamp_ms: when, updated_ms: when,
    explanation: ['ISOLATED_TEST: observed evidence'], data_quality: 'VERIFIED_EXECUTION',
    evidence: {}, metrics: {}, history: [{ status, timestamp_ms: when }],
    agent_evidence: { footprint: { agent: 'footprint', status: 'RUNNING', available: true, approved: true,
      reasons: ['TEST_ONLY stacked imbalance confirmed'], source: 'heatcharting', event_id: id,
      duration_ms: .1, details: { buy_stack: 3 } },
      dom: { agent: 'dom', status: 'WAITING', available: false, approved: false,
        reasons: ['Book input unavailable'], source: 'heatcharting', event_id: id } },
  };
}
function snapshot() {
  return { analysis_only: true,
    sources: [{ source: 'heatcharting', label: 'HeatCharting', status: 'TEST_REPLAY_ONLY',
      fields: { quote: true, trade: true, book: false, reference: true },
      field_health: { quote: 'LIVE', trade: 'LIVE', book: 'UNAVAILABLE', reference: 'STALE' }, last_event_ms: when }],
    signals: [observation('buy-a', 'A', 'CONFIRMED'), observation('sell-a', 'A', 'CONFIRMED', 'SELL'),
      observation('pending', 'A', 'DEVELOPING', null), observation('momentum', 'B', 'CONFIRMED'),
      observation('profile', 'C', 'CONFIRMED'), observation('old', 'B', 'EXPIRED')],
    agents: ids.map((id, index) => ({ id, name: agentNames[index], status: index === 4 ? 'WAITING' : 'RUNNING',
      events_received: 10, events_processed: index === 4 ? 0 : 10, candidates: 4, rejected: 1, confirmed: 2,
      errors: 0, reason: index === 4 ? 'Genuine book input unavailable' : 'ISOLATED_TEST event processed',
      latency_ms: .12, last_success_ms: index === 4 ? null : when })),
    pipeline: { events_received: 10, events_processed: 10, candidate_signals: 4, rejected_signals: 1, confirmed_signals: 2 },
    rejected_signals: [{ id: 'rejected-one', source: 'heatcharting', event_id: 'quality-event', bias: 'BUY',
      tier: 'A', timestamp_ms: when, confidence: 30, entry: 2400.2, stop: 2399,
      reasons: ['Mandatory structural response absent'], agent_decisions: {
        filtering: { agent: 'filtering', available: true, approved: false, status: 'RUNNING',
          reasons: ['Insufficient independent evidence'], event_id: 'quality-event', source: 'heatcharting',
          duration_ms: .08, details: { required_groups: 3, observed_groups: 2 } } } }],
    audit: [{ signal_id: 'buy-a', event_id: 'first', source: 'heatcharting', stage: 'PUBLISHED',
      timestamp_ms: when, reason: 'TEST_ONLY validated evidence' }],
    latency: {}, performance: {}, config: { min_confidence: 60 },
  };
}
async function host(page: Page, get: () => any, sockets: WebSocketRoute[] = []) {
  await page.routeWebSocket('**/api/v1/institutional/stream', socket => { sockets.push(socket); socket.send(JSON.stringify(get())); });
  await page.route('**/api/v1/**', async route => {
    const endpoint = new URL(route.request().url()).pathname;
    await route.fulfill({ json: endpoint.endsWith('/auth/status') ? { authenticated: true, role: 'operator' }
      : endpoint.endsWith('/institutional/snapshot') ? get() : endpoint.endsWith('/risk/summary') ? { paused: true } : [] });
  });
  await page.goto('/');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Institutional AI', exact: true }).click();
  await page.getByRole('group', { name: 'Institutional AI workspaces' }).getByRole('button', { name: 'Signals', exact: true }).click();
}

test('ten signal sections separate confirmed, developing, tier, rejected and expired observations', async ({ page }) => {
  await host(page, snapshot);
  const views = page.getByRole('navigation', { name: 'Signal intelligence sections' });
  await expect(views.getByRole('button')).toHaveCount(10);
  await expect(page.locator('article.record')).toHaveCount(6);
  for (const [name, count] of [['Live confirmed signals', 4], ['Developing signals', 1],
    ['High-conviction BUY', 1], ['High-conviction SELL', 1], ['Momentum signals', 2],
    ['Opportunistic signals', 1], ['Expired signals', 1]] as const) {
    await views.getByRole('button', { name, exact: true }).click();
    await expect(views.getByRole('button', { name, exact: true })).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('article.record')).toHaveCount(count);
  }
  await views.getByRole('button', { name: 'Rejected signals', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Rejected signal audit' })).toBeVisible();
  await page.getByRole('button', { name: /Rejected · BUY/ }).click();
  await expect(page.getByText('Mandatory structural response absent', { exact: true })).toBeVisible();
  await page.getByText('Filtering · Rejected / unconfirmed', { exact: true }).click();
  await expect(page.getByText('Insufficient independent evidence', { exact: true })).toBeVisible();
  await page.getByLabel('Search institutional signals').fill('quality-event');
  await expect(page.locator('article.rejected-record')).toHaveCount(1);
  await page.getByLabel('Search institutional signals').fill('absent-search');
  await expect(page.getByRole('heading', { name: 'No rejected candidates recorded' })).toBeVisible();
});

test('actual agent telemetry and field health remain readable and live changes preserve focus', async ({ page }) => {
  let data = snapshot(); const sockets: WebSocketRoute[] = [];
  await host(page, () => data, sockets);
  await expect(page.getByText('Current field health:', { exact: false })).toContainText('Book Unavailable');
  const view = page.getByRole('navigation', { name: 'Signal intelligence sections' }).getByRole('button', { name: 'Agent status', exact: true });
  await view.focus(); await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Agent status monitor' })).toBeVisible();
  await expect(page.locator('.agent-monitor-card')).toHaveCount(10);
  const counts = page.getByLabel('Signal pipeline counts');
  await expect(counts.locator('div').filter({ hasText: /^Candidates4$/ })).toHaveCount(1);
  await expect(counts.locator('div').filter({ hasText: /^Rejected1$/ })).toHaveCount(1);
  const dom = page.locator('.agent-monitor-card').filter({ has: page.getByRole('heading', { name: 'DOM Intelligence', exact: true }) });
  await expect(dom.getByText('Waiting', { exact: true })).toBeVisible();
  await expect(dom.getByText('Running', { exact: true })).toHaveCount(0);
  data = { ...data, agents: data.agents.map(agent => agent.id === 'footprint'
    ? { ...agent, status: 'ERROR', errors: 1, reason: 'TEST_ONLY processing failure' } : agent) };
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByText('TEST_ONLY processing failure', { exact: true })).toBeVisible();
  await expect(view).toBeFocused();
  await page.setViewportSize({ width: 375, height: 950 });
  await expect(page.getByRole('heading', { name: 'Agent status monitor' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)).toBeFalsy();
});

test('signal details include individual agent evidence and older snapshots never invent running telemetry', async ({ page }) => {
  let data: any = snapshot(); const sockets: WebSocketRoute[] = [];
  await host(page, () => data, sockets);
  await page.getByRole('button', { name: /BUY · XAUUSD · Tier A/ }).first().click();
  await expect(page.getByRole('heading', { name: 'Agent evidence summary' })).toBeVisible();
  await page.getByText('Footprint · Approved', { exact: true }).click();
  await expect(page.getByText('TEST_ONLY stacked imbalance confirmed', { exact: true })).toBeVisible();
  await page.getByText('Pipeline lifecycle audit', { exact: false }).click();
  await expect(page.getByText('TEST_ONLY validated evidence', { exact: true })).toBeVisible();
  data = { ...data, agents: undefined, pipeline: undefined, audit: undefined, rejected_signals: undefined };
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await page.getByRole('navigation', { name: 'Signal intelligence sections' }).getByRole('button', { name: 'Agent status', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Agent telemetry unavailable' })).toBeVisible();
  await expect(page.locator('.agent-monitor-card')).toHaveCount(0);
});

test('structured research settings preserve the supported instrument and only mutate the analysis configuration', async ({ page }) => {
  await host(page, snapshot);
  const saved: any[] = [];
  await page.route('**/api/v1/institutional/config', async route => {
    saved.push(route.request().postDataJSON());
    await route.fulfill({ json: { config: saved.at(-1) } });
  });
  await page.getByRole('button', { name: 'Signal settings', exact: true }).click();
  await expect(page.getByLabel('Primary instrument', { exact: true })).toHaveValue('XAUUSD');
  await expect(page.getByLabel('Primary instrument', { exact: true })).toHaveAttribute('readonly', '');
  await expect(page.getByLabel('Primary timeframe', { exact: true })).toHaveValue('M1');
  await page.getByLabel('Minimum evidence score', { exact: true }).fill('65');
  await page.getByLabel('Duplicate detection window (ms)', { exact: true }).fill('2500');
  await page.getByLabel('Tier B', { exact: true }).uncheck();
  await page.getByLabel('Require DOM confirmation for Tier A', { exact: true }).check();
  await page.getByRole('button', { name: 'Save signal settings', exact: true }).click();
  await expect(page.getByText('Signal configuration saved.', { exact: false })).toBeVisible();
  expect(saved).toHaveLength(1);
  expect(saved[0]).toMatchObject({ min_confidence: 65, duplicate_window_ms: 2500, enabled_tiers: ['A', 'C'], tier_a_require_dom: true });
});
