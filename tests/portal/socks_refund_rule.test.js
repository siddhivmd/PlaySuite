// Drives a real cancellation in Chrome on a booking that has socks on it, and
// checks the refund box offers the play fee only — the behaviour reported from
// the counter as wrong: "when we cancel bills the socks amount is also getting
// in the refund". Socks leave on the kid's feet, so there is nothing to return.
//
//     npm install puppeteer-core
//     python tests/portal/serve_fixture.py . ./refund-harness.db 8477   # terminal 1
//     HARNESS='<the line it printed>' \
//       node tests/portal/socks_refund_rule.test.js                     # terminal 2
//
// Needs a FRESH fixture database each run: it books a kid and cancels them, so
// that kid is unavailable to the next run.
//
// It books, then cancels, through the real UI rather than the API, because the
// bug was in what the dialog *offered* — the server ceiling and the box that
// pre-fills it have to agree, and only driving both catches them drifting.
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
  await p.evaluateOnNewDocument((t, f, n) => {
    localStorage.setItem('fkm_admin_token', t);
    localStorage.setItem('fkm_active_firm_id', String(f));
    localStorage.setItem('fkm_active_firm_name', n);
  }, H.managerToken, H.firmId, H.firmName);

  // ---- Book a kid with 2 pairs of socks, so there is something to cancel.
  await p.goto(BASE + '/admin/register-kid', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 900));
  let reached = false;
  for (const phone of ['9800000001', '9800000002', '9800000003']) {
    await p.evaluate(() => { document.getElementById('searchPhone').value = ''; });
    await p.type('#searchPhone', phone);
    await new Promise((r) => setTimeout(r, 350));
    await p.focus('#searchPhone');
    await p.keyboard.press('Enter');
    await new Promise((r) => setTimeout(r, 1300));
    reached = await p.evaluate(() => {
      const c = [...document.querySelectorAll('#stepExisting .adm-kid-card')]
        .filter((x) => !x.classList.contains('is-disabled'));
      if (!c.length) return false;
      c[0].click();
      return true;
    });
    if (reached) break;
  }
  check('a bookable kid was found', reached, 'every seeded kid is already playing');
  if (!reached) { await b.close(); process.exit(1); }

  await new Promise((r) => setTimeout(r, 300));
  await p.evaluate(() => document.getElementById('btnContinueExisting').click());
  await new Promise((r) => setTimeout(r, 700));
  await p.evaluate(() => { document.getElementById('socksPlus').click(); document.getElementById('socksPlus').click(); });
  await new Promise((r) => setTimeout(r, 250));
  const quoted = await p.evaluate(() => document.getElementById('payTotal').textContent.trim());
  check('booked at play + socks', quoted === '₹310', `quoted=${quoted}`);
  await p.evaluate(() => document.getElementById('btnCheckIn').click());
  await new Promise((r) => setTimeout(r, 1400));

  // ---- Now cancel it from Currently Playing.
  await p.goto(BASE + '/admin/playing', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 1400));

  const opened = await p.evaluate(() => {
    const row = latestPlaying.find((c) => c.socksQuantity > 0);
    if (!row) return null;
    askCancel(row.id);
    return { id: row.id, paid: row.paidAmount, socks: row.socksAmount, refundable: row.refundableAmount };
  });
  check('the socks booking is on the floor and the cancel dialog opens', !!opened, 'no session with socks found');
  if (!opened) { await b.close(); process.exit(1); }

  check('server serves the refundable figure', opened.refundable === 250,
    `paid=${opened.paid} socks=${opened.socks} refundable=${opened.refundable}`);

  const box = await p.evaluate(() => ({
    value: document.getElementById('crRefundAmount').value,
    max: document.getElementById('crRefundAmount').max,
    noteHidden: document.getElementById('crRefundNote').hidden,
    note: document.getElementById('crRefundNote').textContent.trim(),
  }));
  check('refund box defaults to the play fee, not the full paid amount',
    box.value === '250', `value=${box.value} (paid was 310)`);
  check('the box will not accept more than that', box.max === '250', `max=${box.max}`);
  check('and it says why', !box.noteHidden && /not refundable/.test(box.note), box.note);

  // ---- Typing the old full amount must be refused, client-side and server-side.
  await p.evaluate(() => {
    document.getElementById('crRefundAmount').value = '310';
    document.getElementById('btnCancelRefundConfirm').click();
  });
  await new Promise((r) => setTimeout(r, 900));
  check('typing the full paid amount is refused',
    dialogs.some((m) => /cannot exceed/.test(m) && /not refundable/.test(m)),
    JSON.stringify(dialogs));

  const stillPlaying = await p.evaluate(async (fid) => {
    const res = await fetch('/api/checkins?status=checked_in', {
      headers: { Authorization: 'Bearer ' + localStorage.getItem('fkm_admin_token'), 'X-Firm-Id': String(fid) },
    });
    return (await res.json()).some((c) => c.socksQuantity > 0);
  }, H.firmId);
  check('nothing was cancelled while it was refused', stillPlaying, 'the session was cancelled anyway');

  // ---- The allowed refund goes through, and revenue keeps the socks money.
  await p.evaluate(() => {
    document.getElementById('crRefundAmount').value = '250';
    document.getElementById('btnCancelRefundConfirm').click();
  });
  await new Promise((r) => setTimeout(r, 1600));

  const after = await p.evaluate(async (fid) => {
    const h = { Authorization: 'Bearer ' + localStorage.getItem('fkm_admin_token'), 'X-Firm-Id': String(fid) };
    const s = await (await fetch('/api/dashboard/manager-summary', { headers: h })).json();
    const c = await (await fetch('/api/dashboard/cancellations-today', { headers: h })).json();
    return { refundToday: s.refundToday, revenue: s.totalRevenue, refunds: c.map((r) => r.refundAmount) };
  }, H.firmId);

  check('the refund recorded is the play fee only', after.refunds.includes(250),
    JSON.stringify(after.refunds));
  check('the socks money stays as revenue', after.revenue >= 60,
    `revenue=${after.revenue} (expected the 60 of socks to remain)`);

  await b.close();
  const failed = results.filter((r) => !r.pass).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error('harness error:', e.message); process.exit(1); });
