// Funkey Monkey — small helpers shared by the new console screens.
// Loaded after admin.js on every admin page; relies on its apiGet/apiSend,
// escapeHtml and showToast.

const FM_IST = 'Asia/Kolkata';

function fmMoney(value, { decimals } = {}) {
    const n = Number(value || 0);
    const d = decimals != null ? decimals : (Number.isInteger(n) ? 0 : 2);
    const text = Math.abs(n).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
    // A refund reads "−₹499" (minus sign before the rupee), never "₹-499".
    // Checked on the rounded text so -0.001 shows as ₹0, not −₹0.
    return (n < 0 && /[1-9]/.test(text) ? '−₹' : '₹') + text;
}

function fmDate(iso, opts) {
    if (!iso) return '—';
    const d = /^\d{4}-\d{2}-\d{2}$/.test(iso) ? new Date(iso + 'T00:00:00+05:30') : parseUTCDate(iso);
    return d.toLocaleDateString('en-IN', Object.assign({ day: '2-digit', month: 'short', year: 'numeric', timeZone: FM_IST }, opts || {}));
}

function fmTime(iso) {
    if (!iso) return '—';
    return parseUTCDate(iso).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', timeZone: FM_IST });
}

function fmDateTime(iso) {
    if (!iso) return '—';
    return `${fmDate(iso)}, ${fmTime(iso)}`;
}

function fmTodayIso() {
    // The IST calendar date, as YYYY-MM-DD.
    const parts = new Intl.DateTimeFormat('en-CA', { timeZone: FM_IST, year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    return parts;
}

function fmMinutes(mins) {
    mins = Math.round(Number(mins || 0));
    if (mins >= 600) return 'Full day';
    const h = Math.floor(mins / 60), m = mins % 60;
    if (!h) return `${m} min`;
    return m ? `${h} hr ${m} min` : `${h} hr${h > 1 ? 's' : ''}`;
}

const FM_STATUS_TAGS = {
    // tickets
    not_entered: ['Not entered', 'fm-tag-blue'], active: ['Active', 'fm-tag-green'],
    exited: ['Exited', 'fm-tag-muted'], expired: ['Expired', 'fm-tag-red'], void: ['Void', 'fm-tag-muted'],
    // parties
    pending: ['Pending payment', 'fm-tag-yellow'], partially_paid: ['Partially paid', 'fm-tag-violet'],
    confirmed: ['Confirmed', 'fm-tag-green'], completed: ['Completed', 'fm-tag-blue'],
    cancelled: ['Cancelled', 'fm-tag-red'], refunded: ['Refunded', 'fm-tag-muted'],
    // POS
    paid: ['Paid', 'fm-tag-green'], tab: ['On tab', 'fm-tag-yellow'], written_off: ['Written off', 'fm-tag-red'],
    partially_refunded: ['Partially refunded', 'fm-tag-violet'],
    // payments / messages
    success: ['Success', 'fm-tag-green'], failed: ['Failed', 'fm-tag-red'],
    simulated: ['Simulated', 'fm-tag-yellow'], sent: ['Sent', 'fm-tag-green'],
};

function fmTag(status) {
    const [label, cls] = FM_STATUS_TAGS[status] || [String(status || '—').replace(/_/g, ' '), 'fm-tag-muted'];
    return `<span class="fm-tag ${cls}">${escapeHtml(label)}</span>`;
}

const FM_METHOD_LABELS = { cash: 'Cash', upi: 'UPI', card: 'Card', online: 'Online', split: 'Cash + UPI', tab: 'On tab' };
function fmMethod(m) { return FM_METHOD_LABELS[m] || (m ? String(m).toUpperCase() : '—'); }

// apiSend that resolves to data or throws an Error carrying the server's message.
async function fmSend(url, method, body) {
    const res = await apiSend(url, method, body);
    if (!res.ok) {
        const err = new Error((res.data && res.data.error) || 'Something went wrong. Please try again.');
        err.status = res.status;
        err.data = res.data;
        throw err;
    }
    return res.data;
}

// GET that throws instead of returning null, for screens that show the error.
async function fmGet(url) {
    const res = await fetch(url, { headers: adminAuthHeaders() });
    if (res.status === 401) { handleUnauthorized(); throw new Error('Your session could not be verified. Please sign in again.'); }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        if (res.status === 400) handleMissingFirm(400, data);
        const err = new Error(data.error || 'The information could not be loaded. Please try again.');
        err.status = res.status;
        throw err;
    }
    return data;
}

function fmOpenModal(id) { const el = document.getElementById(id); if (el) el.style.display = 'flex'; }
function fmCloseModal(id) { const el = document.getElementById(id); if (el) el.style.display = 'none'; }

// Opens an authenticated PDF/HTML endpoint in a new tab (same pattern as
// admin.js's receipt helpers: open the tab synchronously, fill it later).
async function fmOpenAuthed(path) {
    const w = window.open('', '_blank');
    try {
        const res = await fetch(path, { headers: adminAuthHeaders() });
        if (!res.ok) throw new Error('status ' + res.status);
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        if (w) w.location.href = url; else window.location.href = url;
    } catch (e) {
        if (w) w.close();
        showToast('The document could not be opened. Please try again.');
    }
}
