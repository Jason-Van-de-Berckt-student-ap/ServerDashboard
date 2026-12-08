'use strict';

// ---------------------------------------------------------------------------
// Netwerkpagina: verkeersstroom, Docker-netwerken en host-interfaces.
// Alles wordt als SVG/HTML-string opgebouwd met esc() rond elke waarde uit de API.
// Kleuren gaan via data-color + applyColors(): style-attributen zijn door de CSP verboden.
// ---------------------------------------------------------------------------

const NET_PALETTE = ['#3987e5', '#22a06b', '#a855f7', '#e2b203', '#14b8a6', '#ec4899', '#d95926', '#8b5cf6', '#84cc16', '#06b6d4'];
const NET_GRAY = '#6b7280';
const SVG_NS = 'http://www.w3.org/2000/svg';

let netData = null;
let netColors = {};
let prevCounters = null;
let rates = {};

function applyColors(root) {
    root.querySelectorAll('[data-color]').forEach(el => {
        const c = el.dataset.color;
        if (!/^#[0-9a-f]{6}$/i.test(c)) return;
        if (el instanceof SVGElement) {
            if (el.dataset.colorProp === 'fill') el.setAttribute('fill', c);
            else el.setAttribute('stroke', c);
        } else {
            el.style.background = c;
        }
    });
}

function assignNetworkColors(networks) {
    netColors = {};
    const used = networks.filter(n => n.containers.length && !['host', 'none'].includes(n.name))
        .sort((a, b) => b.containers.length - a.containers.length || a.name.localeCompare(b.name));
    used.forEach((n, i) => { netColors[n.name] = NET_PALETTE[i % NET_PALETTE.length]; });
    netColors.host = NET_GRAY;
}

function containerColor(c) {
    if (!c) return NET_GRAY;
    if (c.mode === 'host') return NET_GRAY;
    const nets = c.networks.map(n => n.name);
    const main = nets.find(n => n !== 'bridge' && netColors[n]) || nets.find(n => netColors[n]);
    return netColors[main] || NET_GRAY;
}

function truncate(text, max) {
    text = String(text ?? '');
    return text.length > max ? text.slice(0, Math.max(1, max - 1)) + '…' : text;
}

function rateText(bytesPerSec) {
    if (bytesPerSec == null) return '…';
    return formatSpeed(bytesPerSec);
}

// ---------------------------------------------------------------------------
// Generieke SVG-kolommenlayout
// nodes: {id, col, label, sub, color, kind, status, order}
// edges: {from, to, kind, title}
// ---------------------------------------------------------------------------

function layoutColumns(nodes, edges, { colX, colW, nodeH, gap, top = 34 }) {
    const byCol = {};
    nodes.forEach(n => { (byCol[n.col] = byCol[n.col] || []).push(n); });
    const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
    const cols = Object.keys(byCol).map(Number).sort((a, b) => a - b);

    // De kolom met de meeste blokken bepaalt de volgorde; die stapelen we gewoon.
    const anchor = cols.reduce((best, c) => (byCol[c].length > (byCol[best] || []).length ? c : best), cols[0]);
    const place = (list, desired) => {
        let bottom = top - gap;
        list.forEach(n => {
            const want = desired ? desired(n) - nodeH / 2 : bottom + gap;
            n.y = Math.max(bottom + gap, want);
            bottom = n.y + nodeH;
        });
    };
    byCol[anchor].sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
    place(byCol[anchor]);

    const neighbours = (n, dir) => edges
        .filter(e => (dir > 0 ? e.from === n.id : e.to === n.id))
        .map(e => byId[dir > 0 ? e.to : e.from])
        .filter(m => m && m.y != null);
    const center = list => list.reduce((s, m) => s + m.y + nodeH / 2, 0) / list.length;

    // Naar rechts en naar links: elk blok zo dicht mogelijk bij het gemiddelde van zijn buren
    const sweep = (colList, dir) => {
        colList.forEach(c => {
            const list = byCol[c];
            list.forEach(n => {
                const nb = neighbours(n, -dir).length ? neighbours(n, -dir) : neighbours(n, dir);
                n._want = nb.length ? center(nb) : null;
            });
            list.sort((a, b) => (a._want ?? 1e9) - (b._want ?? 1e9) || (a.order ?? 0) - (b.order ?? 0));
            place(list, n => n._want ?? -1e9);
        });
    };
    sweep(cols.filter(c => c > anchor), 1);
    sweep(cols.filter(c => c < anchor).reverse(), -1);

    nodes.forEach(n => { n.x = colX[n.col]; n.w = colW[n.col]; n.h = nodeH; });
    const height = Math.max(...nodes.map(n => n.y + nodeH), top + nodeH) + 12;
    return { byId, height };
}

function edgePath(a, b) {
    const x1 = a.x + a.w, y1 = a.y + a.h / 2;
    const x2 = b.x, y2 = b.y + b.h / 2;
    const dx = Math.max(30, (x2 - x1) * 0.5);
    return `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
}

function renderGraph(container, { nodes, edges, width, colX, colW, headers, nodeH = 36, gap = 10, onSelect, frames = [] }) {
    if (!nodes.length) { container.innerHTML = '<div class="text-gray-500 text-sm">Niets om te tonen.</div>'; return; }
    const { byId, height } = layoutColumns(nodes, edges, { colX, colW, nodeH, gap });

    const charW = nodeH >= 34 ? 6.7 : 6.2;
    const headerSvg = headers.map((h, i) => h ? `<text x="${colX[i]}" y="14" class="nm-header">${esc(h)}</text>` : '').join('');

    const frameSvg = frames.map(f => {
        const members = nodes.filter(n => f.cols.includes(n.col));
        if (!members.length) return '';
        const x = Math.min(...members.map(n => n.x)) - 8;
        const y = Math.min(...members.map(n => n.y)) - 22;
        const r = Math.max(...members.map(n => n.x + n.w)) + 8;
        const b = Math.max(...members.map(n => n.y + n.h)) + 8;
        return `<g class="nm-frame"><rect x="${x}" y="${y}" width="${r - x}" height="${b - y}" rx="12"></rect>
            <text x="${x + 10}" y="${y + 15}">${esc(f.label)}</text></g>`;
    }).join('');

    const edgeSvg = edges.map((e, i) => {
        const a = byId[e.from], b = byId[e.to];
        if (!a || !b) return '';
        const colorAttr = e.color ? ` data-color="${esc(e.color)}"` : '';
        return `<path d="${edgePath(a, b)}" class="nm-edge nm-edge-${esc(e.kind)}" data-edge="${i}"${colorAttr}><title>${esc(e.title || '')}</title></path>`;
    }).join('');

    const nodeSvg = nodes.map(n => {
        const maxChars = Math.floor((n.w - 22) / charW);
        const subChars = Math.floor((n.w - 22) / 5.6);
        const status = n.status ? `<circle cx="${n.x + n.w - 10}" cy="${n.y + 10}" r="3.5" class="nm-status nm-status-${n.status === 'running' ? 'up' : 'down'}"><title>${esc(n.status)}</title></circle>` : '';
        const textY = n.sub ? n.y + n.h / 2 - 3 : n.y + n.h / 2 + 4;
        return `<g class="nm-node nm-node-${esc(n.kind)}${n.highlight ? ' nm-node-hl' : ''}" data-node="${esc(n.id)}" tabindex="0" role="button" aria-label="${esc(n.label)}">
            <rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="8" class="nm-box"></rect>
            <rect x="${n.x}" y="${n.y}" width="5" height="${n.h}" rx="2" data-color="${esc(n.color || NET_GRAY)}" data-color-prop="fill" class="nm-bar"></rect>
            <text x="${n.x + 13}" y="${textY}" class="nm-label">${esc(truncate(n.label, maxChars))}</text>
            ${n.sub ? `<text x="${n.x + 13}" y="${n.y + n.h / 2 + 10}" class="nm-sub">${esc(truncate(n.sub, subChars))}</text>` : ''}
            ${status}
            <title>${esc(n.tooltip || [n.label, n.sub].filter(Boolean).join('\n'))}</title>
        </g>`;
    }).join('');

    container.innerHTML = `<svg viewBox="0 0 ${width} ${height}" width="${width}" class="nm-svg" role="img" aria-label="${esc(headers.filter(Boolean).join(' → '))}">
        ${headerSvg}${frameSvg}<g>${edgeSvg}</g><g>${nodeSvg}</g></svg>`;
    applyColors(container);

    // Hover/focus: alleen het pad van en naar dit blok tonen
    const svg = container.querySelector('svg');
    const adj = {};
    edges.forEach((e, i) => {
        (adj[e.from] = adj[e.from] || []).push({ to: e.to, i, dir: 1 });
        (adj[e.to] = adj[e.to] || []).push({ to: e.from, i, dir: -1 });
    });
    const connected = id => {
        const nodesOn = new Set([id]), edgesOn = new Set();
        for (const dir of [1, -1]) {
            const stack = [id];
            while (stack.length) {
                const cur = stack.pop();
                (adj[cur] || []).filter(a => a.dir === dir).forEach(a => {
                    edgesOn.add(a.i);
                    if (!nodesOn.has(a.to)) { nodesOn.add(a.to); stack.push(a.to); }
                });
            }
        }
        return { nodesOn, edgesOn };
    };
    const highlight = id => {
        if (!id) { svg.classList.remove('nm-focus'); return; }
        const { nodesOn, edgesOn } = connected(id);
        svg.classList.add('nm-focus');
        svg.querySelectorAll('[data-node]').forEach(el => el.classList.toggle('nm-on', nodesOn.has(el.dataset.node)));
        svg.querySelectorAll('[data-edge]').forEach(el => el.classList.toggle('nm-on', edgesOn.has(Number(el.dataset.edge))));
    };
    let pinned = null;
    svg.addEventListener('mouseover', e => { const g = e.target.closest('[data-node]'); if (g && !pinned) highlight(g.dataset.node); });
    svg.addEventListener('mouseleave', () => { if (!pinned) highlight(null); });
    const select = g => {
        const id = g.dataset.node;
        pinned = pinned === id ? null : id;
        highlight(pinned);
        svg.querySelectorAll('[data-node]').forEach(el => el.classList.toggle('nm-selected', el.dataset.node === pinned));
        if (onSelect) onSelect(pinned ? byId[pinned] : null);
    };
    svg.addEventListener('click', e => { const g = e.target.closest('[data-node]'); if (g) select(g); });
    svg.addEventListener('keydown', e => {
        const g = e.target.closest('[data-node]');
        if (g && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); select(g); }
    });
}

// ---------------------------------------------------------------------------
// Verkeersstroom
// ---------------------------------------------------------------------------

const VIA_TEXT = {
    'docker-dns': 'intern Docker-netwerk',
    'container-ip': 'intern Docker-netwerk (IP)',
    'published-port': 'via de host (gepubliceerde poort)',
    'host': 'dienst op de host',
    'external': 'ander apparaat',
};

function edgeKindForTarget(t) {
    if (t.via === 'docker-dns' || t.via === 'container-ip') return 'docker';
    if (t.via === 'published-port' || t.via === 'host') return 'host';
    return 'external';
}

function buildFlow(data, showDirect) {
    const nodes = [], edges = [];
    const containers = Object.fromEntries(data.containers.map(c => [c.name, c]));
    const routes = data.npm.routes;
    const streams = data.npm.streams;
    const redirects = data.npm.redirects;
    const add = n => { if (!nodes.find(m => m.id === n.id)) nodes.push(n); return n.id; };

    const isCf = r => Object.values(r.dns).some(d => d.cloudflare);
    const anyCf = routes.some(isCf);
    const anyDirect = routes.some(r => !isCf(r)) || streams.length || redirects.length;

    if (routes.length || streams.length || redirects.length) {
        add({ id: 'src:internet', col: 0, label: 'Internet', sub: 'bezoekers', kind: 'source', color: '#9ca3af',
              info: { type: 'internet' } });
    }
    if (anyCf) {
        add({ id: 'edge:cf', col: 1, label: 'Cloudflare', sub: 'proxy + DNS', kind: 'cloudflare', color: '#f6821f',
              info: { type: 'cloudflare' } });
        edges.push({ from: 'src:internet', to: 'edge:cf', kind: 'cf', title: 'DNS wijst naar Cloudflare' });
    }
    if (anyDirect) {
        add({ id: 'edge:direct', col: 1, label: 'Rechtstreeks', sub: 'DNS → jouw IP', kind: 'direct', color: '#3987e5',
              info: { type: 'direct' } });
        edges.push({ from: 'src:internet', to: 'edge:direct', kind: 'direct', title: 'DNS wijst rechtstreeks naar je eigen IP' });
    }

    const serviceNode = (t, order) => {
        if (t.type === 'container') {
            const c = containers[t.name];
            return add({ id: `svc:c:${t.name}`, col: 3, label: t.name, sub: c ? (c.image || '').split('@')[0] : 'container',
                         kind: 'container', color: containerColor(c), status: c ? c.status : null, order,
                         highlight: data.npm.container === t.name, info: { type: 'container', name: t.name } });
        }
        if (t.type === 'host') {
            return add({ id: `svc:h:${t.name}`, col: 3, label: t.name, sub: 'dienst op de host', kind: 'host', color: NET_GRAY, order,
                         info: { type: 'host', name: t.name } });
        }
        return add({ id: `svc:x:${t.name}`, col: 3, label: t.name, sub: t.detail, kind: 'external', color: '#9ca3af', order,
                     info: { type: 'external', name: t.name, detail: t.detail } });
    };

    routes.forEach((r, i) => {
        const id = add({ id: `route:${r.id}`, col: 2, order: (isCf(r) ? 0 : 1000) + i,
                         label: r.domains[0] + (r.domains.length > 1 ? ` +${r.domains.length - 1}` : ''),
                         sub: `${r.ssl ? '🔒 ' : ''}→ ${r.host}:${r.port}`, kind: 'route', color: isCf(r) ? '#f6821f' : '#3987e5',
                         tooltip: r.domains.join('\n'), info: { type: 'route', route: r } });
        edges.push({ from: isCf(r) ? 'edge:cf' : 'edge:direct', to: id, kind: isCf(r) ? 'cf' : 'direct',
                     title: `${r.domains[0]} → Nginx Proxy Manager (poort ${r.ssl ? '443' : '80'})` });
        const svc = serviceNode(r.target, i);
        edges.push({ from: id, to: svc, kind: edgeKindForTarget(r.target), title: `${r.scheme}://${r.host}:${r.port} — ${VIA_TEXT[r.target.via] || r.target.detail}` });
    });

    streams.forEach((s, i) => {
        const id = add({ id: `stream:${s.id}:${s.listen}:${s.proto}`, col: 2, order: 2000 + i, label: `${s.proto.toUpperCase()} :${s.listen}`,
                         sub: `stream → ${s.host}:${s.port}`, kind: 'stream', color: '#3987e5', info: { type: 'stream', stream: s } });
        edges.push({ from: 'edge:direct', to: id, kind: 'direct', title: `Poort ${s.listen} (${s.proto}) op NPM` });
        const svc = serviceNode(s.target, 100 + i);
        edges.push({ from: id, to: svc, kind: edgeKindForTarget(s.target), title: `${s.host}:${s.port} — ${VIA_TEXT[s.target.via] || s.target.detail}` });
    });

    redirects.forEach((r, i) => {
        const id = add({ id: `redir:${r.id}`, col: 2, order: 3000 + i, label: r.domains[0], sub: `↪ ${r.target}`, kind: 'redirect',
                         color: '#9ca3af', info: { type: 'redirect', redirect: r } });
        edges.push({ from: 'edge:direct', to: id, kind: 'direct', title: 'Doorverwijzing' });
    });

    if (showDirect) {
        const local = data.host.interfaces.filter(i => ['physical', 'wireguard', 'netbird', 'tailscale', 'vpn'].includes(i.kind) && i.addresses.length);
        add({ id: 'src:local', col: 0, label: 'LAN & VPN', sub: local.map(i => i.name).join(', ') || 'lokaal netwerk', kind: 'source',
              color: '#9ca3af', info: { type: 'local', interfaces: local } });
        data.containers.forEach((c, i) => {
            const open = c.ports.filter(p => !p.host_ip.startsWith('127.') && p.host_ip !== '::1');
            if (!open.length || c.status !== 'running') return;
            const svc = serviceNode({ type: 'container', name: c.name }, 500 + i);
            edges.push({ from: 'src:local', to: svc, kind: 'lan',
                         title: `Direct: ${open.map(p => `${p.host_ip === '0.0.0.0' || p.host_ip === '::' ? '' : p.host_ip}:${p.host_port}/${p.proto}`).join(', ')}` });
        });
        (data.host_services || []).forEach((s, i) => {
            const name = s.process || `poort ${s.port}`;
            const svc = add({ id: `svc:h:${name}`, col: 3, label: name, sub: 'dienst op de host', kind: 'host', color: NET_GRAY,
                              order: 800 + i, info: { type: 'host', name } });
            if (!edges.find(e => e.from === 'src:local' && e.to === svc)) {
                edges.push({ from: 'src:local', to: svc, kind: 'lan', title: `Direct: poort(en) op de host` });
            }
        });
    }
    return { nodes, edges };
}

