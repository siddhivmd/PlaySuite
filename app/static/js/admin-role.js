// Fills the sidebar user card from the authenticated session and reveals
// elements permitted for the current role. Relies on
// admin-auth-guard.js firing an 'admin-session-ready' event once
// /api/auth/me resolves. Any element (sidebar nav link, a stat card, a
// whole section) opts into a role by listing it in a space-separated
// data-roles attribute AND the `adm-role-gate` class — that class's CSS
// rule (display: none) is what actually hides it, so a disallowed role
// never sees so much as a flash of the content while this JS is still
// waiting on /api/auth/me; we only ever remove the class, never hide
// via inline style. Elements without data-roles are shown to everyone.
// This is page content visibility only, not a security boundary — the
// API endpoints behind these views enforce roles server-side
// regardless of what's hidden client-side.

// The four roles of the proposal (Admin, Centre Manager, Front Desk, Café
// Manager) first; the narrower roles stay for accounts that use them.
const ADMIN_ROLE_LABELS = {
    super_admin: 'Admin',
    manager: 'Centre Manager',
    staff: 'Front Desk',
    gate_operator: 'Gate Operator',
    party_manager: 'Party Manager',
    cafe_staff: 'Café Manager',
    retail_staff: 'Retail Staff',
    accountant: 'Accountant',
};

