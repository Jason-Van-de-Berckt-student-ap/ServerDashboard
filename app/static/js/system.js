'use strict';

function badge(text, kind) {
    const cls = {
        ok: 'bg-green-900/50 text-green-300 border-green-700',
        warn: 'bg-yellow-900/50 text-yellow-200 border-yellow-700',
        bad: 'bg-red-900/50 text-red-300 border-red-700',
        info: 'bg-gray-700 text-gray-300 border-gray-600',
    }[kind] || '';
    const icon = { ok: '✓ ', warn: '! ', bad: '✕ ', info: '' }[kind] || '';
    return `<span class="text-xs px-2 py-0.5 rounded border ${cls} whitespace-nowrap">${icon}${esc(text)}</span>`;
}

// ---------------------------------------------------------------------------
// Opslag
// ---------------------------------------------------------------------------

async function loadStorage(refresh = false) {
    const { ok, data } = await api(`/api/storage${refresh ? '?refresh=1' : ''}`);
    const mountsEl = document.getElementById('mounts');
    const smartEl = document.getElementById('smart');
    if (!ok) { mountsEl.innerHTML = `<div class="text-red-400 text-sm">${esc(data.message)}</div>`; return; }

    mountsEl.innerHTML = data.mounts.map(m => {
        const level = m.percent >= data.alert_percent ? 'bad' : m.percent >= data.warn_percent ? 'warn' : 'ok';
        const bar = { ok: 'bg-green-500', warn: 'bg-yellow-500', bad: 'bg-red-500' }[level];
        return `
        <div>
            <div class="flex justify-between items-baseline gap-2 text-sm">
                <span class="font-mono text-white truncate" title="${esc(m.device)}">${esc(m.mountpoint)}</span>
                <span class="text-gray-400 whitespace-nowrap">${esc(formatBytes(m.used))} / ${esc(formatBytes(m.total))}
                    <strong class="ml-1 ${level === 'ok' ? 'text-gray-200' : level === 'warn' ? 'text-yellow-300' : 'text-red-300'}">${m.percent.toFixed(0)}%${level !== 'ok' ? ' !' : ''}</strong></span>
            </div>
            <div class="w-full bg-gray-700 rounded-full h-2 mt-1"><div class="${bar} h-2 rounded-full" data-width="${m.percent}"></div></div>
            <div class="text-xs text-gray-500 mt-1">${esc(m.device)} · ${esc(m.fstype)} · ${esc(formatBytes(m.free))} vrij</div>
        </div>`;
    }).join('') || '<div class="text-gray-500 text-sm">Geen schijven gevonden.</div>';
    applyWidths(mountsEl);

    const smart = data.smart || {};
    if (!smart.available) {
        smartEl.innerHTML = `<div class="text-gray-500 text-sm">${esc(smart.message || 'SMART niet beschikbaar')}</div>`;
        return;
    }
    smartEl.innerHTML = (smart.devices || []).map(d => {
        const status = d.error ? badge('niet leesbaar', 'warn')
            : d.issues && d.issues.length ? badge('problemen', 'bad')
            : d.passed ? badge('gezond', 'ok') : badge('onbekend', 'info');
        const facts = [
            d.capacity ? formatBytes(d.capacity) : null,
            d.temperature != null ? `${d.temperature} °C` : null,
            d.power_on_hours != null ? `${d.power_on_hours.toLocaleString('nl-BE')} draaiuren` : null,
            d.percentage_used != null ? `${d.percentage_used}% slijtage` : null,
        ].filter(Boolean).map(esc).join(' · ');
        return `
        <div class="bg-gray-700/30 rounded-lg p-3">
            <div class="flex justify-between items-center gap-2">
                <div class="min-w-0">
                    <div class="font-semibold text-sm truncate">${esc(d.model || d.device)}</div>
                    <div class="text-xs text-gray-500 font-mono">${esc(d.device)}${d.serial ? ' · ' + esc(d.serial) : ''}</div>
                </div>
                ${status}
            </div>
            ${facts ? `<div class="text-xs text-gray-400 mt-2">${facts}</div>` : ''}
            ${d.issues && d.issues.length ? `<ul class="text-xs text-red-300 mt-2 list-disc list-inside">${d.issues.map(i => `<li>${esc(i)}</li>`).join('')}</ul>` : ''}
            ${d.error ? `<div class="text-xs text-yellow-300 mt-2">${esc(d.error)}</div>` : ''}
        </div>`;
    }).join('') + `<div class="text-xs text-gray-500">Uitgelezen ${esc(formatAgo(data.smart_age))}.</div>`;
}

