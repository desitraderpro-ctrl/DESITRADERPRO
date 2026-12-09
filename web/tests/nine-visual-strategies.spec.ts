import { type Page, type WebSocketRoute } from '@playwright/test';
import { test, expect } from './support/isolated';

// Presentation replays only. No fixture is submitted to the production host.
const stamp = Date.UTC(2026, 10, 18, 10, 0);
const names = ['SMC', 'Liquidity sweep', 'EMA momentum', 'VWAP + EMA', 'RSI + Bollinger Bands', 'Breakout + momentum', 'Asian + London liquidity', 'Fibonacci + FVG', 'AI adaptive visual intelligence'];
function snapshot() {
  const signal = { id: 'TEST_ONLY_smc', instrument: 'XAUUSD', timeframe: 'M1', strategy_agent: 'strategy_smc', agent_name: 'SMC',
    direction: 'BUY', status: 'DEVELOPING', signal_state: 'EARLY BUY', confidence: 63, entry_zone: [3777, 3777.2], entry: 3777.1,
    stop: 3776, tp1: 3778.2, tp2: 3779.3, risk_reward: [1, 2], market_condition: 'SMC reversal', category: 'OPPORTUNISTIC BUY',
    origin: 'VISUAL_STRATEGY', source_websites: ['heatcharting'], created_at_ms: stamp, last_observation_ms: stamp,
    expires_at_ms: stamp+60000, supporting_evidence: [{ reasons: ['TEST ONLY liquidity sweep'], label: 'SMC', approved: true }],
    supporting_agents: ['strategy_smc'], execution_eligible: false, observed_data: {}, ai_interpretation: {}, lifecycle: [] };
  const agents = names.map((label, index) => ({ key: `strategy_${index}`, label, status: 'RUNNING', available: true,
    approved: index === 0, bias: index === 0 ? 'BUY' : null, reasons: [index === 0 ? 'TEST ONLY liquidity sweep' : 'No qualifying setup'],
    details: index === 0 ? {stage: 'DEVELOPING', confidence: 63} : {}, processed: 1, errors: 0, duration_ms: .2, last_success_ms: stamp }));
  return {analysis_only: true, sources: [], signals: [], agents: [], rejected_signals: [], audit: [], pipeline: {}, config: {},
    visual: {sources: {}, agents: [], strategy_agents: agents, signals: [signal], observations: [], decisions: [], notifications: [],
      history_counts: {signals: 165, rejected: 283, invalidated: 120, expired: 44},
      ai_market_decision: {direction: 'BUY', buy_strength: 63, sell_strength: 0, confidence: 63, market_regime: 'RANGE',
        active_strategy_count: 1, independent_confirmations: 1, chart_timestamp_ms: stamp, entry_zone: [3777, 3777.2],
        stop: 3776, take_profit: 3779.3, explanation: ['TEST ONLY strongest applicable strategy']}, config: {enabled: true}}};
}
async function load(page: Page, get: () => any, sockets: WebSocketRoute[]) {
  await page.routeWebSocket('**/api/v1/institutional/stream', socket => {sockets.push(socket); socket.send(JSON.stringify(get()));});
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url()).pathname;
    await route.fulfill({json: url.endsWith('/auth/status') ? {authenticated: true, role: 'operator'} :
      url.endsWith('/institutional/snapshot') ? get() : url.endsWith('/risk/summary') ? {paused: true} : []});
  });
  await page.goto('/');
  await page.getByRole('navigation', {name: 'Main navigation'}).getByRole('button', {name: 'Institutional AI', exact: true}).click();
  await page.getByRole('group', {name: 'Institutional AI workspaces'}).getByRole('button', {name: 'Signals', exact: true}).click();
}
test('independent early signal appears in existing dashboard with all eighteen columns', async ({page}) => {
  const data = snapshot(), sockets: WebSocketRoute[] = [];
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await load(page, () => data, sockets);
  const table = page.getByRole('table');
  await expect(table.getByRole('columnheader')).toHaveCount(18);
  await expect(table.getByText('EARLY BUY', {exact: true})).toBeVisible();
  await expect(page.getByRole('region', {name: 'AI market decision'})).toBeVisible();
  await expect(page.locator('.ai-market-decision .visual-agent-card')).toHaveCount(9);
  for (const [name, total] of [['Rejected Signals', '283'], ['Invalidated Signals', '120'], ['Expired Signals', '44'], ['Signal History', '165']]) {
    await expect(page.locator('.master-strategy-counts > div').filter({has: page.getByText(name, {exact: true})}).locator('strong')).toHaveText(total);
  }
  await page.getByRole('navigation', {name: 'Signal intelligence sections'}).getByRole('button', {name: 'Developing signals', exact: true}).click();
  await expect(table.getByRole('row')).toHaveCount(2);
  await table.getByRole('button', {name: 'View SMC evidence'}).click();
  await expect(page.getByLabel('Visual consensus signal breakdown')).toBeVisible();
  expect(errors).toEqual([]);
});
test('streaming confirmation updates a row without duplicating the setup or stealing focus', async ({page}) => {
  const data = snapshot(), sockets: WebSocketRoute[] = [];
  await load(page, () => data, sockets);
  const search = page.getByLabel('Search institutional signals', {exact: true});
  await search.focus(); await search.fill('SMC');
  data.visual.signals[0].status = 'CONFIRMED'; data.visual.signals[0].signal_state = 'CONFIRMED BUY';
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByRole('table').getByText('CONFIRMED BUY', {exact: true})).toBeVisible();
  await expect(page.getByRole('table').getByRole('row')).toHaveCount(2);
  await expect(search).toBeFocused();
});
test('strategy history remains available after the external chart workspace is removed', async ({page}) => {
  await page.addInitScript(() => {
    (window as any).reportedWorkspaces = [];
    (window as any).desktopVendorBridge = {reportWorkspace: (...args: any[]) => (window as any).reportedWorkspaces.push(args)};
  });
  const data = snapshot(), sockets: WebSocketRoute[] = [];
  await load(page, () => data, sockets);
  const chart = page.getByLabel('HeatCharting original website workspace', {exact: true});
  await expect(chart).toHaveCount(0);
  await expect(page.getByRole('table').getByText('EARLY BUY', {exact: true})).toBeVisible();
  expect(await page.evaluate(() => (window as any).reportedWorkspaces)).toEqual([]);
});
