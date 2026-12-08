'use strict';

// ---------------------------------------------------------------------------
// Live metrics
// ---------------------------------------------------------------------------

function setText(id, value) { document.getElementById(id).textContent = value; }

async function updateMetrics() {
    const { ok, data } = await api('/api/metrics');
    if (!ok) return;
    setText('os-name', data.os.name);
    setText('os-uptime', 'Uptime: ' + data.os.uptime);
    setText('os-arch', data.os.arch);
    setText('os-load', (data.cpu.load || []).join(' / '));

    setText('cpu-percent', data.cpu.usage + '%');
    document.getElementById('cpu-bar').style.width = data.cpu.usage + '%';
    setText('cpu-cores', data.cpu.cores ?? '-');
    setText('cpu-threads', data.cpu.threads ?? '-');
    setText('cpu-temp', data.cpu.temp != null ? Math.round(data.cpu.temp) : 'N/A');

    setText('mem-percent', data.memory.percent + '%');
    setText('mem-used', formatBytes(data.memory.used));
    setText('mem-total', formatBytes(data.memory.total));
    document.getElementById('mem-circle').style.strokeDashoffset = 440 - (440 * data.memory.percent) / 100;

    setText('disk-percent', data.disk.percent + '%');
    document.getElementById('disk-bar').style.width = data.disk.percent + '%';
    setText('disk-used', formatBytes(data.disk.used));
    setText('disk-total', formatBytes(data.disk.total));

    setText('net-down', formatSpeed(data.network.down_speed));
    setText('net-up', formatSpeed(data.network.up_speed));
}

// ---------------------------------------------------------------------------
// Historie-grafieken
// ---------------------------------------------------------------------------

let historyRange = localGet('history-range', '24h');
let historyData = null;

function localGet(key, fallback) {
    try { return localStorage.getItem(key) || fallback; } catch (e) { return fallback; }
}
function localSet(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* privévenster */ }
}

function renderHistory() {
    if (!historyData) return;
    const pts = historyData.points;
    const times = pts.map(p => p.t);
    const col = k => pts.map(p => p[k]);
    const pct = v => `${Math.round(v)}%`;
    const common = { times, step: historyData.bucket, longRange: historyData.range === '7d' };

    lineChart(document.getElementById('chart-cpu'), { ...common, yMin: 0, yMax: 100, format: pct,
        series: [{ name: 'CPU', color: CHART_COLORS.series1, values: col('cpu') }] });
    lineChart(document.getElementById('chart-mem'), { ...common, yMin: 0, yMax: 100, format: pct,
        series: [{ name: 'Geheugen', color: CHART_COLORS.series1, values: col('mem') }] });
    lineChart(document.getElementById('chart-temp'), { ...common, autoMin: true, format: v => `${Math.round(v)} °C`,
        series: [{ name: 'Temperatuur', color: CHART_COLORS.series1, values: col('temp') }] });
    lineChart(document.getElementById('chart-net'), { ...common, binary: true, format: v => formatSpeed(v),
        series: [
            { name: 'Download', color: CHART_COLORS.series1, values: col('net_down') },
            { name: 'Upload', color: CHART_COLORS.series2, values: col('net_up') },
        ] });

    if (document.getElementById('history-table-details').open) renderHistoryTable();
}

function renderHistoryTable() {
    if (!historyData) return;
    const pts = historyData.points;
    chartTable(document.getElementById('history-table'), pts.map(p => p.t), [
        { name: 'CPU %', values: pts.map(p => p.cpu), format: v => v.toFixed(1) },
        { name: 'Geheugen %', values: pts.map(p => p.mem), format: v => v.toFixed(1) },
        { name: 'Temp °C', values: pts.map(p => p.temp), format: v => v.toFixed(0) },
        { name: 'Download', values: pts.map(p => p.net_down), format: formatSpeed },
        { name: 'Upload', values: pts.map(p => p.net_up), format: formatSpeed },
    ]);
}

async function loadHistory() {
    document.querySelectorAll('.range-btn').forEach(b => {
        const active = b.dataset.range === historyRange;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', active);
    });
    const { ok, data } = await api(`/api/history?range=${historyRange}`);
    if (ok) { historyData = data; renderHistory(); }
}