function renderFlow() {
    const el = document.getElementById('flow');
    if (!netData.npm.available) {
        el.innerHTML = `<div class="text-yellow-300 text-sm">De configuratie van Nginx Proxy Manager is niet gevonden. Stel <code>NPM_DATA_DIR</code> in (nu: de standaardmap).</div>`;
        return;
    }
    const showDirect = document.getElementById('flow-direct').checked;
    const { nodes, edges } = buildFlow(netData, showDirect);
    const npmLabel = `Nginx Proxy Manager${netData.npm.container ? ` · ${netData.npm.container}` : ''}`;
    renderGraph(el, {
        nodes, edges, width: 1060,
        colX: [0, 170, 360, 730], colW: [130, 140, 280, 320],
        headers: ['Bron', 'Ingang', '', 'Dienst'],
        frames: [{ cols: [2], label: npmLabel }],
        onSelect: showFlowDetail,
    });
    renderFlowLegend();
    showFlowDetail(null);
}

function renderFlowLegend() {
    const items = [
        ['cf', 'Via Cloudflare'], ['direct', 'Rechtstreeks'], ['docker', 'Intern Docker-netwerk'],
        ['host', 'Via de host (gepubliceerde poort)'], ['external', 'Ander apparaat'],
    ];
    if (document.getElementById('flow-direct').checked) items.push(['lan', 'Direct vanaf LAN/VPN']);
    const nets = Object.entries(netColors).filter(([n]) => n !== 'host');
    document.getElementById('flow-legend').innerHTML =
        items.map(([k, l]) => `<span class="flex items-center gap-1.5"><span class="nm-swatch nm-swatch-${k}"></span>${esc(l)}</span>`).join('') +
        (nets.length ? `<span class="text-gray-600">|</span>` + nets.map(([n, c]) =>
            `<span class="flex items-center gap-1.5"><span class="legend-swatch" data-color="${esc(c)}"></span>${esc(n)}</span>`).join('') : '');
    applyColors(document.getElementById('flow-legend'));
}

