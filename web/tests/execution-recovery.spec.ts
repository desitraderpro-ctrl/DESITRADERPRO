import { test, expect } from '@playwright/test';

test('successful demo recovery clears current error while retaining audit and uncertain warnings', async ({ page }) => {
  const failed = { id: 'failed', state: 'REJECTED', action: 'ENTRY', payload: { symbol: 'EURUSD' },
    result: { reason: 'STALE_QUOTE' }, created: '2026-11-13T12:00:00Z' };
  const success = { id: 'success', state: 'ACCEPTANCE_PASSED', action: 'ACCEPTANCE', payload: { symbol: 'EURUSD' },
    result: { passed: true }, created: '2026-11-13T12:01:00Z' };
  const control: any = { state: 'DEMO_EXECUTION_ACTIVE', authorized: true, auto_enabled: true, auto_operational: true,
    verification: { operational: true, terminal_permission: true, broker_permission: true },
    broker_acceptance: { id: 'fixture' }, audit_chain_valid: true, commands: [failed] };
  const account = { id: 'demo', nickname: 'Demo recovery', login: 123, server: 'Fixture-DEMO', mode: 'DEMO',
    broker: 'Synthetic Broker', status: 'CONNECTED_READ_ONLY', symbols: ['EURUSD'], risk: { risk_percent: '0.25' },
    snapshot: { account: {}, positions: [], orders: [] }, execution: control };
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1', '');
    let result: any = [];
    if (path === '/auth/status') result = { authenticated: true, role: 'operator', scope: 'operator' };
    if (path === '/accounts') result = [account];
    if (path === '/system/health') result = { api: 'ONLINE', workers: [] };
    if (path === '/risk/summary') result = { paused: false, default_profile: {} };
    if (path === '/accounts/demo/execution') result = control;
    await route.fulfill({ json: result });
  });
  await page.goto('/');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Live Execution', exact: true }).click();
  const warning = page.locator('.account-card details');
  await expect(warning).toContainText('STALE QUOTE');
  control.commands = [success, failed];
  await expect(warning).toHaveCount(0);
  await expect(page.getByText('REJECTED', { exact: true })).toBeVisible();
  await expect(page.getByText('ACCEPTANCE PASSED', { exact: true })).toBeVisible();
  control.commands = [success, { ...failed, state: 'UNKNOWN', result: { reason: 'BROKER_CONFIRMATION_PENDING' } }];
  await expect(page.getByText('Uncertain broker request:', { exact: false })).toContainText('BROKER CONFIRMATION PENDING');
});
