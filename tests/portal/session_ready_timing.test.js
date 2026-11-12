// Headless check that `admin-session-ready` is never fired into a page whose
// listeners have not loaded yet.
//
//     node tests/portal/session_ready_timing.test.js
//
// Node only, like auth_guard_failure_paths.test.js. admin-auth-guard.js runs
// before admin-role.js (and the page's own script) in base.html. Its optimistic
// dispatch (setTimeout 0) and the /api/auth/me answer can both land while the
// parser is still blocked downloading admin-role.js -- on a cold cache that is
// exactly what happened, and the event reached no listener: the sidebar stayed
// on "Signing in…" with no links and the new-feature tiles stayed hidden until
// the next navigation. The guard now holds the event until DOMContentLoaded
// while the document is still loading.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const BASE = process.argv[2] || path.resolve(__dirname, '..', '..');
const GUARD = fs.readFileSync(path.join(BASE, 'app/static/js/admin-auth-guard.js'), 'utf8');
const ROLE = fs.readFileSync(path.join(BASE, 'app/static/js/admin-role.js'), 'utf8');

function makeEl(className, attrs) {
  const classes = new Set(String(className || '').split(/\s+/).filter(Boolean));
  return {
    _attrs: attrs || {},
    textContent: '',
    innerHTML: '',
    hidden: false,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    },
    getAttribute(n) { return this._attrs[n] || null; },
    setAttribute(n, v) { this._attrs[n] = v; },
    appendChild() {}, insertBefore() {}, querySelector() { return null; },
  };
}

const ADMIN = { role: 'super_admin', name: 'Chain Owner', email: 'a@x.in', activeFirmId: 1, activeFirmName: 'Zone A', newFeatures: true };
const TOKEN = 'header.payload.abcdef0123456789';

async function run(readyState, cached) {
  const timers = [];
  const listeners = {};
  const sessionReady = [];
  const body = makeEl('admin-page adm-pending');
  const userName = makeEl('adm-user-name');
  userName.textContent = 'Signing in…';
  const gated = [makeEl('adm-nav-link adm-role-gate', { 'data-roles': 'super_admin manager' })];
  const byClass = { '.adm-user-name': userName, '.adm-user-role': makeEl(''), '.adm-avatar': makeEl('') };
  const store = new Map(Object.entries({
    fkm_admin_token: TOKEN,
    ...(cached ? { fkm_admin_session: JSON.stringify({ tokenFingerprint: TOKEN.slice(-16), session: ADMIN }) } : {}),
  }));
  const storage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
  const document = {
    readyState,
    body,
    querySelector: (sel) => byClass[sel] || null,
    querySelectorAll: (sel) => (sel === '[data-roles]' ? gated : []),
    getElementById: () => null,
    createElement: (t) => makeEl(t),
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    dispatchEvent: (e) => {
      if (e.type === 'admin-session-ready') sessionReady.push(e.detail);
      (listeners[e.type] || []).slice().forEach((fn) => fn(e));
      return true;
    },
    hidden: false,
  };
  const ctx = {
    window: { location: { href: '/admin/dashboard', pathname: '/admin/dashboard' }, addEventListener: () => {}, __PAGE_ROLES: ['super_admin'] },
    document,
    localStorage: storage,
    sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    console: { warn: () => {}, error: () => {}, log: () => {} },
    CustomEvent: class { constructor(type, opts) { this.type = type; this.detail = opts && opts.detail; } },
    AbortController: class { constructor() { this.signal = {}; } abort() {} },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: () => Promise.resolve({ status: 200, ok: true, json: () => Promise.resolve(ADMIN), headers: { get: () => null } }),
  };
  ctx.globalThis = ctx;
  const drain = async () => {
    for (let i = 0; i < 50; i++) {
      await new Promise((r) => setImmediate(r));
      const next = timers.find((t) => t.ms < 20000);
      if (!next) break;
      timers.splice(timers.indexOf(next), 1);
      next.fn();
    }
  };

  vm.createContext(ctx);
  // 1. Only the guard has run; the optimistic timer and the /api/auth/me answer
  //    both resolve while admin-role.js is still "downloading".
  vm.runInContext(GUARD, ctx);
  await drain();
  const before = { dispatched: sessionReady.length, name: userName.textContent };
  // 2. admin-role.js arrives and runs, then the parser finishes.
  vm.runInContext(ROLE, ctx);
  if (document.readyState === 'loading') {
    document.readyState = 'interactive';
    document.dispatchEvent({ type: 'DOMContentLoaded' });
  }
  await drain();
  return {
    before,
    dispatched: sessionReady.length,
    name: userName.textContent,
    sidebar: gated.every((g) => !g.classList.contains('adm-role-gate')),
  };
}

const cases = [
  {
    name: 'still loading, cached session: nothing fired before the scripts load; sidebar drawn after',
    go: () => run('loading', true),
    expect: (r) => r.before.dispatched === 0 && r.dispatched >= 1 && r.name === 'Chain Owner' && r.sidebar,
  },
  {
    name: 'still loading, no cache: /me answer held until the scripts load; sidebar drawn after',
    go: () => run('loading', false),
    expect: (r) => r.before.dispatched === 0 && r.dispatched === 1 && r.name === 'Chain Owner' && r.sidebar,
  },
  {
    name: 'already loaded: dispatched straight away, as before',
    go: () => run('complete', false),
    expect: (r) => r.before.dispatched === 1 && r.dispatched === 1,
  },
];

(async () => {
  let passed = 0;
  for (const c of cases) {
    const r = await c.go();
    const ok = c.expect(r);
    if (ok) passed += 1;
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${c.name}`);
    if (!ok) console.log('      ' + JSON.stringify(r));
  }
  console.log(`\n${passed}/${cases.length} passed`);
  process.exit(passed === cases.length ? 0 : 1);
})();