function kv(label, value) {
    return `<div class="flex gap-2 text-sm"><span class="text-gray-500 w-36 shrink-0">${esc(label)}</span><span class="text-gray-200 break-all">${value}</span></div>`;
}

function pathSteps(steps) {
    return `<ol class="flex flex-wrap items-center gap-2 text-sm mt-3">${steps.map((s, i) =>
        `${i ? '<li aria-hidden="true" class="text-gray-500">→</li>' : ''}<li class="bg-gray-800 border border-gray-600 rounded-lg px-2.5 py-1">${s}</li>`).join('')}</ol>`;
}

function containerDetail(name) {
    const c = netData.containers.find(x => x.name === name);
    if (!c) return kv('Container', esc(name));
    const nets = c.networks.map(n => `${esc(n.name)}${n.ip ? ` <span class="font-mono text-gray-400">${esc(n.ip)}</span>` : ''}`).join('<br>') || '-';
    const ports = c.ports.map(p => `<span class="font-mono">${esc(p.host_ip)}:${p.host_port} → ${p.container_port}/${esc(p.proto)}</span>`).join('<br>') || 'geen (alleen intern bereikbaar)';
    const domains = netData.npm.routes.filter(r => r.target.type === 'container' && r.target.name === name).flatMap(r => r.domains);
    return kv('Container', `<strong>${esc(c.name)}</strong> <span class="text-gray-500">(${esc(c.status)})</span>`) +
        kv('Image', `<span class="font-mono">${esc(c.image)}</span>`) +
        (c.project ? kv('Compose-project', esc(c.project)) : '') +
        kv('Netwerkmodus', esc(c.mode)) +
        kv('Netwerken', nets) +
        kv('Gepubliceerde poorten', ports) +
        kv('Bereikbaar via domein', domains.map(esc).join('<br>') || '-');
}

