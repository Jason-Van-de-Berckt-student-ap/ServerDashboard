'use strict';

// ---------------------------------------------------------------------------
// Firewallpagina (ufw)
// ---------------------------------------------------------------------------

let fw = null;

function fwBadge(text, kind) {
    const cls = {
        ok: 'bg-green-900/50 text-green-300 border-green-700',
        warn: 'bg-yellow-900/50 text-yellow-200 border-yellow-700',
        bad: 'bg-red-900/50 text-red-300 border-red-700',
        info: 'bg-gray-700 text-gray-300 border-gray-600',
    }[kind];
    return `<span class="text-xs px-2 py-0.5 rounded border ${cls} whitespace-nowrap">${esc(text)}</span>`;
}

function warning(html, kind = 'warn') {
    const cls = kind === 'bad' ? 'border-red-600 bg-red-900/30' : 'border-yellow-600 bg-yellow-900/20';
    return `<div class="border-l-4 ${cls} rounded-lg px-4 py-3 text-sm text-gray-200">${html}</div>`;
}

const ACTION_LABEL = { allow: ['Toestaan', 'ok'], limit: ['Rate-limit', 'ok'], deny: ['Blokkeren', 'bad'], reject: ['Weigeren', 'bad'] };

function blockedOnEnable() {
    return fw.host_ports.filter(p => !p.allowed_by.length && !p.ssh);
}

function renderStatus() {
    document.getElementById('fw-badge').innerHTML = fw.active ? fwBadge('Actief', 'ok') : fwBadge('Uitgeschakeld', 'bad');
    const d = fw.defaults;
    const pol = v => ({ drop: 'blokkeren', deny: 'blokkeren', reject: 'weigeren', accept: 'toestaan', allow: 'toestaan' }[v] || v || '?');
    document.getElementById('fw-defaults').innerHTML =
        `Standaard: inkomend <strong class="text-white">${esc(pol(d.input))}</strong>, uitgaand <strong class="text-white">${esc(pol(d.output))}</strong>` +
        ` · SSH-poort <span class="font-mono text-white">${fw.ssh_port}</span> ${fw.ssh_allowed ? fwBadge('toegestaan', 'ok') : fwBadge('geen regel', 'warn')}`;
    document.getElementById('fw-enable').classList.toggle('hidden', fw.active);
    document.getElementById('fw-disable').classList.toggle('hidden', !fw.active);

    const w = [];
    if (!fw.active) {
        w.push(warning('De firewall staat uit: alles wat op de host luistert is bereikbaar vanaf je LAN en VPN (en van internet als je router het doorstuurt).', 'bad'));
        const blocked = blockedOnEnable();
        if (blocked.length) {
            w.push(warning(`Bij inschakelen worden deze diensten geblokkeerd, tenzij je eerst een regel toevoegt: ` +
                blocked.map(p => `<span class="font-mono">${p.port}/${p.proto}</span> (${esc(p.process || '?')})`).join(', ') + '.'));
        }
    }
    if (fw.nftables_enabled) {
        w.push(warning('<strong>nftables.service</strong> staat aan met een configuratie die bij het opstarten alle firewallregels kan wissen (<code>flush ruleset</code>). ' +
            'Schakel het uit als je ufw gebruikt: <code class="font-mono">sudo systemctl disable --now nftables</code>'));
    }
    if (fw.active && !['drop', 'deny', 'reject'].includes(fw.defaults.input)) {
        w.push(warning('Inkomend verkeer wordt standaard toegestaan; regels om poorten "open te zetten" hebben dan weinig effect.'));
    }
    document.getElementById('fw-warnings').innerHTML = w.join('');
}

function renderSources() {
    const sel = document.getElementById('fw-source');
    const current = sel.value;
    sel.innerHTML = fw.sources.map(s => `<option value="${esc(s.key)}">${esc(s.label)}</option>`).join('') +
        '<option value="custom">Eigen IP-adres of subnet…</option>';
    const lan = fw.sources.find(s => s.key.startsWith('if:'));
    sel.value = [...sel.options].some(o => o.value === current) ? current : (lan ? lan.key : 'any');
    toggleCustom();
}

