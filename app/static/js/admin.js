// Funkey Monkey admin console — shared helpers used by every admin page.
// All business data (customers, kids, check-ins, invoices, pricing) lives in
// the database behind the Flask API; nothing business-related is cached in
// localStorage. Each page template has its own small render script; this
// file only holds cross-page helpers.

// ── Generic API helpers ──────────────────────────────────────────────────
function parseUTCDate(dateStr) {
    if (!dateStr) return new Date();
    if (typeof dateStr === 'string') {
        let s = dateStr.trim().replace(' ', 'T');
        if (!s.endsWith('Z') && !s.includes('+') && !s.slice(10).includes('-')) {
            s += 'Z';
        }
        return new Date(s);
    }
    return new Date(dateStr);
}

// Countdown badges compare a server-issued checkInTime against "now". If the
// browser's clock and the server's clock disagree, that shows up as bogus
// overtime the instant a kid checks in. We correct for this by reading the
// HTTP `Date` response header on every API call and tracking the offset
// between server time and local time, then using that corrected "now" for
// all live countdown calculations.
let serverClockOffsetMs = 0;

function trackServerClockOffset(res) {
    const dateHeader = res.headers.get('Date');
    if (!dateHeader) return;
    const serverMs = Date.parse(dateHeader);
    if (!Number.isNaN(serverMs)) {
        serverClockOffsetMs = serverMs - Date.now();
    }
}

function getServerNow() {
    return new Date(Date.now() + serverClockOffsetMs);
}

// Formats a parent name. If the parent name is not provided, is "—", matches
// the phone number, or is a raw digit sequence (phone number fallback), return fallback (default "—").
function formatParentName(name, phone, fallback = '—') {
    if (!name) return fallback;
    const trimmed = String(name).trim();
    if (!trimmed || trimmed === '—' || trimmed === '-' || trimmed.toLowerCase() === 'none' || trimmed.toLowerCase() === 'null') {
        return fallback;
    }
    if (phone && trimmed === String(phone).trim()) {
        return fallback;
    }
    const digitsOnly = trimmed.replace(/[^0-9]/g, '');
    if (digitsOnly.length >= 7 && digitsOnly.length <= 15 && /^[\d\s+\-()]+$/.test(trimmed)) {
        return fallback;
    }
    return trimmed;
}

// Formats a phone number for CSV export with a tab prefix to prevent Excel from displaying scientific notation (e.g. 4.5E+09)
function formatPhoneCsv(phone) {
    if (!phone) return '-';
    const trimmed = String(phone).trim();
    if (!trimmed || trimmed === '—' || trimmed === '-') return '-';
    return `\t${trimmed}`;
}

// Formats a time value (Date or ISO string) for CSV export as "hh:mm AM/PM" (matching web portal)
// with a tab prefix so Excel treats it as text and never displays "#######"
function formatTimeCsv(val) {
    if (!val) return '-';
    try {
        const d = val instanceof Date ? val : parseUTCDate(val);
        if (!d || Number.isNaN(d.getTime())) return '-';
        const formatted = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        return `\t${formatted}`;
    } catch (_) {
        return '-';
    }
}

// Formats a date for CSV with a tab prefix so Excel treats it as text
function formatDateCsv(val) {
    if (!val) return '-';
    const str = String(val).trim();
    if (!str || str === '—' || str === '-') return '-';
    return `\t${str}`;
}

// getAdminToken() and adminAuthHeaders() are NOT defined here. They live in
// admin-auth-guard.js, which base.html always loads first (this file is only
// ever loaded from that template, after it).
//
// They used to be redefined here as well, and because both files are plain
// classic scripts the later definition silently won at global scope — so every
// apiGet/apiSend below ran on this file's copy, which did not attach the
// X-Firm-Id header the guard's copy adds. It worked only because the server
// prefers the zone recorded on the login session and falls back to the header,
// so the missing header was invisible. Two definitions of the auth header that
// had already drifted apart is a trap; there is now one.

// A hung request (dead connection, backend restart mid-request) used to spin
// forever with no feedback — every fetch here now aborts after 15s so the
// caller always gets a definite result instead of an indefinite loading state.
const API_TIMEOUT_MS = 15000;

// ── Mobile navigation drawer ─────────────────────────────────────────────
// Below 1024px the sidebar slides off-canvas and is opened by a button in the
// topbar. base.html has always shipped an empty <div class="adm-overlay"
// id="admOverlay"> for this; nothing ever styled or wired it, so on a phone the
// nav was a 72px icon rail with its group labels hidden — 20% of a 360px screen
// spent on unlabelled icons.
//
// The button is created here rather than added to all sixteen page templates:
// each page owns its own <header class="adm-topbar">, and admin-role.js already
// builds the topbar's pills the same way. Inserted as the topbar's first child
// so it is a normal flex item — no absolute positioning to collide with the
// page title.
const NAV_OPEN_CLASS = 'adm-nav-open';

function closeAdminNav() {
    document.body.classList.remove(NAV_OPEN_CLASS);
    const toggle = document.querySelector('.adm-nav-toggle');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
}

function setupAdminNavDrawer() {
    const topbar = document.querySelector('.adm-topbar');
    const sidebar = document.getElementById('admSidebar');
    // Pages with their own shell (the fun-zone picker, login) have neither.
    if (!topbar || !sidebar || document.querySelector('.adm-nav-toggle')) return;

    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'adm-nav-toggle';
    toggle.setAttribute('aria-label', 'Menu');
    toggle.setAttribute('aria-controls', 'admSidebar');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.innerHTML = '<i class="bi bi-list"></i>';
    toggle.addEventListener('click', () => {
        const open = !document.body.classList.contains(NAV_OPEN_CLASS);
        document.body.classList.toggle(NAV_OPEN_CLASS, open);
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    topbar.insertBefore(toggle, topbar.firstChild);

    const overlay = document.getElementById('admOverlay');
    if (overlay) overlay.addEventListener('click', closeAdminNav);

    // Tapping a destination should not leave the drawer covering it. The
    // navigation itself would replace the page anyway, but "User Manual" opens
    // in a new tab and would otherwise leave this one with the drawer stuck open.
    sidebar.addEventListener('click', (event) => {
        if (event.target.closest('.adm-nav-link')) closeAdminNav();
    });

    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') closeAdminNav();
    });

    // Rotating a tablet to landscape can cross back above the breakpoint, where
    // the sidebar is permanently visible and the open state is meaningless --
    // leaving the overlay dimming a page with nothing over it.
    window.addEventListener('resize', () => {
        if (window.innerWidth >= 1024) closeAdminNav();
    });
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', setupAdminNavDrawer);
} else {
    setupAdminNavDrawer();
}

// Show/hide for any password field: mark the button with
// data-toggle-password="<input id>". Delegated from the document because the
// account modals are shown and re-shown rather than existing from page load.
document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-toggle-password]');
    if (!button) return;
    const input = document.getElementById(button.getAttribute('data-toggle-password'));
    if (!input) return;
    const nowVisible = input.type === 'password';
    input.type = nowVisible ? 'text' : 'password';
    button.setAttribute('aria-label', nowVisible ? 'Hide password' : 'Show password');
    const icon = button.querySelector('i');
    if (icon) {
        icon.classList.toggle('bi-eye-fill', !nowVisible);
        icon.classList.toggle('bi-eye-slash-fill', nowVisible);
    }
});

function withTimeout() {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), API_TIMEOUT_MS);
    return { signal: controller.signal, clear: () => clearTimeout(timer) };
}

// ── Live refresh ─────────────────────────────────────────────────────────
// Every live table used to sit on a bare `setInterval(render, 15000)` (and
// Currently Playing on 1000). That has two problems on a real till:
//
//   1. Nothing skipped a tick that was still in flight. When a response took
//      longer than the interval — which /api/invoices does on a busy day —
//      each tick queued another identical request behind the last, so the
//      slower the server got, the harder the page pushed.
//   2. Nothing stopped when the tab was in the background. A browser left open
//      on Platform History overnight kept polling all night.
//
// gunicorn's default sync worker serves one request at a time, so that backlog
// is not just wasted traffic: it delays every *other* request, including the
// /api/auth/me the auth guard needs before it can draw the sidebar. Starving
// that check is what made the sidebar come up blank.
//
// Use this instead of setInterval for anything that refreshes itself. `fn` may
// return a promise; the next tick waits for it.
function startPolling(fn, intervalMs) {
    let inFlight = false;

    const tick = () => {
        if (inFlight) return;              // last one hasn't come back yet
        if (document.hidden) return;       // nobody is looking
        inFlight = true;
        let result;
        try {
            result = fn();
        } catch (e) {
            inFlight = false;
            console.warn('Live refresh failed:', e);
            return;
        }
        Promise.resolve(result)
            .catch((e) => console.warn('Live refresh failed:', e))
            .finally(() => { inFlight = false; });
    };

    tick();
    const handle = setInterval(tick, intervalMs);
    // Catch up the moment the tab comes back, rather than showing stale numbers
    // until the next tick happens to land.
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) tick();
    });
    return handle;
}

// A 400 "Select a branch first" means this browser sent no X-Firm-Id — an
// admin whose zone was never chosen or has been cleared. Every operational
// endpoint refuses in that state (deliberately: merging all three zones'
// records would be worse than refusing), so recover by sending them to the
// picker instead of leaving a page full of failed requests and no way out.
//
// Only an Admin, though. The picker is Admin-only (both its __PAGE_ROLES and
// the endpoint behind it), it has no sidebar of its own, and it looks like the
// login card — so sending a Manager or Staff member there produced a
// sidebar-less "am I the Admin now?" screen that then bounced them again. Their
// zone comes from their own account row and is not theirs to choose, so if it
// is somehow missing, the honest answer is to say so and leave them where they
// are for someone to fix the account.
function handleMissingFirm(status, data) {
    if (status !== 400) return false;
    const message = (data && data.error) || '';
    if (!/select a branch/i.test(message)) return false;
    if (window.location.pathname === '/admin/select-firm') return false;

    const role = getAdminRole();
    if (role === 'super_admin') {
        window.location.href = '/admin/select-firm';
        return true;
    }
    if (role) {
        showToast('This account is not linked to a branch. Please ask the Admin to reassign it.');
        return true;
    }
    // Role not confirmed yet (this fired before /api/auth/me came back). Do
    // nothing rather than guess: the auth guard has its own firm gate and sends
    // an Admin with no zone selected to the picker the moment it has an answer,
    // so the only thing a guess could achieve here is dumping a Manager on an
    // Admin-only, sidebar-less screen.
    return true;
}

// One 401 used to be enough to wipe the token and bounce to /login from any
// data call. On a page that polls (Platform History every minute, Currently
// Playing every second) that is a lot of chances for a single odd response —
// a proxy or error page that isn't the app's own answer — to end a working
// shift. So confirm against /api/auth/me first, which is the one endpoint
// whose 401 actually means "this token is dead", and only then sign out.
//
// Re-entrancy matters here: a burst of polls can all come back 401 at once,
// and each must not start its own check or its own redirect.
let sessionInvalidationCheck = null;

function handleUnauthorized() {
    if (sessionInvalidationCheck) return sessionInvalidationCheck;
    // Its own timeout, so this always settles. A hung request would otherwise
    // leave the guard below latched forever and no later 401 could ever sign a
    // genuinely dead session out.
    const { signal, clear } = withTimeout();
    sessionInvalidationCheck = fetch('/api/auth/me', { headers: adminAuthHeaders(), signal })
        .then((res) => {
            if (res.status !== 401) return false;  // transient; keep the session
            removeStored('fkm_admin_token');
            setCachedSession(null);
            window.location.href = '/login';
            return true;
        })
        .catch(() => false)  // unreachable is not the same as unauthenticated
        .finally(() => {
            clear();
            // Cleared on a short delay rather than immediately, so the rest of a
            // burst of 401s reuses this answer instead of re-asking.
            setTimeout(() => { sessionInvalidationCheck = null; }, 5000);
        });
    return sessionInvalidationCheck;
}

