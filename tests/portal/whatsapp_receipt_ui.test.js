// Drives the WhatsApp-receipt UI in Chrome: the Settings toggle (including its
// confirmation), and the Send-on-WhatsApp button on Today's Checked Out.
//
// The send itself is stubbed at the network layer — this is about whether the
// screens ask the right thing and report the right result, not about Meta.
const puppeteer = require('puppeteer-core');
const H = JSON.parse(process.env.HARNESS);
const BASE = process.env.BASE || 'http://127.0.0.1:8477';

const results = [];
const check = (name, pass, detail) => {
  results.push({ name, pass });
  console.log((pass ? 'PASS  ' : 'FAIL  ') + name + (pass ? '' : '   <- ' + detail));
};

const plant = (page, token) => page.evaluateOnNewDocument((t, f, n) => {
  localStorage.setItem('fkm_admin_token', t);
  localStorage.setItem('fkm_active_firm_id', String(f));
  localStorage.setItem('fkm_active_firm_name', n);
}, token, H.firmId, H.firmName);

(async () => {
  const b = await puppeteer.launch({
    executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    headless: 'new',
    args: ['--no-sandbox', '--hide-scrollbars'],
  });

  // ---------- Settings: the toggle and its confirmation ----------
  const s = await b.newPage();
  await s.setViewport({ width: 1366, height: 950 });
  const prompts = [];
  s.on('dialog', async (d) => { prompts.push(d.message()); await d.accept(); });
  await plant(s, H.adminToken);
  await s.goto(BASE + '/admin/settings', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 1200));

  const initial = await s.evaluate(() => ({
    exists: !!document.getElementById('settingsWhatsappReceipts'),
    checked: document.getElementById('settingsWhatsappReceipts').checked,
    label: document.getElementById('whatsappReceiptsLabel').textContent.trim(),
    firm: document.getElementById('whatsappFirmName').textContent.trim(),
  }));
  check('the WhatsApp setting is on the page', initial.exists, 'missing');
  check('it ships OFF', initial.checked === false && initial.label === 'Off',
    `checked=${initial.checked} label=${initial.label}`);
  check('it names the branch it applies to', initial.firm.length > 0, initial.firm);

  await s.evaluate(() => {
    const t = document.getElementById('settingsWhatsappReceipts');
    t.checked = true;
    t.dispatchEvent(new Event('change'));
    document.getElementById('btnSaveWhatsapp').click();
  });
  await new Promise((r) => setTimeout(r, 1400));
  check('turning it on asks first, and says messages are charged',
    prompts.some((m) => /automatically/i.test(m) && /charges/i.test(m)),
    JSON.stringify(prompts));

  const saved = await s.evaluate(async () => {
    const res = await fetch('/api/system-config', {
      headers: { Authorization: 'Bearer ' + localStorage.getItem('fkm_admin_token') },
    });
    return (await res.json()).whatsappReceipts;
  });
  check('and it saves for this zone', saved === true, `saved=${saved}`);

  // Put it back, so the fixture is left as it was found.
  await s.evaluate(() => {
    const t = document.getElementById('settingsWhatsappReceipts');
    t.checked = false;
    t.dispatchEvent(new Event('change'));
    document.getElementById('btnSaveWhatsapp').click();
  });
  await new Promise((r) => setTimeout(r, 1200));
  const off = await s.evaluate(async () => {
    const res = await fetch('/api/system-config', {
      headers: { Authorization: 'Bearer ' + localStorage.getItem('fkm_admin_token') },
    });
    return (await res.json()).whatsappReceipts;
  });
  check('turning it off again needs no confirmation', off === false, `off=${off}`);
  await s.close();

  // ---------- Today's Checked Out: the send button ----------
  const p = await b.newPage();
  await p.setViewport({ width: 1366, height: 950 });
  const alerts = [];
  p.on('dialog', async (d) => { alerts.push(d.message()); await d.accept(); });
  await plant(p, H.managerToken);

  // Stub only the send endpoint, so the button's own behaviour is what is
  // under test rather than Meta's availability.
  await p.setRequestInterception(true);
  let sendCalls = 0;
  p.on('request', (req) => {
    if (/\/send-receipt$/.test(req.url()) && req.method() === 'POST') {
      sendCalls += 1;
      return req.respond({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 1, receiptSent: true }),
      });
    }
    req.continue();
  });

  await p.goto(BASE + '/admin/checked-out', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 1600));

  const before = await p.evaluate(() => {
    const btn = document.querySelector('[data-send-receipt]');
    return btn ? { label: btn.textContent.trim(), disabled: btn.disabled } : null;
  });
  check('a checked-out row offers Send on WhatsApp', !!before && /WhatsApp/.test(before.label),
    JSON.stringify(before));

  if (before) {
    await p.evaluate(() => document.querySelector('[data-send-receipt]').click());
    await new Promise((r) => setTimeout(r, 1500));
    check('pressing it calls the send endpoint once', sendCalls === 1, `calls=${sendCalls}`);
    check('no error was raised at the counter', alerts.length === 0, JSON.stringify(alerts));
  }

  // A booking with no number must not offer a button that cannot work.
  const noNumber = await p.evaluate(() => {
    const html = whatsAppButtonHtml({ id: 99, phone: '', receiptSent: false });
    const d = document.createElement('div');
    d.innerHTML = html;
    const b = d.querySelector('button');
    return { disabled: b.disabled, label: b.textContent.trim() };
  });
  check('a booking with no number shows a disabled "No number" button',
    noNumber.disabled && /No number/.test(noNumber.label), JSON.stringify(noNumber));

  const alreadySent = await p.evaluate(() => {
    const d = document.createElement('div');
    d.innerHTML = whatsAppButtonHtml({ id: 1, phone: '9800000001', receiptSent: true });
    return d.querySelector('button').textContent.trim();
  });
  check('an already-sent receipt says so', /Sent/.test(alreadySent), alreadySent);

  await b.close();
  const failed = results.filter((r) => !r.pass).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error('harness error:', e.message); process.exit(1); });