function showFlowDetail(node) {
    const box = document.getElementById('flow-detail');
    if (!node) { box.classList.add('hidden'); box.innerHTML = ''; return; }
    const info = node.info || {};
    let html = '';
    const npm = esc(netData.npm.container || 'Nginx Proxy Manager');

    if (info.type === 'route') {
        const r = info.route;
        const t = r.target;
        const cf = Object.values(r.dns).some(d => d.cloudflare);
        const viaStep = {
            'docker-dns': `via Docker-netwerk naar <strong>${esc(t.name)}</strong>`,
            'container-ip': `via Docker-netwerk naar <strong>${esc(t.name)}</strong>`,
            'published-port': `via de host (${esc(r.host)}:${r.port}) naar <strong>${esc(t.name)}</strong>`,
            'host': `naar <strong>${esc(t.name)}</strong> op de host`,
            'external': `naar <strong>${esc(t.name)}</strong>`,
        }[t.via];
        html = `<h3 class="font-semibold text-white">${esc(r.domains[0])}</h3>` +
            pathSteps(['Bezoeker', cf ? 'Cloudflare' : 'DNS → jouw IP', `Router → ${npm} (:${r.ssl ? 443 : 80})`, viaStep]) +
            `<div class="mt-4 space-y-1.5">` +
            kv('Domeinen', r.domains.map(d => {
                const dns = r.dns[d] || { ips: [] };
                return `${esc(d)} <span class="text-gray-500 font-mono">${esc(dns.ips.join(', ') || 'niet gevonden')}</span>${dns.cloudflare ? ' <span class="text-orange-300">(Cloudflare)</span>' : ''}`;
            }).join('<br>')) +
            kv('Doel', `<span class="font-mono">${esc(r.scheme)}://${esc(r.host)}:${r.port}</span>`) +
            kv('Route', esc(t.detail)) +
            kv('HTTPS', r.ssl ? (r.force_ssl ? 'ja, HTTP wordt doorgestuurd naar HTTPS' : 'ja (HTTP ook toegestaan)') : 'nee') +
            kv('Access list', r.access_list ? 'ja' : 'geen') +
            kv('NPM proxy host', `#${esc(r.id)}`) +
            `</div>`;
        if (t.type === 'container') html += `<div class="mt-4 pt-4 border-t border-gray-700 space-y-1.5">${containerDetail(t.name)}</div>`;
    } else if (info.type === 'stream') {
        const s = info.stream;
        html = `<h3 class="font-semibold text-white">${esc(s.proto.toUpperCase())}-stream op poort ${s.listen}</h3>` +
            pathSteps(['Bezoeker', `Router → ${npm} (:${s.listen})`, `naar <strong>${esc(s.target.name)}</strong>`]) +
            `<div class="mt-4 space-y-1.5">${kv('Doel', `<span class="font-mono">${esc(s.host)}:${s.port}</span>`)}${kv('Route', esc(s.target.detail))}</div>`;
    } else if (info.type === 'redirect') {
        html = `<h3 class="font-semibold text-white">${esc(info.redirect.domains.join(', '))}</h3><div class="mt-3 space-y-1.5">${kv('Doorverwijzing naar', esc(info.redirect.target))}</div>`;
    } else if (info.type === 'container') {
        html = `<div class="space-y-1.5">${containerDetail(info.name)}</div>`;
    } else if (info.type === 'host') {
        const ports = (netData.host_services || []).filter(s => (s.process || `poort ${s.port}`) === info.name).map(s => s.port);
        html = `<h3 class="font-semibold text-white">${esc(info.name)}</h3><div class="mt-3 space-y-1.5">` +
            kv('Soort', 'dienst die direct op de host draait (geen container)') +
            (ports.length ? kv('Luistert op', ports.map(p => `:${p}`).join(', ') + ' (alle interfaces)') : '') + `</div>`;
    } else if (info.type === 'cloudflare') {
        const n = netData.npm.routes.filter(r => Object.values(r.dns).some(d => d.cloudflare)).length;
        html = `<h3 class="font-semibold text-white">Cloudflare</h3><p class="text-sm text-gray-300 mt-2">${n} domein(en) wijzen naar Cloudflare. Bezoekers zien alleen IP-adressen van Cloudflare; Cloudflare stuurt het verkeer door naar jouw publieke IP, en je router naar Nginx Proxy Manager.</p>`;
    } else if (info.type === 'direct') {
        html = `<h3 class="font-semibold text-white">Rechtstreeks</h3><p class="text-sm text-gray-300 mt-2">Deze domeinen en poorten wijzen rechtstreeks naar jouw publieke IP. Je router stuurt het verkeer naar Nginx Proxy Manager.</p>`;
    } else if (info.type === 'local') {
        html = `<h3 class="font-semibold text-white">LAN & VPN</h3><div class="mt-3 space-y-1.5">` +
            info.interfaces.map(i => kv(i.name, `${esc(ifaceKindLabel(i))} · <span class="font-mono">${esc(i.addresses.join(', '))}</span>`)).join('') +
            `</div><p class="text-xs text-gray-500 mt-3">Apparaten op je netwerk of via VPN kunnen gepubliceerde poorten rechtstreeks bereiken, zonder Nginx Proxy Manager.</p>`;
    } else if (info.type === 'internet') {
        html = `<h3 class="font-semibold text-white">Internet</h3><p class="text-sm text-gray-300 mt-2">Al het verkeer van buitenaf komt binnen via je router${netData.host.gateway ? ` (<span class="font-mono">${esc(netData.host.gateway)}</span>)` : ''} op poort 80/443 en gaat naar Nginx Proxy Manager.</p>`;
    } else {
        html = `<div class="text-sm">${esc(node.label)}</div>`;
    }
    box.innerHTML = html;
    box.classList.remove('hidden');
}