async function apiGet(url) {
    const { signal, clear } = withTimeout();
    try {
        const res = await fetch(url, { headers: adminAuthHeaders(), signal });
        trackServerClockOffset(res);
        if (res.status === 401) {
            handleUnauthorized();
            return null;
        }
        if (!res.ok) {
            if (res.status === 400) {
                handleMissingFirm(400, await res.json().catch(() => ({})));
            }
            return null;
        }
        return await res.json();
    } catch (e) {
        console.warn('GET failed:', url, e);
        if (e.name === 'AbortError') showToast('Could not reach the server. Please check your connection and try again.');
        return null;
    } finally {
        clear();
    }
}

async function apiSend(url, method, body) {
    const { signal, clear } = withTimeout();
    try {
        const res = await fetch(url, {
            method,
            headers: adminAuthHeaders({ 'Content-Type': 'application/json' }),
            body: body !== undefined ? JSON.stringify(body) : undefined,
            signal,
        });
        trackServerClockOffset(res);
        if (res.status === 401) {
            handleUnauthorized();
        }
        const data = await res.json().catch(() => ({}));
        if (handleMissingFirm(res.status, data)) {
            return { ok: false, status: res.status, data };
        }
        return { ok: res.ok, status: res.status, data };
    } catch (e) {
        const timedOut = e.name === 'AbortError';
        if (timedOut) showToast('Could not reach the server. Please check your connection and try again.');
        return { ok: false, status: 0, data: { error: timedOut ? 'The request timed out. Please try again.' : 'Could not reach the server. Please check your connection and try again.' } };
    } finally {
        clear();
    }
}

