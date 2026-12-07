// Pictures inside answers. The assistant writes code blocks, the page draws them:
//   ```plot     charts and function graphs (JSON spec, drawn here as SVG)
//   ```mermaid  diagrams (flowchart, sequence, mindmap...) via the bundled mermaid.min.js
//   ```svg      the assistant's own drawing (sanitized)
//   ```python   matplotlib code: the program runs it (core/pyplot.py) and shows the picture
// A click on a picture opens it large (zoom.html) with hover readouts, zoom and pan.
// While the block is still streaming a "drawing..." card is shown instead of raw code.
(function () {
  const TYPES = { plot: 'plot', chart: 'plot', graph: 'plot', mermaid: 'mermaid', svg: 'svg', python: 'py', py: 'py' };
  const KIND = { plot: 'График', mermaid: 'Схема', svg: 'Рисунок', py: 'Рисунок' };
  const LOADING = { plot: 'Рисую график', mermaid: 'Строю схему', svg: 'Рисую', py: 'Пишу код рисунка' };
  const PALETTE = ['#7c8cff', '#5fe0a0', '#ffb86b', '#ff7b9c', '#59c7ff', '#c792ea', '#f6d55c', '#9aa4b2'];
  const cache = new Map();
  let pending = 0, seq = 0, settleWaiters = [];
  const cfg = { width: () => 600, tex: null, onAsync: null, theme: 'dark', pyHost: false };
  const pySrc = new Map();
  // messages to the program: WebPanel catches console lines with this prefix
  const host = (obj) => console.log('\u001eRECAPY' + JSON.stringify(obj));
  const isPlotting = (src) => /matplotlib|\bplt\.|pyplot/.test(src);

  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const MARK = '\u2063';

  // ---------- markdown hooks ----------
  function extract(md) {
    const items = [];
    md = md.replace(/(^|\n)[ \t]*```[ \t]*(plot|chart|graph|mermaid|svg|python|py)\b[^\n]*\n?([\s\S]*?)(\n[ \t]*```|$)/gi,
      (m, pre, lang, src, close) => {
        if (TYPES[lang.toLowerCase()] === 'py' && !isPlotting(src)) return m;  // ordinary code stays code
        items.push({ type: TYPES[lang.toLowerCase()], lang: lang.toLowerCase(), src, closed: !!close });
        return pre + '\n\n' + MARK + 'G' + (items.length - 1) + 'G' + MARK + '\n\n';
      });
    return { md, items };
  }
  function inject(html, items, streaming) {
    const re = new RegExp('<p>\\s*' + MARK + 'G(\\d+)G' + MARK + '\\s*</p>|' + MARK + 'G(\\d+)G' + MARK, 'g');
    return html.replace(re, (m, a, b) => figure(items[+(a ?? b)], streaming));
  }

  function figure(item, streaming) {
    if (!item) return '';
    const t = item.type;
    if (!item.closed) {
      if (streaming) return loader(t, item.src);
      return fallback(item, 'Ответ оборвался, рисунок не дописан. Код:');
    }
    const w = t === 'plot' ? Math.round(Math.max(300, Math.min(820, cfg.width())) / 10) * 10 : 0;
    const key = t === 'py' ? 'py|' + item.src.trim() : t + '|' + w + '|' + cfg.theme + '|' + item.src.trim();
    let c = cache.get(key);
    if (!c) {
      try { c = t === 'py' ? pyStart(item.src, key) : t === 'plot' ? { html: plotFigure(item.src, w) } : t === 'svg' ? { html: svgFigure(item.src) }
                                                                         : mermaidFigure(item.src, key); }
      catch (e) { c = { error: (e && e.message) || String(e) }; }
      cache.set(key, c);
      if (cache.size > 80) cache.delete(cache.keys().next().value);
    }
    if (c.pending) return loader(t, item.src, true);
    if (c.error) return fallback(item, c.error);
    return c.html;
  }

  // animations survive the 50 ms re-renders while streaming: each copy starts at the same phase
  const phase = (period) => '-' + (performance.now() % period).toFixed(0) + 'ms';

  function loader(t, src, building) {
    const lines = src.split('\n').filter((l) => l.trim()).length;
    const what = building ? (t === 'mermaid' ? 'Раскладываю схему' : t === 'py' ? 'Выполняю код Python' : 'Отрисовываю') : LOADING[t];
    const count = building ? '' : lines ? lines + ' ' + plural(lines, 'строка', 'строки', 'строк') : 'начинаю';
    let art;
    if (t === 'py' && building) {
      art = '<svg viewBox="0 0 260 90" class="gfx-art"><rect x="40" y="14" width="180" height="62" rx="9"/>' +
        '<path d="M60 33 l12 9 -12 9 M80 54 h34" class="gfx-art-line"/></svg>';
    } else if (t === 'mermaid') {
      art = '<svg viewBox="0 0 260 90" class="gfx-art"><rect x="8" y="30" width="62" height="30" rx="8"/>' +
        '<rect x="99" y="8" width="62" height="30" rx="8"/><rect x="99" y="52" width="62" height="30" rx="8"/>' +
        '<rect x="190" y="30" width="62" height="30" rx="8"/><path d="M70 45 C85 45 85 23 99 23 M70 45 C85 45 85 67 99 67' +
        ' M161 23 C176 23 176 45 190 45 M161 67 C176 67 176 45 190 45" class="gfx-art-line"/></svg>';
    } else {
      art = '<svg viewBox="0 0 260 90" class="gfx-art"><path d="M14 8 V80 H252" class="gfx-art-axis"/>' +
        '<path d="M14 62 C40 62 48 20 76 20 S112 70 140 64 S176 14 204 26 S236 52 252 44" class="gfx-art-line"/></svg>';
    }
    return '<div class="gfx gfx-loading" style="--ph:' + phase(1600) + ';--ph2:' + phase(2400) + '">' +
      '<div class="gfx-load-head"><span class="gfx-spin"></span><span class="gfx-load-what">' + what +
      '<span class="gfx-ell"><i>.</i><i>.</i><i>.</i></span></span>' +
      (count ? '<span class="gfx-load-count">' + count + '</span>' : '') + '</div>' + art + '</div>';
  }
  function plural(n, a, b, c) {
    const m10 = n % 10, m100 = n % 100;
    return m10 === 1 && m100 !== 11 ? a : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? b : c;
  }
  function fallback(item, msg) {
    return '<div class="gfx-fail"><div class="gfx-note"><b>' + KIND[item.type] + ' не нарисован.</b> ' + esc(msg) +
      '</div><pre><code>' + esc(item.src) + '</code></pre></div>';
  }
  const ZOOM_ICON = '<svg viewBox="0 0 24 24" width="15" height="15"><path d="M14 4h6v6M10 20H4v-6M20 4l-6.5 6.5M4 20l6.5-6.5"' +
    ' fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  function wrap(t, body, src, title, legend) {
    return '<figure class="gfx gfx-' + t + '" data-lang="' + t + '" title="Нажмите, чтобы открыть крупно">' +
      '<span class="gfx-zoom">' + ZOOM_ICON + '</span>' +
      (title ? '<figcaption>' + richText(title) + '</figcaption>' : '') +
      '<div class="gfx-body">' + body + '</div>' + (legend || '') +
      '<details class="gfx-src"><summary>Код</summary><pre><code>' + esc(src.trim()) + '</code></pre></details>' +
      '</figure>';
  }
  function richText(s) {
    s = String(s);
    if (!cfg.tex) return esc(s.replace(/\$/g, ''));
    return s.split(/(\$[^$]+\$)/).map((p) => /^\$[^$]+\$$/.test(p) ? cfg.tex(p.slice(1, -1), false) : esc(p)).join('');
  }
  function plainMath(s) {  // axis titles inside SVG can't hold KaTeX: a readable approximation
    const sup = { '0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴', '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹', '-': '⁻', n: 'ⁿ' };
    const greek = { alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', Delta: 'Δ', epsilon: 'ε', theta: 'θ', lambda: 'λ',
      mu: 'μ', pi: 'π', rho: 'ρ', sigma: 'σ', tau: 'τ', phi: 'φ', omega: 'ω', Omega: 'Ω', cdot: '·', times: '×',
      infty: '∞', le: '≤', ge: '≥', to: '→', sqrt: '√' };
    return String(s).replace(/\$/g, '').replace(/\\([A-Za-z]+)/g, (m, w) => greek[w] ?? w)
      .replace(/\^\{?([0-9n-]+)\}?/g, (m, d) => d.split('').map((ch) => sup[ch] ?? ch).join(''))
      .replace(/[{}]/g, '').replace(/_/g, '');
  }

  // ---------- plot: spec parsing ----------
  function parseSpec(src) {
    const s0 = src.trim().replace(/^\uFEFF/, '');
    const tries = [
      (s) => s,
      (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:"\\])\/\/[^\n]*/g, '$1').replace(/,\s*([}\]])/g, '$1'),
      (s) => s.replace(/'/g, '"').replace(/([{,]\s*)([A-Za-z_][\w]*)\s*:/g, '$1"$2":'),
    ];
    let s = s0, err;
    for (const f of tries) {
      s = f(s);
      try { return JSON.parse(s); } catch (e) { err = e; }
    }
    throw new Error('Не понял описание графика (JSON): ' + err.message);
  }

  // ---------- plot: formulas ----------
  const FN = {
    sin: Math.sin, cos: Math.cos, tan: Math.tan, tg: Math.tan, asin: Math.asin, acos: Math.acos, atan: Math.atan,
    arcsin: Math.asin, arccos: Math.acos, arctan: Math.atan, arctg: Math.atan, atan2: Math.atan2,
    sinh: Math.sinh, cosh: Math.cosh, tanh: Math.tanh, sh: Math.sinh, ch: Math.cosh, th: Math.tanh,
    exp: Math.exp, ln: Math.log, log: Math.log, lg: Math.log10, log10: Math.log10, log2: Math.log2,
    sqrt: Math.sqrt, cbrt: Math.cbrt, abs: Math.abs, sign: Math.sign, sgn: Math.sign, floor: Math.floor,
    ceil: Math.ceil, round: Math.round, min: Math.min, max: Math.max, pow: Math.pow, hypot: Math.hypot,
    sec: (x) => 1 / Math.cos(x), csc: (x) => 1 / Math.sin(x), cot: (x) => 1 / Math.tan(x), ctg: (x) => 1 / Math.tan(x),
    frac: (x) => x - Math.floor(x), heaviside: (x) => (x < 0 ? 0 : 1),
  };
  const CONST = { pi: 'Math.PI', e: 'Math.E', inf: 'Infinity' };

  function compile(expr, vars) {
    const raw = String(expr);
    let s = raw.replace(/[−–]/g, '-').replace(/[·×]/g, '*').replace(/π/g, 'pi').replace(/√/g, 'sqrt').replace(/\*\*/g, '^')
      .replace(/^\s*[a-z]\s*(\([a-z]\))?\s*=(?!=)/i, '')
      // "sin x", "cos 2x", "ln x^2": a function written without brackets takes the next term
      .replace(/\b(sin|cos|tan|tg|cot|ctg|sec|csc|ln|lg|log|exp|sqrt|abs|arcsin|arccos|arctan|asin|acos|atan|sinh|cosh|tanh|sh|ch|th)\s+([0-9.]*[a-z]?(?:\^[0-9.]+)?)(?![a-z(])/gi,
        (m, f, arg) => (arg ? f + '(' + arg + ')' : m));
    const re = /\s*(?:(\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|([A-Za-z_][A-Za-z_0-9]*)|(<=|>=|==|!=|&&|\|\||[-+*/^(),<>?:%!]))/y;
    let i = 0, out = '', prev = null;  // prev: 'val' | 'fn' | 'op' | '(' | null
    while (i < s.length) {
      re.lastIndex = i;
      const m = re.exec(s);
      if (!m) { if (!s.slice(i).trim()) break; throw new Error('Не понял формулу «' + raw + '»'); }
      i = re.lastIndex;
      let [, num, id, op] = m;
      const valueStart = num || (id && !FN[id.toLowerCase()]) || op === '(' || (id && FN[id.toLowerCase()]);
      if (valueStart && (prev === 'val')) out += '*';  // implicit multiplication: 2x, 3(x+1), x sin(x), (x)(x)
      if (num) { out += num; prev = 'val'; continue; }
      if (id) {
        const lo = id.toLowerCase();
        if (vars.includes(lo)) { out += lo; prev = 'val'; }
        else if (CONST[lo]) { out += CONST[lo]; prev = 'val'; }
        else if (FN[lo]) { out += 'F.' + lo; prev = 'fn'; }
        else throw new Error('Неизвестное имя «' + id + '» в формуле «' + raw + '»');
        continue;
      }
      if (op === '(') { out += '('; prev = '('; continue; }
      if (op === ')') { out += ')'; prev = 'val'; continue; }
      if (op === '^') { out += '**'; prev = '^'; continue; }
      if ((op === '-' || op === '+') && (prev === null || prev === 'op' || prev === '(' || prev === '^')) {
        if (op === '-') out += prev === '^' ? '-' : '(-1)*';
        prev = prev === '^' ? '^' : 'op';
        continue;
      }
      out += op; prev = 'op';
    }
    let f;
    try { f = new Function('F', ...vars, '"use strict"; return (' + out + ');'); }
    catch (e) { throw new Error('Не понял формулу «' + raw + '»'); }
    return (...a) => { const v = f(FN, ...a); return typeof v === 'boolean' ? (v ? 1 : 0) : v; };
  }

  // ---------- plot: scales and ticks ----------
  function niceStep(span, n) {
    const raw = span / Math.max(1, n), mag = Math.pow(10, Math.floor(Math.log10(raw))), norm = raw / mag;
    return (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
  }
  function ticks(lo, hi, n) {
    const step = niceStep(hi - lo, n), out = [];
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
    return { step, values: out };
  }
  function piTicks(lo, hi, n) {
    const steps = [Math.PI / 6, Math.PI / 4, Math.PI / 2, Math.PI, 2 * Math.PI, 4 * Math.PI, 8 * Math.PI];
    const step = steps.find((s) => (hi - lo) / s <= n) || steps[steps.length - 1];
    const out = [];
    for (let k = Math.ceil(lo / step - 1e-9); k * step <= hi + 1e-9; k++) out.push(k * step);
    return { step, values: out, pi: true };
  }
  function fmt(v, step) {
    if (v === 0) return '0';
    const a = Math.abs(v);
    let s;
    if (a >= 1e6 || a < 1e-4) s = v.toExponential(1).replace('e+', 'e');
    else s = v.toFixed(Math.min(6, Math.max(0, -Math.floor(Math.log10(step) + 1e-9)))).replace(/\.?0+$/, (m) => m.includes('.') ? '' : m);
    return s.replace('-', '−');
  }
  function fmtPi(v) {
    const k = v / Math.PI, gcd = (a, b) => (b ? gcd(b, a % b) : a);
    for (const d of [1, 2, 3, 4, 6]) {
      const n = Math.round(k * d);
      if (Math.abs(n / d - k) < 1e-6) {
        if (n === 0) return '0';
        const g = gcd(Math.abs(n), d), nn = n / g, dd = d / g;
        const num = (nn < 0 ? '−' : '') + (Math.abs(nn) === 1 ? '' : Math.abs(nn)) + 'π';
        return dd === 1 ? num : num + '/' + dd;
      }
    }
    return fmt(v, 0.01);
  }
  const num = (v) => (typeof v === 'string' && /pi|π|[a-z]/i.test(v) ? compile(v, [])() : Number(v));

  // ---------- plot: drawing ----------
  function plotFigure(src, W) {
    const r = plotParts(parseSpec(src), W, {});
    return wrap('plot', r.body, src, r.title, r.legend);
  }
  // o.height: fixed height (the large view); returns the svg, legend and a model for hover readouts
  function plotParts(spec, W, o) {
    if (Array.isArray(spec)) spec = { series: spec };
    const type = String(spec.type || spec.kind || '').toLowerCase();
    const r = type === 'pie' || type === 'doughnut' || type === 'donut' ? drawPie(spec, W, type !== 'pie', o) : drawXY(spec, W, type, o);
    r.title = spec.title || '';
    return r;
  }

  function legendHtml(entries) {
    if (!entries.length) return '';
    return '<div class="gfx-legend">' + entries.map((e) => '<span class="gfx-key"><i class="' + (e.dash ? 'dash' : e.dot ? 'dot' : '') +
      '" style="--c:' + esc(e.color) + '"></i>' + richText(e.label) + (e.value != null ? '<b>' + esc(e.value) + '</b>' : '') + '</span>').join('') + '</div>';
  }

  function seriesList(spec) {
    let list = spec.series || spec.functions || spec.datasets || [];
    if (!Array.isArray(list)) list = [list];
    list = list.map((s) => (typeof s === 'string' ? { fn: s } : s));
    if (spec.fn || spec.f || spec.function) list.unshift({ fn: spec.fn || spec.f || spec.function, label: spec.label });
    if (spec.data && !spec.labels) list.push({ points: spec.data });
    else if (spec.data && spec.labels) list.push({ data: spec.data, label: spec.label });
    if (spec.points) list.push({ points: spec.points, type: spec.type === 'scatter' ? 'scatter' : undefined });
    return list;
  }

  function drawXY(spec, W, type, o) {
    const ax = spec.x && typeof spec.x === 'object' && !Array.isArray(spec.x) ? spec.x : {};
    const ay = spec.y && typeof spec.y === 'object' && !Array.isArray(spec.y) ? spec.y : {};
    if (Array.isArray(spec.x)) { ax.min = spec.x[0]; ax.max = spec.x[1]; }
    if (Array.isArray(spec.y)) { ay.min = spec.y[0]; ay.max = spec.y[1]; }
    const labels = Array.isArray(spec.labels) ? spec.labels.map(String) : (Array.isArray(spec.categories) ? spec.categories.map(String) : null);
    const list = seriesList(spec);
    if (!list.length) throw new Error('В графике нет данных (series).');
    const categorical = !!labels;
    const n = categorical ? labels.length : 0;
    const aspect = Math.max(0.32, Math.min(1.1, Number(spec.aspect) || (W < 420 ? 0.72 : 0.58)));
    const H = o.height ? Math.round(o.height) : Math.round(W * aspect);
    const axMin = ax.min != null ? num(ax.min) : null, axMax = ax.max != null ? num(ax.max) : null;

    // gather data
    const S = [];
    let xs = [], ys = [], fnYs = [];
    list.forEach((s, i) => {
      const color = s.color || PALETTE[i % PALETTE.length];
      const st = String(s.type || (type === 'scatter' ? 'scatter' : type === 'bar' || type === 'column' ? 'bar' : type === 'area' ? 'area' : 'line')).toLowerCase();
      const base = { label: s.label || s.name || (s.fn ? 'y = ' + s.fn : ''), color, kind: st, dash: !!s.dash, width: Number(s.width) || 2.4 };
      if (categorical && Array.isArray(s.data)) {
        const vals = s.data.map((v) => (v == null ? null : Number(v)));
        vals.forEach((v) => v != null && isFinite(v) && ys.push(v));
        S.push({ ...base, cat: vals });
      } else if (s.fn || s.f || s.y && typeof s.y === 'string' && !s.x) {
        const f = compile(s.fn || s.f || s.y, ['x']);
        S.push({ ...base, fn: f, domain: s.domain ? s.domain.map(num) : null, label: s.label || 'y = ' + (s.fn || s.f || s.y) });
      } else if (typeof s.x === 'string' && typeof s.y === 'string') {
        const fx = compile(s.x, ['t']), fy = compile(s.y, ['t']);
        const tr = (s.t || s.range || [0, 2 * Math.PI]).map(num), pts = [];
        for (let k = 0; k <= 900; k++) { const t = tr[0] + (tr[1] - tr[0]) * k / 900; const p = [fx(t), fy(t)]; pts.push(isFinite(p[0]) && isFinite(p[1]) ? p : null); }
        pts.forEach((p) => p && (xs.push(p[0]), ys.push(p[1])));
        S.push({ ...base, pts, kind: st === 'bar' ? 'line' : st, param: true });
      } else {
        let pts = s.points || s.data || [];
        if (!Array.isArray(pts)) pts = [];
        if (Array.isArray(s.x) && Array.isArray(s.y)) pts = s.x.map((x, k) => [x, s.y[k]]);
        pts = pts.map((p) => Array.isArray(p) ? [Number(p[0]), Number(p[1])] : p && typeof p === 'object' ? [Number(p.x), Number(p.y)] : null)
          .map((p) => (p && isFinite(p[0]) && isFinite(p[1]) ? p : null));
        pts.forEach((p) => p && (xs.push(p[0]), ys.push(p[1])));
        S.push({ ...base, pts, kind: st === 'bar' && !categorical ? 'stem' : st });
      }
    });
    const marks = (spec.marks || spec.annotations || spec.markers || []).filter((m) => m && typeof m === 'object');
    marks.forEach((m) => { if (m.x != null && m.y != null) { xs.push(num(m.x)); ys.push(num(m.y)); } });

    // x range
    let x0, x1;
    if (categorical) { x0 = 0; x1 = n; }
    else {
      const hasFn = S.some((s) => s.fn);
      const dataLo = xs.length ? Math.min(...xs) : null, dataHi = xs.length ? Math.max(...xs) : null;
      x0 = axMin ?? (dataLo != null ? dataLo : -10);
      x1 = axMax ?? (dataHi != null ? dataHi : 10);
      if (hasFn && axMin == null && axMax == null && dataLo == null) { x0 = -10; x1 = 10; }
      if (x0 === x1) { x0 -= 1; x1 += 1; }
      if (axMin == null && axMax == null && xs.length && !hasFn) { const p = (x1 - x0) * 0.04; x0 -= p; x1 += p; }
    }
    // sample functions
    S.filter((s) => s.fn).forEach((s) => {
      const d0 = s.domain ? Math.max(x0, s.domain[0]) : x0, d1 = s.domain ? Math.min(x1, s.domain[1]) : x1, N = 1000, pts = [];
      for (let k = 0; k <= N; k++) {
        const x = d0 + (d1 - d0) * k / N;
        let y; try { y = s.fn(x); } catch (e) { y = NaN; }
        if (typeof y === 'number' && isFinite(y)) { pts.push([x, y]); fnYs.push(y); } else pts.push(null);
      }
      s.pts = pts;
    });
    // y range: functions with asymptotes would blow it up, so their extremes are trimmed
    let yAll = ys.slice();
    if (fnYs.length) {
      const sorted = fnYs.slice().sort((a, b) => a - b), q = (p) => sorted[Math.floor(p * (sorted.length - 1))];
      const lo = sorted[0], hi = sorted[sorted.length - 1], ilo = q(0.03), ihi = q(0.97);
      const inner = Math.max(ihi - ilo, 1e-9);
      if (hi - lo > inner * 4) yAll.push(ilo - inner * 0.6, ihi + inner * 0.6); else yAll.push(lo, hi);
    }
    if (S.some((s) => s.cat || s.kind === 'bar' || s.kind === 'stem' || s.kind === 'area')) yAll.push(0);
    let y0 = ay.min != null ? num(ay.min) : (yAll.length ? Math.min(...yAll) : -1);
    let y1 = ay.max != null ? num(ay.max) : (yAll.length ? Math.max(...yAll) : 1);
    if (y0 === y1) { y0 -= 1; y1 += 1; }
    if (ay.min == null || ay.max == null) {
      const p = (y1 - y0) * 0.08;
      if (ay.min == null && !(y0 === 0 && yAll.every((v) => v >= 0))) y0 -= p;
      if (ay.max == null) y1 += p;
    }
    if (spec.equal || spec.square || ax.equal) {  // same scale on both axes (circles stay round)
      const sx = (x1 - x0), sy = (y1 - y0);
      const ratio = (W * 0.86) / (H * 0.8);
      if (sx / sy > ratio) { const c = (y0 + y1) / 2, h = sx / ratio / 2; y0 = c - h; y1 = c + h; }
      else { const c = (x0 + x1) / 2, h = sy * ratio / 2; x0 = c - h; x1 = c + h; }
    }

    // layout
    const yt = ticks(y0, y1, Math.max(3, Math.round(H / 46)));
    const ytLab = yt.values.map((v) => fmt(v, yt.step));
    const longest = Math.max(...ytLab.map((s) => s.length), 1);
    const yLabel = plainMath(ay.label || spec.ylabel || ''), xLabel = plainMath(ax.label || spec.xlabel || '');
    let catRot = false;
    const usePi = !!(ax.pi || ax.ticks === 'pi' || spec.pi);
    if (categorical) {
      const maxLen = Math.max(...labels.map((l) => l.length));
      catRot = maxLen * 6.6 > (W - 80) / n - 6;
    }
    const L = 14 + longest * 6.9 + (yLabel ? 18 : 0), R = 16, T = 14;
    const B = 28 + (xLabel ? 18 : 0) + (catRot ? Math.min(70, Math.max(...labels.map((l) => Math.min(l.length, 16))) * 4.6) : 0);
    const pw = W - L - R, ph = H - T - B;
    const X = (v) => L + (v - x0) / (x1 - x0) * pw, Y = (v) => T + ph - (v - y0) / (y1 - y0) * ph;
    const id = 'gfx' + (++seq);
    let g = '';

    // grid + ticks
    yt.values.forEach((v, k) => {
      const y = Y(v).toFixed(1);
      g += '<line class="g-grid' + (v === 0 ? ' g-zero' : '') + '" x1="' + L + '" x2="' + (L + pw) + '" y1="' + y + '" y2="' + y + '"/>';
      g += '<text class="g-tick" x="' + (L - 7) + '" y="' + y + '" dy="0.32em" text-anchor="end">' + ytLab[k] + '</text>';
    });
    if (categorical) {
      const band = pw / n;
      labels.forEach((lab, k) => {
        const cx = L + band * (k + 0.5), short = lab.length > 18 ? lab.slice(0, 17) + '…' : lab;
        g += catRot
          ? '<text class="g-tick" text-anchor="end" transform="translate(' + cx.toFixed(1) + ',' + (T + ph + 12) + ') rotate(-35)">' + esc(short) + '</text>'
          : '<text class="g-tick" x="' + cx.toFixed(1) + '" y="' + (T + ph + 17) + '" text-anchor="middle">' + esc(short) + '</text>';
      });
    } else {
      const xt = usePi ? piTicks(x0, x1, Math.max(3, Math.round(pw / 70))) : ticks(x0, x1, Math.max(3, Math.round(pw / 78)));
      xt.values.forEach((v) => {
        const x = X(v).toFixed(1);
        g += '<line class="g-grid' + (v === 0 ? ' g-zero' : '') + '" y1="' + T + '" y2="' + (T + ph) + '" x1="' + x + '" x2="' + x + '"/>';
        g += '<text class="g-tick" x="' + x + '" y="' + (T + ph + 17) + '" text-anchor="middle">' + (xt.pi ? fmtPi(v) : fmt(v, xt.step)) + '</text>';
      });
    }
    // axes: through zero when it is inside, else along the edge
    const ax0 = !categorical && x0 < 0 && x1 > 0 ? X(0) : L, ay0 = y0 < 0 && y1 > 0 ? Y(0) : T + ph;
    g += '<line class="g-axis" x1="' + L + '" x2="' + (L + pw) + '" y1="' + ay0.toFixed(1) + '" y2="' + ay0.toFixed(1) + '"/>';
    g += '<line class="g-axis" x1="' + ax0.toFixed(1) + '" x2="' + ax0.toFixed(1) + '" y1="' + T + '" y2="' + (T + ph) + '"/>';
    if (xLabel) g += '<text class="g-label" x="' + (L + pw) + '" y="' + (H - 6) + '" text-anchor="end">' + esc(xLabel) + '</text>';
    if (yLabel) g += '<text class="g-label" text-anchor="end" transform="translate(13,' + T + ') rotate(-90)">' + esc(yLabel) + '</text>';

    // series
    let s2 = '';
    const span = y1 - y0, lo = y0 - span * 3, hi = y1 + span * 3;
    const cy = (v) => Y(Math.max(lo, Math.min(hi, v)));
    const bars = S.filter((s) => s.cat && s.kind === 'bar');
    const band = categorical ? pw / n : 0;
    bars.forEach((s, bi) => {
      const gw = band * 0.74, bw = gw / bars.length, many = n * bars.length <= 14;
      s.cat.forEach((v, k) => {
        if (v == null || !isFinite(v)) return;
        const x = L + band * k + (band - gw) / 2 + bw * bi, yb = Y(Math.max(y0, Math.min(y1, 0)));
        const top = Math.min(Y(v), yb), h = Math.max(1, Math.abs(Y(v) - yb)), r = Math.min(5, bw / 4, h / 2);
        const pad = Math.min(3, bw * 0.12);
        s2 += '<path class="g-bar" data-k="' + k + '" fill="' + esc(s.color) + '" d="' + roundedBar(x + pad / 2, top, bw - pad, h, r, v >= 0) + '"/>';
        if (many) s2 += '<text class="g-value" x="' + (x + bw / 2).toFixed(1) + '" y="' + (v >= 0 ? top - 5 : top + h + 13).toFixed(1) + '" text-anchor="middle">' + fmt(v, niceStep(span, 50)) + '</text>';
      });
    });
    S.forEach((s) => {
      if (bars.includes(s)) return;
      let pts = s.pts;
      if (s.cat) pts = s.cat.map((v, k) => (v == null ? null : [k + 0.5, v]));
      const px = (p) => (s.cat ? L + band * p[0] : X(p[0]));
      if (s.kind === 'scatter') {
        pts.forEach((p) => { if (p) s2 += '<circle class="g-dot" cx="' + px(p).toFixed(1) + '" cy="' + cy(p[1]).toFixed(1) + '" r="3.8" fill="' + esc(s.color) + '"/>'; });
        return;
      }
      if (s.kind === 'stem') {
        pts.forEach((p) => { if (p) s2 += '<line stroke="' + esc(s.color) + '" stroke-width="2" x1="' + px(p).toFixed(1) + '" x2="' + px(p).toFixed(1) + '" y1="' + Y(0).toFixed(1) + '" y2="' + cy(p[1]).toFixed(1) + '"/><circle cx="' + px(p).toFixed(1) + '" cy="' + cy(p[1]).toFixed(1) + '" r="3.4" fill="' + esc(s.color) + '"/>'; });
        return;
      }
      // line / area, broken at gaps and asymptotes
      const segs = [];
      let cur = [], prevY = null;
      pts.forEach((p) => {
        if (!p) { if (cur.length) segs.push(cur); cur = []; prevY = null; return; }
        if (prevY != null && s.fn && Math.abs(p[1] - prevY) > span * 1.5 && (Math.max(p[1], prevY) > y1 || Math.min(p[1], prevY) < y0)) {
          if (cur.length) segs.push(cur); cur = [];
        }
        cur.push([px(p), cy(p[1])]); prevY = p[1];
      });
      if (cur.length) segs.push(cur);
      segs.forEach((seg) => {
        const d = seg.map((q, k) => (k ? 'L' : 'M') + q[0].toFixed(1) + ',' + q[1].toFixed(1)).join('');
        if (s.kind === 'area' && seg.length > 1) {
          const b0 = Y(Math.max(y0, Math.min(y1, 0))).toFixed(1);
          s2 += '<path class="g-area" fill="' + esc(s.color) + '" d="' + d + 'L' + seg[seg.length - 1][0].toFixed(1) + ',' + b0 + 'L' + seg[0][0].toFixed(1) + ',' + b0 + 'Z"/>';
        }
        s2 += '<path class="g-line" stroke="' + esc(s.color) + '" stroke-width="' + s.width + '"' + (s.dash ? ' stroke-dasharray="7 5"' : '') + ' d="' + d + '"/>';
      });
      if (!s.fn && (s.cat || pts.length <= 40)) pts.forEach((p) => { if (p) s2 += '<circle class="g-dot" cx="' + px(p).toFixed(1) + '" cy="' + cy(p[1]).toFixed(1) + '" r="3.2" fill="' + esc(s.color) + '"/>'; });
    });
    // marks: labelled points, vertical (x only) and horizontal (y only) guide lines
    // labels of points try spots around the point and take the first one free of other labels and points
    const boxes = [], pointsAt = marks.filter((m) => m.x != null && m.y != null && m.dot !== false)
      .map((m) => [categorical ? L + band * (num(m.x) + 0.5) : X(num(m.x)), cy(num(m.y))]);
    const hit = (b) => boxes.some((o) => b.x < o.x + o.w && o.x < b.x + b.w && b.y < o.y + o.h && o.y < b.y + b.h) ||
      pointsAt.some(([px2, py2]) => px2 > b.x - 5 && px2 < b.x + b.w + 5 && py2 > b.y - 5 && py2 < b.y + b.h + 5) ||
      b.x < L - 4 || b.x + b.w > L + pw + 4 || b.y < T - 4 || b.y + b.h > T + ph + 4;
    const placeLabel = (x, y, lab) => {
      const w = lab.replace(/&[a-z]+;/g, '_').length * 6.9 + 4, h = 15;
      const spots = [[8, -8 - h, 'start'], [-8, -8 - h, 'end'], [8, 6, 'start'], [-8, 6, 'end'],
                     [10, -h / 2, 'start'], [-10, -h / 2, 'end'], [-w / 2, -12 - h, 'middle'], [-w / 2, 8, 'middle']];
      let pick = null;
      for (const [dx, dy, anchor] of spots) {
        const bx = anchor === 'start' ? x + dx : anchor === 'end' ? x + dx - w : x - w / 2;
        const b = { x: bx, y: y + dy, w, h };
        if (!hit(b)) { pick = [b, anchor]; break; }
      }
      if (!pick) pick = [{ x: x + 8, y: y - 8 - h, w, h }, 'start'];
      const [b, anchor] = pick;
      boxes.push(b);
      const tx = anchor === 'start' ? b.x : anchor === 'end' ? b.x + b.w : b.x + b.w / 2;
      s2 += '<text class="g-mark-label" x="' + tx.toFixed(1) + '" y="' + (b.y + h - 3.5).toFixed(1) + '" text-anchor="' + anchor + '">' + lab + '</text>';
    };
    marks.forEach((m) => {
      const col = m.color || 'currentColor', lab = m.label ? esc(plainMath(m.label)) : '';
      if (m.x != null && m.y != null) {
        const x = (categorical ? L + band * (num(m.x) + 0.5) : X(num(m.x))), y = cy(num(m.y));
        if (m.dot !== false) s2 += '<circle class="g-mark" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="4.6" style="--c:' + esc(col) + '"/>';
        if (lab) placeLabel(x, y, lab);
      } else if (m.x != null && !categorical) {
        const x = X(num(m.x)).toFixed(1);
        s2 += '<line class="g-guide" style="--c:' + esc(col) + '" x1="' + x + '" x2="' + x + '" y1="' + T + '" y2="' + (T + ph) + '"/>';
        if (lab) s2 += '<text class="g-mark-label" x="' + (+x + 5) + '" y="' + (T + 12) + '">' + lab + '</text>';
      } else if (m.y != null) {
        const y = Y(num(m.y)).toFixed(1);
        s2 += '<line class="g-guide" style="--c:' + esc(col) + '" x1="' + L + '" x2="' + (L + pw) + '" y1="' + y + '" y2="' + y + '"/>';
        if (lab) s2 += '<text class="g-mark-label" x="' + (L + pw - 4) + '" y="' + (+y - 6) + '" text-anchor="end">' + lab + '</text>';
      }
    });

    const svg = '<svg class="g-plot" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '">' +
      '<defs><clipPath id="' + id + 'c"><rect x="' + (L - 6) + '" y="' + (T - 6) + '" width="' + (pw + 12) + '" height="' + (ph + 12) + '"/></clipPath></defs>' +
      g + '<g clip-path="url(#' + id + 'c)">' + s2 + '</g></svg>';
    const keys = S.filter((s) => s.label).map((s) => ({ label: s.label, color: s.color, dash: s.dash, dot: s.kind === 'scatter' }));
    const model = { kind: 'xy', W, H, L, T, pw, ph, x0, x1, y0, y1, categorical, labels, band, usePi,
      xLabel: xLabel || 'x', yLabel: yLabel || 'y',
      series: S.map((s) => ({ label: s.label, color: s.color, kind: s.kind, fn: s.fn || null, pts: s.cat ? null : s.pts,
                              cat: s.cat || null, param: !!s.param })),
      marks: marks.filter((m) => m.x != null || m.y != null).map((m) => ({ x: m.x != null ? num(m.x) : null, y: m.y != null ? num(m.y) : null, label: m.label || '' })) };
    return { body: svg, model, legend: keys.length > 1 || (keys.length === 1 && !spec.title) ? legendHtml(keys) : '' };
  }

  function roundedBar(x, y, w, h, r, up) {
    w = Math.max(1, w);
    if (up) return 'M' + x.toFixed(1) + ',' + (y + h).toFixed(1) + 'V' + (y + r).toFixed(1) + 'Q' + x.toFixed(1) + ',' + y.toFixed(1) + ' ' + (x + r).toFixed(1) + ',' + y.toFixed(1) +
      'H' + (x + w - r).toFixed(1) + 'Q' + (x + w).toFixed(1) + ',' + y.toFixed(1) + ' ' + (x + w).toFixed(1) + ',' + (y + r).toFixed(1) + 'V' + (y + h).toFixed(1) + 'Z';
    return 'M' + x.toFixed(1) + ',' + y.toFixed(1) + 'V' + (y + h - r).toFixed(1) + 'Q' + x.toFixed(1) + ',' + (y + h).toFixed(1) + ' ' + (x + r).toFixed(1) + ',' + (y + h).toFixed(1) +
      'H' + (x + w - r).toFixed(1) + 'Q' + (x + w).toFixed(1) + ',' + (y + h).toFixed(1) + ' ' + (x + w).toFixed(1) + ',' + (y + h - r).toFixed(1) + 'V' + y.toFixed(1) + 'Z';
  }

  function drawPie(spec, W, hole, o) {
    let labels = spec.labels || spec.categories || [], data = spec.data || spec.values;
    if (!data && spec.series && spec.series[0]) data = spec.series[0].data || spec.series[0].values;
    if (!Array.isArray(data) || !data.length) throw new Error('Для круговой диаграммы нужны "labels" и "data".');
    data = data.map((v) => Math.max(0, Number(v) || 0));
    const total = data.reduce((a, b) => a + b, 0);
    if (!total) throw new Error('В круговой диаграмме все значения нулевые.');
    const colors = spec.colors || PALETTE;
    const H = o.height ? Math.round(o.height) : Math.round(Math.min(W * 0.62, 300)), r = Math.min(H / 2 - 10, W / 2 - 10), cx = W / 2, cy = H / 2, ri = hole ? r * 0.58 : 0;
    let a = -Math.PI / 2, g = '';
    const slices = [];
    data.forEach((v, i) => {
      if (!v) return;
      const da = v / total * Math.PI * 2, a2 = a + da, large = da > Math.PI ? 1 : 0, col = colors[i % colors.length];
      const p = (ang, rad) => (cx + Math.cos(ang) * rad).toFixed(1) + ',' + (cy + Math.sin(ang) * rad).toFixed(1);
      if (da >= Math.PI * 2 - 1e-6) {
        g += '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="' + esc(col) + '"/>' + (hole ? '<circle class="g-hole" cx="' + cx + '" cy="' + cy + '" r="' + ri + '"/>' : '');
      } else {
        g += '<path class="g-slice" data-i="' + i + '" fill="' + esc(col) + '" d="M' + p(a, r) + 'A' + r + ',' + r + ' 0 ' + large + ' 1 ' + p(a2, r) +
          (hole ? 'L' + p(a2, ri) + 'A' + ri + ',' + ri + ' 0 ' + large + ' 0 ' + p(a, ri) : 'L' + cx + ',' + cy) + 'Z"/>';
      }
      if (v / total >= 0.06) {
        const mid = a + da / 2, rr = hole ? (r + ri) / 2 : r * 0.64;
        g += '<text class="g-slice-label" x="' + (cx + Math.cos(mid) * rr).toFixed(1) + '" y="' + (cy + Math.sin(mid) * rr).toFixed(1) +
          '" dy="0.35em" text-anchor="middle">' + Math.round(v / total * 100) + '%</text>';
      }
      slices.push({ a0: a, a1: a2, i, label: String(labels[i] ?? '#' + (i + 1)), value: v, pct: v / total * 100, color: col });
      a = a2;
    });
    if (hole) g += '<text class="g-center" x="' + cx + '" y="' + cy + '" dy="0.35em" text-anchor="middle">' + esc(spec.center ?? fmt(total, niceStep(total, 50))) + '</text>';
    const svg = '<svg class="g-plot" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '">' + g + '</svg>';
    const legend = legendHtml(data.map((v, i) => ({ label: String(labels[i] ?? '#' + (i + 1)), color: colors[i % colors.length], value: fmt(v, niceStep(total, 50)) })));
    return { body: svg, legend, model: { kind: 'pie', W, H, cx, cy, r, ri, slices, total } };
  }

  // ---------- svg ----------
  // ---------- colors: white backgrounds and black ink don't work on the dark panel ----------
  const NAMED = { white: [255, 255, 255], black: [0, 0, 0], snow: [255, 250, 250], ivory: [255, 255, 240], whitesmoke: [245, 245, 245],
    gainsboro: [220, 220, 220], lightgray: [211, 211, 211], lightgrey: [211, 211, 211], silver: [192, 192, 192], gray: [128, 128, 128],
    grey: [128, 128, 128], dimgray: [105, 105, 105], darkgray: [169, 169, 169], lightyellow: [255, 255, 224], lightblue: [173, 216, 230],
    aliceblue: [240, 248, 255], azure: [240, 255, 255], beige: [245, 245, 220], linen: [250, 240, 230], honeydew: [240, 255, 240],
    mintcream: [245, 255, 250], lavender: [230, 230, 250], lightgreen: [144, 238, 144], lightpink: [255, 182, 193], lightcyan: [224, 255, 255],
    lemonchiffon: [255, 250, 205], papayawhip: [255, 239, 213], seashell: [255, 245, 238], ghostwhite: [248, 248, 255], floralwhite: [255, 250, 240],
    navy: [0, 0, 128], darkblue: [0, 0, 139], darkslategray: [47, 79, 79], darkgreen: [0, 100, 0], maroon: [128, 0, 0] };
  function parseColor(c) {
    c = String(c || '').trim().toLowerCase();
    let m;
    if ((m = c.match(/^#([0-9a-f]{3,4})$/))) return m[1].slice(0, 3).split('').map((h) => parseInt(h + h, 16));
    if ((m = c.match(/^#([0-9a-f]{6})([0-9a-f]{2})?$/))) return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16));
    if ((m = c.match(/^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/))) return [+m[1], +m[2], +m[3]];
    return NAMED[c] || null;
  }
  const lum = (rgb) => (rgb ? (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255 : 0);
  const hex = (rgb) => '#' + rgb.map((v) => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0')).join('');
  const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
  // light fills become a dark tint of the same hue, near-black ink becomes the text color
  function adaptColor(c, role, dark) {
    if (!dark) return c;
    const rgb = parseColor(c);
    if (!rgb) return c;
    const L = lum(rgb), sat = Math.max(...rgb) - Math.min(...rgb);
    if (L < 0.22 && sat < 60) return role === 'fill' && L > 0.12 ? hex(mix(rgb, [38, 43, 56], 0.6)) : 'currentColor';
    if (role === 'fill' && L > 0.78) {
      if (sat < 24) return '#1e222b';                       // white / light gray box
      return hex(mix([23, 26, 32], rgb, 0.3));              // pastel box: keep its hue, dark
    }
    return c;
  }
  function svgClean(src) {
    const text = src.trim();
    const doc = new DOMParser().parseFromString(text, 'image/svg+xml');
    const root = doc.documentElement;
    if (!root || root.nodeName.toLowerCase() !== 'svg' || doc.querySelector('parsererror'))
      throw new Error('SVG с ошибкой разметки.');
    root.querySelectorAll('script, foreignObject, iframe, object, embed, audio, video, animate[attributeName^="on"], set').forEach((n) => n.remove());
    const dark = cfg.theme !== 'light';
    const walk = (el) => {
      const tag = el.nodeName.toLowerCase(), isText = tag === 'text' || tag === 'tspan' || tag === 'textpath';
      for (const at of Array.from(el.attributes)) {
        const nm = at.name.toLowerCase(), v = at.value.trim();
        if (nm.startsWith('on')) el.removeAttribute(at.name);
        else if ((nm === 'href' || nm === 'xlink:href') && !v.startsWith('#') && !/^data:image\//i.test(v)) el.removeAttribute(at.name);
        else if (nm === 'fill' || nm === 'stroke' || nm === 'color' || nm === 'stop-color') {
          const c = adaptColor(v, nm === 'stroke' ? 'stroke' : isText ? 'text' : 'fill', dark);
          if (c !== v) el.setAttribute(at.name, c);
        } else if (nm === 'style') {
          el.setAttribute('style', v.replace(/url\((?!\s*['"]?#)[^)]*\)/gi, 'none').replace(/background(-color)?\s*:[^;]+;?/gi, '')
            .replace(/(fill|stroke|color|stop-color)\s*:\s*([^;]+)/gi, (m, k, c) =>
              k + ':' + adaptColor(c.trim(), k.toLowerCase() === 'stroke' ? 'stroke' : isText ? 'text' : 'fill', dark)));
        }
      }
      Array.from(el.children).forEach(walk);
    };
    // a full-size light backdrop would glare on the dark panel: drop it before the colors are adapted
    const vb0 = (root.getAttribute('viewBox') || '').split(/[\s,]+/).map(Number);
    const full = (r) => {
      const w = r.getAttribute('width') || '', h = r.getAttribute('height') || '';
      if (w === '100%' && (h === '100%' || !h)) return true;
      return vb0.length === 4 && parseFloat(w) >= vb0[2] * 0.9 && parseFloat(h) >= vb0[3] * 0.9;
    };
    Array.from(root.children).slice(0, 3).forEach((r) => {
      const f = r.getAttribute('fill') || ((r.getAttribute('style') || '').match(/fill\s*:\s*([^;]+)/) || [])[1] || '#000';
      if (r.nodeName === 'rect' && full(r) && lum(parseColor(f)) > 0.6) r.remove();
    });
    root.removeAttribute('style');
    walk(root);
    if (!root.getAttribute('viewBox')) {
      const w = parseFloat(root.getAttribute('width')), h = parseFloat(root.getAttribute('height'));
      if (w && h) root.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    }
    const vb = (root.getAttribute('viewBox') || '').split(/[\s,]+/).map(Number);
    root.removeAttribute('height');
    root.setAttribute('width', '100%');
    if (vb.length === 4 && vb[2] > 0) root.setAttribute('style', 'max-width:' + Math.max(260, Math.min(760, vb[2] * 1.4)) + 'px');
    root.setAttribute('class', 'g-user');
    let title = '';
    const t = root.querySelector(':scope > title');
    if (t) { title = t.textContent.trim(); t.remove(); }
    return { svg: new XMLSerializer().serializeToString(root), title };
  }
  function svgFigure(src) {
    const r = svgClean(src);
    return wrap('svg', r.svg, src, r.title);
  }

  // ---------- mermaid ----------
  let mmTheme = null;
  function mermaidInit() {
    if (mmTheme === cfg.theme) return;
    mmTheme = cfg.theme;
    const dark = cfg.theme !== 'light';
    const v = dark ? {
      darkMode: true, background: '#171a20', fontSize: '14px',
      primaryColor: '#262c4d', primaryTextColor: '#e8eaee', primaryBorderColor: '#7c8cff',
      secondaryColor: '#1d3a31', secondaryTextColor: '#e8eaee', secondaryBorderColor: '#5fe0a0',
      tertiaryColor: '#33263c', tertiaryTextColor: '#e8eaee', tertiaryBorderColor: '#c792ea',
      lineColor: '#8b93a1', textColor: '#e8eaee', mainBkg: '#262c4d', nodeBorder: '#7c8cff',
      clusterBkg: '#1b1f27', clusterBorder: '#353c4b', edgeLabelBackground: '#1e222a', titleColor: '#e8eaee',
      noteBkgColor: '#2b2616', noteTextColor: '#ffe3a3', noteBorderColor: '#6b5a2e',
      actorBkg: '#262c4d', actorBorder: '#7c8cff', actorTextColor: '#e8eaee', signalColor: '#c4c9d4', signalTextColor: '#e8eaee',
      labelBoxBkgColor: '#262c4d', labelBoxBorderColor: '#7c8cff', labelTextColor: '#e8eaee', loopTextColor: '#c4c9d4',
      activationBkgColor: '#323a63', activationBorderColor: '#7c8cff', sequenceNumberColor: '#171a20',
      pie1: PALETTE[0], pie2: PALETTE[1], pie3: PALETTE[2], pie4: PALETTE[3], pie5: PALETTE[4], pie6: PALETTE[5],
      pieStrokeColor: '#171a20', pieTitleTextColor: '#e8eaee', pieSectionTextColor: '#171a20', pieLegendTextColor: '#e8eaee',
      git0: PALETTE[0], git1: PALETTE[1], git2: PALETTE[2], git3: PALETTE[3],
      cScale0: '#2c3363', cScale1: '#1f4a3c', cScale2: '#4d3a22', cScale3: '#4a2533', cScale4: '#1f3f55', cScale5: '#3d2a4f',
      cScaleLabel0: '#e8eaee', cScaleLabel1: '#e8eaee', cScaleLabel2: '#e8eaee', cScaleLabel3: '#e8eaee', cScaleLabel4: '#e8eaee', cScaleLabel5: '#e8eaee',
    } : {
      background: '#ffffff', fontSize: '14px',
      primaryColor: '#eef0ff', primaryTextColor: '#1b1e27', primaryBorderColor: '#4f5fd6',
      secondaryColor: '#e7f8f0', secondaryTextColor: '#1b1e27', secondaryBorderColor: '#2f9e6e',
      tertiaryColor: '#f5eefc', tertiaryTextColor: '#1b1e27', tertiaryBorderColor: '#9a6cc4',
      lineColor: '#5b6372', textColor: '#1b1e27', mainBkg: '#eef0ff', nodeBorder: '#4f5fd6',
      clusterBkg: '#f7f8fc', clusterBorder: '#dfe2ea', edgeLabelBackground: '#ffffff', titleColor: '#1b1e27',
      noteBkgColor: '#fff6dd', noteTextColor: '#5a4310', noteBorderColor: '#e7cf8a',
      pie1: '#4f5fd6', pie2: '#2f9e6e', pie3: '#e08a2e', pie4: '#d6456b', pie5: '#2a8fd6', pie6: '#9a6cc4',
    };
    window.mermaid.initialize({
      startOnLoad: false, securityLevel: 'strict', theme: 'base', themeVariables: v,
      fontFamily: '"Segoe UI Variable Text", "Segoe UI", sans-serif',
      flowchart: { curve: 'basis', padding: 14, htmlLabels: true }, sequence: { mirrorActors: false },
    });
  }
  function mermaidFigure(src, key) {
    const { text, title } = mermaidPrep(src);
    const id = 'gfxm' + (++seq), entry = { pending: true };
    pending++;
    Promise.resolve().then(() => window.mermaid.render(id, text)).then(({ svg }) => {
      cache.set(key, { html: wrap('mermaid', svg, src, title) });
    }).catch((e) => {
      const msg = String((e && (e.message || e.str)) || e).split('\n')[0].slice(0, 160);
      cache.set(key, { error: 'Ошибка в описании схемы: ' + msg });
    }).finally(() => {
      cleanupMermaid(id);
      asyncDone();
    });
    return entry;
  }
  function cleanupMermaid(id) {
    ['d' + id, id, 'i' + id].forEach((x) => { const n = document.getElementById(x); if (n && !n.closest('#content, #doc, #stage')) n.remove(); });
  }
  function asyncDone() {
    pending--;
    if (cfg.onAsync) cfg.onAsync();
    if (!pending) { const w = settleWaiters; settleWaiters = []; w.forEach((r) => r()); }
  }
  function mermaidRender(src) {  // for the large view
    const { text, title } = mermaidPrep(src), id = 'gfxz' + (++seq);
    return Promise.resolve().then(() => window.mermaid.render(id, text)).then(({ svg }) => ({ svg, title }))
      .finally(() => cleanupMermaid(id));
  }
  function mermaidPrep(src) {
    if (!window.mermaid) throw new Error('Модуль схем не загрузился.');
    mermaidInit();
    let text = src.trim(), title = '';
    const tm = text.match(/^---\s*\n\s*title:\s*(.+)\n---\s*\n/);
    if (tm) { title = tm[1].trim(); text = text.slice(tm[0].length); }
    // the assistant's own theme switches (%%{init}%%) and white node colors would break the dark look
    text = text.replace(/%%\{[\s\S]*?\}%%\s*/g, '');
    if (cfg.theme !== 'light') {
      text = text.split('\n').map((line) => (!/^\s*(style|classDef|linkStyle)\b/.test(line) ? line :
        line.replace(/(fill|color|stroke|background)\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]*\)|[a-zA-Z]+)/g, (m, k, c) => {
          let v = adaptColor(c, k === 'stroke' ? 'stroke' : k === 'color' ? 'text' : 'fill', true);
          if (v === 'currentColor') v = k === 'stroke' ? '#8b93a1' : '#e8eaee';
          return k + ':' + v;
        }))).join('\n');
    }
    return { text, title };
  }

  // ---------- python (matplotlib): the program runs the code and sends back PNG pictures ----------
  function pyStart(src, key) {
    const pre = window.__py && window.__py[src.trim()];   // the PDF export gets results that are already there
    if (pre) return pyResult(src, pre);
    if (!cfg.pyHost) throw new Error('Код Python здесь не выполняется.');
    pySrc.set(key, src);
    pending++;
    host({ op: 'py', key, src });
    return { pending: true };
  }
  function pyResult(src, res) {
    if (res.error && !(res.images || []).length) return { error: res.error };
    // a simple matplotlib figure comes as a chart spec: drawn live (hover, zoom), otherwise as the picture
    const specs = res.specs || [];
    const live = [];
    let specTitle = '';
    const w = Math.round(Math.max(300, Math.min(820, cfg.width())) / 10) * 10;
    const imgs = (res.images || []).map((b, i) => {
      const list = Array.isArray(specs[i]) ? specs[i] : specs[i] ? [specs[i]] : [];
      if (list.length) {
        try {
          const parts = list.map((sp) => plotParts(JSON.parse(JSON.stringify(sp)), w, {}));
          const html = parts.map((r, k) => '<div class="g-live">' + (k && r.title ? '<div class="g-sub">' + richText(r.title) + '</div>' : '') +
            r.body + (r.legend || '') + '</div>').join('');
          if (!live.length) specTitle = parts[0].title;
          const ct = (src.match(/^\s*#\s*(?:title|название)\s*:\s*(.+)$/im) || [])[1];
          live.push(...list.map((sp, k) => (k === 0 && ct && !sp.title ? Object.assign({}, sp, { title: ct.trim() }) : sp)));
          return html;
        } catch (e) { /* fall back to the picture */ }
      }
      return '<img class="g-img" data-i="' + i + '" src="data:image/png;base64,' + b + '">';
    }).join('');
    const out = res.stdout && res.stdout.trim() ? '<pre class="gfx-out">' + esc(res.stdout.trim().slice(0, 4000)) + '</pre>' : '';
    const warn = res.error ? '<div class="gfx-note gfx-note-soft">' + esc(res.error) + '</div>' : '';
    if (!imgs && !out) return { error: 'Код выполнился, но ничего не нарисовал.' };
    const tm = src.match(/^\s*#\s*(?:title|название)\s*:\s*(.+)$/im);
    let html = wrap('py', imgs + out + warn, src, tm ? tm[1].trim() : specTitle);
    // a function as the replacement: "$&" inside the data (formulas in labels) must not be read as a pattern
    if (live.length) html = html.replace('<figure class="gfx gfx-py" data-lang="py"',
      () => '<figure class="gfx gfx-py" data-lang="py" data-specs="' + esc(JSON.stringify(live)) + '"');
    return { html, images: res.images || [] };
  }
  function pyDone(key, res) {
    const src = pySrc.get(key);
    if (src == null) return;
    pySrc.delete(key);
    cache.set(key, pyResult(src, res || { error: 'Нет ответа' }));
    asyncDone();
  }

  // ---------- click: open the picture large ----------
  window.addEventListener('error', (e) => { if (cfg.pyHost) host({ op: 'jserror', text: (e.message || '') + ' @' + (e.lineno || '') }); });
  document.addEventListener('click', (e) => {
    if (!cfg.pyHost) return;
    const fig = e.target.closest && e.target.closest('figure.gfx');
    if (!fig || e.target.closest('.gfx-src') || window.getSelection().toString()) return;
    // live charts from Python code open as charts, several axes of one figure one after another
    const figs = [];
    let index = 0;
    document.querySelectorAll('figure.gfx').forEach((f) => {
      if (f === fig) index = figs.length;
      let specs = null;
      try { specs = f.dataset.specs ? JSON.parse(f.dataset.specs) : null; } catch (er) { specs = null; }
      if (specs) specs.forEach((sp) => figs.push({ type: 'plot', src: JSON.stringify(sp) }));
      else figs.push({ type: f.dataset.lang, src: (f.querySelector('.gfx-src code') || {}).textContent || '' });
    });
    host({ op: 'zoom', index, figs });
  });

  window.Graphics = {
    config(o) { Object.assign(cfg, o); },
    extract, inject,
    settle() { return pending ? new Promise((r) => settleWaiters.push(r)) : Promise.resolve(); },
    has(md) { return /```[ \t]*(plot|chart|graph|mermaid|svg|python|py)\b/i.test(md); },
    pyDone, host,
    // for the large view (zoom.html)
    parseSpec, plotParts, svgClean, mermaidRender, compile, fmt, fmtPi, niceStep, richText, plainMath,
  };
})();
