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
    closed: ['Left for the day', 'fm-tag-muted'],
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

// ── Waiver links ─────────────────────────────────────────────────────────
// A pre-filled waiver link (/waiver?r=…) copied for the parent: sent on
// WhatsApp or SMS by hand, it opens the waiver already filled in.
async function fmCopyWaiverLink(url) {
    const full = new URL(url, window.location.origin).href;
    try {
        await navigator.clipboard.writeText(full);
        showToast('Waiver link copied ✓ — paste it to the parent');
    } catch (e) {
        window.prompt('Copy this waiver link for the parent:', full);
    }
}

// The waiver box of the ticket counter, for any screen with a family:
// which kids a signed waiver covers and, for the rest, a QR / Sign at
// counter / Copy link that opens the waiver filled in with the family, the
// kids and the emergency contact from their last waiver.
//   box = fmWaiverBox(container, () => ({ phone, parentName, email, kids: [{childId, name}] }))
//   box.refresh()   -- after the family or kids change
function fmWaiverBox(container, getFamily) {
    let seq = 0;
    let link = { key: null, url: null };
    const norm = (s) => String(s || '').trim().replace(/\s+/g, ' ').toLowerCase();

    async function linkFor(body) {
        const key = JSON.stringify(body);
        if (link.key === key && link.url) return link.url;
        const res = await fmSend('/api/waivers/requests', 'POST', body);
        link = { key, url: res.url };
        return res.url;
    }

    async function refresh() {
        const fam = getFamily() || {};
        const kids = (fam.kids || []).filter((k) => k && k.name);
        const mine = ++seq;
        if (!fam.phone || !kids.length) { container.hidden = true; container.innerHTML = ''; return; }
        container.hidden = false;
        let w;
        try { w = await fmGet(`/api/waivers/status?phone=${encodeURIComponent(fam.phone)}`); } catch (e) { return; }
        if (mine !== seq) return;
        if (!w.required) {
            container.className = 'tc-waiver';
            container.innerHTML = '<i class="bi bi-shield tc-waiver-icon"></i><div class="tc-waiver-text">Waivers are not required at this branch.</div>';
            return;
        }
        const ids = new Set(w.coveredChildIds || []), names = new Set(w.coveredNames || []);
        const covered = (k) => (k.childId && ids.has(k.childId)) || names.has(norm(k.name));
        const missing = kids.filter((k) => !covered(k));
        const tags = `<div style="margin-top:4px;display:flex;gap:6px;flex-wrap:wrap">${kids.map((k) => covered(k)
            ? `<span class="fm-tag fm-tag-green"><i class="bi bi-check-lg"></i> ${escapeHtml(k.name)}</span>`
            : `<span class="fm-tag fm-tag-red"><i class="bi bi-x-lg"></i> ${escapeHtml(k.name)} not on waiver</span>`).join('')}</div>`;
        if (!missing.length) {
            container.className = 'tc-waiver is-ok';
            container.innerHTML = `<i class="bi bi-shield-fill-check tc-waiver-icon" style="color:var(--adm-green)"></i>
                <div class="tc-waiver-text"><strong>Waiver signed for every kid</strong>${tags}</div>`;
            return;
        }
        container.className = 'tc-waiver is-missing';
        container.innerHTML = `<div class="tc-waiver-qr" data-role="qr" style="display:grid;place-items:center;font-size:.8rem" aria-live="polite">Preparing QR…</div>
            <div class="tc-waiver-text"><strong>${w.valid ? 'Add kids to the waiver' : 'Waiver needed for the gate'}</strong>${tags}
              <div style="font-size:.9rem;margin-top:4px">The parent scans this QR (or opens the copied link) and signs. It opens the waiver already filled in with this family, the kids marked ✗ and their last emergency contact.</div>
              <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
                <button type="button" class="adm-btn adm-btn-secondary adm-btn-sm" data-role="sign" disabled><i class="bi bi-pen"></i> Sign at counter</button>
                <button type="button" class="adm-btn adm-btn-secondary adm-btn-sm" data-role="copy" disabled><i class="bi bi-link-45deg"></i> Copy link</button>
                <button type="button" class="adm-btn adm-btn-secondary adm-btn-sm" data-role="recheck"><i class="bi bi-arrow-repeat"></i> Check again</button>
              </div><div class="fm-error" data-role="error"></div></div>`;
        const el = (role) => container.querySelector(`[data-role="${role}"]`);
        el('recheck').onclick = refresh;
        try {
            const url = await linkFor({
                phone: fam.phone, parentName: fam.parentName || '', email: fam.email || '',
                kids: missing.map((k) => (k.childId ? { childId: k.childId, name: k.name } : { name: k.name })),
            });
            if (mine !== seq) return;
            el('qr').outerHTML = `<img class="tc-waiver-qr" data-role="qr" src="/qr.svg?s=200&path=${encodeURIComponent(url)}" alt="QR code for the parent to open the waiver on their phone">`;
            el('sign').disabled = false;
            el('sign').onclick = () => window.open(url + '&channel=counter', '_blank', 'noopener');
            el('copy').disabled = false;
            el('copy').onclick = () => fmCopyWaiverLink(url);
        } catch (err) {
            if (mine !== seq) return;
            el('qr').textContent = 'No QR';
            el('error').textContent = err.message;
        }
    }

    return { refresh };
}

// ── UPI QR for the exact amount (the branch's HDFC merchant UPI ID) ──────
// Fills ``el`` with the QR the customer scans; the counter then confirms.
let fmUpiSeq = 0;
async function fmUpiQrInto(el, amount, note) {
    const mine = ++fmUpiSeq;
    el.innerHTML = '<div class="fm-page-sub">Preparing the UPI QR…</div>';
    try {
        const q = await fmGet(`/api/payments/upi-qr?amount=${encodeURIComponent(amount)}&note=${encodeURIComponent(note || '')}`);
        if (mine !== fmUpiSeq) return;
        if (!q.configured) { el.innerHTML = `<div class="fm-page-sub"><i class="bi bi-info-circle"></i> ${escapeHtml(q.message)}</div>`; return; }
        el.innerHTML = `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap">
            <div style="width:160px;height:160px;background:#fff;padding:6px;border-radius:8px;border:1px solid var(--adm-border)" aria-label="UPI QR code for ${escapeHtml(fmMoney(q.amount))}">${q.svg}</div>
            <div style="font-size:.9rem"><strong>Scan to pay ${escapeHtml(fmMoney(q.amount, { decimals: q.amount % 1 ? 2 : 0 }))}</strong>
              <div class="fm-page-sub">To ${escapeHtml(q.vpa)}. Please confirm once the payment shows as received.</div></div></div>`;
        const svg = el.querySelector('svg');
        if (svg) { svg.setAttribute('width', '100%'); svg.setAttribute('height', '100%'); }
    } catch (e) {
        if (mine === fmUpiSeq) el.innerHTML = `<div class="fm-error">${escapeHtml(e.message)}</div>`;
    }
}