onAction('storage-refresh', btn => busy(btn, () => loadStorage(true)));

// ---------------------------------------------------------------------------
// apt
// ---------------------------------------------------------------------------

async function loadApt(refresh = false) {
    const el = document.getElementById('apt');
    if (refresh) el.innerHTML = '<div class="text-yellow-400 text-sm animate-pulse">Controleren...</div>';
    const { data } = await api(`/api/apt${refresh ? '?refresh=1' : ''}`);
    if (data.status !== 'success') { el.innerHTML = `<div class="text-red-400 text-sm">Fout: ${esc(data.message)}</div>`; return; }

    const pkgs = data.packages;
    let html = `
        <div class="flex flex-wrap gap-3 mb-4">
            <div class="bg-gray-700/40 rounded-lg px-4 py-2"><div class="text-2xl font-bold">${pkgs.length}</div><div class="text-xs text-gray-400">updates</div></div>
            <div class="bg-gray-700/40 rounded-lg px-4 py-2"><div class="text-2xl font-bold ${data.security_count ? 'text-red-300' : ''}">${data.security_count}</div><div class="text-xs text-gray-400">security</div></div>
            <div class="bg-gray-700/40 rounded-lg px-4 py-2"><div class="text-2xl font-bold">${data.reboot_required.required ? '<span class="text-yellow-300">ja</span>' : 'nee'}</div><div class="text-xs text-gray-400">herstart nodig</div></div>
        </div>`;
    if (pkgs.length) {
        html += `<div class="max-h-72 overflow-y-auto"><table class="w-full text-xs">
            <thead><tr class="text-gray-500 text-left border-b border-gray-700"><th class="py-1">Pakket</th><th class="py-1">Huidig → nieuw</th><th class="py-1"></th></tr></thead>
            <tbody class="font-mono text-gray-300">${pkgs.map(p => `
                <tr class="border-b border-gray-700/40">
                    <td class="py-1 pr-2">${esc(p.name)}</td>
                    <td class="py-1 pr-2 text-gray-400 break-all">${esc(p.current || '-')} → ${esc(p.new)}</td>
                    <td class="py-1 text-right">${p.security ? badge('security', 'bad') : ''}</td>
                </tr>`).join('')}
            </tbody></table></div>`;
    } else {
        html += '<div class="text-green-400 text-sm font-semibold">✓ Alle pakketten zijn up-to-date</div>';
    }
    const listsAge = data.lists_age_hours;
    html += `<p class="text-xs text-gray-500 mt-3">Pakketlijsten ${listsAge == null ? 'onbekend' : `${listsAge} uur oud`}${listsAge > 48 ? ' (draai <code>apt update</code> of zet <code>unattended-upgrades</code> aan)' : ''} · gecontroleerd ${esc(formatAgo(data.age))}. Installeren gebeurt bewust niet via het dashboard.</p>`;
    el.innerHTML = html;
}

onAction('apt-refresh', btn => busy(btn, () => loadApt(true)));

// ---------------------------------------------------------------------------
// Services
// ---------------------------------------------------------------------------

