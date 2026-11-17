// Redirects to the login page if there is no authenticated admin session,
// and enforces per-page role restrictions declared via window.__PAGE_ROLES
// (an array of allowed roles, set in a <script> tag before this file loads;
// omit it on pages open to every role).
// Must load before assets/js/admin-role.js and assets/js/admin.js.
//
// Auth is JWT-based: login.html stores the token from POST /api/auth/login
// in localStorage — deliberately shared across every tab of the browser, so
// there is only ever one active login per browser, not one per tab (logging
// in as a different account in one tab replaces the session everywhere).
// Every request (this guard's own check included) attaches it as an
// Authorization: Bearer header instead of relying on a cookie.
// getAdminToken()/adminAuthHeaders() are shared with admin.js.
//
// Because the token is shared, another tab can change it under this tab's
// feet at any moment (a login, a logout, a switch to a different account).
// The `storage` event fires automatically in every OTHER same-origin tab
// the instant localStorage changes (never in the tab that made the change),
// so it's used below to make every open tab immediately re-validate itself
// instead of silently carrying on as a stale role until its own next
// navigation or poll — that staleness was the actual bug behind "logged in
// as Manager, but it showed Admin".
//
// Every /admin/* page's HTML renders fully server-side with no role check —
// role is only enforced here, client-side, after the page has already
// loaded. Without the reveal-gate below, that meant a disallowed role's page
// (e.g. an Admin-only Dashboard reached by a Manager) would flash on screen
// for the length of this fetch before the redirect below fired. base.html's
// <body> starts with the `adm-pending` class, which admin.css hides `.adm-main`
// under — this file is the only thing that ever removes it (see revealPage()).
//
// Two rules govern everything below, and both were learned the hard way:
//
//   1. A page must never be left mid-rendered. `admin-session-ready` is what
//      admin-role.js waits on to fill the sidebar and un-hide every
//      `[data-roles]` element, so it has to be dispatched on EVERY path that
//      reveals the page — including the ones where the server never answered.
//      It used to fire only on success, which left a revealed page with an
//      empty sidebar and the user card's hard-coded "Admin" placeholder still
//      showing: read, understandably, as "I have been signed in as the Admin".
//   2. Only a 401 from /api/auth/me ends a session. A timeout, a 500, a 502, a
//      body that isn't JSON — none of those mean the login is invalid, and
//      treating them that way threw away working sessions mid-shift.
const ADMIN_ROLE_HOME = {
    super_admin: '/admin/overview',
    manager: '/admin/overview',
    staff: '/admin/ticket-counter',
    gate_operator: '/admin/gate',
    party_manager: '/admin/parties',
    cafe_staff: '/admin/pos',
    retail_staff: '/admin/pos',
    accountant: '/admin/overview',
};

// Where an Admin picks which branch they're working in. Excluded from the
// firm gate below for the obvious reason.
const FIRM_SELECT_PAGE = '/admin/select-firm';

// ---------------------------------------------------------------------------
// Storage access
//
// Every read and write goes through these. `localStorage` does not merely
// return null when a browser refuses it — the property access itself THROWS
// (a hardened privacy setting, "block all cookies", some managed-device
// policies, an iframe with storage partitioned off). An uncaught throw in the
// gate below would abort this whole script: no redirect, no reveal, and a page
// left hidden forever under `.adm-pending`. Failing soft to null instead means
// the worst case is "treated as not logged in", which is recoverable.
// ---------------------------------------------------------------------------
function readStored(key) {
    try {
        return localStorage.getItem(key);
    } catch (e) {
        return null;
    }
}

function writeStored(key, value) {
    try {
        localStorage.setItem(key, value);
        return true;
    } catch (e) {
        return false;
    }
}

function removeStored(key) {
    try {
        localStorage.removeItem(key);
    } catch (e) { /* nothing we can do, and nothing depends on it */ }
}

function getAdminToken() {
    return readStored('fkm_admin_token');
}

