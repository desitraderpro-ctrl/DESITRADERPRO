import { type Page, type WebSocketRoute } from '@playwright/test';
import { test, expect } from './support/isolated';

// These are isolated presentation responses; no fixture enters a vendor capture or broker route.
const when = 1794894600000;
function pipeline(instrument: string, source: string) {
  const report = { id: `TEST_ONLY_review_${instrument}`, candidate_id: 'same-candidate', instrument, source,
    status: 'APPROVED', direction: 'BUY', completed_at_ms: when,
    agents: [{ name: 'Original Trader', status: 'COMPLETED', processing_ms: 12,
      report: `TEST_ONLY ${instrument} source-isolated trader report` }] };
  return { instrument, source, timeframe: 'M1', source_state: 'AWAITING_APPROVED_INTERFACE',
    sources: [{ source, status: 'AWAITING_APPROVED_INTERFACE', fields: { quote: false, trade: false, book: false, reference: false } }],
    config: { primary_instrument: instrument, primary_timeframe: 'M1', min_confidence: 60 },
    signals: [{ id: 'same-candidate', symbol: instrument, source, status: 'CONFIRMED', direction: 'BUY',
      bias: 'BUY', tier: 'A', timeframe: 'M1', entry: 100, stop: 99, confidence: 80,
      timestamp_ms: when, updated_ms: when, explanation: ['TEST_ONLY separate market context'],
      targets: [], evidence: {}, tradingagents_review: report, review_status: 'APPROVED' }],
    rejected_signals: [], agents: [{ id: 'capture', name: 'Data Capture', status: 'DISCONNECTED',
      events_received: 0, events_processed: 0, errors: 0, reason: `TEST_ONLY ${instrument} feed unavailable` }],
    pipeline: { events_received: 0, events_processed: 0 }, latency: {}, performance: { samples: 0 },
    review: { enabled: true, provider: 'ollama', quick_model: 'qwen3:1.7b', deep_model: 'qwen3:1.7b',
      backend_url: 'http://127.0.0.1:11434/v1', status: 'UNAVAILABLE', error: 'TEST_ONLY local server unavailable',
      timeout_seconds: 300, max_tokens: 768, available_models: [], queue_size: 0, credential_configured: false,
      agents: [{ name: 'Original Trader', status: 'WAITING', completed: 0, errors: 0, reason: 'TEST_ONLY waiting for provider' }],
      last_review: report, reviews: [report], repository: { version: 'TEST_ONLY' }, runtime: {} },
    visual: { sources: { [source]: { source, status: 'DISCONNECTED', instrument, timeframe: 'M1', capabilities: {} } },
      agents: [], observations: [], signals: [], decisions: [], notifications: [], config: { enabled: true }, performance: {} },
  };
}
function snapshot() {
  const instrument_pipelines = { BTCUSDT: pipeline('BTCUSDT', 'tradfye'), XAUUSD: pipeline('XAUUSD', 'heatcharting') };
  return { analysis_only: true, instrument_pipelines,
    sources: Object.values(instrument_pipelines).flatMap(item => item.sources),
    signals: Object.values(instrument_pipelines).flatMap(item => item.signals),
    config: instrument_pipelines.XAUUSD.config, rejected_signals: [], agents: [], audit: [], pipeline: {}, latency: {}, performance: {} };
}
async function host(page: Page, get: () => any, sockets: WebSocketRoute[] = [], mutations: { path: string; body: any }[] = []) {
  await page.routeWebSocket('**/api/v1/institutional/stream', socket => { sockets.push(socket); socket.send(JSON.stringify(get())); });
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (!['GET', 'HEAD'].includes(route.request().method())) mutations.push({ path, body: route.request().postDataJSON() });
    await route.fulfill({ json: path.endsWith('/auth/status') ? { authenticated: true, role: 'operator' }
      : path.endsWith('/institutional/snapshot') ? get()
      : path.endsWith('/review/probe') ? { status: 'AVAILABLE', available: true, available_models: ['qwen3:1.7b'] }
      : path.endsWith('/risk/summary') ? { paused: true } : [] });
  });
  await page.goto('/');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Institutional AI', exact: true }).click();
  await page.getByRole('group', { name: 'Institutional AI workspaces' }).getByRole('button', { name: 'Signals', exact: true }).click();
}

