// Stored-XSS audit for the portal's HTML builders.
//
//     node tests/portal/escape_audit.test.js
//
// Node only -- no npm install, no browser. Loads admin-role.js, admin.js and a
// page's inline script into one vm context (the way the browser shares one
// global scope between classic scripts), over a stub DOM that records every
// string assigned to innerHTML. Each scenario feeds the page's own render
// function a row whose every text field is a hostile value, then checks that
// no recorded HTML contains a tag that came from the data.
//
// Ids and minute counts stay numbers: those are integers from the server, not
// text anyone types. Everything a person can type -- names, notes, reasons,
// gift and package names, bill numbers -- is the hostile string.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const BASE = process.argv[2] || path.resolve(__dirname, '..', '..');
const read = (rel) => fs.readFileSync(path.join(BASE, rel), 'utf8');

// Closes an attribute and a tag before opening its own, so it would show up
// whether a value lands in text or inside title="..." / data-x="...".
const H = `"'><img src=x onerror=alert(1)>`;
const INJECTED = /<img\b/i;          // what an unescaped H turns into
const ESCAPED = '&lt;img src=x';     // proof the hostile row was rendered at all

function hostileRow(extra) {
  return Object.assign({
    id: 7, checkinId: 7, childId: 7, parentId: 7, customerId: 7,
    plannedDuration: 30, actualDuration: 30, packageMinutes: 30, minutesLeft: 60, minutesTotal: 120,
    status: 'checked_out', returnGift: true, offline: true, notified: true, active: true,
    extended: false, receiptSent: false, age: 5, socksQuantity: 0, socksAmount: 0,
    childName: H, customerName: H, parentName: H, phone: H, billNumber: H, refundNumber: H,
    managerName: H, reason: H, createdByName: H, notes: H, syncNote: H, returnGiftName: H,
    packageName: H, planName: H, name: H, email: H, purchaseNumber: H, customerPhone: H,
    paymentMethod: H, date: H, dob: H, cancelledAt: H, checkInTime: H, checkOutTime: H,
    lastVisit: H, syncedAt: H, purchasedAt: H, expiresAt: H, refundAmount: H, totalAmount: H,
    paidAmount: H, baseAmount: H, amount: H, totalSpending: H, totalVisits: H, stockQuantity: H,
    price: H, pricePaid: H, hours: H, validityDays: H, role: 'staff',
  }, extra || {});
}

// ---------------------------------------------------------------- stub DOM

function makeWorld() {
  const html = [];
  const timers = [];

  function el(label) {
    const store = { innerHTML: '', textContent: '', value: '', dataset: {}, style: {}, hidden: false };
    const handlers = {};
    const target = function () {};
    const proxy = new Proxy(target, {
      get(t, k) {
        if (k === Symbol.toPrimitive) return () => '';
        if (typeof k === 'symbol') return undefined;
        if (k === 'then') return undefined;
        if (k === '_handlers') return handlers;
        if (k === '_label') return label;
        if (Object.prototype.hasOwnProperty.call(store, k)) return store[k];
        if (k === 'addEventListener') return (ev, fn) => { (handlers[ev] = handlers[ev] || []).push(fn); };
        if (k === 'removeEventListener' || k === 'dispatchEvent') return () => {};
        if (k === 'querySelectorAll' || k === 'getElementsByClassName') return () => [];
        if (k === 'closest') return () => null;
        if (k === 'contains') return () => false;
        if (k === 'children' || k === 'options') return [];
        if (k === 'length') return 0;
        if (k === 'classList') return { add() {}, remove() {}, toggle() {}, contains() { return false; } };
        if (k === 'getBoundingClientRect') return () => ({ top: 0, bottom: 10, left: 0, width: 100, height: 10 });
        store[k] = el(label + '.' + k);
        return store[k];
      },
      set(t, k, v) {
        if (k === 'innerHTML') html.push(String(v));
        store[k] = v;
        return true;
      },
      apply() { return el(label + '()'); },
      construct() { return el('new ' + label); },
    });
    return proxy;
  }

  const byId = new Map();
  const bySelector = new Map();
  const document = el('document');
  const docHandlers = document._handlers;
  const doc = new Proxy(document, {
    get(t, k) {
      if (k === 'getElementById') return (id) => { if (!byId.has(id)) byId.set(id, el('#' + id)); return byId.get(id); };
      if (k === 'querySelector') return (s) => { if (!bySelector.has(s)) bySelector.set(s, el(s)); return bySelector.get(s); };
      if (k === 'createElement') return (tag) => el('<' + tag + '>');
      if (k === 'readyState') return 'complete';
      if (k === 'hidden') return false;
      if (k === 'activeElement') return null;
      return t[k];
    },
  });
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  const ctx = {
    document: doc,
    localStorage: storage,
    sessionStorage: storage,
    location: { pathname: '/admin', search: '', href: 'http://x/admin', replace() {}, assign() {} },
    navigator: { userAgent: 'node' },
    console: { log() {}, warn() {}, error() {}, info() {} },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    requestAnimationFrame: () => 0,
    fetch: () => new Promise(() => {}),
    alert() {}, confirm: () => false,
    getComputedStyle: () => ({ display: 'block' }),
    innerWidth: 1366, innerHeight: 900,
    bootstrap: el('bootstrap'), Chart: el('Chart'),
    CustomEvent: function CustomEvent(type) { this.type = type; },
    setImmediate, URLSearchParams, Date, Math, JSON, Promise, Number, String, Array, Object, Set, Map, Intl, RegExp, Error,
    encodeURIComponent, parseInt, parseFloat, isNaN,
  };
  ctx.window = ctx;
  ctx.addEventListener = () => {};
  ctx.removeEventListener = () => {};
  ctx.open = () => null;
  vm.createContext(ctx);
  return {
    ctx, html, el, doc, byId, docHandlers,
    flushTimers() { const run = timers.splice(0); run.forEach((fn) => { try { fn(); } catch (e) { /* stub DOM */ } }); },
    run(code, name) { return vm.runInContext(code, ctx, { filename: name || 'scenario.js' }); },
  };
}