function toggleCustom() {
    document.getElementById('fw-custom-wrap').classList.toggle('hidden', document.getElementById('fw-source').value !== 'custom');
}

function renderHostPorts() {
    const lan = fw.sources.find(s => s.key.startsWith('if:'));
    const rows = fw.host_ports.map(p => {
        const state = p.allowed_by.length
            ? fwBadge(`toegestaan: ${p.allowed_by.join(', ')}`, 'ok')
            : p.ssh ? fwBadge('SSH, wordt automatisch toegestaan', 'info')
            : fwBadge(fw.active ? 'geblokkeerd' : 'geblokkeerd na inschakelen', fw.active ? 'info' : 'warn');
        const btn = (key, label, title) => `<button data-action="fw-quick" data-port="${p.port}" data-proto="${p.proto}" data-source="${esc(key)}" data-name="${esc(p.process || '')}" class="bg-gray-700 hover:bg-gray-600 text-white px-2 py-1 rounded text-xs font-semibold" title="${esc(title)}">${label}</button>`;
        const docker = fw.sources.find(s => s.key === 'docker');
        const quick = p.allowed_by.length || p.ssh ? '' : `
            <div class="flex gap-1 justify-end">
                ${p.docker_only && docker ? btn('docker', 'Docker', `Toestaan vanaf ${docker.label}`) : `
                ${lan ? btn(lan.key, 'LAN', `Toestaan vanaf ${lan.label}`) : ''}
                ${btn('any', 'Overal', 'Toestaan vanaf overal')}`}
            </div>`;
        return `<tr class="border-b border-gray-700/50 align-middle">
            <td class="py-2 pr-3 font-mono text-white whitespace-nowrap">${p.port}<span class="text-gray-500">/${p.proto}</span></td>
            <td class="py-2 pr-3 text-gray-300">${esc(p.process || '?')}<div class="text-xs text-gray-500">${esc(p.scope)}</div></td>
            <td class="py-2 pr-3">${state}</td>
            <td class="py-2">${quick}</td>
        </tr>`;
    }).join('');
    document.getElementById('fw-host').innerHTML = rows ? `<table class="w-full text-sm">
        <thead><tr class="text-left text-xs text-gray-500 uppercase tracking-wider border-b border-gray-700">
            <th class="py-2 pr-3 font-semibold">Poort</th><th class="py-2 pr-3 font-semibold">Programma</th>
            <th class="py-2 pr-3 font-semibold">Status</th><th class="py-2 font-semibold text-right">Snel toestaan</th></tr></thead>
        <tbody>${rows}</tbody></table>` : '<div class="text-gray-500 text-sm">Geen diensten gevonden die buiten localhost luisteren.</div>';
}

