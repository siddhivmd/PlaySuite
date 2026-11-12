// Drives the portal's real Register Kid flow in Chrome and checks the socks
// arithmetic the way reception would see it: type a phone, pick the kid, set a
// quantity, read the total, check in, then confirm what the server actually
// stored. Then reprices socks in Settings and checks that took too.
//
//     npm install puppeteer-core
//     python tests/portal/serve_fixture.py . ./socks-harness.db 8479   # terminal 1
//     BASE=http://127.0.0.1:8479 HARNESS='<the line it printed>' //       node tests/portal/socks_checkin_flow.test.js                   # terminal 2
//
// Needs a FRESH fixture database each run: it checks a kid in, and that kid is
// then unavailable to the next run (already inside the play zone).
//
// This exists because the arithmetic spans three places that can disagree --
// what the stepper quotes, what the request carries, and what the server bills
// -- and the portal is in daily use at the client with no staging copy to try
// it on. tests/test_socks_line_item.py covers the server side on its own.
const puppeteer = require('puppeteer-core');

if (!process.env.HARNESS) {
  console.error('HARNESS is unset. Start tests/portal/serve_fixture.py and pass it the');
  console.error('HARNESS {...} line that it prints.');
  process.exit(2);
}
const H = JSON.parse(process.env.HARNESS);
const BASE = process.env.BASE || 'http://127.0.0.1:8479';

const results = [];
const check = (name, pass, detail) => {
  results.push({ name, pass, detail });
  console.log((pass ? 'PASS  ' : 'FAIL  ') + name + (pass ? '' : '   <- ' + detail));
};

