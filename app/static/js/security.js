'use strict';

const SEV_ORDER = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW'];
const SEV_COLOR = { CRITICAL: 'text-red-400', HIGH: 'text-orange-300', MEDIUM: 'text-yellow-300', LOW: 'text-blue-300' };

let scanPollTimer = null;

function setScanUi(running, progress) {
    document.querySelectorAll('.scan-btn').forEach(btn => {
        btn.disabled = running;
        btn.classList.toggle('opacity-50', running);
        btn.classList.toggle('cursor-not-allowed', running);
    });
    document.getElementById('scanStatus').classList.toggle('hidden', !running);
    document.getElementById('scanProgress').textContent = running && progress ? `Nu: ${progress}` : '';
}

function renderSummary(data) {
    const last = data.last;
    const info = document.getElementById('scanInfo');
    const schedule = data.schedule && data.schedule !== 'off' ? `Dagelijkse scan om ${data.schedule}.` : 'Geen geplande scan.';
    info.textContent = last ? `Laatste scan: ${formatDate(last.finished)} (${last.trigger === 'schedule' ? 'gepland' : 'handmatig'}). ${schedule}` : `Nog geen scan uitgevoerd. ${schedule}`;

    const el = document.getElementById('scanSummary');
    if (!last) { el.innerHTML = ''; return; }
    const c = last.counts || {};
    const d = data.diff;
    el.innerHTML = `
        <div class="flex flex-wrap gap-3">
            <div class="bg-red-900/30 border border-red-700 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-red-300">${c.CRITICAL || 0}</div><div class="text-xs text-gray-400">critical</div></div>
            <div class="bg-orange-900/20 border border-orange-700 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-orange-300">${c.HIGH || 0}</div><div class="text-xs text-gray-400">high</div></div>
            ${d ? `
            <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold">+${d.new}</div><div class="text-xs text-gray-400">nieuw</div></div>
            <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-green-300">−${d.fixed}</div><div class="text-xs text-gray-400">opgelost</div></div>
            <div class="self-center text-xs text-gray-500">t.o.v. scan van ${esc(formatDate(d.previous))}</div>` : ''}
        </div>
        ${d && d.fixed_list.length ? `<details class="mt-3 text-xs"><summary class="cursor-pointer text-green-300">Opgeloste CVE's tonen</summary>
            <div class="mt-2 font-mono text-gray-400 break-words">${d.fixed_list.map(v => `${esc(v.pkg)}: ${esc(v.id)}`).join(' · ')}</div></details>` : ''}`;
}

