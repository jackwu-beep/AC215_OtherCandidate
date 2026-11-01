const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const base = process.env.IBB_TRIAL_APP_URL || 'http://127.0.0.1:8501';
const api = process.env.IBB_TRIAL_API_URL || 'http://127.0.0.1:8000';
const output = path.resolve(process.env.IBB_TRIAL_EVIDENCE_ROOT || 'test/output/trial-v1');

(async () => {
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({ headless: true, ...(process.env.IBB_CHROME_PATH ? { executablePath: process.env.IBB_CHROME_PATH } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  const errors = [], requests = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('request', r => requests.push(r.url()));
  const get = async url => {
    const response = await context.request.get(api + url);
    if (!response.ok()) throw new Error('Read failed: ' + url + ' ' + response.status());
    return response.json();
  };
  async function wait(predicate, label, timeout = 60000) {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const result = await predicate();
      if (result) return result;
      await new Promise(r => setTimeout(r, 200));
    }
    throw new Error('Timed out: ' + label);
  }
  async function choose(label, option) {
    const select = page.getByRole('combobox', { name: label, exact: true });
    await select.click();
    await page.getByRole('option', { name: option, exact: true }).click();
  }
  const report = { origin: 'real_browser_http_ui_with_mocked_message_api', real_platform_send: false, cases: [], screenshots: [] };
  const screenshot = async name => {
    await page.screenshot({ path: path.join(output, name + '.png'), fullPage: true });
    report.screenshots.push(name + '.png');
  };
  try {
    await page.goto(base, { waitUntil: 'domcontentloaded' });
    await page.getByRole('heading', { name: 'My listings', exact: true }).waitFor();
    await screenshot('listings');
    const options = { purchase: 'Qualified evidence → purchase', decline: 'Battery below minimum → do not buy',
      conflict: 'Conflicting readings → automatic clarification → continue' };
    for (const scenario of ['purchase', 'decline', 'conflict']) {
      await page.getByRole('button', { name: 'Add listing', exact: true }).click();
      await page.getByRole('heading', { name: 'Add listing', exact: true }).waitFor();
      await choose('Listing source', 'Automatic demo');
      await choose('Try a complete purchase path', options[scenario]);
      await page.getByRole('button', { name: 'Start automatic demo', exact: true }).click();
      await page.waitForURL(url => url.searchParams.has('tracker_id'));
      const tracker = new URL(page.url()).searchParams.get('tracker_id');
      const runPath = '/agent/trackers/' + tracker;
      const first = await wait(async () => {
        const record = await get('/trackers/' + tracker), run = await get(runPath);
        return record.replies.length >= 1 && run.result_fresh ? { record, run } : null;
      }, scenario + ' first automatic reply');
      if (scenario === 'conflict') {
        if (!first.run.current_result.findings.some(f => f.evidence_status === 'CONFLICTING')) throw new Error('first reply must create a real conflict');
        await screenshot('conflict-before-clarification');
      }
      const beforeDecision = await wait(async () => {
        const record = await get('/trackers/' + tracker), run = await get(runPath);
        return record.replies.length === (scenario === 'conflict' ? 2 : 1) && run.result_fresh ? { record, run } : null;
      }, scenario + ' automatic message loop');
      if (scenario !== 'decline') {
        await page.getByRole('combobox', { name: 'What can you see?', exact: true }).waitFor();
        await choose('What can you see?', 'Whole front reviewed — no visible cracks');
        await page.getByRole('button', { name: 'Save visual check', exact: true }).click();
      }
      const expected = scenario === 'decline' ? 'UNSUITABLE' : 'SUITABLE';
      const ready = await wait(async () => {
        const run = await get(runPath);
        return run.result_fresh && run.current_result.suitability === expected ? run : null;
      }, scenario + ' final advice');
      await page.getByRole('button', { name: scenario === 'decline' ? 'Mark as not buying' : 'Mark as purchased', exact: true }).waitFor();
      await screenshot(scenario + '-ready');
      await page.getByRole('button', { name: scenario === 'decline' ? 'Mark as not buying' : 'Mark as purchased', exact: true }).click();
      await page.getByRole('button', { name: 'Confirm decision', exact: true }).click();
      const closed = await wait(async () => {
        const run = await get(runPath);
        return run.lifecycle === (scenario === 'decline' ? 'DECLINED' : 'PURCHASED') ? run : null;
      }, scenario + ' close');
      await page.getByRole('heading', { name: scenario === 'decline' ? 'Not buying' : 'Purchased', exact: true }).waitFor();
      await screenshot(scenario + '-closed');
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByRole('heading', { name: scenario === 'decline' ? 'Not buying' : 'Purchased', exact: true }).waitFor();
      const messaging = await get('/messaging/trackers/' + tracker);
      const trace = await get('/agent/runs/' + closed.run_id + '/trace');
      fs.writeFileSync(path.join(output, scenario + '-trace.json'), JSON.stringify(trace, null, 2));
      report.cases.push({ scenario, tracker_id: tracker, run_id: closed.run_id, final_lifecycle: closed.lifecycle,
        final_verdict: ready.current_result.suitability, initial_verdict: first.run.current_result.suitability,
        actual_model_calls: closed.model_calls, automatic_sends: messaging.events.filter(e => e.kind === 'simulated_api_send').length,
        automatic_replies: messaging.events.filter(e => e.kind === 'simulated_api_reply').length,
        buyer_transferred_seller_messages: false, required_human_review: scenario !== 'decline',
        survives_browser_reload: true, real_platform_send: messaging.real_platform_send });
      if (closed.model_calls !== 0 || messaging.real_platform_send) throw new Error('offline / mock boundary broken');
      console.log('PASS', scenario, closed.lifecycle, 'automatic replies', beforeDecision.record.replies.length);
    }
    if (requests.some(url => url.startsWith('http://api:8000'))) throw new Error('browser accessed Docker-only API hostname');
    if (errors.length) throw new Error(errors.join('; '));
    report.status = 'passed';
    console.log('ALL THREE BROWSER PATHS PASS');
  } catch (error) {
    report.status = 'failed'; report.reason = error.message;
    report.visible_text = await page.locator('body').innerText().catch(() => '');
    await screenshot('browser-failure');
    console.error(error.message); process.exitCode = 1;
  } finally {
    fs.writeFileSync(path.join(output, 'browser.json'), JSON.stringify(report, null, 2));
    await browser.close();
  }
})();