// ---------------------------------------------------------------------------
// Active branch
//
// Stored beside the token and shared across tabs the same way, so a browser
// has one active zone rather than one per tab — the same model as the login
// itself. It rides on every request as X-Firm-Id (see adminAuthHeaders), which
// is why multi-firm needed no change to a single endpoint URL.
//
// Sending it from here is safe even though it's client-side state: the server
// only honours it for an Admin. For a Manager or Staff member it reads their
// branch off their own account row and ignores whatever arrives, so this can't
// be edited in devtools to see another zone.
// ---------------------------------------------------------------------------
function getActiveFirmId() {
    return readStored('fkm_active_firm_id');
}

function getActiveFirmName() {
    return readStored('fkm_active_firm_name');
}

function setActiveFirm(id, name) {
    // Returns whether the choice is actually readable back afterwards. It used
    // to return nothing and bail silently on a falsy id, so a failed write was
    // indistinguishable from a successful one -- the caller navigated away and
    // the next page bounced straight back to the picker with no explanation.
    if (!id) return false;
    if (!writeStored('fkm_active_firm_id', String(id))) return false;
    writeStored('fkm_active_firm_name', name || '');
    return getActiveFirmId() === String(id);
}

function clearActiveFirm() {
    removeStored('fkm_active_firm_id');
    removeStored('fkm_active_firm_name');
}

// A redirect to the picker is only useful if the choice then sticks. If it does
// not -- storage blocked, a write that silently failed -- the gate below sends
// the admin back every single time and the picker looks broken with no clue why.
// Count the attempts per tab so we can stop and say something instead.
function countFirmRedirect() {
    try {
        const n = parseInt(sessionStorage.getItem('fkm_firm_redirects') || '0', 10) + 1;
        sessionStorage.setItem('fkm_firm_redirects', String(n));
        return n;
    } catch (e) {
        return 1;  // storage unavailable; let the redirect happen once
    }
}

function resetFirmRedirects() {
    try {
        sessionStorage.removeItem('fkm_firm_redirects');
    } catch (e) { /* nothing to reset */ }
}

/** True if the browser really can hold the choice. Called before relying on it. */
function canPersistFirm() {
    try {
        localStorage.setItem('fkm_storage_probe', '1');
        localStorage.removeItem('fkm_storage_probe');
        return true;
    } catch (e) {
        return false;
    }
}

function adminAuthHeaders(extra) {
    const token = getAdminToken();
    const firmId = getActiveFirmId();
    const headers = Object.assign({}, extra, token ? { Authorization: `Bearer ${token}` } : {});
    // Omitted entirely when no zone is active: an Admin who hasn't picked yet
    // gets consolidated reads across all three, and writes are refused rather
    // than filed under a guessed branch.
    if (firmId) headers['X-Firm-Id'] = firmId;
    return headers;
}

/** Switches zone: clear it on the server, then go back to the picker. */
function adminSwitchFirm() {
    fetch('/api/auth/active-firm', {
        method: 'POST',
        headers: adminAuthHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ firmId: null }),
    }).finally(() => {
        clearActiveFirm();
        resetFirmRedirects();
        window.location.href = FIRM_SELECT_PAGE;
    });
}

function revealPage() {
    document.body.classList.remove('adm-pending');
}

// ---------------------------------------------------------------------------
// The last confirmed /api/auth/me result, cached alongside the token (same
// "shared across tabs" model). Because this is a traditional multi-page site,
// EVERY navigation reruns the reveal-gate fetch below from scratch — on a slow
// connection that meant a visible white flash of the main content area on
// every single click, not just on errors. Reveal optimistically from this
// cache while the real check still runs in the background.
//
// The WHOLE session object is cached, not just the role string, because the
// role alone was not enough to survive a failed check. admin-role.js paints
// the sidebar (and admin.js's getAdminRole() decides which columns and action
// buttons exist) only from the `admin-session-ready` event, which used to be
// dispatched *only* on a successful fetch. So any transient failure left the
// page revealed but with every `[data-roles]` element still hidden by
// `.adm-role-gate` — an empty sidebar next to the user card's hard-coded
// "Admin" placeholder. That is the "it says I'm logged in as Admin and the
// left sidebar is blank" report, and it needed no admin to have ever signed in
// on the device. Caching the full session lets the failure paths below
// dispatch `admin-session-ready` from the last known-good answer instead of
// leaving the page half-rendered.
//
// It is deliberately fingerprinted against the token that produced it: the
// token is shared browser-wide, so a cache written under one account must
// never be trusted to describe another. A mismatch is treated as no cache.
// ---------------------------------------------------------------------------
const SESSION_CACHE_KEY = 'fkm_admin_session';