// Receipt PDFs are behind the same Bearer-token auth as every other API
// call, so a plain <a href="..."> link can't be used directly (a normal
// browser navigation sends no Authorization header and gets a 401). Fetch
// it with the auth header instead and open the resulting file as a blob.
//
// `w` is a tab window.open() already opened *synchronously* inside the
// original click handler (see openReceiptPdf/openChildReceiptPdf below) —
// opening the tab only after this async fetch/blob resolves is what let
// browsers silently popup-block it before (the click's "user gesture" window
// had already closed by the time window.open() ran).
async function fetchAndOpenReceipt(path, w) {
    const { signal, clear } = withTimeout();
    try {
        const res = await fetch(path, { headers: adminAuthHeaders(), signal });
        if (res.status === 401) {
            if (w) w.close();
            handleUnauthorized();
            showToast('The receipt could not be loaded. Please try again.');
            return;
        }
        if (!res.ok) {
            // 409 = this document doesn't exist for the session yet (a receipt
            // is only issued at check-out; a refund slip only after a cancel).
            // The server's own wording is used so a cancelled session says it
            // was cancelled instead of pointing at a Check-Out list it can
            // never appear in.
            let msg = 'The receipt could not be loaded. Please try again.';
            if (res.status === 409) {
                const body = await res.json().catch(() => null);
                msg = (body && body.error) || 'The receipt will be available after check-out.';
            }
            if (w) w.close();
            showToast(msg);
            return;
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        if (w) w.location = url; else window.open(url, '_blank');
    } catch (e) {
        if (w) w.close();
        showToast(e.name === 'AbortError' ? 'The request timed out. Please try again.' : 'Could not reach the server. Please check your connection and try again.');
    } finally {
        clear();
    }
}

// Bill-group receipt (all kids on one bill number). Kept for history views.
function openReceiptPdf(billNumber) {
    const w = window.open('', '_blank');
    if (!w) { showToast('Please allow popups on this site to view receipts.'); return; }
    fetchAndOpenReceipt(`/api/checkins/receipt/${encodeURIComponent(billNumber)}.pdf`, w);
}

// Final per-child receipt — only available once that child has checked out.
function openChildReceiptPdf(checkinId) {
    const w = window.open('', '_blank');
    if (!w) { showToast('Please allow popups on this site to view receipts.'); return; }
    fetchAndOpenReceipt(`/api/checkins/${encodeURIComponent(checkinId)}/receipt.pdf`, w);
}

// Refund slip for a cancelled session. A cancelled kid never checks out, so
// no receipt is ever issued for them — this is what History links to instead.
function openRefundSlipPdf(checkinId) {
    const w = window.open('', '_blank');
    if (!w) { showToast('Please allow popups on this site to view refund slips.'); return; }
    fetchAndOpenReceipt(`/api/checkins/${encodeURIComponent(checkinId)}/refund-slip.pdf`, w);
}

// Reverts a cancelled session back to checked_in status and deletes the cancellation record.
async function revertCancellation(checkinId, childName, onSuccess) {
    if (!checkinId) return;
    const nameLabel = childName ? ` for "${childName}"` : '';
    const confirmed = window.confirm(`Are you sure you want to revert the cancellation${nameLabel}?\n\nThis will restore the child to active play and remove this cancellation record.`);
    if (!confirmed) return;

    try {
        const { ok, data } = await apiSend(`/api/checkins/${encodeURIComponent(checkinId)}/revert`, 'POST', {});
        if (ok) {
            showToast('The cancellation has been reverted and the session has been restored.');
            if (typeof onSuccess === 'function') {
                onSuccess(data);
            }
        } else {
            alert(data && data.error ? data.error : 'The cancellation could not be reverted. Please try again.');
        }
    } catch (err) {
        console.error(err);
        alert('Something went wrong while reverting the cancellation. Please try again.');
    }
}


// ── Payment method / staff filters (Manager & Super Admin views) ────────
// window.__ADMIN_SESSION is set by admin-auth-guard.js once /api/auth/me
// resolves — used here so pages shared with staff (Currently Playing,
// Today's Checked Out) can hide the filter bar and the "Checked In By" /
// "Payment Method" columns from staff without needing a separate template.
function getAdminRole() {
    return window.__ADMIN_SESSION ? window.__ADMIN_SESSION.role : null;
}

function canSeeStaffFilters() {
    const role = getAdminRole();
    return role === 'super_admin' || role === 'manager';
}

const PAYMENT_METHOD_LABELS = { cash: 'Cash', upi: 'UPI' };

// Builds the <option> list for a "Staff" filter dropdown directly from the
// createdByName values already present in the loaded rows — no separate
// (super-admin-only) users lookup needed, and a manager naturally only ever
// sees the staff who actually have records here.
function populateStaffFilterOptions(selectEl, items, key = 'createdByName') {
    if (!selectEl) return;
    const previous = selectEl.value;
    const names = Array.from(new Set(items.map((i) => i[key]).filter(Boolean))).sort();
    selectEl.innerHTML = '<option value="">All Staff</option>' +
        names.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
    if (names.includes(previous)) selectEl.value = previous;
}

function applyPaymentAndStaffFilters(items, paymentValue, staffValue, key = 'createdByName') {
    return items.filter((item) => {
        if (paymentValue && (item.paymentMethod || '').toLowerCase() !== paymentValue) return false;
        if (staffValue && item[key] !== staffValue) return false;
        return true;
    });
}

// Free-text search across whichever fields matter for a given table (kid
// name, parent name, mobile number, etc.) — one search box instead of a
// separate one per column.
function applySearchFilter(items, query, keys) {
    const q = (query || '').trim().toLowerCase();
    if (!q) return items;
    return items.filter((item) => keys.some((k) => String(item[k] || '').toLowerCase().includes(q)));
}

// Inclusive calendar-day range filter over a date/datetime field (ISO string
// or Date). `fromValue`/`toValue` are plain <input type="date"> strings.
function applyDateRangeFilter(items, fromValue, toValue, dateKey) {
    if (!fromValue && !toValue) return items;
    const from = fromValue ? new Date(fromValue + 'T00:00:00') : null;
    const to = toValue ? new Date(toValue + 'T23:59:59') : null;
    return items.filter((item) => {
        const raw = item[dateKey];
        if (!raw) return true;
        const d = parseUTCDate(raw);
        if (from && d < from) return false;
        if (to && d > to) return false;
        return true;
    });
}

// Inclusive DOB range filter over a plain "YYYY-MM-DD" date-of-birth string.
// Deliberately does NOT go through parseUTCDate: a date-only string has no
// time component, and parseUTCDate's "append Z if missing" rule turns
// "2020-05-01" into the malformed "2020-05-01Z" (invalid ISO, fails to
// parse). ISO YYYY-MM-DD strings sort correctly with plain string
// comparison, so that's all this needs. Rows with no dob are excluded
// whenever a filter is active, since we can't place them in the range.
function applyDobRangeFilter(items, fromValue, toValue, key = 'dob') {
    if (!fromValue && !toValue) return items;
    return items.filter((item) => {
        const dob = item[key];
        if (!dob) return false;
        if (fromValue && dob < fromValue) return false;
        if (toValue && dob > toValue) return false;
        return true;
    });
}

// ── Suggestion dropdowns ─────────────────────────────────────────────────
// Every live-suggestion list in the portal (filter Search fields, Register
// Kid's parent mobile number, Sell Package's customer search, the return-gift
// name) shares the pieces below.
//
// Why picking a suggestion used to "do nothing", especially on an iPhone:
//  * The list was closed from blur, scroll and resize listeners. Tapping a row
//    takes focus off the field, and on an iPhone that also starts closing the
//    on-screen keyboard — which resizes and scrolls the viewport. Any of those
//    wiped the list's buttons BEFORE the tap's click event arrived, so the click
//    landed on nothing. A slow mouse click (held past the 150ms blur delay) did
//    the same on a desktop.
//  * Register Kid's list was position:fixed but never given coordinates, so it
//    sat at its static position — the top-left of the search row, on top of the
//    very box being typed into, and only as wide as its own text.
//
// What holds now: a press inside a list keeps focus in the field (mousedown is
// cancelled) and is remembered for a moment, so neither the blur nor the
// keyboard closing can close the list under the finger; scroll and resize
// re-position an open list instead of closing it; and every floating list is
// placed directly under its field, exactly as wide as the field.
const ADM_SUGGEST_PRESS_GRACE_MS = 700;

function admVisibleViewport() {
    // The visual viewport is the part not covered by the iPhone keyboard. Its
    // offset is measured from the layout viewport, the same frame that
    // getBoundingClientRect() and position:fixed use, so the two can be mixed.
    const vv = window.visualViewport;
    if (vv && vv.height) return { top: vv.offsetTop, bottom: vv.offsetTop + vv.height };
    return { top: 0, bottom: window.innerHeight };
}

// Places a floating (position:fixed) list right under its field, as wide as
// the field. Fixed, so a list in a modal card that scrolls its own overflow is
// not clipped by it; that means the coordinates come from the field's screen
// position, and are refreshed while the list is open (see the tracker below).
// An inline list (.adm-search-suggestions-inline, the gift name) is part of the
// page flow already and needs no coordinates.
function positionSuggestionDropdown(inputEl, dropdownEl) {
    admTrackSuggestionDropdown(inputEl, dropdownEl);
    if (dropdownEl.classList.contains('adm-search-suggestions-inline')) return;
    const rect = inputEl.getBoundingClientRect();
    const view = admVisibleViewport();
    const gap = 4;
    const margin = 8;
    const minUsable = 120;
    const cap = 280;
    // A list floating over a modal's own Cancel/Save row would swallow taps
    // meant for them, so the room below ends at the first visible action row
    // under the field.
    let belowLimit = view.bottom - margin;
    const card = inputEl.closest('.adm-confirm-card, .adm-receipt-card, .modal-content');
    if (card) {
        card.querySelectorAll('.adm-confirm-actions').forEach((el) => {
            if (getComputedStyle(el).display === 'none') return;
            const top = el.getBoundingClientRect().top;
            if (top >= rect.bottom && top < belowLimit) belowLimit = top - gap;
        });
    }
    const spaceBelow = belowLimit - rect.bottom - gap;
    const spaceAbove = rect.top - view.top - margin - gap;

    dropdownEl.style.left = `${Math.round(rect.left)}px`;
    dropdownEl.style.width = `${Math.round(rect.width)}px`;
    // Below the field whenever a usable list fits there. Only a field pressed
    // against the bottom of the visible area (keyboard open, landscape) opens
    // it upward — still clear of the field, never on top of what is typed.
    if (spaceBelow < minUsable && spaceAbove > spaceBelow) {
        dropdownEl.style.top = 'auto';
        dropdownEl.style.bottom = `${Math.round(window.innerHeight - rect.top + gap)}px`;
        dropdownEl.style.maxHeight = `${Math.round(Math.max(88, Math.min(cap, spaceAbove)))}px`;
    } else {
        dropdownEl.style.bottom = 'auto';
        dropdownEl.style.top = `${Math.round(rect.bottom + gap)}px`;
        dropdownEl.style.maxHeight = `${Math.round(Math.max(88, Math.min(cap, spaceBelow)))}px`;
    }
}

// Open lists, re-placed on any scroll or resize (the iPhone keyboard opening or
// closing included) and closed once their field is gone or a press lands
// somewhere else. One set of window listeners serves every list on the page.
const admOpenSuggestionDropdowns = new Set();
let admSuggestRaf = 0;

function admHideSuggestionDropdown(dropdownEl) {
    admOpenSuggestionDropdowns.delete(dropdownEl);
    if (typeof dropdownEl._admHide === 'function') dropdownEl._admHide();
    else dropdownEl.style.display = 'none';
}

function admRefreshSuggestionDropdowns() {
    admSuggestRaf = 0;
    admOpenSuggestionDropdowns.forEach((dropdownEl) => {
        const inputEl = dropdownEl._admAnchor;
        if (!inputEl || getComputedStyle(dropdownEl).display === 'none') {
            admOpenSuggestionDropdowns.delete(dropdownEl);
            return;
        }
        const rect = inputEl.getBoundingClientRect();
        const view = admVisibleViewport();
        // Field hidden (its modal closed) or scrolled clean out of sight.
        if (rect.width === 0 || rect.bottom < view.top || rect.top > view.bottom) {
            admHideSuggestionDropdown(dropdownEl);
            return;
        }
        positionSuggestionDropdown(inputEl, dropdownEl);
    });
}

function admScheduleSuggestionRefresh(e) {
    if (admOpenSuggestionDropdowns.size === 0) return;
    // Scrolling a long list itself moves nothing.
    if (e && e.target && e.target.nodeType === 1) {
        for (const dd of admOpenSuggestionDropdowns) if (dd.contains(e.target)) return;
    }
    if (!admSuggestRaf) admSuggestRaf = requestAnimationFrame(admRefreshSuggestionDropdowns);
}

let admSuggestListenersBound = false;
function admTrackSuggestionDropdown(inputEl, dropdownEl) {
    dropdownEl._admAnchor = inputEl;
    admOpenSuggestionDropdowns.add(dropdownEl);
    if (admSuggestListenersBound) return;
    admSuggestListenersBound = true;
    window.addEventListener('scroll', admScheduleSuggestionRefresh, true);
    window.addEventListener('resize', admScheduleSuggestionRefresh);
    if (window.visualViewport) {
        window.visualViewport.addEventListener('resize', admScheduleSuggestionRefresh);
        window.visualViewport.addEventListener('scroll', admScheduleSuggestionRefresh);
    }
    document.addEventListener('pointerdown', () => { admPointerIsDown = true; }, true);
    const released = () => { admPointerIsDown = false; admLastPointerUpAt = Date.now(); };
    document.addEventListener('pointerup', released, true);
    document.addEventListener('pointercancel', released, true);
    // A press anywhere but the field or its list closes the list — the one
    // close that can't race a tap on a row, because it is decided by where
    // the press itself landed.
    document.addEventListener('pointerdown', (e) => {
        const target = e && e.target;
        admOpenSuggestionDropdowns.forEach((dd) => {
            if (dd.style.display === 'none') { admOpenSuggestionDropdowns.delete(dd); return; }
            if (target && (dd.contains(target) || (dd._admAnchor && dd._admAnchor.contains(target)))) return;
            if (dd.classList.contains('adm-search-suggestions-inline')) {
                // An inline list takes up room: closing it on the press would move
                // the button being pressed (Save, Confirm) out from under the
                // pointer before its click. Close once the press is over instead —
                // unless that press put focus straight back in the field.
                admCloseWhenPointerSettles(() => {
                    if (document.activeElement !== dd._admAnchor) admHideSuggestionDropdown(dd);
                });
                return;
            }
            admHideSuggestionDropdown(dd);
        });
    }, true);
}

// Pointer state for admCloseWhenPointerSettles.
let admPointerIsDown = false;
let admLastPointerUpAt = 0;
const ADM_CLICK_SETTLE_MS = 400;

// Runs `fn` once no press is in progress and the last one ended long enough
// ago for its click (synthesised late on an iPhone) to have landed.
function admCloseWhenPointerSettles(fn) {
    const tick = () => {
        if (admPointerIsDown || Date.now() - admLastPointerUpAt < ADM_CLICK_SETTLE_MS) {
            setTimeout(tick, 100);
            return;
        }
        fn();
    };
    tick();
}

// Row picks for a list whose rows are .adm-search-suggestion[data-i] buttons.
// Delegated, so a re-rendered list keeps working. mousedown is cancelled so a
// press never takes focus off the field (no blur, nothing to close the list
// mid-press, however slow the click); the press time is noted for the
// touch case, where the field can lose focus anyway.
function bindSuggestionPicks(dropdownEl, onPick) {
    const mark = () => { dropdownEl._admPressedAt = Date.now(); };
    dropdownEl.addEventListener('pointerdown', mark);
    dropdownEl.addEventListener('touchstart', mark, { passive: true });
    dropdownEl.addEventListener('mousedown', (e) => {
        mark();
        if (e && e.preventDefault) e.preventDefault();
    });
    dropdownEl.addEventListener('click', (e) => {
        const btn = e && e.target && e.target.closest ? e.target.closest('.adm-search-suggestion[data-i]') : null;
        if (btn && dropdownEl.contains(btn)) onPick(Number(btn.dataset.i));
    });
}

// True for a blur caused by a press on the list itself — the list must stay
// until that press's click has picked a row.
function suggestionPressedRecently(dropdownEl) {
    return Date.now() - (dropdownEl._admPressedAt || 0) < ADM_SUGGEST_PRESS_GRACE_MS;
}

// Marks row `index` as the keyboard's current one (.is-active) and keeps it in view.
function highlightSuggestionRow(dropdownEl, index) {
    dropdownEl.querySelectorAll('.adm-search-suggestion').forEach((row, i) => {
        const on = i === index;
        row.classList.toggle('is-active', on);
        row.setAttribute('aria-selected', on ? 'true' : 'false');
        if (on && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
    });
}

// Wires a live suggestions dropdown for a filter Search field, built purely
// from data already loaded on the page (getCandidates(query) — no extra
// network calls). Typing shows matches; picking one (tap, click, or ↑/↓ then
// Enter) fills the field and applies the page's filter via onApply(); Enter
// with no row chosen applies what was typed; Escape closes the list.
function wireSearchSuggestions(inputEl, dropdownEl, getCandidates, onApply, minChars = 2) {
    if (!inputEl || !dropdownEl) return;
    let matches = [];
    let active = -1;
    const isOpen = () => dropdownEl.style.display === 'block';
    const hide = () => {
        dropdownEl.style.display = 'none';
        dropdownEl.innerHTML = '';
        matches = [];
        active = -1;
    };
    dropdownEl._admHide = hide;
    const pick = (i) => {
        if (matches[i] === undefined) return;
        inputEl.value = matches[i];
        hide();
        onApply();
    };
    bindSuggestionPicks(dropdownEl, pick);
    inputEl.addEventListener('input', () => {
        const query = inputEl.value.trim();
        matches = query.length < minChars ? [] : getCandidates(query).slice(0, 5);
        active = -1;
        if (matches.length === 0) { hide(); return; }
        dropdownEl.innerHTML = matches
            .map((m, i) => `<button type="button" class="adm-search-suggestion" tabindex="-1" data-i="${i}">${escapeHtml(m)}</button>`)
            .join('');
        dropdownEl.style.display = 'block';
        positionSuggestionDropdown(inputEl, dropdownEl);
    });
    inputEl.addEventListener('keydown', (e) => {
        if (!e) return;
        if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && isOpen() && matches.length) {
            e.preventDefault();
            const last = matches.length - 1;
            if (e.key === 'ArrowDown') active = active >= last ? 0 : active + 1;
            else active = active <= 0 ? last : active - 1;
            highlightSuggestionRow(dropdownEl, active);
        } else if (e.key === 'Escape' && isOpen()) {
            e.preventDefault();
            hide();
        } else if (e.key === 'Enter') {
            e.preventDefault();
            if (isOpen() && active >= 0) { pick(active); return; }
            hide();
            onApply();
        }
    });
    inputEl.addEventListener('blur', () => {
        setTimeout(() => {
            if (document.activeElement !== inputEl && !suggestionPressedRecently(dropdownEl)) hide();
        }, 150);
    });
}

// Shows a brief, non-blocking bottom-center notification — used in place of
// alert() for messages that shouldn't stop the user (e.g. "receipt available
// after check-out"). Safe to call repeatedly; each call just resets the timer.
let admToastTimer = null;
function showToast(message) {
    let el = document.getElementById('admToast');
    if (!el) {
        el = document.createElement('div');
        el.id = 'admToast';
        el.className = 'adm-toast';
        document.body.appendChild(el);
    }
    el.textContent = message;
    el.classList.add('adm-toast-visible');
    clearTimeout(admToastTimer);
    admToastTimer = setTimeout(() => el.classList.remove('adm-toast-visible'), 2200);
}

// Builds a CSV file from a header row + data rows and triggers a browser
// download — used by every "Export CSV" button so each page only needs to
// supply its own columns and (already-filtered) data.
// Includes UTF-8 BOM (\uFEFF) so Excel opens UTF-8 characters properly without mojibake (e.g. â€“).
function downloadCsv(filename, headerRow, rows) {
    const escapeCell = (val) => {
        if (val == null) return '';
        let str = String(val);
        if (str === '—') str = '-';
        return /[",\n\r]/.test(str) ? `"${str.replace(/"/g, '""')}"` : str;
    };
    // S. No. first, on every export, numbered in the order the rows are given.
    const numbered = [['S. No.', ...headerRow], ...rows.map((row, i) => [i + 1, ...row])];
    const lines = numbered.map((row) => row.map(escapeCell).join(','));
    const blob = new Blob(['\uFEFF' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
}

// ── Shared reception helpers ─────────────────────────────────────────────
async function findCustomerByPhone(phone) {
    const p = (phone || '').trim();
    if (!p) return null;
    return await apiGet(`/api/customers?phone=${encodeURIComponent(p)}`);
}

async function isChildCurrentlyCheckedIn(childId) {
    const checkins = await apiGet('/api/checkins?status=checked_in') || [];
    return checkins.some((c) => c.childId === childId);
}

// A non-empty name (single name or multiple words) — matches the server-side
// check in services/validation.py so a rejected name never sneaks past the UI.
function isFullName(value) {
    const parts = (value || '').trim().split(/\s+/).filter(Boolean);
    // A letter in any script (Zoë, Ñuñez, आरव), as on the server.
    return parts.length >= 1 && parts.every((p) => /^\p{L}/u.test(p));
}

// ── Check-in status ──────────────────────────────────────────────────────
// A session is in one of THREE states. Treating "not playing" as "checked
// out" is what made a cancelled kid show up as Checked Out in History — and
// then sent staff to a Check-Out screen the cancelled kid can never be on.
function checkinStatusLabel(status) {
    if (status === 'checked_in') return 'Playing';
    if (status === 'cancelled') return 'Cancelled';
    return 'Checked Out';
}

function checkinStatusPill(status) {
    const tone = status === 'checked_in' ? 'status-green' : (status === 'cancelled' ? 'status-red' : 'status-muted');
    return `<span class="adm-status-pill ${tone}">${checkinStatusLabel(status)}</span>`;
}

// ── Session note ─────────────────────────────────────────────────────────

// Escapes text bound for innerHTML. A note is free text typed at the payment
// step, so it can't be interpolated into a template string raw.
function escapeHtml(value) {
    return String(value === null || value === undefined ? '' : value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// The note staff typed at the payment step, rendered under the kid's name wherever the
// session shows up. It was being collected, sent and stored, but never displayed anywhere,
// so an allergy or a pickup instruction written there was invisible to whoever needed it.
// Renders nothing when there is no note.
function sessionNoteHtml(notes) {
    const text = String(notes || '').trim();
    if (!text) return '';
    return `<div style="font-size:0.85em;font-weight:400;margin-top:2px;color:var(--adm-text-secondary);">Note: ${escapeHtml(text)}</div>`;
}

// The answer to "Give a return gift?" from the checkout popup. Three states on
// purpose: null means nobody was asked (every visit before the popup existed,
// and any checkout from an older app build), and must read as a dash, never as
// "Not given" -- that would claim reception said no.
function returnGiftLabel(value, name, blank = '—') {
    if (value === true) return name ? `Given (${name})` : 'Given';
    if (value === false) return 'Not given';
    return blank;
}

// Same "not asked" blank as returnGiftLabel, for the same reason: every visit
// before this question existed, and any check-out from an older app build
// that doesn't ask it, must read as nothing rather than a "Not taken" nobody
// actually said.
function socksTakenLabel(value, blank = '—') {
    if (value === true) return 'Taken';
    if (value === false) return 'Not taken';
    return blank;
}

// Gifts offered as one-tap suggestions wherever staff type a return gift's
// name — the Admin-managed catalog from the Inventory page (see
// blueprints.inventory), synced once per page the same way SYSTEM_CONFIG is.
// Only a gift in the catalog with stock left can be given (the server refuses
// anything else), so only those are suggested; giftStockProblem says why a
// typed name can't be used before the request is even sent.
let GIFT_CATALOG = [];        // every active gift, with its stock
let GIFT_CATALOG_NAMES = [];  // the ones in stock: what the suggestions offer
let GIFT_CATALOG_LOADED = false;

async function syncGiftCatalog() {
    // Only where the zone has the new features: the catalog lives on the
    // Inventory page, and anywhere else the API refuses it with a 403.
    if (!admFeatureEnabled()) return;
    const gifts = await apiGet('/api/inventory/gifts');  // active gifts only, by default
    if (gifts) {
        GIFT_CATALOG = gifts;
        GIFT_CATALOG_NAMES = gifts.filter((g) => (g.stockQuantity || 0) > 0).map((g) => g.name);
        GIFT_CATALOG_LOADED = true;
    }
}

// Why this gift can't be given, or null. ``unchangedName`` is the gift already
// on record (Change Gift): keeping it needs no stock, it was handed over
// already. Before the catalog has loaded it says nothing — the server decides.
function giftStockProblem(value, unchangedName) {
    if (!admFeatureEnabled() || !GIFT_CATALOG_LOADED) return null;
    const n = normalizeGiftName(value);
    if (!n) return null;
    if (unchangedName && normalizeGiftName(unchangedName) === n) return null;
    const hit = GIFT_CATALOG.find((g) => normalizeGiftName(g.name) === n);
    if (!hit) return `${String(value).trim()} is not in Inventory. Please add it in Inventory first.`;
    if ((hit.stockQuantity || 0) <= 0) return `${hit.name} is out of stock. Please restock it in Inventory first.`;
    return null;
}

// Case, spaces and punctuation don't count: "keychain", "Key chain" and
// "key-chain" are the same gift to whoever is typing at the counter.
function normalizeGiftName(value) {
    return String(value || '').toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, '');
}

// Catalog names matching what was typed: names starting with it first, then
// names with a word starting with it, then any other name containing it —
// each group in catalog order. Nothing typed offers the whole catalog.
function giftNameCandidates(query) {
    const q = normalizeGiftName(query);
    if (!q) return GIFT_CATALOG_NAMES.slice();
    const starts = [];
    const wordStarts = [];
    const contains = [];
    GIFT_CATALOG_NAMES.forEach((name) => {
        const n = normalizeGiftName(name);
        if (n.startsWith(q)) starts.push(name);
        else if (String(name).toLowerCase().split(/[^\p{L}\p{M}\p{N}]+/u).some((w) => w && w.startsWith(q))) wordStarts.push(name);
        else if (n.includes(q)) contains.push(name);
    });
    return starts.concat(wordStarts, contains);
}

// What to save for a typed gift name: the catalog's own spelling when the
// typed text is the same gift ("keychain" -> "Key chain"), so the Inventory
// page's stock count (matched by name) still moves; otherwise the text as typed.
function canonicalGiftName(value) {
    const typed = String(value || '').trim();
    const n = normalizeGiftName(typed);
    if (!n) return typed;
    const hit = GIFT_CATALOG.find((g) => normalizeGiftName(g.name) === n);
    return hit ? hit.name : typed;
}

// The return-gift name field's suggestion list. Unlike the filter dropdowns it
// is part of the form's own flow (.adm-search-suggestions-inline): it opens
// directly under the field at the field's width and pushes the modal's buttons
// down rather than floating over them — so nothing can sit under a finger
// except the row it is aiming at, and an iPhone keyboard opening or closing has
// no coordinates to invalidate. Focusing an empty field shows the whole
// (short, curated) catalog, so picking a gift is one tap.
function wireGiftNameSuggestions(inputEl, dropdownEl) {
    if (!inputEl || !dropdownEl) return;
    dropdownEl.classList.add('adm-search-suggestions-inline');
    dropdownEl.setAttribute('role', 'listbox');
    inputEl.setAttribute('role', 'combobox');
    inputEl.setAttribute('aria-autocomplete', 'list');
    inputEl.setAttribute('aria-expanded', 'false');
    if (dropdownEl.id) inputEl.setAttribute('aria-controls', dropdownEl.id);

    let matches = [];
    let active = -1;
    let picking = false;
    const isOpen = () => dropdownEl.style.display === 'block';
    const close = () => {
        dropdownEl.style.display = 'none';
        dropdownEl.innerHTML = '';
        matches = [];
        active = -1;
        inputEl.setAttribute('aria-expanded', 'false');
    };
    dropdownEl._admHide = close;
    const open = () => {
        matches = giftNameCandidates(inputEl.value);
        // Nothing left to offer once the field holds exactly the one match.
        // ("keychain" still offers "Key chain": same gift, different spelling.)
        if (matches.length === 0 || (matches.length === 1 && matches[0] === inputEl.value.trim())) {
            close();
            return;
        }
        dropdownEl.innerHTML = matches
            .map((m, i) => `<button type="button" class="adm-search-suggestion" role="option" tabindex="-1" aria-selected="false" data-i="${i}">${escapeHtml(m)}</button>`)
            .join('');
        active = -1;
        dropdownEl.style.display = 'block';
        dropdownEl.scrollTop = 0;
        inputEl.setAttribute('aria-expanded', 'true');
        positionSuggestionDropdown(inputEl, dropdownEl);  // inline: only tracks it
    };
    const pick = (i) => {
        const name = matches[i];
        if (name === undefined) return;
        inputEl.value = name;
        close();
        // Lets the page clear a "which gift?" error the same way typing does.
        picking = true;
        try {
            if (typeof Event === 'function') inputEl.dispatchEvent(new Event('input', { bubbles: true }));
        } finally {
            picking = false;
        }
    };
    bindSuggestionPicks(dropdownEl, pick);

    inputEl.addEventListener('input', () => { if (!picking) open(); });
    inputEl.addEventListener('focus', () => open());
    // Tapping the field again after a pick (focus never left it) reopens the list.
    inputEl.addEventListener('click', () => { if (!isOpen()) open(); });
    inputEl.addEventListener('keydown', (e) => {
        if (!e) return;
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (!isOpen()) open();
            if (!matches.length) return;
            const last = matches.length - 1;
            if (e.key === 'ArrowDown') active = active >= last ? 0 : active + 1;
            else active = active <= 0 ? last : active - 1;
            highlightSuggestionRow(dropdownEl, active);
        } else if (e.key === 'Enter') {
            if (isOpen() && active >= 0) {
                e.preventDefault();
                e.stopPropagation();
                pick(active);
            }
        } else if (e.key === 'Escape') {
            if (isOpen()) {
                e.preventDefault();
                e.stopPropagation();
                close();
            }
        } else if (e.key === 'Tab') {
            close();
        }
    });
    // Focus leaving the field (Tab, or a press elsewhere) closes the list — after
    // any press in progress has delivered its click, since closing an inline
    // list moves everything under it.
    inputEl.addEventListener('blur', () => {
        setTimeout(() => admCloseWhenPointerSettles(() => {
            if (document.activeElement !== inputEl && !suggestionPressedRecently(dropdownEl)) close();
        }), 150);
    });
}

// ── Typed date of birth ──────────────────────────────────────────────────
// A DOB is typed as DD/MM/YYYY, not picked from a calendar: reception reads
// it off the parent's form, and a native date picker opens on the current
// month — a decade of clicking away from a child's birth year.

// Where the caret belongs once `digitsBefore` digits sit behind it. Counting in digits
// rather than characters means the slashes, which the user never typed, don't shift the
// position they meant.
function caretForDigits(formatted, digitsBefore) {
    if (digitsBefore <= 0) return 0;
    let seen = 0;
    for (let i = 0; i < formatted.length; i++) {
        if (formatted[i] >= '0' && formatted[i] <= '9') {
            seen++;
            if (seen === digitsBefore) return i + 1;
        }
    }
    return formatted.length;
}

// Keeps the field to digits and slots the slashes in as they're typed.
function attachTypedDateInput(input) {
    if (!input) return;
    input.setAttribute('inputmode', 'numeric');
    input.setAttribute('maxlength', '10');
    input.addEventListener('input', () => {
        // Assigning to input.value drops the caret at the end of the field, and this reformats
        // on every keystroke -- so a wrong digit in the middle of a date could not be corrected
        // in place, the caret jumped away on the very next key. Note where the caret was, in
        // digits, and put it back after the slashes are re-inserted.
        const caret = input.selectionStart === null ? input.value.length : input.selectionStart;
        const digitsBefore = input.value.slice(0, caret).replace(/[^0-9]/g, '').length;

        // Rebuilt from the digits on every keystroke, so backspacing over a
        // slash removes the digit in front of it instead of stalling on the
        // separator.
        const digits = input.value.replace(/[^0-9]/g, '').slice(0, 8);
        let formatted = digits.slice(0, 2);
        if (digits.length > 2) formatted += '/' + digits.slice(2, 4);
        if (digits.length > 4) formatted += '/' + digits.slice(4, 8);
        input.value = formatted;

        const pos = caretForDigits(formatted, digitsBefore);
        // Guarded: a field that is not focused (or is type="number") throws here.
        try { input.setSelectionRange(pos, pos); } catch (_) { /* not selectable */ }
    });
}

// Parses "DD/MM/YYYY" into a Date, or null. Mirrors parse_dob() in
// services/validation.py so the browser rejects exactly what the server would.
function parseTypedDate(value) {
    const match = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec((value || '').trim());
    if (!match) return null;
    const day = Number(match[1]);
    const month = Number(match[2]);
    const year = Number(match[3]);
    const parsed = new Date(year, month - 1, day);
    // 31/02 and friends: the Date constructor rolls an impossible day over
    // into the next month rather than failing, so compare the parts back.
    if (parsed.getFullYear() !== year || parsed.getMonth() !== month - 1 || parsed.getDate() !== day) return null;
    return parsed;
}

// The field shows DD/MM/YYYY; the API takes ISO.
function typedDateToIso(value) {
    const parsed = parseTypedDate(value);
    if (!parsed) return null;
    const pad = (n) => String(n).padStart(2, '0');
    return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())}`;
}

// Returns null when the typed DOB is usable, or the message to show the user.
// Optional since Oct 2026 (the client asked for reception to be able to skip
// it), so blank is fine; anything typed must still be a real date.
function dobValidationError(value) {
    const text = (value || '').trim();
    if (!text) return null;
    const parsed = parseTypedDate(text);
    if (!parsed) return 'Please enter the date of birth as DD/MM/YYYY.';
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    if (parsed > today) return 'Date of birth cannot be in the future.';
    if (parsed.getFullYear() < 2000) return 'Date of birth must be in the year 2000 or later.';
    return null;
}

// Returns null when the typed value is a usable Indian mobile number, or the
// message to show the user. Kept in one place so every phone-number field
// enforces the same rule (10 digits) and shows the same message rather than
// each field re-implementing (or forgetting) it.
// An Indian mobile number is ten digits beginning 6, 7, 8 or 9 -- the only ranges the TRAI
// numbering plan assigns to mobiles. Asking only "ten digits?" let 0000000000 and 1234567890
// through as real numbers, and a family saved under one can never be reached: it is the key
// reception looks them up by, and where their receipt is sent.
//
// `forLookup` relaxes that last rule for *finding* a record rather than creating one. Numbers
// saved before this rule existed are still ten digits and have to stay reachable -- tightening
// lookup too would strand the very records this stops anyone from adding more of.
function mobileNumberValidationError(value, forLookup) {
    const text = (value || '').trim();
    if (!text) return 'Please enter a mobile number.';
    if (!/^[0-9]+$/.test(text)) return 'The mobile number must contain digits only.';
    if (text.length !== 10) return 'Please enter a valid 10-digit mobile number.';
    if (!forLookup && !/^[6-9]/.test(text)) return 'A mobile number must start with 6, 7, 8 or 9.';
    return null;
}

// Formats a minute count the way a first-time staff member expects to read
// it ("1 Hour", "1.5 Hours") for known play-time options, falling back to a
// plain "X mins" for anything else (e.g. actual/overtime durations).
function formatDuration(mins) {
    if (mins == null) return '—';
    // 90/120/180 are historical values from before the two-flat-plan
    // refactor — kept here only so old records still render a label.
    const knownLabels = { 30: '30 Minutes', 60: '60 Minutes', 90: '1.5 Hours', 120: '2 Hours', 180: '3 Hours' };
    if (knownLabels[mins]) return knownLabels[mins];
    return `${mins} mins`;
}

// Formats a millisecond duration as "X min Y sec" (or "Y sec" under a
// minute) so a countdown reads clearly at a glance.
function formatMinSec(ms) {
    const totalSecs = Math.floor(Math.abs(ms) / 1000);
    const mins = Math.floor(totalSecs / 60);
    const secs = totalSecs % 60;
    if (mins === 0) return `${secs} sec`;
    return `${mins} min ${secs} sec`;
}

// ── Pricing (fetched once per page load, re-used for every duration calc) ──
// Only two flat plans exist: 30 minutes and 60 minutes. No weekday/weekend
// split, and no per-minute overtime — going over time uses the one-time
// extension (30->60 min) or requires a new bill.
let SYSTEM_CONFIG = { plan30Price: 250, plan60Price: 300, extensionPrice: 50, socksPrice: 30 };

async function syncSystemConfigForPricing() {
    const data = await apiGet('/api/system-config');
    if (data) SYSTEM_CONFIG = data;
}

function getSessionPrice(durationMins) {
    return durationMins === 30 ? SYSTEM_CONFIG.plan30Price : SYSTEM_CONFIG.plan60Price;
}

// Falls back to the same 30 the backend defaults to, so a config fetch that has
// not landed yet quotes the right figure rather than ₹0 or NaN. The server
// prices the sale regardless — this is only what reception is shown.
function getSocksPrice() {
    const price = SYSTEM_CONFIG.socksPrice;
    return Number.isFinite(price) ? price : 30;
}

// Pairs of socks on the shelf, where the zone has the new features (null
// elsewhere, or before the config has loaded): more than this can't be sold,
// and the server refuses it. Read from the same SYSTEM_CONFIG as the price, so
// re-sync it after a sale to see the stock move.
function socksInStock() {
    if (!admFeatureEnabled()) return null;
    const n = SYSTEM_CONFIG.socksStock;
    return Number.isFinite(n) ? Math.max(0, n) : null;
}

function socksStockNote(left) {
    if (left == null) return '';
    if (left <= 0) return 'Socks are out of stock. Please restock them in Inventory first.';
    return `${left} ${left === 1 ? 'pair' : 'pairs'} left in stock.`;
}

// ── Kid-named hour packages (new features only) ─────────────────────────
// A package sold for a kid is spent at check-in (services.packages on the
// server). Everything here only quotes and labels; the server does the
// arithmetic for real and is the one that decides what is charged.
const PACKAGE_BLOCK_MINUTES = 30;

// 270 -> "4.5", 600 -> "10". Minutes are always whole 30-minute blocks in
// practice, so one decimal place is all a figure ever needs.
function packageHoursNumber(minutes) {
    const hours = Math.round((Math.max(0, Number(minutes) || 0) / 60) * 10) / 10;
    return Number.isInteger(hours) ? String(hours) : hours.toFixed(1);
}

function formatPackageHours(minutes) {
    const hours = packageHoursNumber(minutes);
    return `${hours} ${hours === '1' ? 'hour' : 'hours'}`;
}

function formatPackageDate(iso) {
    if (!iso) return '—';
    const d = parseUTCDate(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });
}

// Mirrors services.packages.minutes_covered: the whole plan if the package
// can pay for it, otherwise whatever whole 30-minute blocks are left.
function packageMinutesCovered(plannedMinutes, minutesLeft) {
    const usable = Math.floor((Number(minutesLeft) || 0) / PACKAGE_BLOCK_MINUTES) * PACKAGE_BLOCK_MINUTES;
    return Math.max(0, Math.min(plannedMinutes, usable));
}

// The play fee the server charges a kid whose package is used: nothing when
// it covers the whole plan, the extension fee when it covers 30 of a 60-minute
// plan, the plan's normal price when it covers none of it.
function packagePlayFee(plannedMinutes, minutesLeft) {
    const covered = packageMinutesCovered(plannedMinutes, minutesLeft);
    if (covered >= plannedMinutes) return 0;
    if (covered > 0) return SYSTEM_CONFIG.extensionPrice;
    return getSessionPrice(plannedMinutes);
}

// { childId: balance } for the kids that have a usable package. {} where the
// zone doesn't have packages or none of these kids has one; null when the
// server couldn't be asked (callers then quote full price, the safe side).
async function fetchPackageBalances(childIds) {
    if (!admFeatureEnabled()) return {};
    const ids = (childIds || []).map((id) => parseInt(id, 10)).filter((id) => Number.isFinite(id));
    if (ids.length === 0) return {};
    const rows = await apiGet(`/api/packages/balances?childIds=${ids.join(',')}`);
    if (!rows) return null;
    const byChild = {};
    rows.forEach((row) => { byChild[row.childId] = row; });
    return byChild;
}

// "Package" marker for a visit that was paid (in whole or part) from a
// package. Empty for every other visit, so ordinary rows look as they did.
function packageVisitPillHtml(item) {
    const minutes = Number(item && item.packageMinutes) || 0;
    if (minutes <= 0) return '';
    const name = item.packageName ? `${item.packageName}, ` : '';
    const title = escapeHtml(`Paid from package (${name}${formatPackageHours(minutes)})`);
    return ` <span class="adm-status-pill status-blue adm-pill-sm ${admFeatureGateClass()}" data-feature="new" title="${title}">Package</span>`;
}

// ── Offline mode (the Android app's sync, see docs/OFFLINE_SYNC_API.md) ──
// A visit recorded on a phone without internet carries offline=true and when
// it reached the server (syncedAt); one the server flagged on the way in -- a
// price that differed from what was collected, a package shortfall, a late
// sync -- carries the reason in syncNote. Both are badged for a Manager, gated
// like every other new-features element.
function syncBadgesHtml(item) {
    if (!item) return '';
    const gate = admFeatureGateClass();
    let html = '';
    if (item.offline) {
        const when = item.syncedAt
            ? parseUTCDate(item.syncedAt).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
            : '';
        const title = escapeHtml(when ? `Recorded offline on the app · synced at ${when}` : 'Recorded offline on the app');
        html += ` <span class="adm-status-pill status-yellow adm-pill-sm ${gate}" data-feature="new" title="${title}">Offline</span>`;
    }
    const note = String(item.syncNote || '').trim();
    if (note) {
        html += ` <span class="adm-status-pill status-red adm-pill-sm ${gate}" data-feature="new" title="${escapeHtml(note)}">Flagged</span>`;
    }
    return html;
}

/** The flag's text under the row's amount -- a tooltip alone is unreadable on
 * a phone. */
function syncNoteHtml(item) {
    const note = String((item && item.syncNote) || '').trim();
    if (!note) return '';
    return `<div class="adm-sync-note ${admFeatureGateClass()}" data-feature="new"><i class="bi bi-flag-fill"></i> ${escapeHtml(note)}</div>`;
}

function isOfflineOrFlagged(item) {
    return !!(item && (item.offline || String(item.syncNote || '').trim()));
}

/** The "Offline / Flagged only" filter. `select` is the page's #filterSync;
 * ignored where the new features are off. */
function applySyncFilter(items, select) {
    if (!select || !select.value || !admFeatureEnabled()) return items;
    return items.filter(isOfflineOrFlagged);
}

// ── Choice buttons — replaces <select> for small, fixed option sets (Gender,
// Payment Method, Cancellation Reason). `options` is [{value, label}]; only
// one button is ever active. Returns nothing — read the selection back via
// `container.dataset.value` or the `onChange` callback argument.
// `label` is HTML (some carry a <br><small> detail line), so a caller putting
// server data into one escapes it first; `value` is escaped here.
function renderChoiceButtons(container, options, selected, onChange) {
    container.classList.add('adm-choice-group');
    container.dataset.value = selected || '';
    container.innerHTML = options.map((opt) => `
        <button type="button" class="adm-choice-btn${opt.value === selected ? ' active' : ''}" data-value="${escapeHtml(opt.value)}">${opt.label}</button>
    `).join('');
    container.querySelectorAll('.adm-choice-btn').forEach((btn) => {
        btn.addEventListener('click', () => {
            container.querySelectorAll('.adm-choice-btn').forEach((b) => b.classList.remove('active'));
            btn.classList.add('active');
            container.dataset.value = btn.dataset.value;
            if (onChange) onChange(btn.dataset.value);
        });
    });
}

function choiceGroupValue(container) {
    return container ? (container.dataset.value || '') : '';
}

// ── Cash + UPI ──────────────────────────────────────────────────────────
// Everywhere reception picks how a parent paid (Register Kid, the extension,
// a package sale). "Cash + UPI" stores only the UPI part; the server works out
// the cash part as the rest and refuses parts that don't fit the amount
// (services.payments), so these fields only help reception get it right.
const PAYMENT_CHOICES_WITH_SPLIT = [
    { value: 'cash', label: 'Cash' },
    { value: 'upi', label: 'UPI' },
    { value: 'split', label: 'Cash + UPI' },
];

function formatRupees(amount) {
    const n = Math.round((Number(amount) || 0) * 100) / 100;
    return `₹${n.toLocaleString('en-IN')}`;
}

// "CASH", "UPI", or "Cash ₹200 + UPI ₹100" for an item carrying
// paymentMethod / cashAmount / upiAmount (a visit, an invoice, a package sale).
function paymentText(item, method) {
    const m = ((method !== undefined ? method : item && item.paymentMethod) || '').toLowerCase();
    if (!m) return '—';
    if (m === 'split') {
        if (item && item.cashAmount != null && item.upiAmount != null) {
            return `Cash ${formatRupees(item.cashAmount)} + UPI ${formatRupees(item.upiAmount)}`;
        }
        return 'CASH + UPI';
    }
    return m.toUpperCase();
}

// [cash, upi] of an item's money, whichever way it was paid. The server sends
// both parts; the fallback is for an older answer that only had the method.
function paymentParts(item) {
    const amount = Number(item.amount != null ? item.amount : item.pricePaid) || 0;
    if (item.cashAmount != null && item.upiAmount != null) {
        return [Number(item.cashAmount) || 0, Number(item.upiAmount) || 0];
    }
    return (item.paymentMethod || '').toLowerCase() === 'upi' ? [0, amount] : [amount, 0];
}

// The payment buttons plus, for Cash + UPI, a cash and a UPI amount that keep
// adding up to `total` as either is typed. `groupEl` stays the choice group, so
// choiceGroupValue(groupEl) still reads the method. Safe to call again on the
// same element (a reopened dialog): it resets rather than stacking listeners.
function mountPaymentPicker(groupEl, total) {
    let splitEl = document.getElementById(`${groupEl.id}Split`);
    if (!splitEl) {
        splitEl = document.createElement('div');
        splitEl.id = `${groupEl.id}Split`;
        splitEl.className = 'adm-split-pay';
        splitEl.innerHTML = `
            <label class="adm-split-part"><span>Cash ₹</span><input type="number" min="0" step="1" inputmode="decimal" class="adm-form-control" data-part="cash"></label>
            <label class="adm-split-part"><span>UPI ₹</span><input type="number" min="0" step="1" inputmode="decimal" class="adm-form-control" data-part="upi"></label>
            <div class="adm-split-hint"></div>`;
        groupEl.insertAdjacentElement('afterend', splitEl);
    }
    const cashIn = splitEl.querySelector('[data-part="cash"]');
    const upiIn = splitEl.querySelector('[data-part="upi"]');
    const hint = splitEl.querySelector('.adm-split-hint');
    let amountDue = Number(total) || 0;

    const round2 = (n) => Math.round(n * 100) / 100;
    const showHint = () => { hint.textContent = `Total ${formatRupees(amountDue)}`; };
    const fillOther = (typed, other) => {
        const v = Number(typed.value);
        other.value = typed.value === '' || Number.isNaN(v) ? '' : round2(Math.max(0, amountDue - v));
    };
    cashIn.oninput = () => fillOther(cashIn, upiIn);
    upiIn.oninput = () => fillOther(upiIn, cashIn);
    cashIn.value = '';
    upiIn.value = '';
    showHint();

    const show = (method) => { splitEl.hidden = method !== 'split'; };
    renderChoiceButtons(groupEl, PAYMENT_CHOICES_WITH_SPLIT, 'cash', (method) => {
        show(method);
        if (method === 'split') cashIn.focus();
    });
    show('cash');

    const picker = {
        method: () => choiceGroupValue(groupEl) || 'cash',
        setTotal(next) {
            amountDue = Number(next) || 0;
            showHint();
            if (cashIn.value !== '') fillOther(cashIn, upiIn);
        },
        // '' when the payment can be sent; otherwise what to tell reception.
        error() {
            if (picker.method() !== 'split' || amountDue <= 0) return '';
            if (cashIn.value === '' || upiIn.value === '') return 'Please enter how much was paid in cash and how much by UPI.';
            const cash = Number(cashIn.value);
            const upi = Number(upiIn.value);
            if (!(cash > 0) || !(upi > 0)) return 'For Cash + UPI, both parts must be more than ₹0. Otherwise, please choose Cash or UPI.';
            if (Math.abs(cash + upi - amountDue) > 0.005) return `Cash and UPI must add up to ${formatRupees(amountDue)}.`;
            return '';
        },
        // The request fields: paymentMethod, plus upiAmount for Cash + UPI.
        payload() {
            const method = picker.method();
            return method === 'split' ? { paymentMethod: method, upiAmount: Number(upiIn.value) } : { paymentMethod: method };
        },
    };
    return picker;
}

// ── Debounce — used by live search fields (e.g. mobile number type-ahead) ──
function debounce(fn, delayMs) {
    let timer = null;
    return (...args) => {
        clearTimeout(timer);
        timer = setTimeout(() => fn(...args), delayMs);
    };
}

// Live search backing the Register Kid search field's suggestion dropdown —
// no search button, results appear as the user types. The backend matches a
// phone prefix ("987" -> every number starting with 987), a parent-name
// substring, or a kid-name substring, so typing a name works just as well as
// typing a mobile number.
async function searchCustomersByPrefix(query) {
    const q = (query || '').trim();
    if (q.length < 3) return [];
    return (await apiGet(`/api/customers/search?q=${encodeURIComponent(q)}`)) || [];
}

// ── Staff / Manager account management (Staff & Managers pages) ─────────
function initAccountsPage(role) {
    // "kiosk" is the tablet at the entrance (the /kiosk page).
    const roleLabel = { staff: 'Staff', manager: 'Manager', kiosk: 'Tablet' }[role] || 'Manager';
    const titleEl = document.getElementById('addAccountModalTitle');
    if (titleEl) titleEl.textContent = `Add ${roleLabel}`;

    let latestUsers = [];
    let filteredUsers = [];
    let pendingDeleteAccount = null;  // account awaiting the Delete modal's confirmation

    async function loadAccounts() {
        latestUsers = (await apiGet('/api/auth/users') || []).filter((u) => u.role === role);
        renderFilteredAccounts();
    }

    function renderFilteredAccounts() {
        const tb = document.querySelector('#accountsTable tbody');
        if (!tb) return;

        const searchEl = document.getElementById('filterSearch');
        const users = searchEl ? applySearchFilter(latestUsers, searchEl.value, ['name', 'email']) : latestUsers;
        filteredUsers = users;

        tb.innerHTML = '';
        if (users.length === 0) {
            tb.innerHTML = `<tr><td colspan="4" class="adm-table-empty">No ${roleLabel.toLowerCase()} accounts match this filter.</td></tr>`;
            return;
        }

        const avatarClass = role === 'manager' ? 'adm-avatar adm-avatar-manager' : 'adm-avatar';
        users.forEach((u) => {
            const initials = (u.name || u.email || '?').trim().split(/\s+/).map((p) => p[0]).slice(0, 2).join('').toUpperCase();
            const statusBadge = u.active
                ? '<span class="adm-status-pill status-green">Active</span>'
                : '<span class="adm-status-pill status-red">Disabled</span>';
            const statusToggle = `
                <label class="adm-toggle" title="${u.active ? 'Set Inactive' : 'Set Active'}">
                  <input type="checkbox" data-toggle-id="${u.id}" ${u.active ? 'checked' : ''}>
                  <span class="adm-toggle-slider"></span>
                </label>`;
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td class="adm-fw-600"><div class="adm-row-avatar"><span class="${avatarClass}">${escapeHtml(initials)}</span> ${escapeHtml(u.name || '—')}</div></td>
                <td>${escapeHtml(u.email)}</td>
                <td><div class="adm-status-cell">${statusBadge}${statusToggle}</div></td>
                <td class="adm-action-stack">
                  <button type="button" class="adm-btn adm-btn-primary adm-btn-sm" data-edit-id="${u.id}"><i class="bi bi-pencil-square"></i> Edit</button>
                  <button type="button" class="adm-btn adm-btn-solid-danger adm-btn-sm ${admFeatureGateClass()}" data-feature="new" data-delete-id="${u.id}"><i class="bi bi-trash3"></i> Delete</button>
                </td>
            `;
            tb.appendChild(tr);
        });

        tb.querySelectorAll('[data-edit-id]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const user = users.find((u) => u.id === parseInt(btn.dataset.editId));
                if (user) openEditAccount(user);
            });
        });

        tb.querySelectorAll('[data-delete-id]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const user = users.find((u) => u.id === parseInt(btn.dataset.deleteId));
                if (!user) return;
                pendingDeleteAccount = user;
                // textContent, not innerHTML — name/email are admin-editable.
                document.getElementById('deleteAcctMessage').textContent =
                    `Are you sure you want to delete the ${roleLabel.toLowerCase()} account "${user.name || user.email}"? This cannot be undone.`;
                new bootstrap.Modal(document.getElementById('deleteAccountModal')).show();
            });
        });

        // Same PATCH the Edit form's own "Active" checkbox sends — this is a
        // one-click shortcut for it, not a separate permission. A failed
        // request flips the switch back rather than leaving it showing a
        // state the server didn't actually accept.
        tb.querySelectorAll('[data-toggle-id]').forEach((input) => {
            input.addEventListener('change', async () => {
                const nextActive = input.checked;
                input.disabled = true;
                const { ok, data } = await apiSend(`/api/auth/users/${input.dataset.toggleId}`, 'PATCH', { active: nextActive });
                if (!ok) {
                    input.checked = !nextActive;
                    input.disabled = false;
                    alert(data.error || 'This account could not be updated. Please try again.');
                    return;
                }
                loadAccounts();
            });
        });
    }

    const exportBtn = document.getElementById('btnExportCsv');
    if (exportBtn) {
        exportBtn.addEventListener('click', () => {
            const rows = filteredUsers.map((u) => [u.name || '', u.email, u.active ? 'Active' : 'Disabled', formatDateCsv(u.createdAt)]);
            downloadCsv(`${role}-accounts.csv`, ['Name', 'Email', 'Status', 'Created'], rows);
        });
    }

    const searchEl = document.getElementById('filterSearch');
    if (searchEl) searchEl.addEventListener('input', renderFilteredAccounts);

    wireSearchSuggestions(
        document.getElementById('filterSearch'),
        document.getElementById('filterSearchSuggestions'),
        (query) => {
            const q = query.toLowerCase();
            const names = new Set();
            latestUsers.forEach((u) => {
                if ((u.name || '').toLowerCase().includes(q)) names.add(u.name);
                if ((u.email || '').toLowerCase().includes(q)) names.add(u.email);
            });
            return Array.from(names);
        },
        renderFilteredAccounts
    );

    function openEditAccount(user) {
        document.getElementById('editAcctId').value = user.id;
        document.getElementById('editAcctName').value = user.name || '';
        document.getElementById('editAcctPassword').value = '';
        document.getElementById('editAcctActive').checked = !!user.active;
        new bootstrap.Modal(document.getElementById('editAccountModal')).show();
    }

    const addForm = document.getElementById('addAccountForm');
    if (addForm) {
        addForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const payload = {
                name: document.getElementById('acctName').value.trim(),
                email: document.getElementById('acctEmail').value.trim(),
                password: document.getElementById('acctPassword').value,
                role,
            };
            const { ok, data } = await apiSend('/api/auth/users', 'POST', payload);
            if (!ok) {
                alert(data.error || 'The account could not be created. Please try again.');
                return;
            }
            bootstrap.Modal.getInstance(document.getElementById('addAccountModal')).hide();
            addForm.reset();
            loadAccounts();
        });
    }

    const editForm = document.getElementById('editAccountForm');
    if (editForm) {
        editForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const id = document.getElementById('editAcctId').value;
            const payload = {
                name: document.getElementById('editAcctName').value.trim(),
                active: document.getElementById('editAcctActive').checked,
            };
            const password = document.getElementById('editAcctPassword').value;
            if (password) payload.password = password;

            const { ok, data } = await apiSend(`/api/auth/users/${id}`, 'PATCH', payload);
            if (!ok) {
                alert(data.error || 'This account could not be updated. Please try again.');
                return;
            }
            bootstrap.Modal.getInstance(document.getElementById('editAccountModal')).hide();
            loadAccounts();
        });
    }

    const confirmDeleteBtn = document.getElementById('btnConfirmDeleteAccount');
    if (confirmDeleteBtn) {
        confirmDeleteBtn.addEventListener('click', async () => {
            if (!pendingDeleteAccount) return;
            confirmDeleteBtn.disabled = true;
            const { ok, data } = await apiSend(`/api/auth/users/${pendingDeleteAccount.id}`, 'DELETE', {});
            confirmDeleteBtn.disabled = false;
            bootstrap.Modal.getInstance(document.getElementById('deleteAccountModal')).hide();
            if (!ok) {
                alert(data.error || 'This account could not be deleted. Please try again.');
                return;
            }
            pendingDeleteAccount = null;
            loadAccounts();
        });
    }

    loadAccounts();
}

// ── Password visibility toggle (login page) ──────────────────────────────
function setupPasswordToggle() {
    document.querySelectorAll('.toggle-password-btn, #togglePasswordBtn').forEach((btn) => {
        btn.addEventListener('click', () => {
            const targetId = btn.getAttribute('data-target') || 'loginPassword';
            const input = document.getElementById(targetId);
            const icon = btn.querySelector('i');
            if (!input) return;
            if (input.type === 'password') {
                input.type = 'text';
                if (icon) icon.className = 'bi bi-eye-slash-fill';
            } else {
                input.type = 'password';
                if (icon) icon.className = 'bi bi-eye-fill';
            }
        });
    });
}

// Enforce letters-only on every "*Name" text field and digits-only on every
// phone field, site-wide, without needing to touch each form's markup.
//
// Excludes the catalog-style name fields below: a gift or a package plan is
// named like a product ("10 Hours Pass", "3D Puzzle"), not a person, and a
// leading digit there is normal, not a typo -- the letters-only pattern
// silently blocked saving either one whenever its name started with a
// number, with no visible error (native constraint validation blocks the
// form's submit event before any JS even runs).
const NON_PERSON_NAME_FIELD_IDS = [
    'giftName', 'editGiftName', 'planName', 'editPlanName',
    // The return-gift name at checkout and in Change Gift is a catalog name
    // too ("3D Puzzle"); the person-name filter stripped its digits as typed.
    'returnGiftNameInput', 'cgNameInput',
];

function setupNameAndPhoneValidation() {
    // Letters in any script, with their combining marks (the vowel signs of
    // आरव, an accent typed as e + ´), spaces, apostrophes (' and the ’ phone
    // keyboards type) and hyphens. A-Z only used to delete every other
    // letter as it was typed: "Zoë" became "Zo" and "आरव" nothing at all.
    const NAME_PATTERN = /^\p{L}[\p{L}\p{M} .'’-]*$/u;
    const NOT_NAME_CHARS = /[^\p{L}\p{M} .'’-]/gu;

    document.querySelectorAll('input[type="text"][id*="Name"], input[type="text"][id*="name"]').forEach((input) => {
        if (NON_PERSON_NAME_FIELD_IDS.includes(input.id)) return;
        input.setAttribute('pattern', "\\p{L}[\\p{L}\\p{M} '.\\u2019\\-]*");
        input.setAttribute('title', 'Please use only letters, spaces, apostrophes and hyphens.');
        if (!input.hasAttribute('maxlength')) input.setAttribute('maxlength', '60');

        const validate = () => {
            // Only rewrite the value when something was removed: assigning it
            // anyway breaks an IME composition (Hindi, and accents on phones).
            const cleaned = input.value.replace(NOT_NAME_CHARS, '');
            if (cleaned !== input.value) input.value = cleaned;
            const trimmed = input.value.trim();
            input.setCustomValidity(trimmed.length === 0 || NAME_PATTERN.test(trimmed) ? '' : 'Please enter a valid name using letters only.');
        };
        input.addEventListener('input', validate);
        input.addEventListener('blur', () => {
            input.value = input.value.trim();
            validate();
        });
    });

    document.querySelectorAll('input[type="tel"]').forEach((input) => {
        // A field marked data-phone-lookup searches for a record rather than creating one, so
        // it must still accept a number saved before the 6-9 rule existed. Both modes defer to
        // mobileNumberValidationError so there is one definition of a valid number, not three.
        const forLookup = input.hasAttribute('data-phone-lookup');
        input.setAttribute('pattern', forLookup ? '[0-9]{10}' : '[6-9][0-9]{9}');
        input.setAttribute('maxlength', '10');
        input.setAttribute('inputmode', 'numeric');
        input.setAttribute('title', forLookup
            ? 'Please enter a valid 10-digit mobile number.'
            : 'Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.');

        input.addEventListener('input', () => {
            input.value = input.value.replace(/[^0-9]/g, '').slice(0, 10);
            input.setCustomValidity(
                input.value.length === 0 ? '' : (mobileNumberValidationError(input.value, forLookup) || '')
            );
        });
    });
}

document.addEventListener('DOMContentLoaded', () => {
    setupPasswordToggle();
    setupNameAndPhoneValidation();
});

// ── Scroll-position memory (admin pages) ─────────────────────────────
// Every sidebar link is a normal full-page navigation, which always
// starts the new page scrolled to the top. Remembering each page's last
// scroll position (per pathname, per browser tab) means coming back to
// a page you'd scrolled down on picks up where you left off instead of
// jumping back to the top. Restored at three points because the page's
// content — and therefore its scrollable height — keeps growing as
// async data loads in, so an early restore can silently clamp back to 0.
(function rememberScrollPosition() {
    const key = `fkm_scroll:${location.pathname}`;
    const restore = () => {
        const saved = sessionStorage.getItem(key);
        if (saved) window.scrollTo(0, parseInt(saved, 10) || 0);
    };
    restore();
    window.addEventListener('load', restore);
    setTimeout(restore, 400);

    window.addEventListener('scroll', () => {
        sessionStorage.setItem(key, String(window.scrollY));
    }, { passive: true });
})();

// ── Sidebar: keep the selected menu item in view ──────────────────────
// The nav list itself scrolls independently (.adm-nav has its own
// overflow-y:auto for short windows) and every sidebar click is a full
// page reload — a fresh document that starts that list scrolled to its
// top again, regardless of which link is now active. If the active item
// sits below the fold, that hides the very item you just chose. Instead,
// scroll the nav list itself (not the page) just enough to bring the
// active link back into view.
//
// Every nav link carries the `adm-role-gate` class (display:none) until
// admin-role.js reveals the ones the current role may see, in response to
// the async 'admin-session-ready' event — so running this before that
// event fires would try to scrollIntoView an element that isn't laid out
// yet (a no-op). Listening for the same event, registered after
// admin-role.js's own listener (admin-role.js loads first), guarantees
// the active link's gate class is already gone by the time this runs.
const NAV_SCROLL_KEY = 'fkm_nav_scroll';

function rememberNavScroll() {
    const nav = document.querySelector('.adm-nav');
    if (!nav) return;
    const save = () => {
        try { sessionStorage.setItem(NAV_SCROLL_KEY, String(nav.scrollTop)); } catch (e) { /* storage off */ }
    };
    nav.addEventListener('scroll', save, { passive: true });
    nav.addEventListener('click', save);
}

function restoreNavScroll() {
    const nav = document.querySelector('.adm-nav');
    if (!nav) return;
    let saved = null;
    try { saved = sessionStorage.getItem(NAV_SCROLL_KEY); } catch (e) { /* storage off */ }
    if (saved !== null) nav.scrollTop = parseInt(saved, 10) || 0;

    // Only if the active option is still out of view, centre it in the menu.
    const active = nav.querySelector('.adm-nav-link.active');
    if (!active) return;
    const navBox = nav.getBoundingClientRect();
    const linkBox = active.getBoundingClientRect();
    if (linkBox.top < navBox.top || linkBox.bottom > navBox.bottom) {
        nav.scrollTop += (linkBox.top - navBox.top) - (nav.clientHeight - linkBox.height) / 2;
    }
}

rememberNavScroll();
document.addEventListener('admin-session-ready', restoreNavScroll);


// ── Change Password (every role, their own account) ─────────────────────
// The modal lives in partials/change-password-modal.html, on every page that
// extends base.html; the key button beside Logout opens it.
function openChangePassword() {
    const modalEl = document.getElementById('changePasswordModal');
    if (!modalEl) return;
    const form = document.getElementById('changePasswordForm');
    form.reset();
    const err = document.getElementById('cpError');
    err.hidden = true;
    err.textContent = '';
    bootstrap.Modal.getOrCreateInstance(modalEl).show();
    modalEl.addEventListener('shown.bs.modal', () => document.getElementById('cpCurrent').focus(), { once: true });
}

document.addEventListener('submit', async (event) => {
    if (event.target.id !== 'changePasswordForm') return;
    event.preventDefault();
    const current = document.getElementById('cpCurrent').value;
    const next = document.getElementById('cpNew').value;
    const confirm = document.getElementById('cpConfirm').value;
    const err = document.getElementById('cpError');
    const fail = (message) => { err.textContent = message; err.hidden = false; };

    if (!current) return fail('Please enter your current password.');
    if (next.length < 6) return fail('The new password must be at least 6 characters long.');
    if (next !== confirm) return fail('The new password and its confirmation do not match.');
    if (next === current) return fail('The new password must be different from the current one.');

    const btn = document.getElementById('cpSubmit');
    if (btn.disabled) return;
    btn.disabled = true;
    let result;
    try {
        result = await apiSend('/api/auth/change-password', 'POST', { currentPassword: current, newPassword: next });
    } finally {
        btn.disabled = false;
    }
    if (!result.ok) return fail(result.data.error || 'The password could not be changed. Please try again.');
    bootstrap.Modal.getOrCreateInstance(document.getElementById('changePasswordModal')).hide();
    showToast('Your password has been changed. Please use the new password the next time you sign in.');
});


// ── S. No. on every table ────────────────────────────────────────────────
// The client asked for a serial number as the first column of every list.
// Rather than each page's renderer numbering its own rows (and every one of
// them having to remember to), every .adm-table is watched here: a first
// "S. No." cell is kept on each row and renumbered whenever the page redraws
// or filters its rows. A row that is one cell spanning the table (an empty
// state, a date group header) is widened by one and left unnumbered. A table
// opts out with data-no-sno.
function admNumberTableRows(table) {
    const head = table.tHead && table.tHead.rows[0];
    if (head && !head.querySelector('th.adm-sno')) {
        head.insertAdjacentHTML('afterbegin', '<th class="adm-sno">S. No.</th>');
    }
    let n = 0;
    Array.from(table.tBodies).forEach((tbody) => {
        Array.from(tbody.rows).forEach((tr) => {
            if (tr.cells.length === 1 && tr.cells[0].colSpan > 1) {
                if (!tr.dataset.snoSpan) {
                    tr.cells[0].colSpan += 1;
                    tr.dataset.snoSpan = '1';
                }
                return;
            }
            let cell = tr.cells[0] && tr.cells[0].classList.contains('adm-sno') ? tr.cells[0] : null;
            if (!cell) {
                cell = document.createElement('td');
                cell.className = 'adm-sno';
                cell.dataset.label = 'S. No.';
                tr.insertBefore(cell, tr.firstChild);
            }
            const shown = !tr.hidden && tr.style.display !== 'none';
            const text = shown ? String(++n) : '';
            // Compared first: writing the same text is still a mutation, and
            // the observer below would then never settle.
            if (cell.textContent !== text) cell.textContent = text;
        });
    });
}

function admWatchTableNumbers() {
    document.querySelectorAll('table.adm-table:not([data-no-sno])').forEach((table) => {
        if (table._admSnoWatched) return;
        table._admSnoWatched = true;
        admNumberTableRows(table);
        new MutationObserver(() => admNumberTableRows(table))
            .observe(table, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'hidden'] });
    });
}
document.addEventListener('DOMContentLoaded', admWatchTableNumbers);

// ── Enter moves to the next field ────────────────────────────────────────
// On a registration form, Enter takes reception to the next field instead of
// doing nothing (or submitting half a form). Inside `root`: a text field
// moves on; on a choice button (Male / Female, 30 / 60) Enter picks it and
// moves on. A field that handles Enter itself (the mobile-number search) is
// marked data-enter-own and left alone.
function admFocusableFields(root) {
    return Array.from(root.querySelectorAll(
        'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), select, textarea, .adm-choice-group'
    )).filter((el) => {
        if (el.disabled || el.closest('[hidden]')) return false;
        return el.offsetParent !== null;
    });
}

function admFocusField(el) {
    if (el.classList.contains('adm-choice-group')) {
        const btn = el.querySelector('.adm-choice-btn.active') || el.querySelector('.adm-choice-btn');
        if (btn) btn.focus();
        return;
    }
    el.focus();
    if (typeof el.select === 'function' && el.type !== 'number') {
        try { el.select(); } catch (_) { /* not selectable */ }
    }
}

function enableEnterToNext(root) {
    if (!root || root._admEnterBound) return;
    root._admEnterBound = true;
    root.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
        const target = e.target;
        if (target.tagName === 'TEXTAREA' || target.closest('[data-enter-own]')) return;
        const group = target.closest('.adm-choice-group');
        const current = group || target;
        if (!(group || target.matches('input, select'))) return;
        e.preventDefault();
        if (group && target.classList.contains('adm-choice-btn')) target.click();
        const fields = admFocusableFields(root);
        const next = fields[fields.indexOf(current) + 1];
        if (next) admFocusField(next);
    });
}

// ── Socks sizes ──────────────────────────────────────────────────────────
// Optional, one per pair: what the server accepts (services.billing.SOCKS_SIZES).
const SOCKS_SIZES = [
    { value: '1-3', label: '1–3' },
    { value: '3-7', label: '3–7' },
    { value: '7-13', label: '7–13' },
    { value: 'L', label: 'Ladies (L)' },
    { value: 'G', label: 'Gents (G)' },
];

function socksSizeLabel(value) {
    const size = SOCKS_SIZES.find((s) => s.value === value);
    return size ? size.label : value;
}

// "Size 3–7, L" for a visit that has sizes, '' otherwise.
function socksSizesText(item) {
    const sizes = (item && item.socksSizes) || [];
    return sizes.length ? `Size ${sizes.map(socksSizeLabel).join(', ')}` : '';
}

// One optional size picker per pair, redrawn when the quantity changes; the
// sizes already picked are kept for the pairs that remain.
function renderSocksSizePickers(container, quantity, preset) {
    const kept = preset || Array.from(container.querySelectorAll('select')).map((s) => s.value);
    if (container.querySelectorAll('select').length === quantity && !preset) return;
    container.innerHTML = '';
    container.hidden = quantity <= 0;
    for (let i = 0; i < quantity; i++) {
        const select = document.createElement('select');
        select.className = 'adm-form-control adm-socks-size';
        select.setAttribute('aria-label', `Size of pair ${i + 1}`);
        select.innerHTML = `<option value="">Pair ${i + 1}: size (optional)</option>`
            + SOCKS_SIZES.map((s) => `<option value="${s.value}">${s.label}</option>`).join('');
        select.value = kept[i] || '';
        container.appendChild(select);
    }
}

function socksSizesFrom(container) {
    return Array.from(container.querySelectorAll('select')).map((s) => s.value).filter(Boolean);
}

// The mobile number, with the family's alternate number under it when they
// have one -- reception's second way to reach them.
function phoneCellHtml(item) {
    const main = escapeHtml((item && item.phone) || '—');
    return item && item.altPhone
        ? `${main}<div class="adm-text-secondary adm-alt-phone">Alt: ${escapeHtml(item.altPhone)}</div>`
        : main;
}

// "Socks ×2 · Size 3–7, Ladies (L)" under a kid's name, so whoever hands the
// socks over sees the sizes without opening the receipt. '' without socks.
function socksLineHtml(item) {
    const qty = (item && item.socksQuantity) || 0;
    if (!qty) return '';
    const sizes = socksSizesText(item);
    return `<div class="adm-socks-line"><i class="bi bi-bag"></i> Socks ×${escapeHtml(qty)}${sizes ? ` · ${escapeHtml(sizes)}` : ''}</div>`;
}

// ── Extra gift / auto check-out labels ───────────────────────────────────
function extraGiftText(item) {
    if (!item || !item.extraGiftName) return '';
    return `${item.extraGiftName} (${formatRupees(item.extraGiftPrice || 0)})`;
}

function autoCheckoutBadgeHtml(item) {
    return item && item.autoCheckedOut
        ? ' <span class="adm-status-pill adm-pill-sm adm-pill-auto" title="Checked out automatically after the play time and grace period ended.">Auto</span>'
        : '';
}

// ── Tablet check-in requests: the badge on the sidebar link ──────────────
// Polled while any reception page is open, so a parent who just pressed
// Submit on the tablet shows up without anyone refreshing.
async function refreshCheckinRequestBadge() {
    const badge = document.getElementById('admRequestsBadge');
    if (!badge || !['super_admin', 'manager', 'staff'].includes(getAdminRole())) return;
    const data = await apiGet('/api/checkin-requests/count');
    const pending = data && typeof data.pending === 'number' ? data.pending : 0;
    badge.textContent = pending > 99 ? '99+' : String(pending);
    badge.hidden = pending === 0;
    document.dispatchEvent(new CustomEvent('checkin-requests-count', { detail: pending }));
}

document.addEventListener('admin-session-ready', () => {
    if (window._admRequestsPolling) return;
    window._admRequestsPolling = true;
    startPolling(refreshCheckinRequestBadge, 20000);
});

// ── Birthday enquiries: the counts on the sidebar link ───────────────────
// Quiet on purpose: a failed poll must never redirect, sign out or show a
// toast on someone else's page — it just leaves the badges as they were.
// Hence a raw fetch rather than apiGet/fmGet, which send an Admin to the
// branch picker on a 400 and show a toast on a timeout. The Overview card
// listens for 'enquiries-summary' instead of asking the server itself, and
// the inbox page (which polls the same summary) sets the badges through
// applyEnquiryBadges and keeps this poll from starting.
function applyEnquiryBadges(data) {
    const badge = data && data.badge;
    if (!badge || typeof badge !== 'object') return;
    const count = (value) => {
        const n = Number(value);
        return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
    };
    const show = (id, n, label) => {
        const el = document.getElementById(id);
        if (!el) return false;
        el.textContent = n > 99 ? '99+' : String(n);
        el.setAttribute('aria-label', `${n} ${label}`);
        el.hidden = n === 0;
        return n > 0;
    };
    // New enquiries are the Admin's queue: a Branch Manager is only ever
    // handed assigned ones.
    const newShown = show('admEnquiriesNewBadge', getAdminRole() === 'super_admin' ? count(badge.new) : 0, 'new');
    show('admEnquiriesReplyBadge', count(badge.replyNotSent), 'reply not sent');
    // Next to the New badge it keeps a small gap; on its own it goes to the
    // right-hand edge like every other sidebar badge.
    const reply = document.getElementById('admEnquiriesReplyBadge');
    if (reply) reply.style.marginLeft = newShown ? '4px' : 'auto';
}

async function refreshEnquiryBadge() {
    if (!document.getElementById('admEnquiriesLink')) return;
    if (!['super_admin', 'manager'].includes(getAdminRole())) return;
    const { signal, clear } = withTimeout();
    let data = null;
    try {
        const res = await fetch('/api/enquiries/summary', { headers: adminAuthHeaders(), signal });
        if (!res.ok) return;
        data = await res.json();
    } catch (e) {
        return;   // offline, timed out or not JSON: keep what is on screen
    } finally {
        clear();
    }
    if (!data || typeof data !== 'object') return;
    applyEnquiryBadges(data);
    window.__ENQ_SUMMARY = data;
    try {
        document.dispatchEvent(new CustomEvent('enquiries-summary', { detail: data }));
    } catch (e) { /* a listener's problem, not this poll's */ }
}

document.addEventListener('admin-session-ready', () => {
    if (window._admEnquiriesPolling) return;
    if (!document.getElementById('admEnquiriesLink')) return;   // module off, or a page without the sidebar
    if (!['super_admin', 'manager'].includes(getAdminRole())) return;
    window._admEnquiriesPolling = true;
    startPolling(refreshEnquiryBadge, 30000);
});

// ── Meta AI Ads: leads nobody has replied to yet, on the sidebar link ────
// The Admin counts every lead; a Centre Manager only their centre's -- so a
// lead the Admin sends to a centre shows up here for its manager.
async function refreshLeadsBadge() {
    const badge = document.getElementById('admLeadsBadge');
    if (!badge || !['super_admin', 'manager'].includes(getAdminRole())) return;
    const data = await apiGet('/api/leads/count');
    const waiting = data && typeof data.notReplied === 'number' ? data.notReplied : 0;
    badge.textContent = waiting > 99 ? '99+' : String(waiting);
    badge.hidden = waiting === 0;
    badge.title = `${waiting} lead${waiting === 1 ? '' : 's'} not replied to yet`;
}

document.addEventListener('admin-session-ready', () => {
    if (window._admLeadsPolling) return;
    window._admLeadsPolling = true;
    startPolling(refreshLeadsBadge, 60000);
});
