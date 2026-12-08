// Kleine, afhankelijkheidsvrije lijngrafiek (SVG) met crosshair + tooltip.
// Kleuren: gevalideerde categorische slots voor het donkere oppervlak (#1f2937).
'use strict';

const CHART_COLORS = {
    series1: '#3987e5',   // blauw
    series2: '#d95926',   // oranje
    grid: '#374151',      // gray-700
    axis: '#9ca3af',      // gray-400 (tekst)
    surface: '#1f2937',   // gray-800 (kaart)
};

const SVG_NS = 'http://www.w3.org/2000/svg';

function svgEl(tag, attrs = {}) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    return el;
}

function niceMax(v, binary = false) {
    if (!(v > 0)) return 1;
    if (binary) {
        // Ronde waarden in KB/MB/GB (machten van 1024) voor bytes
        const unit = Math.pow(1024, Math.max(0, Math.floor(Math.log(v) / Math.log(1024))));
        return niceMax(v / unit) * unit;
    }
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    const n = v / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p;
}

/**
 * opts = {
 *   times: [unix seconds],
 *   series: [{ name, color, values: [number|null] }],
 *   yMin, yMax (optioneel; anders automatisch), format: v => string,
 *   step: bucketgrootte in seconden (gaten > 2.5*step worden niet verbonden),
 *   longRange: bool (datum i.p.v. tijd op de x-as)
 * }
 */
