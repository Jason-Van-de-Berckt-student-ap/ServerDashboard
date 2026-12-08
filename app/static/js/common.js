// Gedeelde helpers voor alle pagina's. Geen inline scripts/handlers: alles via
// data-action attributen, zodat een strikte Content-Security-Policy mogelijk is.
'use strict';

// HTML escapen zodat namen uit Docker/processen/Trivy nooit als HTML worden uitgevoerd
function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
}

// Alleen http(s)-links toestaan
function safeUrl(u) {
    return /^https?:\/\//i.test(u || '') ? u : '#';
}

function formatBytes(bytes, decimals = 1) {
    if (!+bytes) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    const i = Math.min(Math.floor(Math.log(Math.abs(bytes)) / Math.log(k)), sizes.length - 1);
    return `${parseFloat((bytes / Math.pow(k, i)).toFixed(decimals))} ${sizes[Math.max(i, 0)]}`;
}

function formatSpeed(bytesPerSec) {
    return formatBytes(bytesPerSec) + '/s';
}

function formatDate(value) {
    if (!value) return '-';
    const d = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
    return d.toLocaleString('nl-BE', { dateStyle: 'short', timeStyle: 'short' });
}

function formatAgo(seconds) {
    if (seconds == null) return '-';
    if (seconds < 90) return `${Math.round(seconds)} s geleden`;
    if (seconds < 5400) return `${Math.round(seconds / 60)} min geleden`;
    if (seconds < 172800) return `${Math.round(seconds / 3600)} uur geleden`;
    return `${Math.round(seconds / 86400)} dagen geleden`;
}

// Breedtes van balken zetten na innerHTML (style-attributen in HTML zijn door de CSP verboden)
function applyWidths(root) {
    root.querySelectorAll('[data-width]').forEach(el => {
        el.style.width = Math.max(0, Math.min(100, Number(el.dataset.width) || 0)) + '%';
    });
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

async function api(url, { method = 'GET', body } = {}) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    if (res.status === 401) {
        toast('Sessie verlopen, je wordt opnieuw aangemeld…', 'error');
        setTimeout(() => window.location.reload(), 1500);
        throw new Error('Niet ingelogd');
    }
    let data = {};
    try { data = await res.json(); } catch (e) { /* geen JSON */ }
    if (!res.ok && data.status !== 'error') data = { status: 'error', message: `HTTP ${res.status}` };
    return { ok: res.ok, code: res.status, data };
}

// ---------------------------------------------------------------------------
// Toasts (i.p.v. alert())
// ---------------------------------------------------------------------------

function toast(message, type = 'info') {
    const box = document.getElementById('toasts');
    if (!box) return;
    const colors = {
        info: 'bg-gray-700 border-gray-500',
        success: 'bg-green-900 border-green-500',
        error: 'bg-red-900 border-red-500',
        warning: 'bg-yellow-900 border-yellow-500',
    };
    const icons = { info: 'ℹ', success: '✓', error: '✕', warning: '!' };
    const el = document.createElement('div');
    el.className = `toast flex items-start gap-2 text-sm text-white border-l-4 rounded-lg shadow-lg px-4 py-3 ${colors[type] || colors.info}`;
    el.setAttribute('role', type === 'error' ? 'alert' : 'status');
    const icon = document.createElement('span');
    icon.className = 'font-bold';
    icon.textContent = icons[type] || icons.info;
    const text = document.createElement('span');
    text.textContent = message;
    el.append(icon, text);
    box.appendChild(el);
    setTimeout(() => { el.classList.add('opacity-0'); setTimeout(() => el.remove(), 400); }, type === 'error' ? 8000 : 4000);
}

// ---------------------------------------------------------------------------
// Modal (native <dialog>)
// ---------------------------------------------------------------------------

/**
 * Opent de modal. `body` is een HTML-string (zelf escapen!) of een Node.
 * `actions`: [{label, value, style: 'primary'|'danger'|'secondary'}]
 * Geeft een Promise terug met de value van de gekozen knop (of null bij sluiten).
 */