onAction('history-range', btn => {
    historyRange = btn.dataset.range;
    localSet('history-range', historyRange);
    loadHistory();
});

document.getElementById('history-table-details').addEventListener('toggle', e => {
    if (e.target.open) renderHistoryTable();
});

let resizeTimer;
window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderHistory, 200); });

// ---------------------------------------------------------------------------
// Container-updates
// ---------------------------------------------------------------------------

async function checkUpdates(force = false) {
    const btn = document.getElementById('update-refresh-btn');
    const content = document.getElementById('updates-content');
    btn.classList.add('animate-spin');
    if (force) content.innerHTML = '<div class="text-yellow-400 text-center animate-pulse">Docker-registry controleren...</div>';

    try {
        const { data } = await api(force ? '/api/updates?refresh=1' : '/api/updates');
        if (data.status !== 'success') {
            content.innerHTML = `<div class="text-red-400 text-xs">Fout: ${esc(data.message)}</div>`;
            return;
        }
        const skipped = data.skipped || [];
        const errors = data.errors || [];
        let html = '';

        if (data.updates.length === 0) {
            html += '<div class="text-green-400 text-center font-bold">✓ Alles is up-to-date</div>';
        } else {
            html += '<ul class="divide-y divide-gray-700">';
            data.updates.forEach(u => {
                html += `
                <li class="py-2 flex flex-wrap gap-2 justify-between items-center">
                    <div class="min-w-0">
                        <div class="font-bold text-white text-sm">${esc(u.container)}</div>
                        <div class="text-xs text-gray-400 truncate" title="${esc(u.image)}">${esc(u.image)} · <span class="font-mono">${esc(u.current_id)} → ${esc(u.latest_id)}</span></div>
                    </div>
                    ${u.can_update
                        ? `<button data-action="container-update" data-id="${esc(u.id)}" data-name="${esc(u.container)}" class="bg-yellow-600 hover:bg-yellow-500 text-white text-xs px-3 py-1 rounded font-semibold">Update uitvoeren</button>`
                        : '<span class="bg-yellow-700/60 text-yellow-100 text-xs px-2 py-1 rounded" title="Niet via docker compose gestart of beschermd: handmatig updaten">Update beschikbaar</span>'}
                </li>`;
            });
            html += '</ul>';
        }

        const cacheInfo = data.cached ? ` · uit cache (${esc(data.cache_age)} oud)` : '';
        html += `<div class="text-xs text-gray-500 text-center mt-3">Gecontroleerd: ${esc(data.checked_count)} containers${cacheInfo}</div>`;
        if (skipped.length) {
            html += `<details class="mt-2 text-xs text-gray-500">
                <summary class="cursor-pointer hover:text-gray-300 text-center">${skipped.length} overgeslagen</summary>
                <ul class="mt-2 space-y-1">${skipped.map(x => `<li class="flex justify-between gap-2"><span class="truncate">${esc(x.container)}</span><span class="shrink-0 text-gray-600">${esc(x.reason)}</span></li>`).join('')}</ul>
            </details>`;
        }
        if (errors.length) {
            html += `<details class="mt-2 text-xs text-red-400" open>
                <summary class="cursor-pointer text-center">${errors.length} fout(en) bij controleren</summary>
                <ul class="mt-2 space-y-1">${errors.map(x => `<li><span class="font-bold">${esc(x.container)}</span>: <span class="text-red-300">${esc(x.message)}</span></li>`).join('')}</ul>
            </details>`;
        }
        content.innerHTML = html;
    } catch (e) {
        content.innerHTML = '<div class="text-red-400 text-xs font-bold">Netwerkfout bij updates</div>';
    } finally {
        btn.classList.remove('animate-spin');
    }
}

onAction('updates-refresh', () => checkUpdates(true));

let updateJobTimer = null;

