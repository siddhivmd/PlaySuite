// Pins a real bug found while testing Manager access to Package editing:
// admin.js's site-wide "letters only, must start with a letter" validator
// (setupNameAndPhoneValidation) matches any input[type=text] whose id merely
// *contains* "Name" -- written for person names (customer, kid, staff), it
// also caught the Package Plan name field and the Gift name field, both of
// which are catalog/product names that legitimately start with a digit
// ("10 Hours Pass", "3D Puzzle" -- the spec's own example package names are
// all digit-first). The bug had two faces: typing such a name live stripped
// the leading digits out from under the user, and even a name set
// programmatically (e.g. re-opening Edit on an already-saved "10 Hours
// Pass") silently blocked the form's submit event via native HTML5
// constraint validation -- no dialog, no console error, no network request,
// nothing for a user (or an earlier, less careful test) to notice.
//
//     npm install puppeteer-core
//     python tests/portal/serve_fixture.py . ./gift-harness.db 8477   # terminal 1
//     HARNESS='<the line it printed>' \
//       node tests/portal/name_validation.test.js                     # terminal 2
let puppeteer;
try {
  puppeteer = require('puppeteer-core');
} catch (e) {
  console.error('puppeteer-core is not installed. Run:  npm install puppeteer-core');
  process.exit(2);
}

if (!process.env.HARNESS) {
  console.error('HARNESS is unset. Start tests/portal/serve_fixture.py and pass it the');
  console.error('HARNESS {...} line that it prints.');
  process.exit(2);
}
const H = JSON.parse(process.env.HARNESS);
const BASE = process.env.BASE || 'http://127.0.0.1:8477';

const results = [];
const check = (name, pass, detail) => {
  results.push({ name, pass });
  console.log((pass ? 'PASS  ' : 'FAIL  ') + name + (pass ? '' : '   <- ' + JSON.stringify(detail)));
};
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const b = await puppeteer.launch({
    executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    headless: 'new',
    args: ['--no-sandbox', '--hide-scrollbars'],
  });
  const p = await b.newPage();
  const dialogs = [];
  p.on('dialog', async (d) => { dialogs.push(d.message()); await d.accept(); });
  const pageErrors = [];
  p.on('pageerror', (e) => pageErrors.push(e.message));
  await p.evaluateOnNewDocument((t, f, n) => {
    localStorage.setItem('fkm_admin_token', t);
    localStorage.setItem('fkm_active_firm_id', String(f));
    localStorage.setItem('fkm_active_firm_name', n);
  }, H.adminToken, H.firmId, H.firmName);
  await p.setViewport({ width: 1366, height: 950 });

  // ---- Package Plan: add, then re-edit a digit-first name ----

  await p.goto(BASE + '/admin/packages', { waitUntil: 'networkidle2' });
  await pause(1200);

  // A name distinct from serve_fixture.py's own seeded "10 Hours Pass" plan
  // -- reusing that name would collide (409) and this test would "pass" by
  // reading the fixture's own pre-existing row instead of proving anything.
  await p.click('[data-bs-target="#addPlanModal"]');
  await p.waitForSelector('#addPlanModal.show', { timeout: 3000 });
  await pause(400);
  await p.type('#planName', '20 Hours Pass', { delay: 15 });
  const planTypedValue = await p.$eval('#planName', (el) => el.value);
  check('typing a digit-first package name is not stripped live', planTypedValue === '20 Hours Pass', planTypedValue);
  await p.type('#planHours', '20', { delay: 10 });
  await p.type('#planPrice', '900', { delay: 10 });
  await p.click('#addPlanForm button[type=submit]');
  await pause(800);
  const afterAdd = await p.$eval('#plansTableBody', (el) => el.textContent);
  check('a package named "20 Hours Pass" can be added', afterAdd.includes('20 Hours Pass'), afterAdd);

  // Re-opening Edit repopulates the field via .value = plan.name, not typing
  // -- this is the path that silently failed even after the first fix
  // attempt (the real-time stripper never ran, but native submit-time
  // pattern validation still blocked the form).
  const clickedEdit = await p.evaluate(() => {
    const row = [...document.querySelectorAll('#plansTableBody tr')].find((tr) => tr.textContent.includes('20 Hours Pass'));
    const btn = row && row.querySelector('[data-edit-plan]');
    if (!btn) return false;
    btn.click();
    return true;
  });
  check('found and clicked Edit on the digit-first plan', clickedEdit);
  await p.waitForSelector('#editPlanModal.show', { timeout: 3000 });
  await pause(500);
  await p.evaluate(() => { document.getElementById('editPlanPrice').value = '1000'; });
  await p.click('#editPlanForm button[type=submit]');
  await pause(800);
  const afterEdit = await p.$eval('#plansTableBody', (el) => el.textContent);
  check('editing it afterward (price only) actually saves', afterEdit.includes('₹1,000'), afterEdit);
  const editModalClosed = await p.evaluate(() => !document.getElementById('editPlanModal').classList.contains('show'));
  check('the Edit modal closed after that save', editModalClosed);

  // ---- Gift: the same digit-first-name path on the Inventory page ----

  await p.goto(BASE + '/admin/inventory', { waitUntil: 'networkidle2' });
  await pause(1200);

  await p.click('[data-bs-target="#addGiftModal"]');
  await p.waitForSelector('#addGiftModal.show', { timeout: 3000 });
  await pause(400);
  await p.type('#giftName', '3D Puzzle', { delay: 15 });
  const giftTypedValue = await p.$eval('#giftName', (el) => el.value);
  check('typing a digit-first gift name is not stripped live', giftTypedValue === '3D Puzzle', giftTypedValue);
  await p.click('#addGiftForm button[type=submit]');
  await pause(800);
  const afterGiftAdd = await p.$eval('#giftsTableBody', (el) => el.textContent);
  check('a gift named "3D Puzzle" can be added', afterGiftAdd.includes('3D Puzzle'), afterGiftAdd);

  check('no dialog but the expected ones (none, here) was raised', dialogs.length === 0, dialogs);
  check('no script error on any page', pageErrors.length === 0, pageErrors);

  await b.close();
  const passed = results.filter((r) => r.pass).length;
  console.log(`\n${passed}/${results.length} passed`);
  process.exit(passed === results.length ? 0 : 1);
})().catch((e) => { console.error('FATAL:', e); process.exit(1); });