function renderResults(vulns) {
    const resultsDiv = document.getElementById('scanResults');
    resultsDiv.classList.remove('hidden');
    if (!vulns.length) {
        document.getElementById('scanCount').textContent = '';
        resultsDiv.innerHTML = '<div class="text-green-400 font-bold p-4 text-center border border-green-500 rounded bg-green-900/20">✓ Geen HIGH/CRITICAL kwetsbaarheden gevonden</div>';
        return;
    }

    // Groeperen per pakket, sorteren op ernst en daarna naam
    const groups = {};
    vulns.forEach(v => { (groups[v.pkg] = groups[v.pkg] || []).push(v); });
    const weight = list => Math.min(...list.map(v => { const i = SEV_ORDER.indexOf(v.severity); return i < 0 ? 9 : i; }));
    const pkgs = Object.keys(groups).sort((a, b) => weight(groups[a]) - weight(groups[b]) || a.localeCompare(b));

    // Zelfde opmaak als de Docker-containerlijst: één kaartje per pakket
    const SEV_BADGE = { CRITICAL: 'bg-red-900/60 text-red-200 border-red-700', HIGH: 'bg-orange-900/50 text-orange-200 border-orange-700',
                        MEDIUM: 'bg-yellow-900/50 text-yellow-200 border-yellow-700', LOW: 'bg-blue-900/50 text-blue-200 border-blue-700' };
    resultsDiv.innerHTML = pkgs.map(pkg => {
        const list = groups[pkg];
        const severities = SEV_ORDER.filter(s => list.some(v => v.severity === s));
        const versions = [...new Set(list.map(v => v.installed).filter(Boolean))].join(', ');
        const fixed = [...new Set(list.map(v => v.fixed).filter(Boolean))];
        const anyNew = list.some(v => v.new);
        const worst = severities[0];
        return `
        <div class="bg-gray-700/30 p-3 rounded-lg hover:bg-gray-700 transition">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-3 min-w-0 flex-1">
                    <span class="w-2 h-2 rounded-full shrink-0 ${worst === 'CRITICAL' ? 'bg-red-500' : 'bg-orange-400'}" title="${esc(worst)}"></span>
                    <div class="min-w-0">
                        <div class="font-bold text-white text-sm font-mono truncate">${esc(pkg)}${anyNew ? ' <span class="text-xs bg-red-600 text-white px-1.5 py-0.5 rounded font-sans">NIEUW</span>' : ''}</div>
                        <div class="text-xs text-gray-500 truncate">${versions ? esc(versions) : 'versie onbekend'} · ${fixed.length ? `<span class="text-green-300">fix: ${esc(fixed.join(', '))}</span>` : 'nog geen fix'}</div>
                    </div>
                </div>
                <div class="flex gap-1">${severities.map(sev =>
                    `<span class="text-xs px-2 py-0.5 rounded border whitespace-nowrap ${SEV_BADGE[sev] || ''}">${list.filter(v => v.severity === sev).length} ${esc(sev)}</span>`).join('')}</div>
            </div>
            <div class="mt-2 pl-5 text-xs font-mono leading-relaxed break-all">${severities.map(sev =>
                `<div><span class="font-bold ${SEV_COLOR[sev] || ''}">${esc(sev)}:</span> ${list.filter(v => v.severity === sev).map(v =>
                    `<a href="${esc(safeUrl(v.url))}" target="_blank" rel="noopener noreferrer" title="${esc(v.title)}" class="${v.new ? 'text-red-300 font-bold' : 'text-gray-400'} hover:text-white hover:underline">${esc(v.id)}</a>`
                ).join(', ')}</div>`).join('')}</div>
        </div>`;
    }).join('');
    document.getElementById('scanCount').textContent = `${vulns.length} kwetsbaarheden in ${pkgs.length} pakketten · scroll in de lijst voor meer.`;
}

function renderHistory(history) {
    const el = document.getElementById('scanHistory');
    if (!history.length) { el.innerHTML = '<div class="text-gray-500">Nog geen scans.</div>'; return; }
    el.innerHTML = `<table class="w-full text-xs font-mono">
        <thead><tr class="text-gray-500 text-left border-b border-gray-700"><th class="py-1 pr-4">Datum</th><th class="py-1 pr-4">Type</th><th class="py-1 pr-4 text-right">Critical</th><th class="py-1 pr-4 text-right">High</th><th class="py-1 text-right">Totaal</th></tr></thead>
        <tbody class="text-gray-300">${history.map(h => `
            <tr class="border-b border-gray-700/40">
                <td class="py-1 pr-4">${esc(formatDate(h.finished))}</td>
                <td class="py-1 pr-4">${h.trigger === 'schedule' ? 'gepland' : 'handmatig'}</td>
                <td class="py-1 pr-4 text-right">${h.counts.CRITICAL || 0}</td>
                <td class="py-1 pr-4 text-right">${h.counts.HIGH || 0}</td>
                <td class="py-1 text-right">${h.total}</td>
            </tr>`).join('')}</tbody></table>`;
}

async function refreshScanStatus() {
    clearTimeout(scanPollTimer);
    try {
        const { ok, data } = await api('/api/scan');
        if (!ok) return;
        renderSummary(data);
        renderHistory(data.history || []);

        if (data.state === 'running') {
            setScanUi(true, data.progress);
            scanPollTimer = setTimeout(refreshScanStatus, 5000);
            return;
        }
        setScanUi(false);
        loadImages();
        if (data.state === 'error') toast(`Scan mislukt: ${data.message}`, 'error');
        if (data.last) renderResults(data.last.vulns || []);
    } catch (e) {
        // Netwerkfout (bv. proxy even weg): later opnieuw proberen
        scanPollTimer = setTimeout(refreshScanStatus, 10000);
    }
}

onAction('scan-start', async btn => {
    setScanUi(true);
    const { ok, code, data } = await api('/api/scan', { method: 'POST', body: { kind: btn.dataset.kind } });
    if (!ok && code !== 409) {
        setScanUi(false);
        toast(`Scan starten mislukt: ${data.message}`, 'error');
        return;
    }
    refreshScanStatus();
});