// ---------------------------------------------------------------------------
// Docker-netwerken
// ---------------------------------------------------------------------------

function renderDockerMap() {
    const showEmpty = document.getElementById('dnet-empty').checked;
    const nets = netData.networks.filter(n => showEmpty || n.containers.length)
        .sort((a, b) => b.containers.length - a.containers.length || a.name.localeCompare(b.name));
    const nodes = [], edges = [];
    nets.forEach((n, i) => nodes.push({
        id: `net:${n.name}`, col: 0, order: i, label: n.name,
        sub: [n.subnets[0], n.driver, n.internal ? 'intern' : null].filter(Boolean).join(' · ') || n.driver,
        kind: 'network', color: netColors[n.name] || NET_GRAY,
    }));
    const shown = new Set(nets.map(n => n.name));
    const netIndex = Object.fromEntries(nets.map((n, i) => [n.name, i]));
    netData.containers.forEach((c, i) => {
        const memberOf = c.networks.filter(n => shown.has(n.name));
        if (!memberOf.length) return;
        const multi = memberOf.length > 1;
        // Containers gegroepeerd per (eerste) netwerk, zodat elk netwerk naast zijn containers staat
        const group = Math.min(...memberOf.map(n => netIndex[n.name]));
        nodes.push({
            id: `ctr:${c.name}`, col: 1, order: group * 1000 + i, label: c.name,
            sub: memberOf.map(n => n.ip).filter(Boolean).join(' · ') || c.mode,
            kind: 'container', color: containerColor(c), status: c.status,
            highlight: multi || c.name === netData.npm.container,
            tooltip: `${c.name}\n${memberOf.map(n => `${n.name}: ${n.ip || '-'}`).join('\n')}${multi ? '\nVerbindt meerdere netwerken' : ''}`,
        });
        memberOf.forEach(n => edges.push({ from: `net:${n.name}`, to: `ctr:${c.name}`, kind: 'member',
                                            color: netColors[n.name] || NET_GRAY, title: `${c.name} in ${n.name}: ${n.ip || '-'}` }));
    });
    reduceCrossings(nodes, edges);
    renderGraph(document.getElementById('dnet-map'), {
        nodes, edges, width: 1060, colX: [0, 560], colW: [300, 360], headers: ['Netwerk', 'Container'],
        nodeH: 30, gap: 6,
    });

    const empty = netData.networks.length - netData.networks.filter(n => n.containers.length).length;
    document.getElementById('dnet-empty').parentElement.lastChild.textContent = ` Lege netwerken tonen (${empty})`;
    renderDockerCards(nets);
}