function renderRules() {
    const rows = fw.rules.map((r, i) => {
        const [label, kind] = ACTION_LABEL[r.action] || [r.action || '?', 'info'];
        const port = r.app ? esc(r.app) : r.port ? `${esc(r.port)}${r.proto ? '/' + esc(r.proto) : ''}` : 'alle poorten';
        const del = r.protected
            ? `<span class="text-xs text-gray-500" title="Enige regel die SSH toestaat">🔒 beschermd</span>`
            : `<button data-action="fw-delete" data-index="${i}" class="text-red-400 hover:text-red-300 text-xs font-semibold">Verwijderen</button>`;
        return `<tr class="border-b border-gray-700/50">
            <td class="py-2 pr-3">${fwBadge(label, kind)}${r.route ? ' <span class="text-xs text-gray-500">route</span>' : ''}${r.direction === 'out' ? ' <span class="text-xs text-gray-500">uitgaand</span>' : ''}</td>
            <td class="py-2 pr-3 font-mono text-white whitespace-nowrap">${port}</td>
            <td class="py-2 pr-3 text-gray-300">${esc(r.source_label)}</td>
            <td class="py-2 pr-3 text-gray-400">${esc(r.comment || '')}</td>
            <td class="py-2 text-right whitespace-nowrap">${del}</td>
        </tr>`;
    }).join('');
    document.getElementById('fw-rules').innerHTML = rows ? `<table class="w-full text-sm">
        <thead><tr class="text-left text-xs text-gray-500 uppercase tracking-wider border-b border-gray-700">
            <th class="py-2 pr-3 font-semibold">Actie</th><th class="py-2 pr-3 font-semibold">Poort</th>
            <th class="py-2 pr-3 font-semibold">Vanaf</th><th class="py-2 pr-3 font-semibold">Omschrijving</th><th class="py-2"></th></tr></thead>
        <tbody>${rows}</tbody></table>` : '<div class="text-gray-500 text-sm">Nog geen regels.</div>';
}

function renderDocker() {
    // tcp en udp van dezelfde poort samenvoegen tot één regel
    const merged = [];
    const byKey = {};
    fw.docker_ports.forEach(p => {
        const key = `${p.container}|${p.host_ip}|${p.host_port}|${p.container_port}`;
        if (byKey[key]) { byKey[key].proto += `+${p.proto}`; return; }
        byKey[key] = { ...p };
        merged.push(byKey[key]);
    });
    const rows = merged.map(p => {
        const everywhere = ['0.0.0.0', '::', ''].includes(p.host_ip);
        return `<tr class="border-b border-gray-700/50">
            <td class="py-2 pr-3 text-white">${esc(p.container)}</td>
            <td class="py-2 pr-3 font-mono text-gray-300 whitespace-nowrap">${everywhere ? '' : esc(p.host_ip) + ':'}${p.host_port} → ${p.container_port}/${esc(p.proto)}</td>
            <td class="py-2">${everywhere ? fwBadge('alle interfaces', 'warn') : p.host_ip.startsWith('127.') ? fwBadge('alleen lokaal', 'ok') : fwBadge(`alleen ${p.host_ip}`, 'info')}</td>
        </tr>`;
    }).join('');
    document.getElementById('fw-docker').innerHTML = rows ? `<table class="w-full text-sm">
        <thead><tr class="text-left text-xs text-gray-500 uppercase tracking-wider border-b border-gray-700">
            <th class="py-2 pr-3 font-semibold">Container</th><th class="py-2 pr-3 font-semibold">Poort</th><th class="py-2 font-semibold">Bereikbaar op</th></tr></thead>
        <tbody>${rows}</tbody></table>` : '<div class="text-gray-500 text-sm">Geen gepubliceerde poorten.</div>';
}

async function loadFirewall() {
    const { ok, data } = await api('/api/firewall');
    if (!ok) {
        const msg = `<div class="text-red-400 text-sm">${esc(data.message || 'Laden mislukt')}</div>`;
        document.getElementById('fw-defaults').innerHTML = msg;
        ['fw-host', 'fw-rules', 'fw-docker'].forEach(id => { document.getElementById(id).innerHTML = msg; });
        return;
    }
    fw = data;
    renderStatus();
    renderSources();
    renderHostPorts();
    renderRules();
    renderDocker();
}

// ---------------------------------------------------------------------------
// Acties
// ---------------------------------------------------------------------------

async function addRule(body, btn) {
    await busy(btn, async () => {
        const { ok, data } = await api('/api/firewall/rule', { method: 'POST', body });
        toast(data.message, ok ? 'success' : 'error');
        if (ok) await loadFirewall();
    });
    return true;
}