async function refreshUpdateJob() {
    clearTimeout(updateJobTimer);
    const { ok, data } = await api('/api/container-update/status');
    if (!ok) return;
    const box = document.getElementById('update-job');
    if (data.state === 'idle') { box.classList.add('hidden'); return; }

    const label = { running: 'bezig…', done: 'klaar', error: 'mislukt' }[data.state] || data.state;
    const color = { running: 'border-yellow-600', done: 'border-green-600', error: 'border-red-600' }[data.state] || 'border-gray-600';
    box.className = `mb-4 border ${color} rounded-lg p-3 text-xs`;
    box.innerHTML = `
        <div class="font-bold text-sm mb-2">Update ${esc(data.container)}: ${esc(label)}${data.message ? ` <span class="text-red-300 font-normal">${esc(data.message)}</span>` : ''}</div>
        <pre class="log max-h-48">${esc(data.log || '')}</pre>`;
    if (data.state === 'running') updateJobTimer = setTimeout(refreshUpdateJob, 3000);
    else { checkUpdates(false); updateContainers(); }
}

onAction('container-update', async btn => {
    const name = btn.dataset.name;
    if (!await confirmModal('Container updaten?',
        `Nieuwste image voor ${name} binnenhalen en de container opnieuw aanmaken (docker compose pull + up -d). De container is even onbereikbaar.`,
        'Updaten', 'primary')) return;
    await busy(btn, async () => {
        const { ok, data } = await api(`/api/container/update/${encodeURIComponent(btn.dataset.id)}`, { method: 'POST' });
        toast(data.message, ok ? 'info' : 'error');
        if (ok) refreshUpdateJob();
    });
});

// ---------------------------------------------------------------------------
// Containers
// ---------------------------------------------------------------------------

let containerStats = {};

async function updateContainerStats() {
    const { ok, data } = await api('/api/containers/stats');
    if (!ok) return;
    containerStats = data.data || {};
    document.querySelectorAll('[data-stats-for]').forEach(el => {
        const s = containerStats[el.dataset.statsFor];
        el.textContent = s ? `CPU ${s.cpu}% · RAM ${formatBytes(s.mem)}` : '';
    });
}

async function updateContainers() {
    const list = document.getElementById('containers-list');
    const { ok, data } = await api('/api/containers');
    if (!ok) {
        list.innerHTML = `<div class="text-red-400 text-xs">Fout: ${esc(data.message)}</div>`;
        return;
    }
    list.innerHTML = data.data.map(c => {
        const isUp = c.status.startsWith('running');
        const s = containerStats[c.id];
        const btn = 'px-2 py-1 hover:bg-gray-600 rounded text-xs border border-gray-500 text-gray-300';
        return `
        <div class="flex flex-wrap items-center justify-between gap-2 bg-gray-700/30 p-3 rounded-lg hover:bg-gray-700 transition group">
            <div class="flex items-center gap-3 min-w-0 flex-1">
                <span class="w-2 h-2 rounded-full shrink-0 ${isUp ? 'bg-green-500' : 'bg-red-500'}" title="${esc(c.status)}"></span>
                <div class="min-w-0">
                    <div class="font-bold text-white text-sm truncate" title="${esc(c.name)}">${esc(c.name)}${c.protected ? ' <span class="text-xs text-gray-500 font-normal">🔒</span>' : ''}</div>
                    <div class="text-xs text-gray-500 truncate" title="${esc(c.image)}">${esc(c.image)} · ${esc(c.status)}</div>
                    ${c.vulns && (c.vulns.CRITICAL || c.vulns.HIGH) ? `<a href="/security#images" class="inline-flex gap-1 mt-1" title="Kwetsbaarheden in de image (laatste scan)">
                        ${c.vulns.CRITICAL ? `<span class="text-xs px-1.5 rounded border bg-red-900/60 text-red-200 border-red-700">${esc(c.vulns.CRITICAL)} CRITICAL</span>` : ''}
                        ${c.vulns.HIGH ? `<span class="text-xs px-1.5 rounded border bg-orange-900/50 text-orange-200 border-orange-700">${esc(c.vulns.HIGH)} HIGH</span>` : ''}</a>` : ''}
                    <div class="text-xs text-gray-400 font-mono" data-stats-for="${esc(c.id)}">${s ? esc(`CPU ${s.cpu}% · RAM ${formatBytes(s.mem)}`) : ''}</div>
                </div>
            </div>
            <div class="flex items-center gap-2 md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100 transition-opacity">
                <button data-action="container-logs" data-id="${esc(c.id)}" data-name="${esc(c.name)}" class="${btn}">Logs</button>
                ${c.protected ? '' : `
                <button data-action="container-action" data-id="${esc(c.id)}" data-name="${esc(c.name)}" data-op="${isUp ? 'stop' : 'start'}" class="${btn}">${isUp ? 'Stop' : 'Start'}</button>
                <button data-action="container-action" data-id="${esc(c.id)}" data-name="${esc(c.name)}" data-op="restart" class="${btn}" title="Herstarten" aria-label="Herstarten">↻</button>`}
            </div>
        </div>`;
    }).join('') || '<div class="text-gray-500 text-center py-4">Geen containers</div>';
}

