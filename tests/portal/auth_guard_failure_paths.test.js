// Headless harness for admin-auth-guard.js + admin-role.js.
//
//     node tests/portal/auth_guard_failure_paths.test.js
//
// Node only -- no npm install, no browser, nothing to add to requirements.
// Not part of the pytest suite (that one covers the API; this covers the two
// portal scripts that decide what the browser draws).
//
// The point is to prove the FAILURE paths. Those are the ones that cannot be
// reproduced by clicking around a healthy site, and they are where the
// "sidebar is blank and it says I'm the Admin" bug lived: /api/auth/me did not
// come back, the guard revealed the page without dispatching
// `admin-session-ready`, so admin-role.js never ran, every role-gated nav link
// stayed hidden, and the user card kept its hard-coded "Admin" placeholder.
//
// The rules these scenarios pin down:
//   * a revealed page always has a rendered sidebar, or says "Reconnecting…";
//   * nothing ever names a role the server has not confirmed;
//   * only a 401 from /api/auth/me may end a session;
//   * a cached session is only reused for the token that produced it.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

// Defaults to the repo root, two levels up from tests/portal/.
const BASE = process.argv[2] || path.resolve(__dirname, '..', '..');
const GUARD = fs.readFileSync(path.join(BASE, 'app/static/js/admin-auth-guard.js'), 'utf8');
const ROLE = fs.readFileSync(path.join(BASE, 'app/static/js/admin-role.js'), 'utf8');

// Both files are classic scripts sharing one global lexical scope in the
// browser, so concatenating them is faithful.
const SRC = GUARD + '\n;\n' + ROLE;

function makeStore(initial, throwing) {
  const map = new Map(Object.entries(initial || {}));
  return {
    getItem(k) { if (throwing) throw new Error('storage blocked'); return map.has(k) ? map.get(k) : null; },
    setItem(k, v) { if (throwing) throw new Error('storage blocked'); map.set(k, String(v)); },
    removeItem(k) { if (throwing) throw new Error('storage blocked'); map.delete(k); },
    _map: map,
  };
}

// Minimal element/DOM stubs: only what these two files actually touch.
function makeEl(className, attrs) {
  const classes = new Set(String(className || '').split(/\s+/).filter(Boolean));
  return {
    className,
    _attrs: attrs || {},
    textContent: '',
    innerHTML: '',
    hidden: false,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      // Two-argument form included: applyRoleUI relies on it to re-hide.
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
      _classes: classes,
    },
    getAttribute(n) { return this._attrs[n] || null; },
    setAttribute(n, v) { this._attrs[n] = v; },
    appendChild() {}, insertBefore() {}, querySelector() { return null; },
  };
}