/** Enough of the token to tell two of them apart; never the whole thing. */
function tokenFingerprint(token) {
    return token ? String(token).slice(-16) : '';
}

function getCachedSession() {
    const token = getAdminToken();
    if (!token) return null;
    const raw = readStored(SESSION_CACHE_KEY);
    if (!raw) return null;
    let cached;
    try {
        cached = JSON.parse(raw);
    } catch (e) {
        return null;  // corrupt or from an older format
    }
    if (!cached || typeof cached !== 'object') return null;
    if (cached.tokenFingerprint !== tokenFingerprint(token)) return null;
    if (!cached.session || !cached.session.role) return null;
    return cached.session;
}

function setCachedSession(session) {
    if (!session || !session.role) {
        removeStored(SESSION_CACHE_KEY);
        removeStored('fkm_admin_role');
        return;
    }
    writeStored(SESSION_CACHE_KEY, JSON.stringify({
        tokenFingerprint: tokenFingerprint(getAdminToken()),
        session: session,
    }));
    // Kept in step for one release only: a browser still running the previously
    // cached copy of this file reads the role from here.
    writeStored('fkm_admin_role', session.role);
}

/** True when `role` is permitted on this page. No declaration means "everyone". */
function roleAllowedHere(role) {
    const allowedRoles = window.__PAGE_ROLES;
    if (!role) return false;
    if (!Array.isArray(allowedRoles)) return true;
    return allowedRoles.includes(role);
}

// Draws the page from the last confirmed session before the fetch below has
// answered, so a navigation on a slow connection shows a complete screen
// instead of a revealed page with an empty sidebar. The real answer replaces
// this the moment it lands, and admin-role.js applies a corrected role in both
// directions (it re-hides as well as un-hides), so a cached role that has since
// changed is fully undone rather than half-applied.
//
// Only ever the cache for THIS token (getCachedSession fingerprints it), and
// only when that role is permitted on this page — so this can show a page its
// role may not have, but never another account's identity.
function maybeRevealOptimistically() {
    const cached = getCachedSession();
    if (!cached || !roleAllowedHere(cached.role)) return;
    window.__ADMIN_SESSION = cached;
    revealPage();
    dispatchSessionReadySoon(cached);
}

// A blank/broken page after this check used to be possible: any transient
// failure here (a gunicorn worker cycling mid-request, a momentary network
// blip, a slow response) was treated the same as "not logged in" — wiping an
// otherwise-valid token and bouncing to /login. Only a real 401 means the
// session is actually invalid; anything else is retried, and if every attempt
// fails the page falls back to the cached session (see ensurePageUsable)
// rather than being yanked out from under the user or left hidden forever
// under the reveal-gate.
//
// 403 is deliberately NOT treated as an invalid session. /api/auth/me only
// ever answers 200 or 401 (see blueprints/auth.me), so a 403 arriving here did
// not come from the session check at all — it would be a proxy, a WAF or an
// error page — and destroying a working login over one was a hair trigger with
// no upside.
//
// This fetch also needs its own timeout: without one, a request that stalls
// (flaky WiFi, a dead connection that never actually errors) would simply
// never resolve or reject — meaning revealPage() below would never run and
// the page would stay hidden under the reveal-gate indefinitely, which is
// exactly the "blank screen" this whole guard exists to prevent.
//
// The timeout is generous on purpose. It was 8s, which is shorter than
// /api/invoices takes to come back on a busy day — and because gunicorn's
// default sync worker serves one request at a time, a Platform History poll
// in flight could hold this check off for longer than its own deadline. The
// check then "failed" while the server was perfectly healthy, which is what
// made the blank sidebar look random and made Platform History (by far the
// heaviest page) the one that triggered it most.
const SESSION_CHECK_TIMEOUT_MS = 20000;

// Attempts before falling back, and how long to wait between them. Backing off
// rather than hammering: if the worker is busy, three rapid retries just join
// the queue that caused the problem.
const SESSION_CHECK_RETRY_DELAYS_MS = [1000, 3000, 6000];

