// DCRYSTAL_PLAYWRIGHT_MODULE=/path/to/playwright node --test server/tests/test_purchase_recommendation_browser.cjs
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {resolve} = require('node:path');
const {mkdirSync} = require('node:fs');
const {chromium} = require(process.env.DCRYSTAL_PLAYWRIGHT_MODULE || 'playwright');
const port = 18793;
const base = `http://127.0.0.1:${port}`;

test('browser: ABC links, scenarios, branch details, gaps, retry, mobile and safe text', async () => {
    const server = spawn(resolve('venv/bin/python'), ['server/tests/fixtures/purchase_recommendation_app.py', String(port)],
        {env: {...process.env, PYTHONPATH: resolve('server')}, stdio: ['ignore', 'pipe', 'pipe']});
    let browser;
    try {
        for (let attempt = 0; ; attempt++) {
            try { if ((await fetch(base + '/purchase-recommendation')).ok) break; } catch {}
            if (attempt > 60) throw new Error('Fixture server did not start');
            await new Promise(resolve => setTimeout(resolve, 100));
        }
        browser = await chromium.launch({headless: true, executablePath: process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
        const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        const screenshot = async name => {
            if (!process.env.DCRYSTAL_SCREENSHOT_DIR) return;
            mkdirSync(process.env.DCRYSTAL_SCREENSHOT_DIR, {recursive: true});
            await page.screenshot({path: resolve(process.env.DCRYSTAL_SCREENSHOT_DIR, `${name}.png`), fullPage: true});
        };
        const query = '?start=2026-04-01&end=2026-06-29&hierarchy=default&branch_id=1';
        await page.goto(base + '/sales-xyz-drilldown' + query);
        await page.waitForSelector('#xyz-rows a');
        const top = new URL(await page.locator('#xyz-purchase-recommendation').getAttribute('href'), base);
        assert.equal(top.searchParams.get('branch_id'), '1');
        assert.equal(top.searchParams.get('start'), '2026-04-01');
        const contextual = new URL(await page.locator('#xyz-rows a').first().getAttribute('href'), base);
        assert.deepEqual(JSON.parse(contextual.searchParams.get('parent')), ['1']);
        await page.locator('#xyz-purchase-recommendation').click();
        await page.waitForSelector('#pr-table-wrap:not([hidden])');
        await page.locator('#pr-assumptions summary').click();
        assert.match(await page.locator('#pr-warnings').innerText(), /Provisional scenario/);
        await page.locator('#pr-assumptions summary').click();
        assert.match(await page.locator('#pr-body').innerText(), /Unknown/);
        assert.equal(await page.locator('h1').evaluate(el => getComputedStyle(el).fontSize), '15px');
        await page.getByRole('button', {name: 'Calculation guide', exact: true}).click();
        assert.equal(await page.locator('#pr-guide').evaluate(el => el.open), true);
        await page.getByRole('button', {name: 'Close calculation guide'}).click();
        await page.getByRole('button', {name: 'Planning inputs', exact: true}).click();
        assert.equal(await page.locator('#pr-settings').isVisible(), false);
        await page.getByRole('button', {name: 'Planning inputs', exact: true}).click();
        await page.locator('[name=lead_days]').fill('10');
        await page.locator('[name=review_days]').fill('7');
        await page.locator('[name=safety_days]').fill('5');
        await page.getByRole('button', {name: 'Apply / Refresh'}).click();
        await page.waitForSelector('#pr-table-wrap:not([hidden])');
        const first = page.locator('#pr-body tr').first();
        const purchaseColumn = (await page.locator('#pr-head th').allTextContents()).indexOf('Provisional purchase pcs');
        assert.equal(await first.locator('td').nth(purchaseColumn).innerText(), '14');
        assert.match(await first.innerText(), /Reorder — provisional/);
        assert.equal(await page.locator('#pr-stat-pieces').innerText(), '16');
        assert.equal(await page.locator('#pr-stat-review').innerText(), '0');
        await screenshot('purchase-recommendation-desktop');
        await page.evaluate(() => document.documentElement.classList.add('dark'));
        assert.equal(await page.locator('#purchase-recommendation').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(22, 33, 49)');
        await screenshot('purchase-recommendation-dark');
        await page.evaluate(() => document.documentElement.classList.remove('dark'));
        await first.getByRole('button', {name: 'Inspect branches'}).click();
        assert.equal(await page.locator('#pr-branches').evaluate(dialog => dialog.open), true);
        assert.match(await page.locator('#pr-branch-body').innerText(), /Shop 1/);
        await page.getByRole('button', {name: 'Close', exact: true}).click();
        await page.locator('#pr-view').selectOption('gap');
        assert.match(await page.locator('#pr-head').innerText(), /Mix gap/);
        await page.locator('#pr-view').selectOption('details');
        assert.match(await page.locator('#pr-head').innerText(), /Request pcs/);
        await page.locator('#pr-view').selectOption('recommendation');
        await page.locator('#pr-body tr').first().locator('td').first().getByRole('button').first().click();
        await page.waitForSelector('#pr-table-wrap:not([hidden])');
        assert.match(await page.locator('#pr-status').innerText(), /Purity/);
        await page.getByRole('button', {name: 'All filtered products'}).click();
        await page.waitForSelector('#pr-table-wrap:not([hidden])');
        await page.locator('#pr-search').fill('nothing matches');
        assert.match(await page.locator('#pr-body').innerText(), /No matching groups/);
        await page.locator('#pr-search').fill('');
        await page.setViewportSize({width: 390, height: 844});
        await page.waitForFunction(() => document.getElementById('pr-settings').hidden);
        assert.equal(await page.locator('#pr-table-wrap').evaluate(el => el.scrollWidth > el.clientWidth), true);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2), true);
        assert.equal(await page.locator('#pr-settings').isVisible(), false);
        await screenshot('purchase-recommendation-mobile');
        await page.getByRole('button', {name: 'Planning inputs', exact: true}).click();
        assert.equal(await page.locator('#pr-settings').isVisible(), true);
        await screenshot('purchase-recommendation-mobile-inputs');
        await page.route('**/api/purchase-recommendation?**', route => route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({message: 'Fixture unavailable'})}));
        await page.getByRole('button', {name: 'Apply / Refresh'}).click();
        await page.waitForFunction(() => document.getElementById('pr-state-message').textContent.includes('Fixture unavailable'));
        assert.equal(await page.locator('#pr-table-wrap').isVisible(), false);
        assert.equal(await page.locator('#pr-stat-pieces').innerText(), '—');
        assert.equal(await page.locator('#pr-assumptions').isVisible(), false);
        assert.doesNotMatch(await page.locator('#pr-state').innerText(), /grant|administrator/);
        await screenshot('purchase-recommendation-error');
        await page.unroute('**/api/purchase-recommendation?**');
        await page.route('**/api/purchase-recommendation?**', async route => {
            const response = await route.fetch(); const json = await response.json();
            json.data.rows[0].label = '<img src=x onerror="window.fixtureXss=true">';
            await route.fulfill({json});
        });
        await page.getByRole('button', {name: 'Retry report'}).click();
        await page.waitForSelector('#pr-table-wrap:not([hidden])');
        assert.equal(await page.locator('#pr-body img').count(), 0);
        assert.match(await page.locator('#pr-body').innerText(), /<img src=x/);
        await page.unroute('**/api/purchase-recommendation?**');
        await page.route('**/api/purchase-recommendation?**', async route => {
            const response = await route.fetch(); const json = await response.json();
            json.data.rows = []; json.data.total = null;
            await route.fulfill({json});
        });
        await page.getByRole('button', {name: 'Planning inputs', exact: true}).click();
        await page.getByRole('button', {name: 'Apply / Refresh'}).click();
        await page.waitForFunction(() => document.getElementById('pr-state-title').textContent === 'No matching sales or stock');
        assert.equal(await page.locator('#pr-table-wrap').isVisible(), false);
        await screenshot('purchase-recommendation-empty');
        assert.deepEqual(errors, []);
    } finally {
        await browser?.close(); server.kill('SIGTERM');
    }
});