function lineChart(container, opts) {
    container.replaceChildren();
    container.classList.add('chart');

    const { times, series, format = v => String(v), step = 60 } = opts;
    if (!times.length) {
        const empty = document.createElement('div');
        empty.className = 'text-gray-500 text-sm text-center py-10';
        empty.textContent = 'Nog geen gegevens. De historie vult zich elke minuut.';
        container.appendChild(empty);
        return;
    }

    const width = Math.max(container.clientWidth || 600, 240);
    const height = 150;
    const multi = series.length > 1;
    const m = { top: 10, right: multi ? 78 : 14, bottom: 22, left: opts.binary ? 70 : 52 };
    const iw = width - m.left - m.right;
    const ih = height - m.top - m.bottom;

    const all = series.flatMap(s => s.values).filter(v => v != null);
    let yMin = opts.yMin ?? 0;
    let yMax = opts.yMax ?? niceMax(Math.max(...all, 0) * 1.1, opts.binary);
    if (opts.yMin == null && opts.autoMin) {
        const lo = Math.min(...all);
        yMin = Math.max(0, Math.floor((lo - 5) / 10) * 10);
        yMax = Math.max(yMin + 10, Math.ceil((Math.max(...all) + 5) / 10) * 10);
    }
    const t0 = times[0], t1 = times[times.length - 1] || t0 + 1;
    const x = t => m.left + (t1 === t0 ? iw / 2 : ((t - t0) / (t1 - t0)) * iw);
    const y = v => m.top + ih - ((v - yMin) / (yMax - yMin || 1)) * ih;

    const svg = svgEl('svg', { viewBox: `0 0 ${width} ${height}`, width, height, role: 'img', tabindex: '0',
        'aria-label': `${series.map(s => s.name).join(' en ')}, ${times.length} meetpunten` });

    // Rasterlijnen + y-labels (3 stuks, recessief)
    for (let i = 0; i <= 2; i++) {
        const v = yMin + ((yMax - yMin) * i) / 2;
        svg.appendChild(svgEl('line', { x1: m.left, x2: m.left + iw, y1: y(v), y2: y(v), stroke: CHART_COLORS.grid, 'stroke-width': 1 }));
        const label = svgEl('text', { x: m.left - 6, y: y(v) + 4, 'text-anchor': 'end', fill: CHART_COLORS.axis, 'font-size': 11 });
        label.textContent = format(v);
        svg.appendChild(label);
    }

    // X-labels (4 stuks)
    const fmtTime = t => new Date(t * 1000).toLocaleString('nl-BE', opts.longRange
        ? { weekday: 'short', day: 'numeric' } : { hour: '2-digit', minute: '2-digit' });
    for (let i = 0; i < 4; i++) {
        const t = t0 + ((t1 - t0) * i) / 3;
        const label = svgEl('text', { x: x(t), y: height - 5, fill: CHART_COLORS.axis, 'font-size': 11,
            'text-anchor': i === 0 ? 'start' : i === 3 ? 'end' : 'middle' });
        label.textContent = fmtTime(t);
        svg.appendChild(label);
    }

    // Lijnen (2px), onderbroken bij gaten
    const endLabels = [];
    series.forEach(s => {
        let d = '', prevT = null, lastIdx = -1;
        s.values.forEach((v, i) => {
            if (v == null) { prevT = null; return; }
            const gap = prevT == null || times[i] - prevT > step * 2.5;
            d += `${gap ? 'M' : 'L'}${x(times[i]).toFixed(1)},${y(v).toFixed(1)}`;
            prevT = times[i];
            lastIdx = i;
        });
        svg.appendChild(svgEl('path', { d, fill: 'none', stroke: s.color, 'stroke-width': 2,
            'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
        if (lastIdx >= 0) {
            // Eindpunt: 8px marker met 2px oppervlakte-ring
            svg.appendChild(svgEl('circle', { cx: x(times[lastIdx]), cy: y(s.values[lastIdx]), r: 4,
                fill: s.color, stroke: CHART_COLORS.surface, 'stroke-width': 2 }));
            if (multi) endLabels.push({ s, y: y(s.values[lastIdx]) });
        }
    });

    // Directe labels rechts (bij 2+ series), simpel uit elkaar geduwd
    endLabels.sort((a, b) => a.y - b.y);
    for (let i = 1; i < endLabels.length; i++) {
        if (endLabels[i].y - endLabels[i - 1].y < 13) endLabels[i].y = endLabels[i - 1].y + 13;
    }
    endLabels.forEach(l => {
        const t = svgEl('text', { x: m.left + iw + 8, y: l.y + 4, fill: '#e5e7eb', 'font-size': 11 });
        t.textContent = l.s.name;
        svg.appendChild(t);
    });

    // Crosshair + tooltip
    const cross = svgEl('line', { y1: m.top, y2: m.top + ih, stroke: CHART_COLORS.axis, 'stroke-width': 1, visibility: 'hidden' });
    svg.appendChild(cross);
    const dots = series.map(s => {
        const c = svgEl('circle', { r: 4, fill: s.color, stroke: CHART_COLORS.surface, 'stroke-width': 2, visibility: 'hidden' });
        svg.appendChild(c);
        return c;
    });
    const hit = svgEl('rect', { x: m.left, y: m.top, width: iw, height: ih, fill: 'transparent' });
    svg.appendChild(hit);

    const tip = document.createElement('div');
    tip.className = 'chart-tip hidden';
    container.append(svg, tip);

    let current = -1;
    const show = idx => {
        current = idx = Math.max(0, Math.min(times.length - 1, idx));
        const cx = x(times[idx]);
        cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); cross.setAttribute('visibility', 'visible');
        tip.replaceChildren();
        const head = document.createElement('div');
        head.className = 'text-gray-400 mb-1';
        head.textContent = new Date(times[idx] * 1000).toLocaleString('nl-BE', { dateStyle: 'short', timeStyle: 'short' });
        tip.appendChild(head);
        series.forEach((s, i) => {
            const v = s.values[idx];
            if (v == null) dots[i].setAttribute('visibility', 'hidden');
            else {
                dots[i].setAttribute('cx', cx); dots[i].setAttribute('cy', y(v)); dots[i].setAttribute('visibility', 'visible');
            }
            const row = document.createElement('div');
            row.className = 'flex items-center gap-2';
            const sw = document.createElement('span');
            sw.className = 'chart-swatch';
            sw.style.background = s.color;
            const name = document.createElement('span');
            name.textContent = `${s.name}:`;
            const val = document.createElement('span');
            val.className = 'font-bold text-white ml-auto pl-3';
            val.textContent = v == null ? '-' : format(v);
            row.append(sw, name, val);
            tip.appendChild(row);
        });
        tip.classList.remove('hidden');
        const left = (cx / width) * container.clientWidth;
        tip.style.left = `${Math.min(left + 12, container.clientWidth - tip.offsetWidth - 4)}px`;
        tip.style.top = '4px';
        if (left + 12 + tip.offsetWidth > container.clientWidth) tip.style.left = `${Math.max(0, left - tip.offsetWidth - 12)}px`;
    };
    const hide = () => {
        current = -1;
        cross.setAttribute('visibility', 'hidden');
        dots.forEach(d => d.setAttribute('visibility', 'hidden'));
        tip.classList.add('hidden');
    };
    const nearest = clientX => {
        const rect = svg.getBoundingClientRect();
        const px = ((clientX - rect.left) / rect.width) * width;
        const t = t0 + ((px - m.left) / iw) * (t1 - t0);
        let best = 0;
        for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - t) < Math.abs(times[best] - t)) best = i;
        return best;
    };
    svg.addEventListener('pointermove', e => show(nearest(e.clientX)));
    svg.addEventListener('pointerleave', hide);
    svg.addEventListener('blur', hide);
    svg.addEventListener('keydown', e => {
        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
            e.preventDefault();
            show((current < 0 ? times.length - 1 : current) + (e.key === 'ArrowRight' ? 1 : -1));
        } else if (e.key === 'Escape') hide();
    });
}

// Tabelweergave van dezelfde data (toegankelijkheid / exacte waarden)
function chartTable(container, times, columns) {
    const rows = times.map((t, i) => `<tr class="border-b border-gray-700/50">
        <td class="py-1 pr-4 text-gray-400">${esc(formatDate(t))}</td>
        ${columns.map(c => `<td class="py-1 pr-4 text-right">${c.values[i] == null ? '-' : esc(c.format(c.values[i]))}</td>`).join('')}
    </tr>`).reverse().join('');
    container.innerHTML = `<table class="w-full text-xs font-mono">
        <thead><tr class="text-gray-500 text-left border-b border-gray-700 sticky top-0 bg-gray-800">
            <th class="py-1 pr-4">Tijd</th>${columns.map(c => `<th class="py-1 pr-4 text-right">${esc(c.name)}</th>`).join('')}
        </tr></thead><tbody class="text-gray-300">${rows}</tbody></table>`;
}