async function loadServices() {
    const el = document.getElementById('services');
    const { ok, data } = await api('/api/services');
    if (!ok) { el.innerHTML = `<div class="text-red-400 text-sm">${esc(data.message)}</div>`; return; }
    const btn = 'px-2 py-1 hover:bg-gray-600 rounded text-xs border border-gray-500 text-gray-300';
    el.innerHTML = data.data.map(s => {
        const st = !s.loaded ? badge('niet gevonden', 'info')
            : s.active === 'active' ? badge(s.sub || 'actief', 'ok')
            : s.active === 'failed' ? badge('mislukt', 'bad') : badge(s.active, 'warn');
        return `
        <div class="flex flex-wrap items-center justify-between gap-2 bg-gray-700/30 p-3 rounded-lg">
            <div class="min-w-0">
                <div class="font-semibold text-sm">${esc(s.name)} ${st}</div>
                <div class="text-xs text-gray-500 truncate">${esc(s.description)}${s.enabled ? ' · ' + esc(s.enabled) : ''}</div>
            </div>
            ${s.loaded ? `<div class="flex gap-2">
                ${s.active === 'active'
                    ? `<button data-action="service" data-name="${esc(s.name)}" data-op="restart" class="${btn}">Herstarten</button>
                       <button data-action="service" data-name="${esc(s.name)}" data-op="stop" class="${btn}">Stop</button>`
                    : `<button data-action="service" data-name="${esc(s.name)}" data-op="start" class="${btn}">Start</button>`}
            </div>` : ''}
        </div>`;
    }).join('') || '<div class="text-gray-500 text-sm">Geen services ingesteld.</div>';
}

onAction('services-refresh', () => loadServices());
onAction('service', async btn => {
    const { name, op } = btn.dataset;
    const words = { start: 'starten', stop: 'stoppen', restart: 'herstarten' };
    const extra = name === 'ssh' && op === 'stop' ? ' Je kunt dan niet meer via SSH inloggen!' : '';
    if (!await confirmModal(`Service ${words[op]}?`, `Wil je ${name} ${words[op]}?${extra}`, 'Ja', op === 'start' ? 'primary' : 'danger')) return;
    await busy(btn, async () => {
        const { ok, data } = await api(`/api/service/${encodeURIComponent(name)}/${op}`, { method: 'POST' });
        toast(data.message, ok ? 'success' : 'error');
        loadServices();
    });
});

// ---------------------------------------------------------------------------
// Back-ups
// ---------------------------------------------------------------------------