onAction('containers-refresh', () => { updateContainers(); updateContainerStats(); });

onAction('container-action', async btn => {
    const { id, name, op } = btn.dataset;
    const words = { start: 'starten', stop: 'stoppen', restart: 'herstarten' };
    if (!await confirmModal(`Container ${words[op]}?`, `Wil je ${name} echt ${words[op]}?`, words[op][0].toUpperCase() + words[op].slice(1),
        op === 'start' ? 'primary' : 'danger')) return;
    await busy(btn, async () => {
        const { ok, data } = await api(`/api/container/${op}/${encodeURIComponent(id)}`, { method: 'POST' });
        toast(data.message, ok ? 'success' : 'error');
        updateContainers();
    });
});

onAction('container-logs', async btn => {
    const { id, name } = btn.dataset;
    const body = document.createElement('div');
    body.innerHTML = `
        <div class="flex flex-wrap items-center gap-4 mb-2 text-sm text-gray-400">
            <label class="flex items-center gap-2">Regels
                <select class="bg-gray-900 border border-gray-600 rounded px-2 py-1 text-white" data-tail>
                    <option>100</option><option selected>200</option><option>500</option><option>1000</option>
                </select>
            </label>
            <label class="flex items-center gap-2"><input type="checkbox" data-follow> Live meekijken</label>
        </div>
        <pre class="log h-[60vh]" data-logs>Laden...</pre>`;
    const pre = body.querySelector('[data-logs]');
    const tail = body.querySelector('[data-tail]');
    const follow = body.querySelector('[data-follow]');
    let timer = null;

    const load = async () => {
        clearTimeout(timer);
        const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
        const { ok, data } = await api(`/api/container/${encodeURIComponent(id)}/logs?tail=${tail.value}`);
        pre.textContent = ok ? (data.logs || '(geen logs)') : `Fout: ${data.message}`;
        if (atBottom || !follow.checked) pre.scrollTop = pre.scrollHeight;
        if (follow.checked && document.getElementById('modal').open) timer = setTimeout(load, 3000);
    };
    tail.addEventListener('change', load);
    follow.addEventListener('change', load);

    const dialog = document.getElementById('modal');
    dialog._onClose = () => clearTimeout(timer);
    openModal({ title: `Logs: ${name}`, body, wide: true, onOpen: load });
});

// ---------------------------------------------------------------------------
// Processen
// ---------------------------------------------------------------------------

let processSort = localGet('process-sort', 'mem');

async function updateProcesses() {
    document.querySelectorAll('.sort-btn').forEach(b => {
        const active = b.dataset.sort === processSort;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', active);
    });
    const { ok, data } = await api(`/api/processes?sort=${processSort}`);
    if (!ok) return;
    document.getElementById('processes-list').innerHTML = data.data.map(p => `
        <tr class="border-b border-gray-700/50 hover:bg-gray-700/50">
            <td class="py-2 truncate max-w-[160px]" title="${esc(p.name)}">${esc(p.name)}</td>
            <td class="py-2 text-right text-gray-500">${esc(p.pid)}</td>
            <td class="py-2 text-right ${processSort === 'cpu' ? 'text-pink-400 font-bold' : ''}">${Number(p.cpu_percent || 0).toFixed(1)}%</td>
            <td class="py-2 text-right ${processSort === 'mem' ? 'text-purple-400 font-bold' : ''}">${Number(p.memory_percent || 0).toFixed(1)}%</td>
        </tr>`).join('');
}