// ---------------------------------------------------------------------------
// Audit-log
// ---------------------------------------------------------------------------

let auditRows = [];

function renderAudit() {
    const q = document.getElementById('audit-filter').value.trim().toLowerCase();
    const rows = auditRows.filter(r => !q || Object.values(r).join(' ').toLowerCase().includes(q));
    const resultCls = r => r === 'ok' || r === 'gestart' || r === 'gepland' || r === 'verstuurd' ? 'text-green-300'
        : r === 'geweigerd' || r === 'fout' ? 'text-red-300' : 'text-gray-300';
    document.getElementById('audit').innerHTML = rows.length ? `<table class="w-full text-xs">
        <thead><tr class="text-gray-500 text-left border-b border-gray-700 sticky top-0 bg-gray-800">
            <th class="py-2 pr-3">Tijd</th><th class="py-2 pr-3">Gebruiker</th><th class="py-2 pr-3">IP</th><th class="py-2 pr-3">Actie</th><th class="py-2 pr-3">Doel</th><th class="py-2 pr-3">Resultaat</th><th class="py-2">Detail</th>
        </tr></thead>
        <tbody class="text-gray-300">${rows.map(r => `
            <tr class="border-b border-gray-700/40 align-top">
                <td class="py-1.5 pr-3 whitespace-nowrap">${esc(formatDate(r.ts))}</td>
                <td class="py-1.5 pr-3">${esc(r.user)}</td>
                <td class="py-1.5 pr-3 font-mono">${esc(r.ip)}</td>
                <td class="py-1.5 pr-3 font-semibold">${esc(r.action)}</td>
                <td class="py-1.5 pr-3 font-mono">${esc(r.target)}</td>
                <td class="py-1.5 pr-3 ${resultCls(r.result)}">${esc(r.result)}</td>
                <td class="py-1.5 text-gray-500 break-words max-w-xs">${esc(r.detail)}</td>
            </tr>`).join('')}</tbody></table>` : '<div class="text-gray-500 text-sm">Geen regels.</div>';
}

async function loadAudit() {
    const { ok, data } = await api('/api/audit');
    if (ok) { auditRows = data.data; renderAudit(); }
}

onAction('audit-filter', () => renderAudit());
document.getElementById('audit-filter').addEventListener('input', renderAudit);


// ---------------------------------------------------------------------------
// Container-images
// ---------------------------------------------------------------------------

const SEV_BADGE_CLS = { CRITICAL: 'bg-red-900/60 text-red-200 border-red-700', HIGH: 'bg-orange-900/50 text-orange-200 border-orange-700' };

function sevBadges(counts) {
    return ['CRITICAL', 'HIGH'].filter(s => counts && counts[s]).map(s =>
        `<span class="text-xs px-2 py-0.5 rounded border whitespace-nowrap ${SEV_BADGE_CLS[s]}">${esc(counts[s])} ${s}</span>`).join('');
}

function vulnLinks(vulns) {
    return SEV_ORDER.filter(s => vulns.some(v => v.severity === s)).map(sev => `<div><span class="font-bold ${SEV_COLOR[sev] || ''}">${esc(sev)}:</span> ${
        vulns.filter(v => v.severity === sev).map(v => `<a href="${esc(safeUrl(v.url))}" target="_blank" rel="noopener noreferrer" title="${esc(v.pkg)} ${esc(v.installed || '')}${v.fixed ? ' → ' + esc(v.fixed) : ''}" class="${v.new ? 'text-red-300 font-bold' : 'text-gray-400'} hover:text-white hover:underline">${esc(v.id)}</a>`).join(', ')}</div>`).join('');
}