function renderSyncthing(st) {
    if (!st || !st.configured) return '';
    if (st.error) return `<div class="text-red-300 text-sm mb-3">⚠ ${esc(st.error)}</div>`;
    return st.folders.map(f => {
        const remotes = f.remotes.map(r => {
            const done = r.completion >= 100;
            const status = !r.connected ? badge('offline', r.overdue ? 'bad' : 'info')
                : done ? badge('bijgewerkt', 'ok') : badge(`bezig ${r.completion}%`, 'warn');
            const lastSeen = r.connected ? 'nu verbonden' : `laatst gezien ${esc(formatDate(r.last_seen))}`;
            return `
            <div class="bg-gray-700/30 p-3 rounded-lg">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex items-center gap-3 min-w-0">
                        <span class="w-2 h-2 rounded-full shrink-0 ${r.connected ? 'bg-green-500' : 'bg-gray-500'}"></span>
                        <div class="min-w-0">
                            <div class="font-semibold text-sm truncate">${esc(r.name)}</div>
                            <div class="text-xs text-gray-500">${lastSeen}</div>
                        </div>
                    </div>
                    ${status}
                </div>
                <div class="w-full bg-gray-700 rounded-full h-1.5 mt-3"><div class="${done ? 'bg-green-500' : 'bg-yellow-500'} h-1.5 rounded-full" data-width="${r.completion}"></div></div>
                <div class="flex flex-wrap justify-between gap-2 text-xs text-gray-400 mt-1">
                    <span>${done ? 'Alles gesynchroniseerd' : `Nog ${esc(formatBytes(r.need_bytes))} (${esc(r.need_items)} bestanden)`}</span>
                    <span class="${r.overdue ? 'text-red-300 font-semibold' : ''}">Laatst volledig bijgewerkt: ${esc(formatDate(r.last_ok))}</span>
                </div>
            </div>`;
        }).join('');
        const twoWay = f.type === 'sendreceive';
        return `
        <div class="mb-4">
            <div class="flex flex-wrap justify-between items-baseline gap-2 mb-2">
                <div class="min-w-0">
                    <span class="font-semibold text-sm">${esc(f.label)}</span>
                    <span class="text-xs text-gray-500 font-mono ml-1">${esc(f.path)}</span>
                </div>
                <span class="text-xs text-gray-400">${esc(formatBytes(f.global_bytes))} · ${esc(f.global_files.toLocaleString('nl-BE'))} bestanden</span>
            </div>
            <div class="space-y-2">${remotes || '<div class="text-gray-500 text-sm">Niet gedeeld met een ander apparaat.</div>'}</div>
            ${f.error_count ? `<details class="mt-2 text-xs text-yellow-300"><summary class="cursor-pointer">${esc(f.error_count)} bestand(en) met synchronisatiefout</summary>
                <ul class="mt-1 font-mono text-gray-400 break-all space-y-1">${f.errors.map(e => `<li>${esc(e)}</li>`).join('')}</ul></details>` : ''}
            ${twoWay ? `<p class="text-xs text-gray-500 mt-2">Let op: deze map synchroniseert in twee richtingen. Een bestand dat hier verwijderd of versleuteld wordt, verdwijnt ook op de back-up. Zet de map op de PC op <em>Alleen ontvangen</em> en zet daar <em>bestandsversiebeheer</em> aan voor een echte back-up.</p>` : ''}
        </div>`;
    }).join('') + `<p class="text-xs text-gray-500">Syncthing ${esc(st.version || '')} · melding als een apparaat langer dan ${esc(st.max_age_hours)} uur niet volledig bijgewerkt is.</p>`;
}

async function loadBackups() {
    const el = document.getElementById('backups');
    const { ok, data } = await api('/api/backups');
    if (!ok) { el.innerHTML = `<div class="text-red-400 text-sm">Back-ups ophalen mislukt: ${esc(data.message)}</div>`; return; }
    let html = renderSyncthing(data.syncthing);

    if (data.configured) {
        html += `<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-1">Back-upmappen</h3>` + data.data.map(b => `
        <div class="flex flex-wrap justify-between items-center gap-2 py-2 border-b border-gray-700/50">
            <div class="min-w-0">
                <div class="font-semibold text-sm">${esc(b.name)}</div>
                <div class="text-xs text-gray-500 font-mono truncate">${esc(b.path)}</div>
            </div>
            <div class="text-right">
                ${b.status === 'ok' ? badge('recent', 'ok') : b.status === 'missing' ? badge('pad niet gevonden', 'bad') : badge('te oud', 'bad')}
                <div class="text-xs text-gray-400 mt-1">${b.last ? esc(formatDate(b.last)) : '-'}</div>
            </div>
        </div>`).join('') + `<p class="text-xs text-gray-500 mt-2">Waarschuwing als de laatste back-up ouder is dan ${esc(data.max_age_hours)} uur.</p>`;
    } else if (!html) {
        html = '<p class="text-sm text-gray-400">Geen back-up gevonden. Stel Syncthing in (<code>SYNCTHING_URL</code>) of <code>BACKUP_PATHS</code> in <code>.env</code>.</p>';
    }
    el.innerHTML = html;
    applyWidths(el);
}

// ---------------------------------------------------------------------------
// Poorten
// ---------------------------------------------------------------------------

let portsData = [];