onAction('processes-sort', btn => { processSort = btn.dataset.sort; localSet('process-sort', processSort); updateProcesses(); });
onAction('processes-refresh', () => updateProcesses());

// ---------------------------------------------------------------------------
// Speedtest
// ---------------------------------------------------------------------------

onAction('speedtest', async btn => {
    const status = document.getElementById('speedtest-status');
    const results = document.getElementById('speedtest-results');
    status.classList.remove('hidden');
    results.classList.add('opacity-30', 'blur-sm');
    await busy(btn, async () => {
        try {
            const { ok, data } = await api('/api/speedtest');
            if (ok) {
                setText('st-download', data.download + ' Mbps');
                setText('st-upload', data.upload + ' Mbps');
                setText('st-ping', data.ping + ' ms');
                if (data.server && data.server.sponsor) setText('st-server', `${data.server.sponsor} (${data.server.name})`);
            } else {
                toast('Fout bij speedtest: ' + data.message, 'error');
            }
        } finally {
            status.classList.add('hidden');
            results.classList.remove('opacity-30', 'blur-sm');
        }
    });
});

// ---------------------------------------------------------------------------
// Dienstenlinks
// ---------------------------------------------------------------------------

let linksData = [];
let linksEditing = false;

function linkHost(url) {
    try { const u = new URL(url); return u.host; } catch (e) { return url; }
}

function renderLinks() {
    const el = document.getElementById('links');
    if (!linksData.length) {
        el.innerHTML = `<div class="sm:col-span-2 lg:col-span-4 text-sm text-gray-400 text-center py-6 border border-dashed border-gray-600 rounded-lg">
            Nog geen diensten. Klik op <strong>+ Toevoegen</strong> om je eerste link te maken (bv. CasaOS, NPM of Syncthing).</div>`;
        return;
    }
    const btn = 'px-2 py-1 rounded text-xs border border-gray-500 text-gray-300 hover:bg-gray-600';
    el.innerHTML = linksData.map((l, i) => {
        const st = l.status;
        let dot = 'bg-gray-500', label = l.check_enabled ? 'controleren…' : 'geen check';
        if (l.check_enabled && st) {
            dot = st.up ? 'bg-green-500' : 'bg-red-500';
            label = st.up ? `online · ${st.ms} ms` : `offline${st.error ? ' · ' + st.error : st.code ? ' · HTTP ' + st.code : ''}`;
        }
        const icon = l.icon ? esc(l.icon) : esc(l.name.trim().charAt(0).toUpperCase());
        const inner = `
            <span class="w-10 h-10 rounded-lg bg-gray-700 flex items-center justify-center text-lg font-bold shrink-0">${icon}</span>
            <span class="min-w-0 flex-1">
                <span class="block font-semibold text-sm text-white truncate">${esc(l.name)}</span>
                <span class="block text-xs text-gray-500 truncate">${esc(l.description || linkHost(l.url))}</span>
                <span class="flex items-center gap-1.5 text-xs text-gray-400 mt-0.5"><span class="w-2 h-2 rounded-full ${dot}"></span>${esc(label)}</span>
            </span>`;
        if (!linksEditing) {
            return `<a href="${esc(safeUrl(l.url))}" target="_blank" rel="noopener noreferrer"
                       class="flex items-center gap-3 bg-gray-700/30 hover:bg-gray-700 p-3 rounded-lg transition">${inner}</a>`;
        }
        return `<div class="bg-gray-700/30 p-3 rounded-lg border border-dashed border-gray-600">
            <div class="flex items-center gap-3">${inner}</div>
            <div class="flex flex-wrap gap-1 mt-3">
                <button data-action="link-move" data-id="${l.id}" data-dir="up" class="${btn}" ${i === 0 ? 'disabled' : ''} aria-label="Naar voren">←</button>
                <button data-action="link-move" data-id="${l.id}" data-dir="down" class="${btn}" ${i === linksData.length - 1 ? 'disabled' : ''} aria-label="Naar achteren">→</button>
                <button data-action="link-edit" data-id="${l.id}" class="${btn}">Wijzigen</button>
                <button data-action="link-delete" data-id="${l.id}" class="${btn} text-red-300">Verwijderen</button>
            </div>
        </div>`;
    }).join('');
}

