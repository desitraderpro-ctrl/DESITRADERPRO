import { test, expect } from './support/isolated';

test('Command Center displays reconciled results, unavailable accuracy and date filters', async ({page}) => {
  const windows: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator'}});
    if (url.pathname.endsWith('/performance')) {
      windows.push(url.searchParams.get('since')??'');
      return route.fulfill({json:{
        accounts:[], binance:[], gold_baskets:[],
        totals:[{mode:'DEMO',currency:'USD',session:[],metrics:{
          closed:2,wins:1,losses:1,break_even:0,win_rate:50,net:-0.09,profitability:'NET LOSS',history:[],
          average_duration:3,profit_factor:1.16,longest_win_streak:1,longest_loss_streak:1,
        }}],
        accuracy:{minimum_sample:10,mapped_sample_limit:200,cards:[{
          name:'Final Department C signals',signals:1,executed:0,evaluated:1,correct:1,incorrect:0,accuracy:null,
          sides:{BUY:{evaluated:1,correct:1},SELL:{evaluated:0,correct:0}},
        }]},
        execution:{entry_attempts:3,entry_confirmed:2,latency:{close_detection_to_send_ms:{mean_ms:18.4,samples:1}}},
      }});
    }
    return route.fulfill({json:url.pathname.endsWith('/accounts')||url.pathname.endsWith('/positions')||
      url.pathname.endsWith('/quotes')||url.pathname.endsWith('/records/orders') ? [] : {}});
  });
  await page.goto('/');
  const performance=page.getByRole('region',{name:'EA performance'});
  await expect(performance.getByText('NET LOSS',{exact:true})).toBeVisible();
  await expect(performance.getByText('50.0% · 2 closed',{exact:true})).toBeVisible();
  await expect(performance.getByRole('region',{name:'Performance overview'})).toContainText('Unavailable · 1 evaluated');
  await expect(performance.getByText('18.4 ms · 1 samples',{exact:true})).toBeVisible();
  await expect(performance.getByRole('region',{name:'AI signal performance'})).toContainText('Unavailable');
  await performance.getByLabel('Performance period').selectOption('All available history');
  await expect.poll(()=>windows.at(-1)).toBe('0');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
});