function renderPorts() {
    const publicOnly = document.getElementById('ports-public-only').checked;
    const rows = portsData.filter(p => !publicOnly || p.public);
    // Zelfde opmaak als de Docker-containerlijst: één kaartje per poort
    document.getElementById('ports').innerHTML = rows.map(p => {
        const owner = [
            p.process ? `${p.process}${p.pid ? ` (${p.pid})` : ''}` : 'onbekend proces',
            p.container ? `container ${p.container}` : null,
        ].filter(Boolean).join(' · ');
        return `
        <div class="flex flex-wrap items-center justify-between gap-2 bg-gray-700/30 p-3 rounded-lg hover:bg-gray-700 transition">
            <div class="flex items-center gap-3 min-w-0 flex-1">
                <span class="w-2 h-2 rounded-full shrink-0 ${p.public ? 'bg-yellow-500' : 'bg-gray-500'}" title="${esc(p.scope)}"></span>
                <div class="min-w-0">
                    <div class="font-bold text-white text-sm font-mono">${esc(p.port)}</div>
                    <div class="text-xs text-gray-500 truncate" title="${esc(owner)}">${esc(owner)}</div>
                </div>
            </div>
            ${p.public ? badge('alle interfaces', 'warn') : badge(p.scope, 'info')}
        </div>`;
    }).join('') || '<div class="text-gray-500 text-sm text-center py-4">Geen poorten</div>';
    document.getElementById('ports-summary').textContent =
        `${rows.length} getoond · ${portsData.filter(p => p.public).length} van ${portsData.length} poorten luisteren op alle interfaces. ` +
        'Of ze ook vanaf internet bereikbaar zijn, hangt af van je router/firewall.';
}

async function loadPorts(refresh = false) {
    const { ok, data } = await api(`/api/ports${refresh ? '?refresh=1' : ''}`);
    if (!ok) { document.getElementById('ports').innerHTML = `<div class="text-red-400 text-sm">${esc(data.message)}</div>`; return; }
    portsData = data.data;
    renderPorts();
}

onAction('ports-refresh', btn => busy(btn, () => loadPorts(true)));
onAction('ports-filter', () => renderPorts());

// ---------------------------------------------------------------------------
// Meldingen
// ---------------------------------------------------------------------------

async function loadNotify() {
    const { ok, data } = await api('/api/host/status');
    if (!ok) return;
    const ch = data.notify_channels || [];
    const DAYNAMES = { mon: 'maandag', tue: 'dinsdag', wed: 'woensdag', thu: 'donderdag', fri: 'vrijdag', sat: 'zaterdag', sun: 'zondag' };
    const [day, hm] = (data.weekly_summary || 'off').split(' ');
    document.getElementById('notify-weekly').textContent = data.weekly_summary && data.weekly_summary !== 'off'
        ? `Weekoverzicht: elke ${DAYNAMES[day.slice(0, 3)] || day} om ${hm} (WEEKLY_SUMMARY).` : 'Weekoverzicht staat uit (WEEKLY_SUMMARY=off).';
    document.getElementById('notify-channels').innerHTML = ch.length
        ? `Actieve kanalen: ${ch.map(c => badge(c, 'ok')).join(' ')}`
        : 'Nog geen kanaal ingesteld. Zet <code>NTFY_URL</code>, <code>DISCORD_WEBHOOK_URL</code> of <code>TELEGRAM_BOT_TOKEN</code> + <code>TELEGRAM_CHAT_ID</code> in <code>.env</code>.';
}

onAction('notify-weekly', btn => busy(btn, async () => {
    toast('Weekoverzicht samenstellen… (kan een halve minuut duren)', 'info');
    const { ok, data } = await api('/api/notify/weekly', { method: 'POST' });
    toast(data.message, ok ? 'success' : 'error');
}));

// ---------------------------------------------------------------------------
// Docker opruimen
// ---------------------------------------------------------------------------

const CLEANUP = [
    { key: 'dangling_images', label: 'Ongebruikte image-lagen (dangling)', hint: 'Restjes van oude builds en updates. Altijd veilig.', default: true },
    { key: 'build_cache', label: 'Build-cache', hint: 'Wordt bij een volgende build opnieuw aangemaakt.', default: true },
    { key: 'networks', label: 'Ongebruikte netwerken', hint: 'Netwerken zonder containers.', default: true },
    { key: 'unused_images', label: 'Alle images zonder container', hint: 'Ook getagde images die je nu niet gebruikt; moeten later opnieuw gedownload worden.', default: false },
    { key: 'stopped_containers', label: 'Gestopte containers', hint: 'Verwijdert ze definitief (hun volumes blijven bestaan).', default: false, danger: true },
];