test('two instrument sections, shared filters and original reports retain isolated candidate identity', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await host(page, snapshot);
  await expect(page.getByRole('heading', { name: 'BTCUSDT — Tradfye', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'XAUUSD — HeatCharting', exact: true })).toBeVisible();
  await expect(page.locator('article.record')).toHaveCount(2);
  await page.getByRole('button', { name: /BUY · BTCUSDT · Tier A/ }).click();
  const btcRecord = page.locator('article.record').filter({ has: page.getByRole('button', { name: /BUY · BTCUSDT · Tier A/ }) });
  const goldRecord = page.locator('article.record').filter({ has: page.getByRole('button', { name: /BUY · XAUUSD · Tier A/ }) });
  await expect(btcRecord.getByRole('heading', { name: 'Original TradingAgents candidate review' })).toBeVisible();
  await expect(goldRecord.getByRole('heading', { name: 'Original TradingAgents candidate review' })).toHaveCount(0);
  await btcRecord.getByText('Original Trader · Completed', { exact: true }).click();
  await expect(btcRecord.getByText('TEST_ONLY BTCUSDT source-isolated trader report', { exact: true })).toBeVisible();
  await page.getByLabel('Signal instrument', { exact: true }).selectOption('XAUUSD');
  await expect(page.locator('article.record')).toHaveCount(1);
  await expect(page.getByRole('heading', { name: 'BTCUSDT — Tradfye', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /BUY · XAUUSD · Tier A/ })).toBeVisible();
  await page.getByLabel('Confirmed direction', { exact: true }).selectOption('SELL');
  await expect(page.getByRole('heading', { name: 'No signals match these filters' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('signal settings and Ollama configuration mutate only their selected instrument', async ({ page }) => {
  const mutations: { path: string; body: any }[] = [];
  await host(page, snapshot, [], mutations);
  await page.getByRole('button', { name: 'Signal settings', exact: true }).click();
  await page.getByLabel('Instrument settings', { exact: true }).selectOption('BTCUSDT');
  await expect(page.getByLabel('Primary instrument', { exact: true })).toHaveValue('BTCUSDT');
  await page.getByText('Tier B minimum evidence score', { exact: true }).locator('..').getByRole('spinbutton').fill('67');
  await page.getByRole('button', { name: 'Save signal settings', exact: true }).click();
  expect(mutations[0].path).toBe('/api/v1/institutional/pipelines/BTCUSDT/config');
  expect(mutations[0].body.primary_instrument).toBe('BTCUSDT');
  expect(mutations[0].body.tier_score_thresholds.B).toBe(67);
  await page.getByRole('button', { name: 'XAUUSD model settings', exact: true }).click();
  await expect(page.getByLabel('XAUUSD LLM provider')).toHaveValue('ollama');
  await expect(page.getByLabel('XAUUSD model server URL')).toHaveValue('http://127.0.0.1:11434/v1');
  await page.getByLabel('XAUUSD quick model').fill('qwen3:4b');
  await page.getByRole('button', { name: 'Save XAUUSD model settings', exact: true }).click();
  expect(mutations[1].path).toBe('/api/v1/institutional/pipelines/XAUUSD/review/config');
  expect(mutations[1].body.quick_model).toBe('qwen3:4b');
  await page.getByRole('button', { name: 'Check XAUUSD model provider', exact: true }).click();
  expect(mutations[2].path).toBe('/api/v1/institutional/pipelines/XAUUSD/review/probe');
  await expect(page.getByText('Provider check: Available', { exact: true })).toBeVisible();
  expect(mutations.every(item => item.path.startsWith('/api/v1/institutional/pipelines/'))).toBe(true);
});

test('original and deterministic agent monitors preserve disconnected status and mobile layout', async ({ page }) => {
  let data = snapshot(); const sockets: WebSocketRoute[] = [];
  await host(page, () => data, sockets);
  await page.getByRole('navigation', { name: 'Signal intelligence sections' }).getByRole('button', { name: 'Agent status', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'BTCUSDT · Agent status monitor', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'XAUUSD · Agent status monitor', exact: true })).toBeVisible();
  const original = page.getByLabel('BTCUSDT TradingAgents review', { exact: true });
  await expect(original.getByText('Waiting', { exact: true })).toBeVisible();
  await expect(original.getByText('Running', { exact: true })).toHaveCount(0);
  data.instrument_pipelines.BTCUSDT.agents[0].status = 'ERROR';
  data.instrument_pipelines.BTCUSDT.agents[0].reason = 'TEST_ONLY source failure';
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByText('TEST_ONLY source failure', { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 375, height: 900 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)).toBeFalsy();
});

test('visual settings and history remain bound to the assigned market source', async ({ page }) => {
  const mutations: { path: string; body: any }[] = [];
  await host(page, snapshot, [], mutations);
  await page.getByRole('button', { name: 'BTCUSDT visual analysis settings', exact: true }).click();
  const visual = page.getByLabel('BTCUSDT live browser observation intelligence', { exact: true });
  await visual.getByRole('button', { name: 'Save visual analysis settings', exact: true }).click();
  expect(mutations[0].path).toBe('/api/v1/institutional/pipelines/BTCUSDT/visual/config');
  const requests: string[] = []; page.on('request', request => requests.push(new URL(request.url()).pathname));
  await page.getByRole('button', { name: 'Load BTCUSDT stored signal history', exact: true }).click();
  await expect.poll(() => requests).toContain('/api/v1/institutional/pipelines/BTCUSDT/history');
  await visual.getByRole('button', { name: 'Load stored visual signal history', exact: true }).click();
  await expect.poll(() => requests).toContain('/api/v1/institutional/pipelines/BTCUSDT/visual/history');
  expect(requests).not.toContain('/api/v1/institutional/visual/history');
});

test('blank provider credentials preserve the saved key and configuration failures keep focus', async ({ page }) => {
  const mutations: { path: string; body: any }[] = [];
  await host(page, snapshot, [], mutations);
  await page.getByRole('button', { name: 'BTCUSDT model settings', exact: true }).click();
  await page.getByLabel('BTCUSDT LLM provider').selectOption('openai');
  await page.getByRole('button', { name: 'Save BTCUSDT model settings', exact: true }).click();
  expect(mutations[0].body).not.toHaveProperty('api_key');
  await page.getByRole('button', { name: 'BTCUSDT model settings', exact: true }).click();
  await page.route('**/api/v1/institutional/pipelines/BTCUSDT/review/config', route => route.fulfill({ status: 422, json: { detail: 'TEST_ONLY invalid model configuration' } }));
  await page.getByRole('button', { name: 'Save BTCUSDT model settings', exact: true }).click();
  const error = page.getByRole('alert').filter({ hasText: 'TEST_ONLY invalid model configuration' });
  await expect(error).toBeVisible(); await expect(error).toBeFocused();
  await expect(page.getByLabel('BTCUSDT quick model')).toBeVisible();
});
