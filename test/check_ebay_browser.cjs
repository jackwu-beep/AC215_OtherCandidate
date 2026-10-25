const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

(async () => {
  const root = path.resolve('test/output/trial-v1');
  const source = JSON.parse(fs.readFileSync(path.join(root, 'ebay-production.json'), 'utf8'));
  if (source.status !== 'passed') throw new Error('real Production read must succeed first');
  const browser = await chromium.launch({ headless: true, ...(process.env.IBB_CHROME_PATH ? { executablePath: process.env.IBB_CHROME_PATH } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  const report = { real_product_read: true, real_platform_send: false, status: 'running' };
  try {
    const before = await (await context.request.get('http://127.0.0.1:8000/agent/budget')).json();
    await page.goto('http://127.0.0.1:8501/add', { waitUntil: 'domcontentloaded' });
    await page.getByRole('heading', { name: 'Add listing', exact: true }).waitFor();
    await page.getByRole('textbox', { name: 'eBay listing URL', exact: true }).fill(source.listing.canonical_url);
    await page.getByRole('button', { name: 'Fetch listing preview', exact: true }).click();
    await page.getByRole('heading', { name: 'Review the exact item', exact: true }).waitFor();
    await page.getByRole('heading', { name: source.listing.title, exact: true }).waitFor();
    await page.screenshot({ path: path.join(root, 'ebay-preview.png'), fullPage: true });
    await page.getByText('I reviewed this listing and want to track this exact item or variant', { exact: true }).click();
    await page.getByRole('button', { name: 'Start purchase assessment', exact: true }).click();
    await page.waitForURL(url => url.searchParams.has('tracker_id'));
    const trackerId = new URL(page.url()).searchParams.get('tracker_id');
    const record = await (await context.request.get('http://127.0.0.1:8000/trackers/' + trackerId)).json();
    if (record.is_simulated || record.ebay_source.environment !== 'production' || !record.ebay_source.sha256) throw new Error('real product provenance was not retained');
    const after = await (await context.request.get('http://127.0.0.1:8000/agent/budget')).json();
    if (before.used !== after.used) throw new Error('read/import unexpectedly consumed trial model budget');
    await page.getByRole('heading', { name: source.listing.title, exact: true }).waitFor();
    await page.screenshot({ path: path.join(root, 'ebay-imported.png'), fullPage: true });
    Object.assign(report, { status: 'passed', tracker_id: trackerId, title: record.title,
      item_id: record.ebay_source.item_id, variant: record.variant, source_sha256: record.ebay_source.sha256,
      model_requests_added: after.used - before.used });
    console.log('REAL EBAY PREVIEW AND IMPORT VIA BROWSER PASS');
  } catch (error) {
    report.status = 'failed'; report.reason = error.message;
    report.visible_text = await page.locator('body').innerText();
    await page.screenshot({ path: path.join(root, 'ebay-ui-failure.png'), fullPage: true });
    console.error(error.message); process.exitCode = 1;
  } finally {
    fs.writeFileSync(path.join(root, 'ebay-browser.json'), JSON.stringify(report, null, 2));
    await browser.close();
  }
})();