// Once we have fallen back, keep checking quietly in the background so the page
// heals itself the moment the server is reachable again, instead of staying
// degraded until the user happens to click something.
const SESSION_RECHECK_INTERVAL_MS = 30000;

let sessionRecheckTimer = null;

/** Announces the session to admin-role.js and the page's own render scripts.
 *
 * Isolated in a try/catch because `dispatchEvent` runs its listeners
 * synchronously and re-throws whatever they throw. Inside the fetch chain
 * below that exception would land in `.catch` and be misread as a failed
 * session check — retrying, and on a page whose render code throws every
 * time, retrying forever. A broken render script must not be able to look
 * like a broken login.
 */
function dispatchSessionReady(admin) {
    whenPageScriptsLoaded(() => {
        try {
            document.dispatchEvent(new CustomEvent('admin-session-ready', { detail: admin }));
        } catch (e) {
            console.error('A page render script failed after the session was confirmed:', e);
        }
    });
}

/** Runs `fn` once every script in the page has executed.
 *
 * The listeners for `admin-session-ready` live in admin-role.js, admin.js and
 * the page's own script — all parsed AFTER this file. A timer or a fetch can
 * resolve while the parser is still blocked downloading one of them (a cold
 * cache, a slow static file), and an event fired then reaches no listener and
 * is lost for good: the sidebar stayed on "Signing in…" with no links, and the
 * new-feature tiles stayed hidden, until the next navigation. While the
 * document is still loading, wait for DOMContentLoaded — by then every
 * parser-blocking script has run, and this listener (added by the first of
 * them) fires before the page scripts' own DOMContentLoaded handlers.
 */
function whenPageScriptsLoaded(fn) {
    if (typeof document !== 'undefined' && document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', fn, { once: true });
    } else {
        fn();
    }
}

// Set the moment the server's own answer has been applied. After that, no
// cached/optimistic answer may be dispatched: a queued one describes an older
// state, and applying it on top would undo the correction. This is not
// theoretical — the optimistic dispatch below is deferred by a macrotask, and
// nothing guarantees a fetch cannot settle first.
let sessionConfirmed = false;

/** Same as dispatchSessionReady, but safe to call before the rest of the
 * page's scripts exist, and never able to overwrite a confirmed answer.
 *
 * The gate at the bottom of this file runs while this is still the last script
 * the browser has executed: admin-role.js and the page's own render script,
 * both of which listen for this event, are the NEXT <script> tags in
 * base.html and have not loaded yet. Dispatching synchronously from there
 * would fire the event into a document with no listeners on it and silently
 * lose it. One macrotask is not always enough to get behind them (the parser
 * can still be waiting on their download), so dispatchSessionReady itself also
 * holds the event until the document has finished loading.
 */
function dispatchSessionReadySoon(admin) {
    setTimeout(() => {
        if (sessionConfirmed) return;  // the server has since answered; it wins
        dispatchSessionReady(admin);
    }, 0);
}

/** Makes the page usable without a confirmed answer from the server.
 *
 * Without this, a failed check revealed the page but never dispatched
 * `admin-session-ready` — so admin-role.js never ran, every `[data-roles]`
 * element stayed hidden under `.adm-role-gate`, and the sidebar was left empty
 * with its hard-coded "Admin" placeholder showing. Replaying the last confirmed
 * session produces the correct sidebar for the actual signed-in user.
 *
 * Idempotent, keyed off `window.__ADMIN_SESSION`: whichever path set that — a
 * real answer or an earlier fallback — has already rendered the sidebar, so
 * there is nothing to do but make sure the page is visible. That also covers a
 * bfcache restore, which re-hides the page before re-checking.
 */
