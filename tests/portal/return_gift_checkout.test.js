// Drives the checkout popup's "Give a return gift?" question in Chrome, then
// reads the answer back off every screen that shows a checked-out visit.
// Yes doesn't check out by itself -- it opens a second step asking which
// gift, backed by a one-letter autosuggest -- so this also drives that step
// and checks the typed name travels everywhere the plain Given/Not given
// answer already did.
//
//     npm install puppeteer-core
//     python tests/portal/serve_fixture.py . ./gift-harness.db 8477   # terminal 1
//     HARNESS='<the line it printed>' \
//       node tests/portal/return_gift_checkout.test.js                # terminal 2
//
// Needs a FRESH fixture database each run: it checks out the fixture's two
// kids who are still playing, so there is nobody left to check out afterwards.
//
// The two check-outs the fixture itself made send no answer at all, which is
// exactly what an older app build does. Those rows must read "—", never
// "Not given": nobody was asked.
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
  console.log((pass ? 'PASS  ' : 'FAIL  ') + name + (pass ? '' : '   <- ' + detail));
};
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

// Every body cell of a table, keyed by its header text, one object per row.
const readTable = (page, tableId) => page.evaluate((id) => {
  const table = document.getElementById(id);
  const heads = [...table.querySelectorAll('thead th')].map((th) => th.textContent.trim());
  return [...table.querySelectorAll('tbody tr')]
    .filter((tr) => tr.children.length === heads.length)
    .map((tr) => Object.fromEntries([...tr.children].map((td, i) => [heads[i], td.textContent.trim()])));
}, tableId);