async function submitForm(btn) {
    const body = {
        port: document.getElementById('fw-port').value.trim(),
        proto: document.getElementById('fw-proto').value,
        source: document.getElementById('fw-source').value,
        custom: document.getElementById('fw-custom').value.trim(),
        action: document.getElementById('fw-action').value,
        comment: document.getElementById('fw-comment').value.trim(),
    };
    if (!/^\d{1,5}(:\d{1,5})?$/.test(body.port)) { toast('Vul een poort in, bv. 8080 of 25500:25600', 'warning'); return; }
    if (body.source === 'custom' && !body.custom) { toast('Vul een IP-adres of subnet in', 'warning'); return; }
    if (body.source === 'any' && body.action !== 'deny' &&
        !await confirmModal('Poort voor iedereen openzetten?', `Poort ${body.port} wordt bereikbaar vanaf overal, ook vanaf internet als je router hem doorstuurt.`, 'Openzetten')) return;
    await addRule(body, btn);
    if (fw) {
        document.getElementById('fw-port').value = '';
        document.getElementById('fw-comment').value = '';
    }
}

onAction('fw-add', btn => submitForm(btn));
document.getElementById('fw-form').addEventListener('submit', e => {
    e.preventDefault();
    submitForm(document.querySelector('[data-action="fw-add"]'));
});

onAction('fw-source', toggleCustom);

onAction('fw-quick', async btn => {
    const src = fw.sources.find(s => s.key === btn.dataset.source);
    const where = btn.dataset.source === 'any' ? 'overal (ook internet als je router hem doorstuurt)' : (src ? src.label : btn.dataset.source);
    if (!await confirmModal(`Poort ${btn.dataset.port}/${btn.dataset.proto} toestaan?`, `${btn.dataset.name || 'Deze dienst'} op poort ${btn.dataset.port}/${btn.dataset.proto} wordt bereikbaar vanaf ${where}.`, 'Toestaan', 'primary')) return;
    const comment = (btn.dataset.name || '').replace(/[^\w .,:/()+&@#-]/g, '').slice(0, 60);
    await addRule({ port: btn.dataset.port, proto: btn.dataset.proto || 'tcp', source: btn.dataset.source, action: 'allow', comment }, btn);
});

onAction('fw-delete', async btn => {
    const r = fw.rules[Number(btn.dataset.index)];
    if (!r) return;
    if (!await confirmModal('Regel verwijderen?', r.spec, 'Verwijderen')) return;
    await busy(btn, async () => {
        const { ok, data } = await api('/api/firewall/delete', { method: 'POST', body: { spec: r.spec } });
        toast(data.message, ok ? 'success' : 'error');
        if (ok) await loadFirewall();
    });
});

onAction('fw-enable', async btn => {
    const blocked = blockedOnEnable();
    const msg = `Inkomend verkeer naar de host wordt geblokkeerd, behalve wat in de regels staat.` +
        (fw.ssh_allowed ? '' : ` Er wordt automatisch een regel voor SSH (poort ${fw.ssh_port}) toegevoegd.`) +
        (blocked.length ? ` Niet meer bereikbaar: ${blocked.map(p => `${p.port}/${p.proto} (${p.process || '?'})`).join(', ')}.` : '');
    if (!await confirmModal('Firewall inschakelen?', msg, 'Inschakelen', 'primary')) return;
    await busy(btn, async () => {
        const { ok, data } = await api('/api/firewall/enable', { method: 'POST' });
        toast(data.message, ok ? 'success' : 'error');
        await loadFirewall();
    });
});

onAction('fw-disable', async btn => {
    if (!await confirmModal('Firewall uitschakelen?', 'Alle diensten op de host worden dan weer bereikbaar vanaf je LAN en VPN.', 'Uitschakelen')) return;
    await busy(btn, async () => {
        const { ok, data } = await api('/api/firewall/disable', { method: 'POST' });
        toast(data.message, ok ? 'success' : 'error');
        await loadFirewall();
    });
});

onAction('fw-refresh', btn => busy(btn, loadFirewall));

loadFirewall();