async function loadImages() {
    const { ok, data } = await api('/api/scan/images');
    const list = document.getElementById('imagesList');
    if (!ok) { list.innerHTML = `<div class="text-red-400 text-sm">${esc(data.message)}</div>`; return; }
    const images = Object.entries(data.images || {});
    document.getElementById('imagesInfo').textContent = data.last
        ? `Laatste scan: ${formatDate(data.last.finished)} (${data.last.trigger === 'schedule' ? 'gepland' : 'handmatig'}) · ${images.length} images`
        : 'Nog geen images gescand. Klik op "Images scannen".';

    const crit = images.reduce((n, [, i]) => n + (i.counts.CRITICAL || 0), 0);
    const high = images.reduce((n, [, i]) => n + (i.counts.HIGH || 0), 0);
    const clean = images.filter(([, i]) => !i.error && !i.vulns.length).length;
    document.getElementById('imagesSummary').innerHTML = images.length ? `<div class="flex flex-wrap gap-3">
        <div class="bg-red-900/30 border border-red-700 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-red-300">${crit}</div><div class="text-xs text-gray-400">critical</div></div>
        <div class="bg-orange-900/20 border border-orange-700 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-orange-300">${high}</div><div class="text-xs text-gray-400">high</div></div>
        <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-green-300">${clean}</div><div class="text-xs text-gray-400">schoon</div></div>
        ${data.not_scanned.length ? `<div class="self-center text-xs text-yellow-300">${data.not_scanned.length} nieuwe image(s) nog niet gescand</div>` : ''}
    </div>` : '';

    images.sort(([, a], [, b]) => (b.counts.CRITICAL || 0) - (a.counts.CRITICAL || 0) || (b.counts.HIGH || 0) - (a.counts.HIGH || 0));
    list.innerHTML = images.map(([ref, img]) => {
        const worst = img.error ? 'bg-yellow-500' : img.counts.CRITICAL ? 'bg-red-500' : img.counts.HIGH ? 'bg-orange-400' : 'bg-green-500';
        const anyNew = img.vulns.some(v => v.new);
        const pkgs = [...new Set(img.vulns.map(v => v.pkg))];
        return `
        <details class="bg-gray-700/30 rounded-lg hover:bg-gray-700/60 transition group">
            <summary class="flex flex-wrap items-center justify-between gap-2 p-3 cursor-pointer list-none">
                <span class="flex items-center gap-3 min-w-0 flex-1">
                    <span class="w-2 h-2 rounded-full shrink-0 ${worst}"></span>
                    <span class="min-w-0">
                        <span class="block font-bold text-white text-sm font-mono truncate" title="${esc(ref)}">${esc(ref)}${anyNew ? ' <span class="text-xs bg-red-600 text-white px-1.5 py-0.5 rounded font-sans">NIEUW</span>' : ''}</span>
                        <span class="block text-xs text-gray-500 truncate">${esc(img.containers.join(', '))}${img.os ? ' · ' + esc(img.os) : ''}</span>
                    </span>
                </span>
                <span class="flex gap-1">${img.error ? `<span class="text-xs px-2 py-0.5 rounded border bg-yellow-900/50 text-yellow-200 border-yellow-700">scan mislukt</span>`
                    : img.vulns.length ? sevBadges(img.counts) : '<span class="text-xs px-2 py-0.5 rounded border bg-green-900/50 text-green-300 border-green-700">✓ schoon</span>'}</span>
            </summary>
            ${img.error ? `<div class="px-3 pb-3 text-xs text-yellow-300 font-mono break-all">${esc(img.error)}</div>`
              : img.vulns.length ? `<div class="px-3 pb-3 pl-8 text-xs font-mono leading-relaxed break-all space-y-1">
                    <div class="text-gray-500 font-sans">${pkgs.length} pakket(ten): ${esc(pkgs.slice(0, 12).join(', '))}${pkgs.length > 12 ? ' …' : ''}</div>${vulnLinks(img.vulns)}</div>` : ''}
        </details>`;
    }).join('') || '<div class="text-gray-500 text-sm">Geen resultaten.</div>';
}

// ---------------------------------------------------------------------------
// SSH
// ---------------------------------------------------------------------------