function formatLiveClock() {
    return new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

// Ticking clock + fun-zone pill in the topbar — unlike a toast, these stay on
// screen on every page for as long as the admin is logged in, and only go
// away because logging out takes them back to login.html. Not every page
// template defines its own `.adm-topbar-actions` container (only the ones
// with a page-specific button, like Staff/Managers' "Add" button, do) — so
// one is created on demand, which is what makes this show up on every admin
// page rather than just those two.
function ensureWelcomeBanner(admin) {
    const topbar = document.querySelector('.adm-topbar');
    if (!topbar) return;
    let topbarActions = document.querySelector('.adm-topbar-actions');
    if (!topbarActions) {
        topbarActions = document.createElement('div');
        topbarActions.className = 'adm-topbar-actions';
        topbar.appendChild(topbarActions);
    }

    // Repeated from the sidebar on purpose: the sidebar collapses on mobile, and
    // this is the one fact that has to survive that — which branch you're acting on.
    const firmName = getActiveFirmName();
    if (firmName) {
        let firmPill = document.getElementById('admFirmPill');
        if (!firmPill) {
            firmPill = document.createElement('div');
            firmPill.id = 'admFirmPill';
            firmPill.className = 'adm-live-pill adm-firm-pill';
            topbarActions.insertBefore(firmPill, topbarActions.firstChild);
        }
        // textContent, not innerHTML — the firm name is admin-editable.
        firmPill.textContent = '';
        const icon = document.createElement('i');
        icon.className = 'bi bi-shop';
        const label = document.createElement('span');
        label.textContent = firmName;
        firmPill.appendChild(icon);
        firmPill.appendChild(document.createTextNode(' '));
        firmPill.appendChild(label);
    }

    let clockEl = document.getElementById('admClockPill');
    if (!clockEl) {
        clockEl = document.createElement('div');
        clockEl.id = 'admClockPill';
        clockEl.className = 'adm-live-pill adm-clock-pill';
        topbarActions.insertBefore(clockEl, topbarActions.firstChild);
        setInterval(() => {
            clockEl.innerHTML = `<i class="bi bi-clock-fill"></i> ${formatLiveClock()}`;
        }, 1000);
    }
    clockEl.innerHTML = `<i class="bi bi-clock-fill"></i> ${formatLiveClock()}`;
}

// The active branch, shown in the sidebar under the logo. Reads the name the
// auth guard cached in localStorage — for a Manager/Staff member that came from
// their own account, for an Admin from the zone they picked.
function applyFirmUI() {
    const block = document.getElementById('admFirmBlock');
    const nameEl = document.getElementById('admFirmStripName');
    if (!block || !nameEl) return;

    const firmName = getActiveFirmName();
    if (!firmName) {
        block.hidden = true;
        return;
    }
    nameEl.textContent = firmName;
    block.hidden = false;
}

// ── Per-zone feature gate ────────────────────────────────────────────────
// A branch only gets this release's new features (Inventory, Packages,
// Add Socks, Change Gift, the gift-name and socks-taken checkout steps,
// account Delete, Manager-run Staff, Daily Summary date navigation, the
// Socks & Gifts figures) once the server says so — /api/auth/me's
// `newFeatures` for the active zone. Missing (an older server, no zone
// chosen) means off: the portal must then look and behave exactly as it did
// before those features existed.
//
// Same shape as the role gate above, and the same rule: hidden by default.
//   data-feature="new"     shown only where the zone has the new features.
//                          With data-feature-roles="manager" (space-
//                          separated), the gate applies only to those roles —
//                          everyone else sees it regardless of the zone.
//   data-feature="legacy"  the reverse: shown only where the zone does NOT
//                          have them (something the new features replaced).
// Either way the element carries `adm-feature-gate` in its markup, so nothing
// flashes before the session answer arrives; applyFeatureUI then toggles it
// both ways, because the auth guard can apply a cached answer first and the
// server's real one after it.
//
// Page scripts read the flag at click/render time through admNewFeatures
// (or admFeatureEnabled(roles) for a role-specific gate), and give rows they
// render themselves the same attribute + admFeatureGateClass() so a row drawn
// before the session answer is corrected by the next applyFeatureUI.
// Like data-roles, this is presentation only — the server refuses the gated
// endpoints with a 403 on its own.
window.admNewFeatures = false;
window.admSessionRole = null;

/** True when a feature gated for `roles` (array/space-separated string, or
 * empty for every role) is available to the signed-in user right now. Until
 * the session answer arrives the role is unknown, so this says no. */
function admFeatureEnabled(roles) {
    if (window.admNewFeatures === true) return true;
    const list = Array.isArray(roles) ? roles : String(roles || '').split(/\s+/).filter(Boolean);
    if (list.length === 0) return false;
    if (!window.admSessionRole) return false;
    return !list.includes(window.admSessionRole);
}

/** Class for a dynamically rendered data-feature="new" element (no roles). */
function admFeatureGateClass() {
    return admFeatureEnabled() ? '' : 'adm-feature-gate';
}

const ADM_FEATURE_NOTICE_TEXT = 'This feature is not enabled for this branch yet.';

function applyFeatureUI(admin) {
    window.admNewFeatures = admin.newFeatures === true;
    window.admSessionRole = admin.role || null;

    document.querySelectorAll('[data-feature]').forEach((el) => {
        const kind = el.getAttribute('data-feature');
        const enabled = admFeatureEnabled(el.getAttribute('data-feature-roles'));
        if (kind === 'new') el.classList.toggle('adm-feature-gate', !enabled);
        else if (kind === 'legacy') el.classList.toggle('adm-feature-gate', enabled);
    });

    // A whole page that only exists with the new features (Inventory,
    // Packages; Staff for a Manager). Declared by the template as
    // window.__PAGE_FEATURE = { roles: [...] } (roles optional, as above),
    // which also adds `adm-feature-page` to <html> so admin.css keeps the
    // content hidden until this has decided. Reached by a typed URL or a
    // bookmark while the zone doesn't have it, the page says so instead of
    // drawing an empty, half-working screen out of 403s.
    const pageFeature = window.__PAGE_FEATURE;
    if (pageFeature) {
        const root = document.documentElement;
        const off = !admFeatureEnabled(pageFeature.roles);
        const content = document.querySelector('.adm-content');
        if (content && !document.getElementById('admFeatureNotice')) {
            const notice = document.createElement('div');
            notice.id = 'admFeatureNotice';
            notice.className = 'adm-card adm-feature-notice';
            const icon = document.createElement('i');
            icon.className = 'bi bi-lock';
            const text = document.createElement('span');
            text.textContent = ' ' + ADM_FEATURE_NOTICE_TEXT;
            notice.appendChild(icon);
            notice.appendChild(text);
            content.insertBefore(notice, content.firstChild);
        }
        root.classList.toggle('adm-feature-page-off', off);
        root.classList.add('adm-feature-page-ready');
    }
}

function applyRoleUI(admin) {
    const nameEl = document.querySelector('.adm-user-name');
    const roleEl = document.querySelector('.adm-user-role');
    const avatarEl = document.querySelector('.adm-avatar');

    const displayName = admin.name || admin.email;
    if (nameEl) nameEl.textContent = displayName;
    if (roleEl) roleEl.textContent = ADMIN_ROLE_LABELS[admin.role] || admin.role;
    if (avatarEl) {
        const initials = displayName
            .split(/\s+/)
            .filter(Boolean)
            .slice(0, 2)
            .map((w) => w[0].toUpperCase())
            .join('');
        // No 'AD' fallback: an account with an unusable name is not evidence
        // that it is the Admin, and the sidebar must never imply a role the
        // server didn't confirm (see the comment in partials/sidebar.html).
        avatarEl.textContent = initials || '·';
    }

    // Toggle, not just remove. This used to only ever un-hide, on the
    // assumption that it ran exactly once per page with a confirmed answer.
    // The auth guard now calls it twice in the case that matters — first from
    // the last confirmed session, so the sidebar is there immediately even when
    // the server is slow, then again with the real answer when it arrives — so
    // it has to be able to put an element back. Without that, a role that had
    // changed since the cached check (a Manager moved to Staff) would leave the
    // links from the old role on screen for the rest of the session.
    document.querySelectorAll('[data-roles]').forEach((el) => {
        const roles = el.getAttribute('data-roles').split(/\s+/).filter(Boolean);
        el.classList.toggle('adm-role-gate', !roles.includes(admin.role));
    });

    applyFeatureUI(admin);
    applyFirmUI();
    ensureWelcomeBanner(admin);
    syncLowStockAlert();
}

// ── Low-stock alert ──────────────────────────────────────────────────────
// A compact red banner at the top of every admin page telling the Admin or a
// Manager which return gifts (and socks) are running low, with a link to
// Inventory. Inventory is one of the new features, so this exists only where
// the zone has them (admFeatureEnabled) — everywhere else nothing is fetched
// and nothing is drawn. Staff never see it. /api/inventory/summary refuses on
// its own (403) for a zone without the features or for Staff, and any failure
// here simply leaves the banner hidden: it is a nudge, never a blocker.
//
// The × hides it until the *set* of low items changes (a new item drops
// below the line, or one is restocked), remembered per tab in sessionStorage
// and per zone, so an Admin switching zones still hears about the other one.
// The Inventory page has its own "Running low" card, so no banner there.
const LOW_STOCK_ROLES = ['super_admin', 'manager'];
const LOW_STOCK_REFRESH_MS = 5 * 60 * 1000;
const LOW_STOCK_TIMEOUT_MS = 15000;
const LOW_STOCK_DISMISS_KEY = 'fkm_low_stock_dismissed';
const LOW_STOCK_INVENTORY_PATH = '/admin/inventory';

let lowStockTimer = null;
let lowStockInFlight = false;
let lowStockVisibilityHooked = false;
let lowStockItemsShown = [];

function lowStockEligible() {
    // Off: this banner watched the old gift and socks stock, which now lives
    // in the till's products (Products & Stock shows their low stock).
    return false;
}

/** Identifies the set of low items (names only — a count going from 3 to 2
 * is not a new alert), scoped to the active zone. */
function lowStockSignature(items) {
    const names = items
        .map((item) => String((item && item.name) || '').trim().toLowerCase())
        .filter(Boolean)
        .sort();
    const firmId = (typeof getActiveFirmId === 'function' && getActiveFirmId()) || '';
    return `${firmId}|${names.join('\n')}`;
}

function readLowStockDismissed() {
    try {
        return sessionStorage.getItem(LOW_STOCK_DISMISS_KEY);
    } catch (e) {
        return null;
    }
}

function writeLowStockDismissed(signature) {
    try {
        sessionStorage.setItem(LOW_STOCK_DISMISS_KEY, signature);
    } catch (e) { /* storage blocked: the × still hides it for this page view */ }
}

function hideLowStockBanner() {
    const banner = document.getElementById('admLowStockBanner');
    if (banner) banner.hidden = true;
}

function ensureLowStockBanner() {
    let banner = document.getElementById('admLowStockBanner');
    if (banner) return banner;
    const content = document.querySelector('.adm-content');
    if (!content) return null;

    banner = document.createElement('div');
    banner.id = 'admLowStockBanner';
    banner.className = 'adm-lowstock-banner';
    banner.setAttribute('role', 'alert');
    banner.hidden = true;

    const icon = document.createElement('i');
    icon.className = 'bi bi-exclamation-triangle-fill';
    icon.setAttribute('aria-hidden', 'true');

    const text = document.createElement('span');
    text.className = 'adm-lowstock-text';
    text.id = 'admLowStockText';

    const link = document.createElement('a');
    link.className = 'adm-lowstock-link';
    link.href = LOW_STOCK_INVENTORY_PATH;
    link.textContent = 'Open Inventory';

    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'adm-lowstock-close';
    close.setAttribute('aria-label', 'Dismiss low stock alert');
    close.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';
    close.addEventListener('click', () => {
        writeLowStockDismissed(lowStockSignature(lowStockItemsShown));
        hideLowStockBanner();
    });

    banner.appendChild(icon);
    banner.appendChild(text);
    banner.appendChild(link);
    banner.appendChild(close);
    // First thing in the page body. (A feature page's "not enabled" notice is
    // only drawn with the features off, when this banner never shows.)
    content.insertBefore(banner, content.firstChild);
    return banner;
}

function renderLowStockBanner(items) {
    lowStockItemsShown = items;
    if (items.length === 0 || readLowStockDismissed() === lowStockSignature(items)) {
        hideLowStockBanner();
        return;
    }
    const banner = ensureLowStockBanner();
    if (!banner) return;
    // textContent: gift names are admin-editable.
    const list = items.map((item) => `${item.name} (${item.stockQuantity})`).join(', ');
    banner.querySelector('#admLowStockText').textContent = `Low stock: ${list}`;
    banner.hidden = false;
}

async function refreshLowStock() {
    if (!lowStockEligible()) {
        hideLowStockBanner();
        return;
    }
    if (lowStockInFlight || document.hidden) return;
    if (typeof adminAuthHeaders !== 'function') return;
    lowStockInFlight = true;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), LOW_STOCK_TIMEOUT_MS);
    try {
        // Deliberately not apiGet: this runs in the background on every page,
        // and must not raise "could not reach the server" toasts or start the
        // sign-out check — the page's own calls already do that.
        const res = await fetch('/api/inventory/summary', { headers: adminAuthHeaders(), signal: controller.signal });
        if (!res.ok) {
            hideLowStockBanner();
            return;
        }
        const data = await res.json();
        // The session answer may have changed while this was in flight.
        if (!lowStockEligible()) {
            hideLowStockBanner();
            return;
        }
        const items = Array.isArray(data && data.lowStockItems)
            ? data.lowStockItems.filter((item) => item && item.name)
            : [];
        renderLowStockBanner(items);
    } catch (e) {
        // Offline or timed out: keep whatever is on screen until the next try.
    } finally {
        clearTimeout(timer);
        lowStockInFlight = false;
    }
}

/** Starts or stops the check to match the current session answer. Runs on
 * every admin-session-ready (the auth guard can send a cached answer first and
 * the server's after it). */
function syncLowStockAlert() {
    if (!lowStockEligible()) {
        if (lowStockTimer) {
            clearInterval(lowStockTimer);
            lowStockTimer = null;
        }
        hideLowStockBanner();
        return;
    }
    if (!lowStockTimer) lowStockTimer = setInterval(refreshLowStock, LOW_STOCK_REFRESH_MS);
    if (!lowStockVisibilityHooked) {
        lowStockVisibilityHooked = true;
        // Back on the tab: catch up instead of waiting for the next 5-minute tick.
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden && lowStockTimer) refreshLowStock();
        });
    }
    refreshLowStock();
}

document.addEventListener('admin-session-ready', (e) => applyRoleUI(e.detail));