// Barycentermethode: schuif elk blok afwisselend naar het gemiddelde van zijn buren in de
// andere kolom. Na een paar rondes kruisen er veel minder lijnen; een container die veel
// netwerken verbindt (zoals NPM) komt vanzelf in het midden te staan.
function reduceCrossings(nodes, edges, rounds = 8) {
    const left = nodes.filter(n => n.col === 0);
    const right = nodes.filter(n => n.col === 1);
    const nb = {};
    edges.forEach(e => {
        (nb[e.from] = nb[e.from] || []).push(e.to);
        (nb[e.to] = nb[e.to] || []).push(e.from);
    });
    const rank = list => Object.fromEntries(list.map((n, i) => [n.id, i]));
    const sortBy = (list, other) => {
        const r = rank(other);
        const pos = Object.fromEntries(list.map((n, i) => [n.id, i]));
        const key = n => {
            const ids = (nb[n.id] || []).filter(id => id in r);
            return ids.length ? ids.reduce((s, id) => s + r[id], 0) / ids.length : pos[n.id];
        };
        list.sort((a, b) => key(a) - key(b) || pos[a.id] - pos[b.id]);
    };
    right.sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
    for (let i = 0; i < rounds; i++) {
        sortBy(left, right);
        sortBy(right, left);
    }
    left.forEach((n, i) => { n.order = i; });
    right.forEach((n, i) => { n.order = i; });
}