function openModal({ title, body, actions = [{ label: 'Sluiten', value: null }], wide = false, onOpen }) {
    const dialog = document.getElementById('modal');
    dialog.classList.toggle('modal-wide', wide);
    dialog.querySelector('[data-modal-title]').textContent = title;
    const bodyEl = dialog.querySelector('[data-modal-body]');
    bodyEl.replaceChildren();
    if (typeof body === 'string') bodyEl.innerHTML = body; else if (body) bodyEl.appendChild(body);

    const footer = dialog.querySelector('[data-modal-actions]');
    footer.replaceChildren();
    const styles = {
        primary: 'bg-blue-600 hover:bg-blue-500 text-white',
        danger: 'bg-red-600 hover:bg-red-500 text-white',
        secondary: 'bg-gray-700 hover:bg-gray-600 text-gray-200',
    };

    return new Promise(resolve => {
        let result = null;
        actions.forEach(a => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = `px-4 py-2 rounded-lg text-sm font-semibold transition ${styles[a.style || 'secondary']}`;
            btn.textContent = a.label;
            btn.addEventListener('click', () => { result = a.value; dialog.close(); });
            footer.appendChild(btn);
        });
        dialog.addEventListener('close', () => {
            if (dialog._onClose) dialog._onClose();
            dialog._onClose = null;
            resolve(result);
        }, { once: true });
        dialog.showModal();
        if (onOpen) onOpen(bodyEl, dialog);
    });
}

async function confirmModal(title, message, confirmLabel = 'Bevestigen', style = 'danger') {
    const value = await openModal({
        title,
        body: `<p class="text-gray-300">${esc(message)}</p>`,
        actions: [{ label: 'Annuleren', value: false }, { label: confirmLabel, value: true, style }],
    });
    return value === true;
}

// ---------------------------------------------------------------------------
// Polling die pauzeert als het tabblad niet zichtbaar is
// ---------------------------------------------------------------------------

const pollers = [];

function poll(fn, intervalMs) {
    const p = { fn, intervalMs, timer: null, last: 0 };
    const run = async () => {
        clearTimeout(p.timer);
        if (document.hidden) return;
        p.last = Date.now();
        try { await fn(); } catch (e) { console.error(e); }
        p.timer = setTimeout(run, intervalMs);
    };
    p.run = run;
    pollers.push(p);
    run();
    return p;
}

document.addEventListener('visibilitychange', () => {
    pollers.forEach(p => {
        if (document.hidden) clearTimeout(p.timer);
        else if (Date.now() - p.last > p.intervalMs) p.run();
        else p.timer = setTimeout(p.run, p.intervalMs - (Date.now() - p.last));
    });
});

// ---------------------------------------------------------------------------
// Event-delegatie: <button data-action="naam" data-...>
// ---------------------------------------------------------------------------

const actions = {};

function onAction(name, handler) { actions[name] = handler; }

document.addEventListener('click', e => {
    const el = e.target.closest('[data-action]');
    if (!el || !actions[el.dataset.action]) return;
    e.preventDefault();
    actions[el.dataset.action](el, e);
});

document.addEventListener('change', e => {
    const el = e.target.closest('[data-change]');
    if (el && actions[el.dataset.change]) actions[el.dataset.change](el, e);
});

// Knop tijdelijk uitschakelen tijdens een actie
async function busy(btn, fn) {
    if (btn) { btn.disabled = true; btn.classList.add('opacity-50', 'cursor-not-allowed'); }
    try { return await fn(); }
    finally { if (btn) { btn.disabled = false; btn.classList.remove('opacity-50', 'cursor-not-allowed'); } }
}

// ---------------------------------------------------------------------------
// Header: hoststatus-banners en herstart/afsluiten
// ---------------------------------------------------------------------------

let hostStatus = null;