function ensurePageUsable(why) {
    // Already rendered — by a confirmed answer or by the optimistic path — so
    // there is nothing to draw, only a page to un-hide.
    if (sessionConfirmed || window.__ADMIN_SESSION) {
        revealPage();
        return true;
    }
    const cached = getCachedSession();
    if (cached && roleAllowedHere(cached.role)) {
        console.warn('Could not verify admin session (' + why + ') — using the last confirmed session.');
        window.__ADMIN_SESSION = cached;
        revealPage();
        dispatchSessionReady(cached);
        return true;
    }
    // No trustworthy cache. Reveal anyway (a hidden page helps nobody) but do
    // NOT invent a role: the sidebar's placeholder is neutral now, so the page
    // reads as "still loading" rather than as a different account. Say so
    // plainly instead of leaving "Signing in…" sitting there indefinitely —
    // the retries keep running and will fill it in properly.
    console.warn('Could not verify admin session (' + why + ') — no cached session to fall back on.');
    const nameEl = document.querySelector('.adm-user-name');
    if (nameEl) nameEl.textContent = 'Reconnecting…';
    revealPage();
    return false;
}

/** Retries the check quietly, forever, until it succeeds. */
function scheduleSessionRecheck() {
    if (sessionRecheckTimer !== null) return;  // already pending
    sessionRecheckTimer = setTimeout(() => {
        sessionRecheckTimer = null;
        if (!getAdminToken()) return;  // signed out meanwhile; nothing to verify
        runAdminSessionCheck(0);
    }, SESSION_RECHECK_INTERVAL_MS);
}

function retryOrFallBack(attempt, why) {
    // Fall back on the FIRST failure, not after the last retry. Four attempts
    // at a 20s timeout is over a minute, and spending that with the page
    // revealed but the sidebar empty would be the very symptom this is meant to
    // remove. So make the page fully usable from the cache straight away and
    // let the retries run underneath — a successful one replaces the cached
    // session with the confirmed one.
    ensurePageUsable(why);

    const delay = SESSION_CHECK_RETRY_DELAYS_MS[attempt];
    if (delay !== undefined) {
        setTimeout(() => runAdminSessionCheck(attempt + 1), delay);
    } else {
        // Out of quick retries: drop to the slow heartbeat so the page still
        // heals itself once the server is reachable again.
        scheduleSessionRecheck();
    }
}

function runAdminSessionCheck(attempt) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), SESSION_CHECK_TIMEOUT_MS);
    fetch('/api/auth/me', { headers: adminAuthHeaders(), signal: controller.signal })
        .finally(() => clearTimeout(timer))
        .then((res) => {
            if (res.status === 401) {
                removeStored('fkm_admin_token');
                setCachedSession(null);
                window.location.href = '/login';
                return null;
            }
            if (!res.ok) {
                retryOrFallBack(attempt, 'status ' + res.status);
                return null;
            }
            return res.json();
        })
        .then((admin) => {
            if (!admin) return;
            // A 200 that isn't the shape we expect (a proxy's HTML error page
            // served as JSON, a truncated body) must not be mistaken for a
            // session. Treat it like any other transient failure.
            if (!admin.role) {
                retryOrFallBack(attempt, 'unrecognised response');
                return;
            }
            // Confirmed good: this answer now outranks any cached one, including
            // an optimistic dispatch still sitting on the macrotask queue.
            sessionConfirmed = true;
            // Stop any background re-check still pending.
            if (sessionRecheckTimer !== null) {
                clearTimeout(sessionRecheckTimer);
                sessionRecheckTimer = null;
            }
            window.__ADMIN_SESSION = admin;
            setCachedSession(admin);

            const allowedRoles = window.__PAGE_ROLES;
            if (Array.isArray(allowedRoles) && !allowedRoles.includes(admin.role)) {
                // The optimistic reveal above may have already painted this page from a
                // stale cached role — now confirmed wrong, so navigate away immediately
                // rather than leaving it visible.
                const home = ADMIN_ROLE_HOME[admin.role] || '/admin/overview';
                window.location.href = home;
                return;
            }

            // An Admin belongs to no single zone, so they must pick one before any page
            // can mean anything. Reads would otherwise silently show all three branches
            // added together and writes would be refused with "Select a branch first".
            // The server says which zone this login is in. Deciding from
            // localStorage is what caused the pick-a-zone loop: a browser that
            // would not persist the value sent the admin back every time.
            // localStorage is now only a display cache, kept in step below.
            if (admin.activeFirmId) {
                setActiveFirm(admin.activeFirmId, admin.activeFirmName);
            } else if (admin.role === 'super_admin') {
                clearActiveFirm();
            }

            if (admin.role === 'super_admin' && !admin.activeFirmId && !window.__PAGE_SKIP_FIRM_GATE) {
                if (countFirmRedirect() > 3) {
                    // Sending them round again would just repeat this forever.
                    // Dispatch anyway: the session itself is confirmed good, so the
                    // sidebar must still render — bailing out with only revealPage()
                    // left an empty sidebar on top of an already confusing state.
                    revealPage();
                    dispatchSessionReady(admin);
                    console.error('Branch selection is not sticking on the server.');
                    alert(
                        'The selected branch could not be confirmed. Please sign out and sign in again, ' +
                        'and contact technical support if this keeps happening.'
                    );
                    return;
                }
                window.location.href = FIRM_SELECT_PAGE;
                return;
            }
            // Got through with a zone in hand, so the count is meaningless now.
            resetFirmRedirects();

            revealPage();
            dispatchSessionReady(admin);
        })
        .catch((e) => {
            // Includes the AbortError from our own timeout above, and any throw
            // from the .then handlers (e.g. a body that isn't JSON).
            retryOrFallBack(attempt, (e && e.name) || 'network error');
        });
}