(async () => {
  const b = await puppeteer.launch({
    executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    headless: 'new',
    args: ['--no-sandbox', '--hide-scrollbars'],
  });
  const p = await b.newPage();
  await p.setViewport({ width: 1366, height: 950 });
  const dialogs = [];
  p.on('dialog', async (d) => { dialogs.push(d.message()); await d.accept(); });
  const pageErrors = [];
  p.on('pageerror', (e) => pageErrors.push(e.message));
  await p.evaluateOnNewDocument((t, f, n) => {
    localStorage.setItem('fkm_admin_token', t);
    localStorage.setItem('fkm_active_firm_id', String(f));
    localStorage.setItem('fkm_active_firm_name', n);
  }, H.managerToken, H.firmId, H.firmName);

  await p.goto(BASE + '/admin/playing', { waitUntil: 'networkidle2' });
  await pause(1200);

  // The empty state is a single placeholder cell, not a kid.
  const playing = async () => p.$$eval('#playingTableBody tr td:first-child:not(.adm-table-empty)', (tds) => tds.map((td) => td.textContent.trim()));
  // Waits for the checkout response rather than guessing at a delay: reading
  // the popup early shows whatever the *previous* checkout left in it.
  const waitForDone = () => p.waitForFunction(
    () => getComputedStyle(document.getElementById('checkoutDoneOverlay')).display !== 'none',
    { timeout: 10000 });
  const openCheckout = async (kid) => p.evaluate((name) => {
    const row = [...document.querySelectorAll('#playingTableBody tr')]
      .find((tr) => tr.children[0].textContent.trim().startsWith(name));
    row.querySelector('button[onclick^="askCheckout"]').click();
  }, kid);

  const kids = await playing();
  check('two kids are still playing in the fixture', kids.length === 2, JSON.stringify(kids));
  const [first, second] = kids;

  // ---- The popup asks the question.
  await openCheckout(first);
  await pause(300);
  const popup = await p.evaluate(() => {
    const o = document.getElementById('checkoutConfirmOverlay');
    return {
      shown: getComputedStyle(o).display !== 'none',
      text: o.innerText,
      kid: document.getElementById('ccKidName').textContent,
    };
  });
  check('checkout opens the popup', popup.shown, JSON.stringify(popup));
  check('the popup asks about a return gift', /Give a return gift\?/.test(popup.text), popup.text);
  check('the popup names the kid', popup.kid === first, popup.kid);
  check('the popup offers Yes and No',
    /\bYes\b/.test(popup.text) && /\bNo\b/.test(popup.text), popup.text);

  // ---- Cancel leaves the kid playing.
  await p.click('#btnCheckoutCancel');
  await pause(400);
  check('Cancel closes the popup',
    await p.$eval('#checkoutConfirmOverlay', (o) => getComputedStyle(o).display === 'none'), 'still open');
  check('Cancel checks nobody out', (await playing()).length === 2, JSON.stringify(await playing()));

  // ---- Yes opens a second step asking which gift, rather than checking out
  // immediately — Confirm is what actually checks the kid out.
  await openCheckout(first);
  await pause(300);
  await p.click('#btnReturnGiftYes');
  await pause(300);
  const nameStep = await p.evaluate(() => ({
    choiceHidden: getComputedStyle(document.getElementById('returnGiftChoiceStep')).display === 'none',
    nameShown: getComputedStyle(document.getElementById('returnGiftNameStep')).display !== 'none',
    stillPlaying: !!document.querySelector('#playingTableBody tr td:first-child:not(.adm-table-empty)'),
  }));
  check('Yes reveals the gift-name step instead of checking out immediately',
    nameStep.choiceHidden && nameStep.nameShown && nameStep.stillPlaying, JSON.stringify(nameStep));

  // Confirm with nothing typed must refuse, not quietly check out "Given"
  // with no name on the bill — the exact gap reported from the counter.
  await p.click('#btnReturnGiftConfirm');
  await pause(300);
  const emptyNameRejected = await p.evaluate(() => ({
    stillOpen: getComputedStyle(document.getElementById('checkoutConfirmOverlay')).display !== 'none',
    errorShown: document.getElementById('returnGiftNameError').classList.contains('visible'),
    stillPlaying: !!document.querySelector('#playingTableBody tr td:first-child:not(.adm-table-empty)'),
  }));
  check('Confirm with no gift name is refused, not checked out',
    emptyNameRejected.stillOpen && emptyNameRejected.errorShown && emptyNameRejected.stillPlaying,
    JSON.stringify(emptyNameRejected));

  // Scrolling the dropdown's own list (6 options, taller than its max-height)
  // must not close it — it's position:fixed so it can float outside a
  // modal's own scrolling card, and the fix for that regressed this: a
  // window-level scroll listener meant to close a dropdown left behind by a
  // moved-away field was also firing for a scroll that never left the
  // dropdown at all.
  await p.focus('#returnGiftNameInput');
  await pause(200);
  await p.evaluate(() => {
    const dd = document.getElementById('returnGiftNameSuggestions');
    dd.scrollTop = 40;
    dd.dispatchEvent(new Event('scroll', { bubbles: true }));
  });
  await pause(150);
  const afterInternalScroll = await p.$eval('#returnGiftNameSuggestions', (el) => getComputedStyle(el).display !== 'none');
  check('scrolling inside the suggestions list does not close it', afterInternalScroll, String(afterInternalScroll));

  // The one-letter autosuggest offers a match, and clicking it fills the field.
  await p.type('#returnGiftNameInput', 'B');
  await pause(200);
  const suggestion = await p.evaluate(() => {
    const dd = document.getElementById('returnGiftNameSuggestions');
    return {
      shown: getComputedStyle(dd).display !== 'none',
      options: [...dd.querySelectorAll('.adm-search-suggestion')].map((b) => b.textContent),
    };
  });
  check('typing one letter offers a matching gift suggestion',
    suggestion.shown && suggestion.options.includes('Ball'), JSON.stringify(suggestion));
  await p.evaluate(() => {
    [...document.querySelectorAll('#returnGiftNameSuggestions .adm-search-suggestion')]
      .find((b) => b.textContent === 'Ball').click();
  });
  const filled = await p.$eval('#returnGiftNameInput', (el) => el.value);
  check('clicking the suggestion fills the input', filled === 'Ball', filled);

  await p.click('#btnReturnGiftConfirm');
  await waitForDone();
  const doneYes = await p.evaluate(() => ({
    shown: getComputedStyle(document.getElementById('checkoutDoneOverlay')).display !== 'none',
    rowShown: getComputedStyle(document.getElementById('cdReturnGiftRow')).display !== 'none',
    value: document.getElementById('cdReturnGift').textContent,
  }));
  check('Confirm checks the kid out', doneYes.shown, JSON.stringify(doneYes));
  check('Checkout Complete says the gift was given, by name',
    doneYes.rowShown && doneYes.value === 'Given (Ball)', JSON.stringify(doneYes));
  await p.click('#btnCheckoutDoneClose');
  await pause(1500);

  // ---- No.
  await openCheckout(second);
  await pause(300);
  await p.click('#btnReturnGiftNo');
  await waitForDone();
  const doneNo = await p.evaluate(() => document.getElementById('cdReturnGift').textContent);
  check('Checkout Complete says no gift was given', doneNo === 'Not given', doneNo);
  await p.click('#btnCheckoutDoneClose');
  await pause(1500);
  check('both kids have left Currently Playing', (await playing()).length === 0, JSON.stringify(await playing()));

  // ---- Today's Checked Out.
  await p.goto(BASE + '/admin/checked-out', { waitUntil: 'networkidle2' });
  await pause(1500);
  const out = await readTable(p, 'checkedOutTable');
  const outGift = Object.fromEntries(out.map((r) => [r['Child Name'], r['Return Gift']]));
  check('Checked Out has a Return Gift column', out.length > 0 && 'Return Gift' in out[0], JSON.stringify(out[0]));
  check('Checked Out shows Given, with the gift\'s name', outGift[first] === 'Given (Ball)', JSON.stringify(outGift));
  check('Checked Out shows Not given', outGift[second] === 'Not given', JSON.stringify(outGift));
  const unasked = out.filter((r) => r['Child Name'] !== first && r['Child Name'] !== second);
  check('a checkout that was never asked shows a dash, not "Not given"',
    unasked.length === 2 && unasked.every((r) => r['Return Gift'] === '—'), JSON.stringify(unasked));

  // ---- History (every checkout ever, from the invoice ledger).
  await p.goto(BASE + '/admin/history', { waitUntil: 'networkidle2' });
  await pause(1500);
  const hist = await readTable(p, 'historyTable');
  const histGift = Object.fromEntries(hist.map((r) => [r['Child'], r['Return Gift']]));
  check('History shows Given, with the gift\'s name', histGift[first] === 'Given (Ball)', JSON.stringify(histGift));
  check('History shows Not given', histGift[second] === 'Not given', JSON.stringify(histGift));

  // ---- Today's Check-ins.
  await p.goto(BASE + '/admin/today-checkins', { waitUntil: 'networkidle2' });
  await pause(1500);
  const today = await p.evaluate(() => {
    const table = document.querySelector('#todayCheckinsTableBody').closest('table');
    const heads = [...table.querySelectorAll('thead th')].map((th) => th.textContent.trim());
    return [...table.querySelectorAll('tbody tr')].map((tr) =>
      Object.fromEntries([...tr.children].map((td, i) => [heads[i], td.textContent.trim()])));
  });
  const todayGift = Object.fromEntries(today.map((r) => [r['Child Name'], r['Return Gift']]));
  check("Today's Check-ins shows the answer", todayGift[first] === 'Given (Ball)' && todayGift[second] === 'Not given', JSON.stringify(todayGift));

  check('no alert was raised', dialogs.length === 0, JSON.stringify(dialogs));
  check('no script error on any page', pageErrors.length === 0, JSON.stringify(pageErrors));

  await b.close();
  const failed = results.filter((r) => !r.pass).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
