import { test as base, expect } from '@playwright/test';
import { spawn } from 'node:child_process';
import net from 'node:net';
import path from 'node:path';

// Tests that exercise real HTTP persistence get a fresh backend per test.
// Route-based SIMULATED tests may keep using the ordinary Playwright fixture.
export const test = base.extend<{ isolatedHost: string; liveExchange: boolean }>({
  liveExchange: [false, { option: true }],
  isolatedHost: async ({ liveExchange }, use, testInfo) => {
    const socket = net.createServer();
    await new Promise<void>(resolve => socket.listen(0, '127.0.0.1', resolve));
    const port = (socket.address() as net.AddressInfo).port;
    await new Promise<void>((resolve, reject) => socket.close(error => error ? reject(error) : resolve()));
    const child = spawn(process.env.DTP_TEST_PYTHON || 'python', [
      path.resolve('tests/support/qa_host.py'), '--port', String(port),
      '--data-dir', testInfo.outputPath('isolated-data'), ...(liveExchange ? ['--live-exchange'] : []),
    ], { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
    let log = '', launchError = '';
    child.stdout.on('data', data => { log += data.toString(); });
    child.stderr.on('data', data => { log += data.toString(); });
    child.on('error', error => { launchError = error.message; });
    const url = `http://127.0.0.1:${port}`;
    try {
      await expect.poll(async () => {
        if (launchError || child.exitCode !== null) throw new Error(launchError || log);
        try { return (await fetch(url + '/api/v1/auth/status')).ok; } catch { return false; }
      }, { timeout: 25000, message: 'Fresh isolated test host starts' }).toBe(true);
      await use(url);
    } finally {
      child.kill();
      await testInfo.attach('isolated-host.log', { body: log, contentType: 'text/plain' });
    }
  },
  baseURL: async ({ isolatedHost }, use) => { await use(isolatedHost); },
});
export { expect };