function renderDockerCards(nets) {
    const memberships = {};
    netData.containers.forEach(c => { memberships[c.name] = c.networks.map(n => n.name); });
    document.getElementById('dnet-cards').innerHTML = nets.map(n => `
        <div class="bg-gray-900/60 border border-gray-700 rounded-xl p-4">
            <div class="flex items-center gap-2">
                <span class="legend-swatch" data-color="${esc(netColors[n.name] || NET_GRAY)}"></span>
                <span class="font-semibold text-white truncate" title="${esc(n.name)}">${esc(n.name)}</span>
                <span class="text-xs text-gray-500">${esc(n.driver)}${n.internal ? ' · intern' : ''}</span>
            </div>
            <div class="text-xs text-gray-400 mt-1 font-mono">${esc(n.subnets.join(', ') || '-')}${n.gateways.length ? ` · gw ${esc(n.gateways.join(', '))}` : ''}</div>
            ${n.bridge ? `<div class="text-xs text-gray-500 mt-1">Interface <span class="font-mono">${esc(n.bridge)}</span> ·
                ↓ <span data-rate-rx="${esc(n.bridge)}">${rateText(rates[n.bridge]?.rx)}</span>
                ↑ <span data-rate-tx="${esc(n.bridge)}">${rateText(rates[n.bridge]?.tx)}</span></div>` : ''}
            <ul class="mt-3 space-y-1 text-sm">${n.containers.map(c => {
                const others = (memberships[c.name] || []).filter(x => x !== n.name);
                return `<li class="flex items-center gap-2">
                    <span class="w-2 h-2 rounded-full shrink-0 ${c.status === 'running' ? 'bg-green-500' : 'bg-red-500'}" title="${esc(c.status)}"></span>
                    <span class="truncate text-gray-200" title="${esc(c.name)}">${esc(c.name)}</span>
                    <span class="ml-auto font-mono text-xs text-gray-500 whitespace-nowrap">${esc(c.ip || '')}</span>
                    ${others.length ? `<span class="text-xs text-blue-300 whitespace-nowrap" title="Ook in: ${esc(others.join(', '))}">↔ ${others.length}</span>` : ''}
                </li>`;
            }).join('') || '<li class="text-gray-500 text-xs">Geen containers</li>'}</ul>
        </div>`).join('');
    applyColors(document.getElementById('dnet-cards'));
}

// ---------------------------------------------------------------------------
// Host-interfaces
// ---------------------------------------------------------------------------

function ifaceKindLabel(i) {
    if (i.kind === 'docker') {
        const net = netData.networks.find(n => n.bridge === i.name);
        return net ? `Docker: ${net.name}` : 'Docker-bridge';
    }
    return { physical: 'Fysiek netwerk', wireguard: 'WireGuard VPN', netbird: 'NetBird VPN', tailscale: 'Tailscale VPN',
             vpn: 'VPN-tunnel', vm: 'Virtuele machine' }[i.kind] || i.kind;
}

function renderInterfaces() {
    const list = netData.host.interfaces;
    document.getElementById('ifaces').innerHTML = `
        <table class="w-full text-sm">
            <thead><tr class="text-left text-xs text-gray-500 uppercase tracking-wider border-b border-gray-700">
                <th class="py-2 pr-3 font-semibold">Interface</th><th class="py-2 pr-3 font-semibold">Soort</th>
                <th class="py-2 pr-3 font-semibold">Adres</th><th class="py-2 pr-3 font-semibold text-right">↓ nu</th>
                <th class="py-2 pr-3 font-semibold text-right">↑ nu</th><th class="py-2 font-semibold text-right">Totaal ↓ / ↑</th>
            </tr></thead>
            <tbody>${list.map(i => `
                <tr class="border-b border-gray-700/50">
                    <td class="py-2 pr-3 font-mono text-white whitespace-nowrap">${esc(i.name)}${i.default_route ? ' <span class="text-xs text-green-300 font-sans" title="Standaardroute naar internet">● internet</span>' : ''}</td>
                    <td class="py-2 pr-3 text-gray-300 whitespace-nowrap">${esc(ifaceKindLabel(i))}</td>
                    <td class="py-2 pr-3 font-mono text-gray-400">${esc(i.addresses.join(', ') || '-')}</td>
                    <td class="py-2 pr-3 text-right whitespace-nowrap" data-rate-rx="${esc(i.name)}">${rateText(rates[i.name]?.rx)}</td>
                    <td class="py-2 pr-3 text-right whitespace-nowrap" data-rate-tx="${esc(i.name)}">${rateText(rates[i.name]?.tx)}</td>
                    <td class="py-2 text-right text-gray-500 whitespace-nowrap" data-total="${esc(i.name)}">${esc(formatBytes(i.rx))} / ${esc(formatBytes(i.tx))}</td>
                </tr>`).join('')}</tbody>
        </table>
        <p class="text-xs text-gray-500 mt-3">${netData.host.veth_count} virtuele container-koppelingen (veth) verborgen.${netData.host.gateway ? ` Router: <span class="font-mono">${esc(netData.host.gateway)}</span> via ${esc(netData.host.gateway_iface)}.` : ''}</p>`;
}

