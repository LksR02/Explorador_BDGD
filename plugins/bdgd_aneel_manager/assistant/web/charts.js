'use strict';
/* Interactive charts from query results: the model names the columns, every
   number comes from the query.  Each chart answers to the pointer and to the
   keyboard, and its full table stays under "Dados e SQL". */

const Charts = (() => {
  const SERIES = ['#0b62e0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17'];
  const NS = 'http://www.w3.org/2000/svg';
  const { make } = Markdown;
  const context = document.createElement('canvas').getContext('2d');

  const svg = (tag, attributes = {}, text) => {
    const node = document.createElementNS(NS, tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const measure = (text, size = 11, weight = 400) => {
    context.font = `${weight} ${size}px "Segoe UI", system-ui, sans-serif`;
    return context.measureText(text).width;
  };
  const shorten = (text, room, size = 11) => {
    if (measure(text, size) <= room) return text;
    let kept = text;
    while (kept.length > 1 && measure(kept + '…', size) > room) kept = kept.slice(0, -1);
    return kept.trimEnd() + '…';
  };
  const digits = (value, decimals) => value.toLocaleString('pt-BR', { maximumFractionDigits: decimals });

  /* 1.234 · 12,5 mil · 3,2 mi */
  const short = value => {
    const size = Math.abs(value);
    for (const [limit, divisor, name] of [[1e9, 1e9, ' bi'], [1e6, 1e6, ' mi'], [1e4, 1e3, ' mil']]) {
      if (size >= limit) return digits(value / divisor, Math.abs(value / divisor) >= 100 ? 0 : 1) + name;
    }
    return digits(value, Number.isInteger(value) || size >= 1000 ? 0 : size >= 10 ? 1 : 2);
  };
  const full = value => value === null ? '—' : digits(value, Math.abs(value) >= 100 ? 1 : 3);

  function ticks(low, high, wanted = 4) {
    const span = high - low || Math.abs(high) || 1, power = 10 ** Math.floor(Math.log10(span / wanted));
    const step = [1, 2, 2.5, 5, 10].map(item => item * power).find(item => span / item <= wanted) || power * 10;
    const result = [];
    for (let value = Math.ceil(low / step) * step; value <= high + step * 1e-6; value += step) result.push(Math.abs(value) < step * 1e-6 ? 0 : value);
    return result;
  }

  // --------------------------------------------------------------- tooltip
  const tip = make('div', 'tip');
  tip.setAttribute('role', 'status');
  const hide = () => { tip.hidden = true; };
  hide();
  function show(x, y, title, rows) {
    if (!tip.isConnected) document.body.append(tip);
    tip.replaceChildren(make('div', 'tip-title', title), ...rows.map(([color, name, value]) => {
      const key = make('i');
      key.style.background = color;
      return make('div', 'tip-row', key, make('b', '', value), make('span', '', name));
    }));
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = `${Math.max(6, Math.min(innerWidth - box.width - 6, x + 14))}px`;
    tip.style.top = `${y - box.height - 12 < 6 ? y + 16 : y - box.height - 12}px`;
  }
  const reachable = (node, label, details) => {
    node.setAttribute('tabindex', '0');
    node.setAttribute('role', 'img');
    node.setAttribute('aria-label', label);
    node.addEventListener('pointermove', event => details(event.clientX, event.clientY));
    node.addEventListener('focus', () => { const box = node.getBoundingClientRect(); details(box.left + box.width / 2, box.top); });
    for (const name of ['pointerleave', 'blur']) node.addEventListener(name, hide);
  };

  // ----------------------------------------------------------------- marks
  /* A bar: square at the baseline, rounded where the value ends. */
  function bar(x, y, width, height, side, color) {
    const r = Math.min(4, width / 2, height / 2), w = Math.max(0, width), h = Math.max(0, height);
    const path = {
      right: `M${x},${y}h${w - r}q${r},0 ${r},${r}v${h - 2 * r}q0,${r} ${-r},${r}h${-(w - r)}z`,
      left: `M${x + w},${y}h${-(w - r)}q${-r},0 ${-r},${r}v${h - 2 * r}q0,${r} ${r},${r}h${w - r}z`,
      up: `M${x},${y + h}v${-(h - r)}q0,${-r} ${r},${-r}h${w - 2 * r}q${r},0 ${r},${r}v${h - r}z`,
      down: `M${x},${y}v${h - r}q0,${r} ${r},${r}h${w - 2 * r}q${r},0 ${r},${-r}v${-(h - r)}z`,
    }[side];
    return svg('path', { d: path, fill: color, class: 'mark' });
  }

  const extent = spec => {
    const values = spec.series.flatMap(([, items]) => items).filter(value => value !== null);
    return [Math.min(0, ...values), Math.max(0, ...values) || 1];
  };

  function horizontal(spec, width) {
    const count = spec.series.length, thick = Math.min(18, count > 1 ? 13 : 18), slot = count * (thick + 2) + 10, single = count === 1;
    const [low, high] = extent(spec), names = Math.min(width * 0.42, Math.max(...spec.categories.map(name => measure(name))) + 10);
    const right = single ? Math.max(...spec.series[0][1].map(value => value === null ? 0 : measure(short(value)))) + 10 : 12;
    const left = names + (low < 0 && single ? right : 0), room = width - left - right, scale = value => left + (value - low) / (high - low) * room;
    const height = spec.categories.length * slot + (single ? 4 : 24), root = svg('svg', { width, height });
    if (!single) {
      for (const value of ticks(low, high)) {
        root.append(svg('line', { x1: scale(value), x2: scale(value), y1: 0, y2: height - 20, class: 'grid' }));
        root.append(svg('text', { x: scale(value), y: height - 6, 'text-anchor': 'middle', class: 'axis' }, short(value)));
      }
    }
    spec.categories.forEach((name, index) => {
      const top = index * slot + 5, group = svg('g', { class: 'hit' });
      group.append(svg('rect', { x: 0, y: top - 4, width, height: slot - 1, class: 'back' }));
      group.append(svg('text', { x: names - 8, y: top + (slot - 10) / 2, 'text-anchor': 'end', 'dominant-baseline': 'central', class: 'name' }, shorten(name, names - 10)));
      spec.series.forEach(([, values], series) => {
        const value = values[index];
        if (value === null) return;
        const from = scale(Math.min(0, value)), size = scale(Math.max(0, value)) - from, y = top + series * (thick + 2);
        group.append(bar(from, y, Math.max(size, 1), thick, value < 0 ? 'left' : 'right', SERIES[series]));
        if (single) group.append(svg('text', { x: value < 0 ? from - 6 : from + size + 6, y: y + thick / 2, 'dominant-baseline': 'central', 'text-anchor': value < 0 ? 'end' : 'start', class: 'value' }, short(value)));
      });
      const rows = spec.series.map(([label, values], series) => [SERIES[series], spec.series.length > 1 ? label : spec.value_label || label, full(values[index])]);
      reachable(group, `${name}: ${rows.map(row => `${row[1]} ${row[2]}`).join(', ')}`, (x, y) => show(x, y, name, rows));
      root.append(group);
    });
    root.append(svg('line', { x1: scale(0), x2: scale(0), y1: 0, y2: spec.categories.length * slot, class: 'base' }));
    return root;
  }

  function frame(low, high, width, height, bottom = 24) {
    const marks = ticks(low, high), left = Math.max(...marks.map(value => measure(short(value), 10.5))) + 12;
    const y = value => 8 + (high - value) / (high - low) * (height - bottom - 8), root = svg('svg', { width, height });
    for (const value of marks) {
      root.append(svg('line', { x1: left, x2: width - 4, y1: y(value), y2: y(value), class: 'grid' }));
      root.append(svg('text', { x: left - 7, y: y(value), 'text-anchor': 'end', 'dominant-baseline': 'central', class: 'axis' }, short(value)));
    }
    return { root, left, y };
  }

  function names(root, categories, at, slot, height) {
    const step = Math.max(1, Math.ceil((Math.max(...categories.map(name => measure(name, 10.5))) + 10) / slot));
    categories.forEach((name, index) => {
      if (index % step === 0) root.append(svg('text', { x: at(index), y: height - 7, 'text-anchor': 'middle', class: 'axis' }, name));
    });
  }

  function vertical(spec, width) {
    const height = 230, [low, high] = extent(spec), { root, left, y } = frame(low, high * 1.06, width, height), count = spec.series.length;
    const slot = (width - left - 4) / spec.categories.length, thick = Math.min(24, Math.max(2, (slot * 0.74 - 2 * (count - 1)) / count));
    const at = index => left + slot * (index + 0.5);
    spec.categories.forEach((name, index) => {
      const group = svg('g', { class: 'hit' });
      group.append(svg('rect', { x: at(index) - slot / 2, y: 8, width: slot, height: height - 32, class: 'back' }));
      spec.series.forEach(([, values], series) => {
        const value = values[index];
        if (value === null) return;
        const x = at(index) - (count * (thick + 2) - 2) / 2 + series * (thick + 2), top = y(Math.max(0, value));
        group.append(bar(x, top, thick, Math.max(1, y(Math.min(0, value)) - top), value < 0 ? 'down' : 'up', SERIES[series]));
        if (count === 1 && spec.categories.length <= 8) group.append(svg('text', { x: at(index), y: top - 5, 'text-anchor': 'middle', class: 'value' }, short(value)));
      });
      const rows = spec.series.map(([label, values], series) => [SERIES[series], count > 1 ? label : spec.value_label || label, full(values[index])]);
      reachable(group, `${name}: ${rows.map(row => `${row[1]} ${row[2]}`).join(', ')}`, (px, py) => show(px, py, name, rows));
      root.append(group);
    });
    root.append(svg('line', { x1: left, x2: width - 4, y1: y(0), y2: y(0), class: 'base' }));
    names(root, spec.categories, at, slot, height);
    return root;
  }

  function lines(spec, width) {
    const height = 230, values = spec.series.flatMap(([, items]) => items).filter(value => value !== null);
    const least = Math.min(...values), most = Math.max(...values), margin = (most - least) * 0.12 || Math.abs(most) * 0.1 || 1;
    const low = least >= 0 && least < most * 0.45 ? 0 : least - margin, ends = spec.series.map(([, items]) => short(items.filter(value => value !== null).slice(-1)[0] ?? 0));
    const { root, left, y } = frame(low, most + margin, width, height), right = Math.max(...ends.map(text => measure(text, 11, 600))) + 16;
    const count = spec.categories.length, slot = (width - left - right) / Math.max(1, count - 1), at = index => left + (count > 1 ? slot * index : (width - left - right) / 2);
    const placed = [];
    spec.series.forEach(([, items], series) => {
      let path = '', open = false, last = -1;
      items.forEach((value, index) => {
        if (value === null) { open = false; return; }
        path += `${open ? 'L' : 'M'}${at(index)},${y(value)}`;
        open = true;
        last = index;
      });
      root.append(svg('path', { d: path, fill: 'none', stroke: SERIES[series], 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
      if (last < 0) return;
      root.append(svg('circle', { cx: at(last), cy: y(items[last]), r: 4, fill: SERIES[series], class: 'ring' }));
      if (placed.every(other => Math.abs(other - y(items[last])) >= 13)) {
        root.append(svg('text', { x: at(last) + 9, y: y(items[last]), 'dominant-baseline': 'central', class: 'value' }, short(items[last])));
        placed.push(y(items[last]));
      }
    });
    names(root, spec.categories, at, Math.max(1, slot), height);
    const cross = svg('line', { y1: 8, y2: height - 24, class: 'cross', visibility: 'hidden' }), dots = spec.series.map((_, series) => svg('circle', { r: 4.5, fill: SERIES[series], class: 'ring', visibility: 'hidden' }));
    const cover = svg('rect', { x: left - 8, y: 0, width: width - left + 8, height, fill: 'transparent' });
    root.append(cross, ...dots, cover);
    let chosen = count - 1;
    const point = (index, x, py) => {
      chosen = Math.max(0, Math.min(count - 1, index));
      cross.setAttribute('x1', at(chosen));
      cross.setAttribute('x2', at(chosen));
      cross.setAttribute('visibility', 'visible');
      spec.series.forEach(([, items], series) => {
        dots[series].setAttribute('visibility', items[chosen] === null ? 'hidden' : 'visible');
        if (items[chosen] !== null) { dots[series].setAttribute('cx', at(chosen)); dots[series].setAttribute('cy', y(items[chosen])); }
      });
      show(x, py, spec.categories[chosen], spec.series.map(([label, items], series) => [SERIES[series], spec.series.length > 1 ? label : spec.value_label || label, full(items[chosen])]));
    };
    const clear = () => { hide(); [cross, ...dots].forEach(node => node.setAttribute('visibility', 'hidden')); };
    cover.addEventListener('pointermove', event => {
      const box = root.getBoundingClientRect();
      point(Math.round((event.clientX - box.left - left) / Math.max(1, slot)), event.clientX, event.clientY);
    });
    cover.addEventListener('pointerleave', clear);
    root.setAttribute('tabindex', '0');
    root.addEventListener('focus', () => { const box = root.getBoundingClientRect(); point(chosen, box.left + at(chosen), box.top + 30); });
    root.addEventListener('blur', clear);
    root.addEventListener('keydown', event => {
      const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!move) return;
      event.preventDefault();
      const box = root.getBoundingClientRect();
      point(chosen + move, box.left + at(Math.max(0, Math.min(count - 1, chosen + move))), box.top + 30);
    });
    return root;
  }

  function scatter(spec, width) {
    const height = 260, pairs = spec.categories.map((x, index) => [x, spec.series[0][1][index]]).filter(([x, y]) => x !== null && y !== null);
    const pad = items => { const a = Math.min(...items), b = Math.max(...items), m = (b - a) * 0.05 || 1; return [a - m, b + m]; };
    const [x0, x1] = pad(pairs.map(pair => pair[0])), [y0, y1] = pad(pairs.map(pair => pair[1])), { root, left, y } = frame(y0, y1, width, height, 40);
    const x = value => left + (value - x0) / (x1 - x0) * (width - left - 8), crowded = pairs.length > 400;
    for (const value of ticks(x0, x1)) root.append(svg('text', { x: x(value), y: height - 24, 'text-anchor': 'middle', class: 'axis' }, short(value)));
    root.append(svg('text', { x: (left + width) / 2, y: height - 6, 'text-anchor': 'middle', class: 'axis' }, shorten(spec.x_label, width - left)));
    const cloud = svg('g', { fill: SERIES[0], 'fill-opacity': crowded ? 0.35 : 0.85 });
    for (const [a, b] of pairs) cloud.append(svg('circle', { cx: x(a), cy: y(b), r: crowded ? 2.2 : 4, class: crowded ? '' : 'ring' }));
    const ring = svg('circle', { r: 6, fill: 'none', stroke: '#0f2438', 'stroke-width': 1.5, visibility: 'hidden' });
    root.append(cloud, ring);
    root.addEventListener('pointermove', event => {
      const box = root.getBoundingClientRect(), px = event.clientX - box.left, py = event.clientY - box.top;
      let best = null, distance = 900;
      for (const pair of pairs) {
        const gap = (x(pair[0]) - px) ** 2 + (y(pair[1]) - py) ** 2;
        if (gap < distance) { distance = gap; best = pair; }
      }
      ring.setAttribute('visibility', best ? 'visible' : 'hidden');
      if (!best) { hide(); return; }
      ring.setAttribute('cx', x(best[0]));
      ring.setAttribute('cy', y(best[1]));
      show(event.clientX, event.clientY, `${spec.x_label}: ${full(best[0])}`, [[SERIES[0], spec.value_label || spec.series[0][0], full(best[1])]]);
    });
    root.addEventListener('pointerleave', () => { hide(); ring.setAttribute('visibility', 'hidden'); });
    return root;
  }

  function histogram(spec, width) {
    const values = spec.categories.filter(value => value !== null).sort((a, b) => a - b), least = values[0], most = values[values.length - 1];
    const quarter = share => values[Math.floor(share * (values.length - 1))], spread = 2 * (quarter(0.75) - quarter(0.25)) / Math.cbrt(values.length);
    const amount = Math.max(4, Math.min(40, spread > 0 ? Math.ceil((most - least) / spread) : 10)), size = (most - least) / amount || 1, counts = Array(amount).fill(0);
    for (const value of values) counts[Math.min(amount - 1, Math.floor((value - least) / size))] += 1;
    const height = 230, { root, left, y } = frame(0, Math.max(...counts) * 1.06, width, height, 40), slot = (width - left - 8) / amount;
    counts.forEach((count, index) => {
      const x = left + slot * index, group = svg('g', { class: 'hit' }), label = `${short(least + size * index)} a ${short(least + size * (index + 1))}`;
      group.append(svg('rect', { x, y: 8, width: slot, height: height - 48, class: 'back' }));
      if (count) group.append(bar(x + 1, y(count), Math.max(1, slot - 2), y(0) - y(count), 'up', SERIES[0]));
      reachable(group, `${label}: ${count}`, (px, py) => show(px, py, label, [[SERIES[0], spec.value_label || 'Quantidade', full(count)]]));
      root.append(group);
    });
    const step = Math.max(1, Math.ceil(56 / slot));
    for (let index = 0; index <= amount; index += step) root.append(svg('text', { x: left + slot * index, y: height - 24, 'text-anchor': 'middle', class: 'axis' }, short(least + size * index)));
    root.append(svg('text', { x: (left + width) / 2, y: height - 6, 'text-anchor': 'middle', class: 'axis' }, shorten(spec.x_label, width - left)));
    root.append(svg('line', { x1: left, x2: width - 4, y1: y(0), y2: y(0), class: 'base' }));
    return root;
  }

  /* Names stay level: when they do not fit under columns, the bars lie down. */
  const level = (spec, width) => {
    const slot = (width - 60) / spec.categories.length, longest = Math.max(...spec.categories.map(name => measure(name)));
    return longest + 6 <= slot || spec.categories.every(name => name.length <= 7 && /\d/.test(name));
  };

  function card(spec, save) {
    const plot = make('div', 'plot'), head = make('div', 'chart-head', make('strong', '', spec.title));
    const button = make('button', 'link', 'Salvar imagem');
    button.addEventListener('click', save);
    head.append(button);
    const node = make('figure', 'chart', head);
    if (spec.value_label) node.append(make('div', 'chart-unit', spec.value_label));
    if (spec.series.length > 1) {
      node.append(make('div', 'chart-legend', ...spec.series.map(([name], index) => {
        const key = make('i', spec.kind === 'linhas' ? 'line' : '');
        key.style.background = SERIES[index];
        return make('span', '', key, name);
      })));
    }
    node.append(plot);
    if (spec.shown < spec.total) node.append(make('div', 'chart-note', `Exibidos ${digits(spec.shown, 0)} de ${digits(spec.total, 0)} itens`));
    let drawn = 0;
    new ResizeObserver(([entry]) => {
      const width = Math.floor(entry.contentRect.width);
      if (width < 120 || Math.abs(width - drawn) < 4) return;
      drawn = width;
      const kind = spec.kind === 'barras' && !level(spec, width) ? 'barras_horizontais' : spec.kind;
      plot.replaceChildren({ barras: vertical, barras_horizontais: horizontal, linhas: lines, dispersao: scatter, histograma: histogram }[kind](spec, width));
    }).observe(plot);
    return node;
  }

  return { card };
})();