async function loadSsh(refresh = false) {
    const el = document.getElementById('ssh');
    const { ok, data } = await api(`/api/ssh${refresh ? '?refresh=1' : ''}`);
    if (!ok) { el.innerHTML = `<div class="text-red-400 text-sm">${esc(data.message)}</div>`; return; }

    const sessions = (data.sessions || []).map(s => `
        <div class="flex flex-wrap items-center justify-between gap-2 bg-gray-700/30 p-3 rounded-lg">
            <span class="flex items-center gap-3 min-w-0"><span class="w-2 h-2 rounded-full bg-green-500 shrink-0"></span>
                <span><span class="font-semibold text-sm">${esc(s.user)}</span> <span class="text-xs text-gray-500 font-mono">${esc(s.tty)}</span>
                <span class="block text-xs text-gray-400 font-mono">${esc(s.ip || 'IP onbekend')}</span></span></span>
            <span class="text-xs text-gray-400">sinds ${esc(formatDate(s.since))}</span>
        </div>`).join('') || '<div class="text-gray-500 text-sm">Geen actieve sessies.</div>';

    if (!data.available) {
        el.innerHTML = `<h3 class="text-sm font-semibold text-gray-300 mb-2">Actieve sessies</h3><div class="space-y-2">${sessions}</div>
            <p class="text-yellow-300 text-sm mt-3">SSH-log niet leesbaar: ${esc(data.message)}</p>`;
        return;
    }

    const logins = data.logins.map(e => `
        <div class="flex flex-wrap items-center justify-between gap-2 bg-gray-700/30 p-3 rounded-lg">
            <span class="min-w-0"><span class="font-semibold text-sm">${esc(e.user)}</span>
                <span class="text-xs text-gray-500 ml-1">${esc(e.method)}</span>
                <span class="block text-xs text-gray-400 font-mono">${esc(e.ip)}</span></span>
            <span class="text-xs text-gray-400">${esc(formatDate(e.ts))}</span>
        </div>`).join('') || '<div class="text-gray-500 text-sm">Geen logins.</div>';

    const failed = data.failed_by_ip.map(r => `
        <div class="flex flex-wrap items-center justify-between gap-2 bg-gray-700/30 p-3 rounded-lg">
            <span class="flex items-center gap-3 min-w-0 flex-1"><span class="w-2 h-2 rounded-full shrink-0 ${r.count >= 10 ? 'bg-red-500' : 'bg-orange-400'}"></span>
                <span class="min-w-0"><span class="font-mono text-sm font-bold">${esc(r.ip)}</span>
                <span class="block text-xs text-gray-500 truncate" title="${esc(r.users.join(', '))}">probeerde: ${esc(r.users.join(', '))}</span></span></span>
            <span class="text-right"><span class="text-sm font-bold">${esc(r.count)}×</span>
                <span class="block text-xs text-gray-400">laatst ${esc(formatDate(r.last))}</span></span>
        </div>`).join('') || '<div class="text-green-400 text-sm">✓ Geen mislukte pogingen.</div>';

    el.innerHTML = `
        <div class="flex flex-wrap gap-3 mb-4">
            <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold">${data.sessions.length}</div><div class="text-xs text-gray-400">actieve sessies</div></div>
            <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold text-green-300">${data.logins_total}</div><div class="text-xs text-gray-400">logins</div></div>
            <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold ${data.failed_24h ? 'text-orange-300' : ''}">${data.failed_24h}</div><div class="text-xs text-gray-400">mislukt (24 u)</div></div>
            <div class="bg-gray-700/40 border border-gray-600 rounded-lg px-4 py-2"><div class="text-2xl font-bold ${data.failed_total ? 'text-orange-300' : ''}">${data.failed_total}</div><div class="text-xs text-gray-400">mislukt (7 d) · ${data.failed_ips} IP's</div></div>
        </div>
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div><h3 class="text-sm font-semibold text-gray-300 mb-2">Actieve sessies</h3><div class="space-y-2">${sessions}</div></div>
            <div><h3 class="text-sm font-semibold text-gray-300 mb-2">Recente logins</h3><div class="space-y-2 overflow-y-auto max-h-[420px] pr-1">${logins}</div></div>
            <div><h3 class="text-sm font-semibold text-gray-300 mb-2">Mislukte pogingen per IP</h3><div class="space-y-2 overflow-y-auto max-h-[420px] pr-1">${failed}</div></div>
        </div>
        <p class="text-xs text-gray-500 mt-3">Bron: systemd-journal van de host (ssh.service) · bijgewerkt ${esc(formatAgo(data.age))}.</p>`;
}

onAction('ssh-refresh', btn => busy(btn, () => loadSsh(true)));

refreshScanStatus();
loadImages();
poll(() => loadSsh(), 60000);
poll(loadAudit, 30000);
