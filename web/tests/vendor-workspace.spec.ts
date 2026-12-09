import { test, expect } from './support/isolated';

const removedSnapshot = {analysis_only: true, external_websites_enabled: false, sources: [], signals: [], agents: [], config: {}, pipeline: {}, rejected_signals: [], audit: []};

test('external website views are removed from both dashboard entry points', async ({ page }) => {
  const externalRequests: string[] = [];
  page.on('request', request => { if (/heatcharting|tradfye/i.test(request.url())) externalRequests.push(request.url()); });
  await page.routeWebSocket('**/api/v1/institutional/stream', socket => socket.send(JSON.stringify(removedSnapshot)));
  await page.route('**/api/v1/**', async route => {
    const endpoint = new URL(route.request().url()).pathname;
    await route.fulfill({ json: endpoint.endsWith('/auth/status') ? { authenticated: true, role: 'operator' }
      : endpoint.endsWith('/institutional/snapshot') ? removedSnapshot : endpoint.endsWith('/risk/summary') ? { paused: true } : [] });
  });
  await page.goto('/');
  const navigation = page.getByRole('navigation', { name: 'Main navigation' });
  await navigation.getByRole('button', { name: 'Institutional AI', exact: true }).click();
  const workspaces = page.getByRole('group', { name: 'Institutional AI workspaces' });
  await expect(workspaces.getByRole('button')).toHaveCount(3);
  await workspaces.getByRole('button', { name: 'Analysis', exact: true }).click();
  await expect(page.getByRole('button', { name: 'HeatCharting', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Tradfye', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Liquidity → Displacement → Structure → FVG' })).toBeVisible();
  await workspaces.getByRole('button', { name: 'Signals', exact: true }).click();
  await expect(page.getByText('External chart sources have been removed.', { exact: false })).toBeVisible();
  await expect(page.locator('.vendor-workspace')).toHaveCount(0);
  await expect(page.getByLabel('Live browser observation intelligence', { exact: true })).toHaveCount(0);
  await navigation.getByRole('button', { name: 'Signals', exact: true }).click();
  await expect(page.getByText('External chart sources have been removed.', { exact: false })).toBeVisible();
  await expect(page.locator('.vendor-workspace, iframe')).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Open original website' })).toHaveCount(0);
  expect(externalRequests).toEqual([]);
});

test('removed workspaces never report geometry even when an old bridge is present', async ({ page }) => {
  await page.addInitScript(() => {
    (window as any).workspaceReports = [];
    (window as any).desktopVendorBridge = { reportWorkspace: (...args: unknown[]) => (window as any).workspaceReports.push(args) };
  });
  await page.route('**/api/v1/**', async route => {
    const endpoint = new URL(route.request().url()).pathname;
    await route.fulfill({ json: endpoint.endsWith('/auth/status') ? { authenticated: true, role: 'operator' }
      : endpoint.endsWith('/risk/summary') ? { paused: true } : [] });
  });
  await page.goto('/');
  const navigation = page.getByRole('navigation', { name: 'Main navigation' });
  await navigation.getByRole('button', { name: 'Institutional AI', exact: true }).click();
  await page.getByRole('group', { name: 'Institutional AI workspaces' }).getByRole('button', { name: 'Signals', exact: true }).click();
  await page.getByRole('button', { name: 'Add account', exact: true }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await navigation.getByRole('button', { name: 'Markets', exact: true }).click();
  expect(await page.evaluate(() => (window as any).workspaceReports)).toEqual([]);
});