function run(scenario) {
  const log = [];
  const timers = [];
  let timerId = 1;

  const body = makeEl('admin-page adm-pending');
  // Initialised to exactly what partials/sidebar.html now ships as placeholders.
  const userName = makeEl('adm-user-name');
  userName.textContent = 'Signing in…';
  const userRole = makeEl('adm-user-role');
  userRole.textContent = '—';
  const avatar = makeEl('adm-avatar');
  // Two representative role-gated nav links, as the real sidebar has.
  const gated = [
    makeEl('adm-nav-link adm-role-gate', { 'data-roles': 'super_admin manager' }),
    makeEl('adm-nav-link adm-role-gate', { 'data-roles': 'super_admin' }),
  ];

  const byClass = {
    '.adm-user-name': userName,
    '.adm-user-role': userRole,
    '.adm-avatar': avatar,
    '.adm-topbar': null,
    '.adm-topbar-actions': null,
  };

  const listeners = {};
  const sessionReady = [];

  const document = {
    body,
    querySelector: (sel) => (sel in byClass ? byClass[sel] : null),
    querySelectorAll: (sel) => (sel === '[data-roles]' ? gated : []),
    getElementById: () => null,
    createElement: (t) => makeEl(t),
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    dispatchEvent: (e) => {
      if (e.type === 'admin-session-ready') sessionReady.push(e.detail);
      (listeners[e.type] || []).forEach((fn) => fn(e));
      return true;
    },
    hidden: false,
  };

  const location = { _href: '/admin/history' };
  Object.defineProperty(location, 'href', {
    get() { return this._href; },
    set(v) { log.push('NAVIGATE ' + v); this._href = v; },
  });

  const win = { location, addEventListener: () => {}, __PAGE_ROLES: scenario.pageRoles };

  let call = 0;
  const ctx = {
    window: win,
    document,
    localStorage: makeStore(scenario.storage, scenario.storageThrows),
    sessionStorage: makeStore({}),
    console: {
      warn: (...a) => log.push('warn: ' + a.join(' ')),
      error: (...a) => log.push('error: ' + a.join(' ')),
      log: () => {},
    },
    CustomEvent: class { constructor(type, opts) { this.type = type; this.detail = opts && opts.detail; } },
    AbortController: class { constructor() { this.signal = {}; } abort() { this.aborted = true; } },
    setTimeout: (fn, ms) => { const id = timerId++; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: (url) => {
      call += 1;
      const r = scenario.responses[Math.min(call - 1, scenario.responses.length - 1)];
      log.push('FETCH ' + url + ' -> ' + (r.hang ? 'never answers' : r.reject ? 'reject(' + r.reject + ')' : r.status));
      if (r.hang) return new Promise(() => {});  // a request that simply never comes back
      if (r.reject) return Promise.reject(Object.assign(new Error(r.reject), { name: r.reject }));
      return Promise.resolve({
        status: r.status,
        ok: r.status >= 200 && r.status < 300,
        json: () => (r.body === undefined ? Promise.reject(new Error('bad json')) : Promise.resolve(r.body)),
        headers: { get: () => null },
      });
    },
  };
  ctx.globalThis = ctx;

  try {
    vm.runInNewContext(SRC, ctx);
  } catch (e) {
    log.push('THREW AT LOAD: ' + e.message);
  }

  // Drain microtasks + queued timers until quiet (skipping the long heartbeat,
  // which would otherwise loop forever).
  const drain = async () => {
    for (let i = 0; i < 400; i++) {
      await new Promise((r) => setImmediate(r));
      const next = timers.find((t) => t.ms < 20000);
      if (!next) break;
      timers.splice(timers.indexOf(next), 1);
      try { next.fn(); } catch (e) { log.push('timer threw: ' + e.message); }
    }
  };

  return drain().then(() => ({
    log,
    revealed: !body.classList.contains('adm-pending'),
    sessionReadyCount: sessionReady.length,
    sessionReadyRoles: sessionReady.map((s) => s.role),
    sidebarUnhidden: gated.filter((g) => !g.classList.contains('adm-role-gate')).length,
    userName: userName.textContent,
    userRole: userRole.textContent,
    tokenAfter: ctx.localStorage._map.get('fkm_admin_token') || null,
    navigations: log.filter((l) => l.startsWith('NAVIGATE')),
    fetches: log.filter((l) => l.startsWith('FETCH')).length,
  }));
}

// A manager session as the guard would have cached it after a good check.
const MANAGER = { role: 'manager', name: 'Priya', email: 'p@x.in', activeFirmId: 2, activeFirmName: 'Zone B' };
const cachedManager = (token) => JSON.stringify({ tokenFingerprint: token.slice(-16), session: MANAGER });

const TOKEN = 'header.payload.abcdef0123456789';

const scenarios = [
  {
    name: 'A. /me 500s on every attempt, manager session cached  (the reported bug)',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 500 }],
    expect: (r) => r.revealed && r.sessionReadyCount >= 1
      && r.sessionReadyRoles.every((x) => x === 'manager')
      && r.sidebarUnhidden === 1 && r.userRole === 'Branch Manager' && r.userName === 'Priya'
      && r.tokenAfter === TOKEN && r.navigations.length === 0,
  },
  {
    name: 'B. /me times out on every attempt, manager session cached',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ reject: 'AbortError' }],
    expect: (r) => r.revealed && r.sessionReadyRoles.every((x) => x === 'manager')
      && r.sidebarUnhidden === 1 && r.tokenAfter === TOKEN && r.navigations.length === 0,
  },
  {
    name: 'C. /me 500s with NO cache — must not claim a role',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN },
    responses: [{ status: 500 }],
    expect: (r) => r.revealed && r.sessionReadyCount === 0 && r.sidebarUnhidden === 0
      && r.userName === 'Reconnecting…' && r.userRole === '—'
      && r.tokenAfter === TOKEN && r.navigations.length === 0,
  },
  {
    name: 'D. /me 403 — must NOT destroy a working session',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 403 }],
    expect: (r) => r.tokenAfter === TOKEN && r.navigations.length === 0 && r.revealed,
  },
  {
    name: 'E. /me 401 — a real dead session still signs out',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 401 }],
    expect: (r) => r.tokenAfter === null && r.navigations.join() === 'NAVIGATE /login',
  },
  {
    name: 'F. /me recovers on the 2nd attempt — confirmed session wins',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 502 }, { status: 200, body: MANAGER }],
    expect: (r) => r.revealed && r.sessionReadyRoles.includes('manager')
      && r.sidebarUnhidden === 1 && r.navigations.length === 0,
  },
  {
    name: 'G. cached session belongs to a DIFFERENT token — must be ignored',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager('someone.elses.tokenAAAAAAAAAAAA') },
    responses: [{ status: 500 }],
    expect: (r) => r.sessionReadyCount === 0 && r.sidebarUnhidden === 0 && r.userName === 'Reconnecting…',
  },
  {
    name: 'H. cached role is not allowed on this page — must not be painted',
    pageRoles: ['super_admin'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 500 }],
    expect: (r) => r.sessionReadyCount === 0 && r.sidebarUnhidden === 0,
  },
  {
    name: 'I. localStorage throws outright — no crash, no page left hidden',
    pageRoles: ['super_admin', 'manager'],
    storage: {},
    storageThrows: true,
    responses: [{ status: 200, body: MANAGER }],
    expect: (r) => r.navigations.join() === 'NAVIGATE /login'
      && !r.log.some((l) => l.startsWith('THREW AT LOAD')),
  },
  {
    name: 'J. /me 200 but an unusable body — treated as transient, not a logout',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 200, body: { error: 'nope' } }],
    expect: (r) => r.tokenAfter === TOKEN && r.navigations.length === 0
      && r.revealed && r.sessionReadyRoles.every((x) => x === 'manager'),
  },
  {
    name: 'K. sidebar is drawn from cache BEFORE /me answers (slow server)',
    pageRoles: ['super_admin', 'manager'],
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    // Never answers at all: nothing but the optimistic path can have run.
    responses: [{ hang: true }],
    expect: (r) => r.revealed && r.sidebarUnhidden === 1
      && r.userRole === 'Branch Manager' && r.userName === 'Priya',
  },
  {
    name: 'L. cached role is stale — the confirmed role re-hides the old links',
    pageRoles: ['super_admin', 'manager', 'staff'],
    // Cache says manager; the server says this account is now staff. The
    // manager-only link must not be left on screen.
    storage: { fkm_admin_token: TOKEN, fkm_admin_session: cachedManager(TOKEN) },
    responses: [{ status: 200, body: { role: 'staff', name: 'Priya', email: 'p@x.in', activeFirmId: 2, activeFirmName: 'Zone B' } }],
    expect: (r) => r.revealed && r.sidebarUnhidden === 0
      && r.userRole === 'Reception' && r.navigations.length === 0,
  },
];

(async () => {
  let failed = 0;
  for (const s of scenarios) {
    const r = await run(s);
    let ok = false;
    try { ok = !!s.expect(r); } catch (e) { ok = false; }
    if (!ok) failed += 1;
    console.log((ok ? 'PASS  ' : 'FAIL  ') + s.name);
    if (!ok) {
      console.log('        revealed=' + r.revealed
        + ' sessionReady=' + JSON.stringify(r.sessionReadyRoles)
        + ' unhidden=' + r.sidebarUnhidden
        + ' name=' + JSON.stringify(r.userName)
        + ' role=' + JSON.stringify(r.userRole)
        + ' token=' + (r.tokenAfter ? 'kept' : 'cleared')
        + ' nav=' + JSON.stringify(r.navigations)
        + ' fetches=' + r.fetches);
      r.log.forEach((l) => console.log('        | ' + l));
    }
  }
  console.log('\n' + (scenarios.length - failed) + '/' + scenarios.length + ' passed');
  process.exit(failed ? 1 : 0);
})();