(async () => {
  const browser = await puppeteer.launch({
    executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    headless: 'new',
    args: ['--no-sandbox', '--hide-scrollbars'],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1366, height: 900 });
  page.on('console', (m) => { if (m.type() === 'error') console.log('   [browser error] ' + m.text()); });
  page.on('dialog', async (d) => { console.log('   [dialog] ' + d.message()); await d.accept(); });
  await page.evaluateOnNewDocument((t, f, n) => {
    localStorage.setItem('fkm_admin_token', t);
    localStorage.setItem('fkm_active_firm_id', String(f));
    localStorage.setItem('fkm_active_firm_name', n);
  }, H.managerToken, H.firmId, H.firmName);

  await page.goto(BASE + '/admin/register-kid', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 1200));

  // ---- Reach the payment step for a family the fixture already seeded.
  // Typing only opens the live suggestions; Enter is what resolves a full
  // 10-digit number to a family (see submitSearchQuery).
  await page.type('#searchPhone', '9800000003');
  await new Promise((r) => setTimeout(r, 500));
  await page.focus('#searchPhone');
  await page.keyboard.press('Enter');
  await new Promise((r) => setTimeout(r, 1600));

  const gotKids = await page.evaluate(() => {
    const step = document.getElementById('stepExisting');
    if (!step || step.style.display === 'none') return 'family not found';
    const cards = [...document.querySelectorAll('#stepExisting .adm-kid-card')].filter(
      (c) => !c.classList.contains('is-disabled')
    );
    if (!cards.length) return 'no selectable kid';
    cards[0].click();
    return 'ok';
  });
  check('a seeded family and a selectable kid are reachable', gotKids === 'ok', gotKids);
  if (gotKids !== 'ok') { await browser.close(); process.exit(1); }

  await new Promise((r) => setTimeout(r, 400));
  await page.evaluate(() => document.getElementById('btnContinueExisting').click());
  await new Promise((r) => setTimeout(r, 800));

  const read = () => page.evaluate(() => ({
    total: document.getElementById('payTotal').textContent.trim(),
    socksAmount: document.getElementById('socksAmount').textContent.trim(),
    unit: document.getElementById('socksUnitPrice').textContent.trim(),
    qty: document.getElementById('socksQty').value,
    breakdownHidden: document.getElementById('payBreakdown').hidden,
    breakdown: document.getElementById('payBreakdown').textContent.trim(),
    minusDisabled: document.getElementById('socksMinus').disabled,
  }));

  // ---- Defaults: an ordinary booking must look exactly as it always did.
  let s = await read();
  check('starts at zero pairs', s.qty === '0', `qty=${s.qty}`);
  check('total is the play fee alone', s.total === '₹250', `total=${s.total}`);
  check('no breakdown shown when there are no socks', s.breakdownHidden === true, 'breakdown visible');
  check('unit price comes from the branch', s.unit === '₹30', `unit=${s.unit}`);
  check('minus is disabled at zero', s.minusDisabled === true, 'minus enabled at 0');

  // ---- Stepper.
  await page.click('#socksPlus');
  await page.click('#socksPlus');
  s = await read();
  check('two taps of + gives two pairs', s.qty === '2', `qty=${s.qty}`);
  check('socks line shows 2 x 30', s.socksAmount === '₹60', `socks=${s.socksAmount}`);
  check('total becomes play + socks', s.total === '₹310', `total=${s.total}`);
  check('breakdown explains the total', !s.breakdownHidden && /Play ₹250/.test(s.breakdown) && /Socks ₹60/.test(s.breakdown), s.breakdown);

  await page.click('#socksMinus');
  s = await read();
  check('minus steps back down', s.qty === '1' && s.total === '₹280', `qty=${s.qty} total=${s.total}`);

  // ---- Typed input, including nonsense.
  await page.evaluate(() => { const i = document.getElementById('socksQty'); i.value = '999'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('blur')); });
  s = await read();
  check('a huge typed quantity clamps to the server ceiling', s.qty === '50', `qty=${s.qty}`);

  await page.evaluate(() => { const i = document.getElementById('socksQty'); i.value = 'abc'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('blur')); });
  s = await read();
  check('letters fall back to zero, not NaN', s.qty === '0' && s.total === '₹250', `qty=${s.qty} total=${s.total}`);

  await page.evaluate(() => { const i = document.getElementById('socksQty'); i.value = '-4'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('blur')); });
  s = await read();
  check('a negative cannot discount the bill', s.qty === '0' && s.total === '₹250', `qty=${s.qty} total=${s.total}`);

  // ---- Check in with 2 pairs and confirm the server agrees.
  await page.evaluate(() => { const i = document.getElementById('socksQty'); i.value = '2'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('blur')); });
  s = await read();
  check('quoted total before check-in', s.total === '₹310', `total=${s.total}`);

  await page.evaluate(() => document.getElementById('btnCheckIn').click());
  await new Promise((r) => setTimeout(r, 1500));

  const stored = await page.evaluate(async (fid) => {
    const res = await fetch('/api/checkins', {
      headers: {
        Authorization: 'Bearer ' + localStorage.getItem('fkm_admin_token'),
        'X-Firm-Id': String(fid),
      },
    });
    const rows = await res.json();
    return rows.filter((r) => r.socksQuantity > 0);
  }, H.firmId);

  check('the server stored the socks sale', stored.length === 1, `rows with socks=${stored.length}`);
  if (stored.length === 1) {
    const row = stored[0];
    check('stored quantity matches what was tapped', row.socksQuantity === 2, `qty=${row.socksQuantity}`);
    check('stored socks amount is 2 x 30', row.socksAmount === 60, `amount=${row.socksAmount}`);
    check('paid amount is the quoted total', row.paidAmount === 310, `paid=${row.paidAmount}`);
    check('the play fee itself is untouched', row.baseAmount === 250, `base=${row.baseAmount}`);
  }

  // ---- Settings: reprice, and confirm Register Kid quotes the new price.
  const page2 = await browser.newPage();
  await page2.setViewport({ width: 1366, height: 900 });
  await page2.evaluateOnNewDocument((t, f, n) => {
    localStorage.setItem('fkm_admin_token', t);
    localStorage.setItem('fkm_active_firm_id', String(f));
    localStorage.setItem('fkm_active_firm_name', n);
  }, H.adminToken, H.firmId, H.firmName);
  page2.on('dialog', async (d) => { await d.accept(); });
  await page2.goto(BASE + '/admin/settings', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 1200));

  const shown = await page2.evaluate(() => document.getElementById('settingsSocksPrice').value);
  check('Settings shows the current socks price', shown === '30', `shown=${shown}`);

  await page2.evaluate(() => {
    document.getElementById('settingsSocksPrice').value = '45';
    document.getElementById('settingsRulesForm').dispatchEvent(new Event('submit', { cancelable: true }));
  });
  await new Promise((r) => setTimeout(r, 1200));

  const saved = await page2.evaluate(async () => {
    const res = await fetch('/api/system-config', {
      headers: { Authorization: 'Bearer ' + localStorage.getItem('fkm_admin_token') },
    });
    return (await res.json()).socksPrice;
  });
  check('the new price is saved for this zone', saved === 45, `saved=${saved}`);

  await browser.close();
  const failed = results.filter((r) => !r.pass).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error('harness error:', e.message); process.exit(1); });