function templateScript(rel) {
  const source = read(rel);
  const blocks = [...source.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
  return blocks.join('\n;\n')
    .replace(/\{\{[\s\S]*?\}\}/g, '"jinja"')
    .replace(/\{%[\s\S]*?%\}/g, '');
}

function loadPage(rel) {
  const w = makeWorld();
  w.run(read('app/static/js/admin-role.js'), 'admin-role.js');
  w.run(read('app/static/js/admin.js'), 'admin.js');
  // Every role-gated column visible, every new-features element on: the
  // widest render, so nothing escapes the audit by being hidden.
  w.run(`getAdminRole = () => 'super_admin'; admFeatureEnabled = () => true; admFeatureGateClass = () => '';`);
  if (rel) w.run(templateScript(rel), rel);
  w.html.length = 0;
  return w;
}

// ---------------------------------------------------------------- scenarios

const results = [];
function check(name, pass, detail) {
  results.push({ name, pass });
  console.log((pass ? 'PASS  ' : 'FAIL  ') + name + (pass ? '' : '   <- ' + detail));
}

function audit(name, strings) {
  const all = strings.join('\n');
  const bad = strings.find((s) => INJECTED.test(s));
  if (bad) {
    const i = bad.search(INJECTED);
    check(name, false, 'unescaped: ' + bad.slice(Math.max(0, i - 80), i + 40).replace(/\s+/g, ' '));
    return;
  }
  // Escaping is not enough inside an inline handler: the browser decodes the
  // attribute before running it, so &#39; is a quote again. Data reaches a
  // handler through data-* (this.dataset.x), never spliced into its code.
  const handler = all.match(/\son\w+="[^"]*(?:img|&#39;|&quot;)[^"]*"/);
  if (handler) {
    check(name, false, 'data inside an inline handler: ' + handler[0]);
    return;
  }
  check(name, all.includes(ESCAPED), 'the hostile row never reached the HTML (scenario did not render)');
}

async function scenario(name, rel, code) {
  let w;
  try {
    w = loadPage(rel);
    w.ctx.__H = H;
    w.ctx.__row = hostileRow;
    w.ctx.__flush = w.flushTimers;
    await w.run(`(async () => { ${code} })()`, name);
    w.flushTimers();
    await new Promise((r) => setImmediate(r));
    audit(name, w.html.concat(w.ctx.__returned || []));
  } catch (e) {
    check(name, false, 'threw: ' + (e && e.stack ? e.stack.split('\n').slice(0, 3).join(' | ') : e));
  }
}

(async () => {
  // admin.js helpers that return HTML for the pages to splice in.
  await scenario('admin.js: note / package pill / sync badges / sync note', null, `
    globalThis.__returned = [
      sessionNoteHtml(__H),
      packageVisitPillHtml(__row()),
      syncBadgesHtml(__row()),
      syncNoteHtml(__row()),
    ];`);
  await scenario('admin.js: staff filter options', null, `
    populateStaffFilterOptions(document.getElementById('filterStaff'), [__row()]);`);
  await scenario('admin.js: choice button values', null, `
    renderChoiceButtons(document.getElementById('choices'), [{ value: __H, label: 'Plain' }], '');`);
  await scenario('admin.js: search suggestions', null, `
    const input = document.getElementById('q'); const dd = document.getElementById('qs');
    wireSearchSuggestions(input, dd, () => [__H], () => {});
    input.value = 'ab';
    input._handlers.input.forEach((fn) => fn());`);
  await scenario('admin.js: gift name suggestions on focus', null, `
    GIFT_CATALOG_NAMES = [__H];
    const input = document.getElementById('g'); const dd = document.getElementById('gs');
    wireGiftNameSuggestions(input, dd);
    input.value = '';
    input._handlers.focus.forEach((fn) => fn());`);
  await scenario('admin.js: staff / manager accounts table', null, `
    apiGet = async () => [__row({ role: 'staff' })];
    initAccountsPage('staff');
    await new Promise((r) => setImmediate(r));`);

  await scenario('cancellations.html: table', 'app/templates/admin/cancellations.html', `
    apiGet = async () => [__row()];
    await loadCancellations();`);
  await scenario('checked-out.html: table', 'app/templates/admin/checked-out.html', `
    latestCheckedOutToday = [__row()];
    renderFilteredCheckedOut();`);
  await scenario('customers.html: table', 'app/templates/admin/customers.html', `
    latestCustomerRows = [__row()];
    renderFilteredCustomers();`);
  await scenario('dashboard.html: frequent customers + cancellations', 'app/templates/admin/dashboard.html', `
    renderFrequentCustomers([__row()]);
    renderCancellationsToday([__row()]);`);
  await scenario('frequent-customers.html: table', 'app/templates/admin/frequent-customers.html', `
    apiGet = async () => [__row()];
    await loadFrequentCustomers();`);
  await scenario('history.html: table', 'app/templates/admin/history.html', `
    latestInvoices = [__row()];
    renderFilteredHistory();`);
  await scenario('inventory.html: gifts table', 'app/templates/admin/inventory.html', `
    latestGifts = [__row()];
    renderGiftsTable();`);
  await scenario('manager-dashboard.html: cancellations', 'app/templates/admin/manager-dashboard.html', `
    apiGet = async () => [__row()];
    await loadCancellationDetails();`);
  await scenario('monthly-report.html: by manager', 'app/templates/admin/monthly-report.html', `
    currentCancellations = [__row()];
    expandedManagers = new Set([__H]);
    renderByManager();`);
  await scenario('my-history.html: table', 'app/templates/admin/my-history.html', `
    apiGet = async () => [__row({ status: 'checked_out' })];
    await renderMyHistory();`);
  await scenario('packages.html: plans, purchases, sell choices', 'app/templates/admin/packages.html', `
    latestPlans = [__row()];
    renderPlansTable();
    renderPurchasesTable([__row()]);
    renderSellPlanChoices();
    sellKids = [__row()];
    renderSellKidChoices('');`);
  await scenario('packages.html: sell customer suggestions', 'app/templates/admin/packages.html', `
    apiGet = async () => [__row()];
    runSellCustomerSearch('abc');
    __flush();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));`);
  await scenario('playing.html: table', 'app/templates/admin/playing.html', `
    latestPlaying = [__row({ status: 'checked_in' })];
    renderFilteredPlaying();`);
  await scenario('register-kid.html: suggestions, kid cards, chips, confirmation', 'app/templates/admin/register-kid.html', `
    renderSuggestions([__row()], __H);
    apiGet = async () => [__row()];
    isChildCurrentlyCheckedIn = async () => false;
    await renderKidCards(7);
    selectedChildren = [__row()];
    goToPayment();
    showCheckinConfirmation([__row()]);`);
  await scenario('today-checkins.html: table', 'app/templates/admin/today-checkins.html', `
    latestTodayCheckins = [__row()];
    renderFilteredTodayCheckins();`);

  const failed = results.filter((r) => !r.pass).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})();