async function pollTraffic() {
    const { ok, data } = await api('/api/network/traffic');
    if (!ok) return;
    if (prevCounters) {
        const dt = data.time - prevCounters.time;
        if (dt > 0) {
            rates = {};
            for (const [name, [rx, tx]] of Object.entries(data.data)) {
                const prev = prevCounters.data[name];
                if (!prev) continue;
                rates[name] = { rx: Math.max(0, (rx - prev[0]) / dt), tx: Math.max(0, (tx - prev[1]) / dt) };
            }
        }
    }
    prevCounters = data;
    document.querySelectorAll('[data-rate-rx]').forEach(el => { el.textContent = rateText(rates[el.dataset.rateRx]?.rx); });
    document.querySelectorAll('[data-rate-tx]').forEach(el => { el.textContent = rateText(rates[el.dataset.rateTx]?.tx); });
    document.querySelectorAll('[data-total]').forEach(el => {
        const c = data.data[el.dataset.total];
        if (c) el.textContent = `${formatBytes(c[0])} / ${formatBytes(c[1])}`;
    });
}

// ---------------------------------------------------------------------------
// Overzicht
// ---------------------------------------------------------------------------

function renderSummary() {
    const d = netData;
    const used = d.networks.filter(n => n.containers.length).length;
    const running = d.containers.filter(c => c.status === 'running').length;
    const cf = d.npm.routes.filter(r => Object.values(r.dns).some(x => x.cloudflare)).length;
    const lan = d.host.interfaces.find(i => i.default_route) || d.host.interfaces.find(i => i.kind === 'physical');
    const vpn = d.host.interfaces.filter(i => ['wireguard', 'netbird', 'tailscale', 'vpn'].includes(i.kind));
    const tile = (label, value, sub) => `<div class="bg-gray-900/60 border border-gray-700 rounded-xl p-3">
        <div class="text-xs text-gray-500">${esc(label)}</div><div class="text-lg font-semibold text-white truncate">${value}</div>
        <div class="text-xs text-gray-500 truncate">${sub}</div></div>`;
    document.getElementById('net-summary').innerHTML =
        tile('Domeinen', d.npm.routes.length, `${cf} via Cloudflare`) +
        tile('Streams', d.npm.streams.length, 'TCP/UDP via NPM') +
        tile('Docker-netwerken', used, `${d.networks.length - used} leeg`) +
        tile('Containers', `${running}/${d.containers.length}`, 'draaiend') +
        tile('LAN', lan ? esc((lan.addresses[0] || '-').split('/')[0]) : '-', lan ? `${esc(lan.name)} · router ${esc(d.host.gateway || '-')}` : '') +
        tile('VPN', vpn.length, esc(vpn.map(i => i.name).join(', ') || 'geen'));
    document.getElementById('net-updated').textContent =
        `Ingelezen ${formatAgo(d.age || 0)} · wordt elke minuut ververst`;
}

// ---------------------------------------------------------------------------

async function loadNetwork(refresh = false) {
    const { ok, data } = await api(`/api/network${refresh ? '?refresh=1' : ''}`);
    if (!ok) {
        const msg = `<div class="text-red-400 text-sm">${esc(data.message || 'Laden mislukt')}</div>`;
        ['flow', 'dnet-map', 'ifaces'].forEach(id => { document.getElementById(id).innerHTML = msg; });
        return;
    }
    // Alleen opnieuw tekenen als er iets veranderd is, zodat een geopend detail blijft staan
    const sig = structureSignature(data);
    const changed = refresh || sig !== lastSignature;
    lastSignature = sig;
    netData = data;
    renderSummary();
    if (!changed) return;
    assignNetworkColors(data.networks);
    renderFlow();
    renderDockerMap();
    renderInterfaces();
}

let lastSignature = null;

function structureSignature(d) {
    return JSON.stringify({
        ...d, age: 0, generated: 0,
        host: { ...d.host, interfaces: d.host.interfaces.map(i => ({ ...i, rx: 0, tx: 0 })) },
    });
}

onAction('net-refresh', btn => busy(btn, () => loadNetwork(true)));
onAction('flow-direct', () => netData && renderFlow());
onAction('dnet-empty', () => netData && renderDockerMap());

poll(loadNetwork, 60000);
poll(pollTraffic, 5000);