async function refreshHostStatus() {
    const { ok, data } = await api('/api/host/status');
    if (!ok) return;
    hostStatus = data;
    const banners = document.getElementById('banners');
    let html = '';

    if (data.scheduled) {
        const mode = data.scheduled.mode === 'reboot' ? 'herstart' : 'afgesloten';
        const at = new Date(data.scheduled.at * 1000);
        html += `
        <div class="flex flex-wrap items-center justify-between gap-3 bg-red-900/40 border border-red-500 rounded-xl px-4 py-3">
            <span class="font-bold text-red-200">⚠ De server wordt ${mode} om ${esc(at.toLocaleTimeString('nl-BE'))}.</span>
            <button data-action="server-cancel" class="bg-gray-200 text-gray-900 hover:bg-white px-3 py-1 rounded-lg text-sm font-bold">Annuleren</button>
        </div>`;
    }
    if (data.reboot_required && data.reboot_required.required) {
        const pkgs = data.reboot_required.packages || [];
        html += `
        <div class="bg-yellow-900/30 border border-yellow-600 rounded-xl px-4 py-3 text-sm text-yellow-200">
            <span class="font-bold">↻ Herstart nodig</span> om updates te activeren${pkgs.length ? `: <span class="font-mono text-yellow-300">${pkgs.map(esc).join(', ')}</span>` : '.'}
        </div>`;
    }
    if (data.alerts && data.alerts.length) {
        html += `
        <div class="bg-orange-900/30 border border-orange-600 rounded-xl px-4 py-3 text-sm text-orange-200">
            <span class="font-bold">! Actieve waarschuwingen:</span> <span class="font-mono">${data.alerts.map(esc).join(', ')}</span>
        </div>`;
    }
    banners.innerHTML = html;
    banners.classList.toggle('hidden', !html);
}

async function serverAction(action) {
    if (!hostStatus) await refreshHostStatus();
    const name = hostStatus ? hostStatus.hostname : '';
    const word = action === 'reboot' ? 'herstarten' : 'uitschakelen';

    const body = document.createElement('div');
    body.innerHTML = `
        <p class="text-gray-300 mb-3">De server wordt over <strong>1 minuut</strong> ${action === 'reboot' ? 'herstart' : 'uitgeschakeld'}. In die minuut kun je het nog annuleren.</p>
        ${action === 'shutdown' ? '<p class="text-red-300 mb-3 text-sm">Let op: na afsluiten moet je de server fysiek (of via WoL) weer aanzetten.</p>' : ''}
        <label class="block text-sm text-gray-400 mb-1">Typ <code class="text-white bg-gray-700 px-1 rounded">${esc(name)}</code> om te bevestigen:</label>
        <input type="text" autocomplete="off" spellcheck="false" class="w-full bg-gray-900 border border-gray-600 rounded-lg px-3 py-2 text-white font-mono focus:outline-none focus:border-red-500">`;
    const input = body.querySelector('input');

    const choice = await openModal({
        title: `Server ${word}?`,
        body,
        actions: [{ label: 'Annuleren', value: false }, { label: `Ja, ${word}`, value: true, style: 'danger' }],
        onOpen: () => input.focus(),
    });
    if (!choice) return;

    const { ok, data } = await api(`/api/action/${action}`, { method: 'POST', body: { confirm: input.value } });
    toast(data.message, ok ? 'warning' : 'error');
    refreshHostStatus();
}

onAction('server-reboot', () => serverAction('reboot'));
onAction('server-shutdown', () => serverAction('shutdown'));
onAction('server-cancel', async btn => {
    await busy(btn, async () => {
        const { ok, data } = await api('/api/action/cancel', { method: 'POST' });
        toast(data.message, ok ? 'success' : 'error');
        refreshHostStatus();
    });
});

document.addEventListener('DOMContentLoaded', () => {
    if (document.getElementById('banners')) poll(refreshHostStatus, 15000);
});

// ---------------------------------------------------------------------------
// PWA: service worker registreren (toont een offline-pagina als de server weg is)
// ---------------------------------------------------------------------------
if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
        navigator.serviceWorker.register('/sw.js').catch(e => console.warn('Service worker niet geregistreerd', e));
    });
}