async function loadLinks() {
    const { ok, data } = await api('/api/links');
    if (ok) { linksData = data.data; renderLinks(); }
}

async function linkForm(link) {
    const body = document.createElement('div');
    const input = 'w-full bg-gray-900 border border-gray-600 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-blue-500';
    body.innerHTML = `
        <div class="space-y-3 text-sm">
            <label class="block"><span class="text-gray-400">Naam *</span><input data-f="name" maxlength="60" class="${input}" placeholder="Bv. CasaOS"></label>
            <label class="block"><span class="text-gray-400">URL *</span><input data-f="url" maxlength="500" class="${input}" placeholder="https://… of http://192.168.0.157:81"></label>
            <div class="grid grid-cols-3 gap-3">
                <label class="block"><span class="text-gray-400">Icoon</span><input data-f="icon" maxlength="8" class="${input}" placeholder="🏠"></label>
                <label class="block col-span-2"><span class="text-gray-400">Beschrijving</span><input data-f="description" maxlength="120" class="${input}" placeholder="optioneel"></label>
            </div>
            <label class="flex items-center gap-2 text-gray-300"><input type="checkbox" data-f="check_enabled"> Controleren of de dienst online is</label>
            <label class="flex items-center gap-2 text-gray-300"><input type="checkbox" data-f="verify_tls"> TLS-certificaat controleren <span class="text-gray-500">(uitzetten voor eigen certificaten)</span></label>
            <p data-err class="text-red-300 hidden"></p>
        </div>`;
    const f = k => body.querySelector(`[data-f="${k}"]`);
    const cur = link || { check_enabled: 1, verify_tls: 1 };
    ['name', 'url', 'icon', 'description'].forEach(k => { f(k).value = cur[k] || ''; });
    f('check_enabled').checked = !!cur.check_enabled;
    f('verify_tls').checked = !!cur.verify_tls;

    while (true) {
        const choice = await openModal({
            title: link ? `${link.name} wijzigen` : 'Dienst toevoegen', body,
            actions: [{ label: 'Annuleren', value: false }, { label: 'Opslaan', value: true, style: 'primary' }],
            onOpen: () => f('name').focus(),
        });
        if (!choice) return;
        const payload = {
            name: f('name').value, url: f('url').value.trim(), icon: f('icon').value, description: f('description').value,
            check_enabled: f('check_enabled').checked, verify_tls: f('verify_tls').checked,
        };
        const { ok, data } = await api(link ? `/api/links/${link.id}` : '/api/links', { method: link ? 'PUT' : 'POST', body: payload });
        if (ok) { toast(data.message, 'success'); await loadLinks(); setTimeout(loadLinks, 6000); return; }
        // Fout: formulier opnieuw tonen met de melding
        const err = body.querySelector('[data-err]');
        err.textContent = data.message; err.classList.remove('hidden');
    }
}

onAction('link-add', () => linkForm(null));
onAction('link-edit', btn => linkForm(linksData.find(l => l.id === Number(btn.dataset.id))));
onAction('links-edit', btn => {
    linksEditing = !linksEditing;
    btn.textContent = linksEditing ? 'Klaar' : 'Bewerken';
    btn.setAttribute('aria-pressed', linksEditing);
    renderLinks();
});
onAction('link-move', async btn => {
    await api(`/api/links/${btn.dataset.id}/move/${btn.dataset.dir}`, { method: 'POST' });
    loadLinks();
});
onAction('link-delete', async btn => {
    const link = linksData.find(l => l.id === Number(btn.dataset.id));
    if (!link || !await confirmModal('Dienst verwijderen?', `${link.name} (${link.url}) verwijderen?`, 'Verwijderen')) return;
    const { ok, data } = await api(`/api/links/${link.id}`, { method: 'DELETE' });
    toast(data.message, ok ? 'success' : 'error');
    loadLinks();
});

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------

poll(loadLinks, 30000);
poll(updateMetrics, 2000);
poll(loadHistory, 60000);
poll(async () => { await updateContainers(); await updateContainerStats(); }, 15000);
poll(updateProcesses, 10000);
checkUpdates(false);
refreshUpdateJob();