(function () {
    if (!getAdminToken()) {
        window.location.href = '/login';
        return;
    }
    maybeRevealOptimistically();
    runAdminSessionCheck(0);
})();

// Browsers can restore a page from the back/forward cache (bfcache) — e.g.
// hitting the Back button — without re-running any of the checks above,
// just repainting whatever was on screen the moment the user navigated away.
// If a different account logged in since then (same browser, another tab,
// or this same tab after a logout), Back could silently show that STALE,
// possibly wrong-role page with none of this file's guards having run again.
// Forcing a fresh check on every bfcache restore closes that gap.
window.addEventListener('pageshow', (event) => {
    if (event.persisted) {
        document.body.classList.add('adm-pending');
        maybeRevealOptimistically();
        runAdminSessionCheck(0);
    }
});

// Fires in every OTHER open tab the moment fkm_admin_token changes here —
// someone logged in, logged out, or switched accounts. Without this, those
// other tabs would keep running under whatever role they last checked,
// possibly not matching the browser's actual current session anymore, until
// something else (a click, a poll) happened to trigger a fresh check. This
// makes that happen immediately instead.
window.addEventListener('storage', (event) => {
    // The active branch is shared across tabs just like the token, so a switch
    // in one tab leaves every other tab displaying another branch's rows under
    // the new branch's name — the same class of staleness as the role bug above,
    // and a far more dangerous one, since it invites acting on the wrong books.
    // A reload is enough: every request re-reads the header from localStorage.
    if (event.key === 'fkm_active_firm_id') {
        window.location.reload();
        return;
    }
    if (event.key !== 'fkm_admin_token') return;
    if (!event.newValue) {
        // Logged out (or the token was cleared) in another tab. Drop the cached
        // session too, so the next login on this browser cannot be painted as
        // the account that just left.
        setCachedSession(null);
        window.location.href = '/login';
        return;
    }
    // Deliberately no maybeRevealOptimistically() here — the token just changed
    // out from under this tab, so the cached role may belong to a different
    // account entirely. Wait for a real confirmation instead of risking exactly
    // the "showed the wrong role's page" bug this listener exists to prevent.
    //
    // Clearing __ADMIN_SESSION is part of that: it is what ensurePageUsable()
    // treats as "already rendered and still valid", and it currently describes
    // the account that has just been replaced. The session cache is
    // fingerprinted against the token, so it will not be reused for the new one
    // either — this tab now genuinely does not know who it is, and says so
    // until the server answers.
    window.__ADMIN_SESSION = undefined;
    document.body.classList.add('adm-pending');
    runAdminSessionCheck(0);
});

function adminLogout() {
    fetch('/api/auth/logout', { method: 'POST', headers: adminAuthHeaders() })
        .finally(() => {
            removeStored('fkm_admin_token');
            setCachedSession(null);
            // Otherwise the next person to log in on this browser inherits
            // whichever zone the previous session happened to be looking at.
            clearActiveFirm();
            window.location.href = '/login';
        });
}