let cleanupData = null;

function renderCleanup() {
    const el = document.getElementById('cleanup');
    const t = cleanupData.totals;
    document.getElementById('cleanup-totals').textContent =
        `In gebruik door Docker: images ${formatBytes(t.images)} · containers ${formatBytes(t.containers)} · volumes ${formatBytes(t.volumes)} · build-cache ${formatBytes(t.build_cache)}`;
    el.innerHTML = CLEANUP.map(o => {
        const d = cleanupData.options[o.key] || { count: 0, size: 0 };
        const items = d.items && d.items.length
            ? `<details class="mt-1"><summary class="cursor-pointer text-xs text-gray-500">${d.items.length} tonen</summary>
                <div class="text-xs text-gray-400 font-mono mt-1 break-all">${d.items.map(i => esc(typeof i === 'string' ? i : `${i.name} (${i.status})`)).join('<br>')}</div></details>` : '';
        return `
        <label class="flex items-start gap-3 bg-gray-700/30 p-3 rounded-lg ${d.count ? 'cursor-pointer hover:bg-gray-700' : 'opacity-50'}">
            <input type="checkbox" class="mt-1" data-cleanup="${o.key}" ${d.count && o.default ? 'checked' : ''} ${d.count ? '' : 'disabled'}>
            <span class="min-w-0 flex-1">
                <span class="flex flex-wrap justify-between gap-2">
                    <span class="font-semibold text-sm ${o.danger ? 'text-orange-200' : ''}">${esc(o.label)}</span>
                    <span class="text-sm font-mono">${d.size ? esc(formatBytes(d.size)) : ''} <span class="text-gray-500">(${esc(d.count)})</span></span>
                </span>
                <span class="block text-xs text-gray-500">${esc(o.hint)}</span>${items}
            </span>
        </label>`;
    }).join('');
}

async function loadCleanup(refresh = false) {
    const { ok, data } = await api(`/api/docker/usage${refresh ? '?refresh=1' : ''}`);
    if (!ok) { document.getElementById('cleanup').innerHTML = `<div class="text-red-400 text-sm">${esc(data.message)}</div>`; return; }
    cleanupData = data;
    renderCleanup();
}

onAction('cleanup-refresh', btn => busy(btn, () => loadCleanup(true)));
onAction('cleanup-run', async btn => {
    const chosen = [...document.querySelectorAll('[data-cleanup]:checked')].map(c => c.dataset.cleanup);
    if (!chosen.length) { toast('Kies eerst wat er opgeruimd mag worden', 'warning'); return; }
    const labels = CLEANUP.filter(o => chosen.includes(o.key)).map(o => o.label);
    const est = chosen.reduce((n, k) => n + ((cleanupData.options[k] || {}).size || 0), 0);
    if (!await confirmModal('Docker opruimen?', `Dit wordt verwijderd: ${labels.join(', ')}. Geschat vrij te maken: ${formatBytes(est)}. Dit kan niet ongedaan gemaakt worden.`, 'Opruimen')) return;
    await busy(btn, async () => {
        const { ok, data } = await api('/api/docker/prune', { method: 'POST', body: { options: chosen } });
        toast(data.message, ok ? 'success' : 'error');
        loadCleanup(true);
    });
});

onAction('notify-test', btn => busy(btn, async () => {
    const { ok, data } = await api('/api/notify/test', { method: 'POST' });
    toast(data.message, ok ? 'success' : 'error');
}));

// ---------------------------------------------------------------------------

loadStorage();
loadApt();
poll(loadBackups, 60000);
loadNotify();
loadCleanup();
poll(loadServices, 30000);
poll(loadPorts, 60000);
