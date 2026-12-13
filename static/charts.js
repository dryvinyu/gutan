/* Local Canvas quote panel. All x coordinates use trading sessions, not wall time. */
(() => {
  'use strict';
  const UP = '#ff7271',
    DOWN = '#32d5ab',
    DIM = '#8997a9',
    LINE = '#2c3440';
  const MA = [
    [5, '#f7c36a'],
    [10, '#b49afa'],
    [20, '#76b4ff'],
  ];
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const price = (v) => v.toFixed(2);
  const volume = (v) =>
    v >= 1e8 ? (v / 1e8).toFixed(2) + '亿' : v >= 1e4 ? (v / 1e4).toFixed(1) + '万' : v.toLocaleString('zh-CN');
  const cleanups = new WeakMap();

  function prepare(items, mode) {
    const bars = [];
    for (const row of items || []) {
      if (mode === 'trend') {
        const m = /^(\d{4}-\d\d-\d\d) (\d\d):(\d\d)/.exec(row.time);
        if (!m || !(+row.price > 0)) continue;
        const t = +m[2] * 60 + +m[3];
        if (t < 570 || (t > 690 && t < 780) || t > 900) continue;
        bars.push({ ...row, close: +row.price, date: row.time, minute: t - (t <= 690 ? 570 : 660) });
        continue;
      }
      if (![row.low, row.open, row.high, row.close].every((n) => Number.isFinite(n) && n > 0)) continue;
      if (mode === 'week') {
        // Monday through Sunday, including short weeks and weeks spanning New Year.
        const week = Math.floor((Date.parse(row.date) / 86400000 + 3) / 7);
        const last = bars.at(-1);
        if (last && last.week === week) {
          last.date = row.date;
          last.close = row.close;
          last.low = Math.min(last.low, row.low);
          last.high = Math.max(last.high, row.high);
          last.volume += row.volume;
          last.amount = last.amount == null || row.amount == null ? null : last.amount + row.amount;
        } else bars.push({ ...row, week, first: row.date });
      } else bars.push({ ...row });
    }
    // Averages include history outside the visible range. No partial-window estimates.
    if (mode !== 'trend')
      for (const [period] of MA) {
        let sum = 0;
        bars.forEach((b, i) => {
          sum += b.close;
          if (i >= period) sum -= bars[i - period].close;
          if (i + 1 >= period) b['ma' + period] = sum / period;
        });
      }
    return bars;
  }

  window.paintChart = function paintChart(container, items, mode = 'day', referencePrice) {
    if (!container) return;
    cleanups.get(container)?.();
    const data = prepare(items, mode);
    const trend = mode === 'trend',
      weekly = mode === 'week';
    if (!data.length) {
      const blank = document.createElement('div');
      blank.className = 'empty';
      blank.textContent = trend ? '暂无可用分时数据' : '暂无可用日线数据';
      container.replaceChildren(blank);
      return;
    }

    const canvas = document.createElement('canvas');
    const tip = document.createElement('div');
    tip.className = 'tip';
    tip.hidden = true;
    tip.style.zIndex = '2';
    canvas.style.touchAction = 'pan-y';
    canvas.tabIndex = 0;
    canvas.setAttribute('role', 'img');
    canvas.setAttribute(
      'aria-label',
      (trend ? '分时' : weekly ? '周K' : '日K') +
        '走势与成交量，最新 ' +
        data.at(-1).date +
        '，价格 ' +
        price(data.at(-1).close) +
        '。左右方向键查看数据'
    );
    container.replaceChildren(canvas, tip);
    const ctx = canvas.getContext('2d');
    let count = null,
      start = 0,
      hover = -1,
      drag = null,
      frame = 0,
      geometry;
    let observer;
    const controller = new AbortController();
    const on = (type, fn, opts = {}) => canvas.addEventListener(type, fn, { ...opts, signal: controller.signal });
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(draw);
    };
    function cleanup() {
      observer?.disconnect();
      controller.abort();
      cancelAnimationFrame(frame);
      if (cleanups.get(container) === cleanup) cleanups.delete(container);
    }
    cleanups.set(container, cleanup);

    function line(x1, y1, x2, y2, color, pattern = []) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.setLineDash(pattern);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    function label(text, x, y, color = DIM, align = 'left') {
      ctx.fillStyle = color;
      ctx.textAlign = align;
      ctx.fillText(text, x, y);
    }
    function dot(x, y, r, color) {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, 2 * Math.PI);
      ctx.fill();
    }
    function tooltip(bar, i, w, h, px) {
      const title = weekly && bar.date !== bar.first ? bar.first + ' 至 ' + bar.date.slice(5) : bar.date;
      const prior = trend ? +referencePrice : data[i - 1]?.close;
      const change = prior > 0 ? (bar.close / prior - 1) * 100 : null;
      const pct = change == null ? '' : '   ' + (change >= 0 ? '+' : '') + change.toFixed(2) + '%';
      const fmt = (v) =>
        Number(v.toFixed(3)).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 3 });
      const info = [title];
      if (trend) info.push('价格  ' + fmt(bar.close) + pct);
      else
        info.push(
          '开  ' + fmt(bar.open) + '    高  ' + fmt(bar.high),
          '收  ' + fmt(bar.close) + '    低  ' + fmt(bar.low)
        );
      if (!trend && pct) info.push('涨跌幅' + pct);
      if (Number.isFinite(bar.volume)) info.push('成交量  ' + volume(bar.volume) + '股');
      if (Number.isFinite(bar.amount)) info.push('成交额  ' + volume(bar.amount) + '元');
      tip.textContent = info.join('\n');
      tip.hidden = false;
      const room = geometry.right - tip.offsetWidth - 5;
      const rightSide = room > px + 8 ? room : w - tip.offsetWidth - 5;
      tip.style.left = clamp(px > w / 2 ? 5 : rightSide, 0, Math.max(0, w - tip.offsetWidth)) + 'px';
      tip.style.top = Math.max(0, Math.min(8, h - tip.offsetHeight)) + 'px';
    }
    function draw() {
      frame = 0;
      if (!canvas.isConnected || canvas.parentNode !== container) {
        cleanup();
        return;
      }
      const w = canvas.clientWidth,
        h = canvas.clientHeight;
      if (w < 100 || h < 75) return;
      const scale = Math.min(window.devicePixelRatio || 1, 3);
      const pw = Math.round(w * scale),
        ph = Math.round(h * scale);
      if (canvas.width !== pw || canvas.height !== ph) {
        canvas.width = pw;
        canvas.height = ph;
      }
      ctx.setTransform(pw / w, 0, 0, ph / h, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.textBaseline = 'middle';
      ctx.lineJoin = 'round';
      const small = w < 430;
      const font = (small ? '10' : '11') + 'px "SF Pro Text",Inter,Arial,sans-serif';
      ctx.font = font;
      const n = trend ? data.length : Math.min(data.length, count ?? clamp(Math.floor((w - 44) / 9), 26, 64));
      start = count == null ? data.length - n : clamp(start, 0, data.length - n);
      const rows = data.slice(start, start + n);
      const values = [];
      for (const b of rows) {
        if (trend) values.push(b.close);
        else {
          values.push(b.high, b.low);
          for (const [period] of MA) if (b['ma' + period]) values.push(b['ma' + period]);
        }
      }
      const baseline = trend && Number.isFinite(+referencePrice) && +referencePrice > 0 ? +referencePrice : null;
      if (baseline) values.push(baseline);
      let lo = Math.min(...values),
        hi = Math.max(...values);
      const pad = Math.max((hi - lo) * 0.09, 0.025);
      lo = Math.max(0, lo - pad);
      hi += pad;
      const left = 3,
        right = w - Math.max(45, Math.ceil(ctx.measureText(price(hi)).width) + 15);
      const top = 11,
        bottom = Math.round(h * 0.71),
        vtop = bottom + 12,
        floor = h - 24;
      const pxWidth = right - left;
      const step = pxWidth / (trend ? 240 : n);
      const x = (i) => (trend ? left + step * rows[i].minute : left + step * (i + 0.5));
      const y = (v) => top + ((hi - v) / (hi - lo)) * (bottom - top);
      const volMax = Math.max(1, ...rows.map((b) => b.volume || 0));
      const indexes = rows.map((_, i) => x(i));
      geometry = { left, right, step, n, xs: indexes };
      const last = rows.at(-1);
      const cross = hover >= start && hover < start + n ? hover - start : -1;
      const selected = cross >= 0 ? rows[cross] : last;
      const mark = y(selected.close);
      const ink = cross >= 0 ? '#e6eaf0' : trend ? '#6eceff' : last.close >= last.open ? UP : DOWN;

      // Price scale, trading-time grid and lower volume pane.
      for (let i = 0; i <= 4; i++) {
        const v = hi - ((hi - lo) * i) / 4,
          yy = y(v);
        line(left, yy, right, yy, LINE, [3, 4]);
        if (Math.abs(yy - mark) > 13 && (!baseline || Math.abs(yy - y(baseline)) > 12))
          label(price(v), w - 3, yy, DIM, 'right');
      }
      if (baseline) {
        const yy = y(baseline);
        line(left, yy, right, yy, '#7c8c9f99', [5, 4]);
        if (Math.abs(yy - mark) > 13) label(price(baseline), w - 3, yy, '#b3bfd1', 'right');
      }
      const ticks = trend ? (small ? [0, 120, 240] : [0, 60, 120, 180, 240]) : null;
      const num = trend ? ticks.length : Math.min(n, clamp(Math.floor(pxWidth / 96) + 1, 3, 7));
      for (let j = 0; j < num; j++) {
        const index = Math.round((j / Math.max(1, num - 1)) * (n - 1));
        const xx = trend ? left + ticks[j] * step : x(index);
        const date = rows[index].date;
        const text = trend
          ? ['09:30', '10:30', '11:30/13:00', '14:00', '15:00'][ticks[j] / 60]
          : (weekly && !j) || (date.slice(0, 4) !== last.date.slice(0, 4) && !j)
            ? date.slice(2)
            : date.slice(5);
        if (j && j !== num - 1) line(xx, top, xx, floor, '#29313a', [3, 5]);
        const half = ctx.measureText(text).width / 2;
        label(text, clamp(xx, left + half, right - half), h - 9, DIM, 'center');
      }
      line(left, vtop - 4, right, vtop - 4, LINE);
      line(left, floor, right, floor, LINE);
      label(volume(volMax), w - 3, vtop + 3, DIM, 'right');
      label('股', w - 3, floor - 6, DIM, 'right');

      const width = Math.max(0.7, Math.min(20, step * (trend ? 0.72 : 0.67)));
      for (let i = 0; i < n; i++) {
        const b = rows[i],
          xx = x(i);
        const prior = trend ? (rows[i - 1]?.close ?? baseline ?? b.close) : b.open;
        const color = b.close > prior ? UP : b.close < prior ? DOWN : '#95a2b1';
        if (!trend) {
          line(xx, y(b.high), xx, y(b.low), color);
          ctx.fillStyle = color;
          ctx.fillRect(
            xx - width / 2,
            Math.min(y(b.open), y(b.close)),
            width,
            Math.max(1.35, Math.abs(y(b.open) - y(b.close)))
          );
        }
        const vh = ((b.volume || 0) / volMax) * (floor - vtop);
        ctx.fillStyle = color + 'a8';
        if (vh > 0) ctx.fillRect(xx - width / 2, floor - vh, width, vh);
      }

      if (trend) {
        const fill = ctx.createLinearGradient(0, top, 0, bottom);
        fill.addColorStop(0, '#50beff52');
        fill.addColorStop(1, '#3283ff03');
        ctx.beginPath();
        rows.forEach((b, i) => ctx[i ? 'lineTo' : 'moveTo'](x(i), y(b.close)));
        ctx.strokeStyle = '#65cbff';
        ctx.lineWidth = 1.8;
        ctx.stroke();
        ctx.lineTo(x(n - 1), bottom);
        ctx.lineTo(x(0), bottom);
        ctx.closePath();
        ctx.fillStyle = fill;
        ctx.fill();
        dot(x(n - 1), y(last.close), 4.5, '#65cbff3b');
        dot(x(n - 1), y(last.close), 2.2, '#74d2ff');
      } else
        for (const [period, color] of MA) {
          ctx.beginPath();
          let started = false;
          rows.forEach((b, i) => {
            const v = b['ma' + period];
            if (!v) return;
            ctx[started ? 'lineTo' : 'moveTo'](x(i), y(v));
            started = true;
          });
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.35;
          ctx.stroke();
        }

      line(left, mark, right, mark, ink + (cross >= 0 ? '90' : '75'), [4, 4]);
      ctx.fillStyle = ink;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(right + 1, mark - 8, w - right - 1, 16, 3);
      else ctx.rect(right + 1, mark - 8, w - right - 1, 16);
      ctx.fill();
      ctx.font = '600 ' + font;
      label(price(selected.close), (right + w) / 2, mark, '#101821', 'center');
      if (cross >= 0) {
        const px = x(cross);
        line(px, top, px, floor, '#bec9d49e', [4, 4]);
        dot(px, mark, 4, '#171b21');
        dot(px, mark, 2.6, ink);
        tooltip(selected, hover, w, h, px);
      } else tip.hidden = true;
    }

    function point(e) {
      if (!geometry) return;
      const { left, right, xs, step, n } = geometry;
      const px = e.clientX - canvas.getBoundingClientRect().left;
      if (drag && !trend) {
        const offset = Math.round((px - drag.x) / step);
        if (offset || drag.moved) {
          drag.moved = true;
          count = n;
          start = clamp(drag.start - offset, 0, data.length - n);
          hover = -1;
          schedule();
          return;
        }
      }
      if (px < left - 3 || px > right + 3 || (trend && px > xs.at(-1) + step)) hover = -1;
      else {
        let nearest = 0;
        for (let i = 1; i < xs.length; i++) if (Math.abs(px - xs[i]) <= Math.abs(px - xs[nearest])) nearest = i;
        hover = start + nearest;
      }
      schedule();
    }
    on('pointerdown', (e) => {
      if (e.button !== 0 || !geometry) return;
      if (!trend && e.pointerType !== 'touch') {
        canvas.setPointerCapture(e.pointerId);
        drag = { x: e.clientX - canvas.getBoundingClientRect().left, start };
      }
      point(e);
    });
    on('pointermove', point);
    on('pointerup', () => {
      drag = null;
    });
    on('lostpointercapture', () => {
      drag = null;
    });
    on('pointerleave', (e) => {
      if (e.pointerType !== 'touch') {
        hover = -1;
        schedule();
      }
    });
    on('pointercancel', () => {
      drag = null;
      hover = -1;
      schedule();
    });
    on('blur', () => {
      hover = -1;
      schedule();
    });
    on('focus', (e) => {
      if (e.target.matches(':focus-visible')) {
        hover = start + (geometry?.n || 1) - 1;
        schedule();
      }
    });
    const reset = () => {
      count = null;
      hover = -1;
      drag = null;
      schedule();
    };
    on('dblclick', reset);
    on('keydown', (e) => {
      if (e.key === 'Escape') return reset();
      if (!geometry || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault();
      const end = start + geometry.n - 1;
      const index = hover < 0 ? end : hover;
      hover =
        e.key === 'Home'
          ? start
          : e.key === 'End'
            ? end
            : clamp(index + (e.key === 'ArrowLeft' ? -1 : 1), start, end);
      schedule();
    });
    on(
      'wheel',
      (e) => {
        if (!e.ctrlKey || !geometry || trend || !e.deltaY) return;
        e.preventDefault();
        const { left, right, n } = geometry;
        const pivot = clamp((e.clientX - canvas.getBoundingClientRect().left - left) / (right - left), 0, 1);
        const target = clamp(Math.round(n * (e.deltaY > 0 ? 1.16 : 0.86)), Math.min(12, data.length), data.length);
        start = clamp(Math.round(start + (n - target) * pivot), 0, data.length - target);
        count = target;
        hover = -1;
        schedule();
      },
      { passive: false }
    );
    window.addEventListener('resize', schedule, { signal: controller.signal });
    if (window.ResizeObserver) {
      observer = new ResizeObserver(schedule);
      observer.observe(canvas);
    }
    draw();
    return cleanup;
  };
})();
