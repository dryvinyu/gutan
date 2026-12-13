'use strict';
const $ = (selector) => document.querySelector(selector);
const esc = (t) =>
  String(t ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]
  );
const num = (v, n = 2) =>
  v == null || !Number.isFinite(Number(v))
    ? '—'
    : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: n, maximumFractionDigits: n });
const rate = (v) => (v == null ? '—' : (v > 0 ? '+' : '') + num(v) + '%');
const tone = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const color = (v, t) => `<span class="${tone(v)}">${t ?? rate(v)}</span>`;
const yi = (v) => (v == null ? '—' : num(v / 1e8) + ' 亿');
const names = {
  home: '市场总览',
  scan: '选股雷达',
  book: '自选持仓',
  paper: '模拟账户',
  log: '复盘日志',
  alerts: '消息中心',
  settings: '偏好设置',
  chat: '股探助手',
  stock: '个股研究',
};
const paths = {
  search: 'M20 20l-5.1-5.1 M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  refresh: 'M21 3v6h-6M3 21v-6h6M4 9a8 8 0 0 1 13-4l4 4M3 15l4 4a8 8 0 0 0 13-4',
  settings: 'M5 5h14M3 12h18M5 19h14M9 3v4M15 10v4M10 17v4',
  spark: 'M11 2Q11 12 2 12Q11 12 11 22Q11 12 20 12Q11 12 11 2M19 2v5M16.5 4.5h5',
  star: 'M12 2l3 6.4 7 1-5 5 1.1 7L12 18l-6.1 3.4 1.1-7-5-5 7-1z',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  close: 'M5 5l14 14M5 19L19 5',
};
function icon(key) {
  return `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[key]}"/></svg>`;
}
document.querySelectorAll('[data-icon]').forEach((i) => (i.innerHTML = icon(i.dataset.icon)));
const act = (op, label, cls = '', arg = '') =>
  `<button class="${cls}" data-do="${op}" data-arg="${esc(arg)}">${label}</button>`;
const tabs = (op, list, selected) =>
  `<div class="tabs">${Object.entries(list)
    .map(([k, t]) => act(op, t, k === selected ? 'active' : '', k))
    .join('')}</div>`;
const empty = (title, body = '', action = '') => `<div class="empty"><b>${esc(title)}</b>${body}${action}</div>`;
const pill = (txt, cls = '') => `<span class="pill ${cls}">${esc(txt)}</span>`;
const kindtext = { strong: '热点追强', pullback: '强势回踩' };
const dataForm = (form) => Object.fromEntries(new FormData(form).entries());
let S,
  R = {},
  current = 'home',
  selected = '',
  mode = 'day',
  token = 0,
  timer,
  currentPage = 0,
  order = 'amount',
  direction = -1;
let filters = { kind: 'all', sector: '', pct: '', cap: '', money: '', safe: true },
  chat = [],
  details = {},
  extraTab = 'notices',
  userBusy = false,
  listMode = 'all';
const stock = (c) => R[c] || S.book[c] || {};
const updated = (c) => (S.hot[c]?.asof > R[c]?.asof ? S.hot[c] : R[c]);
function tip(text) {
  clearTimeout(timer);
  const target = $('#modal').open ? $('#modalError') : $('#toast');
  target.textContent = text;
  target.hidden = false;
  timer = setTimeout(() => (target.hidden = true), 3800);
}
async function api(url, body) {
  const res = await fetch(
    '/api/' + url,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Gutan': 'local' },
          body: JSON.stringify(body),
        }
  );
  const result = await res.json();
  if (!res.ok) throw Error(result.error || '本地请求未完成');
  return result;
}
function header() {
  $('#nav').innerHTML = Object.keys(names)
    .slice(0, 6)
    .map((k) => act(k, names[k], current === k ? 'active' : ''))
    .join('');
  $('#title').textContent = names[current];
  let m = S.meta;
  $('#time').textContent = (m.asof ? '行情 ' + m.asof : '等待行情') + ' · ' + (m.offline ? '离线' : m.origin);
  $('#session').className = m.session === '盘中快照' ? 'live' : '';
  $('#session').textContent = m.session;
  $('#refresh').disabled = !!m.busy;
  $('#refresh').innerHTML = `<i>${icon('refresh')}</i>${m.busy ? '更新中' : '刷新'}`;
  const warn = [
    m.error,
    m.session === '行情延迟' ? '盘中报价过期，暂不确认价格条件' : '',
    /部分|缺失|遗漏/.test(m.coverage) ? m.coverage : '',
    S.settings.push && !S.bot.connected ? '飞书未连接，主动推送不可用。请查看消息中心' : '',
  ].filter(Boolean);
  $('#warning').innerHTML = warn.length ? `<div class="alert">${esc(warn.join(' · '))}</div>` : '';
  $('#source').textContent =
    `${m.source || '主板观察'}   /   ${m.coverage || '暂无记录'}   /   ${S.bot.connected ? '飞书已连接' : '飞书未连接'}`;
}
let reqNo = 0;
async function sync(render = true) {
  const req = ++reqNo;
  const d = await api('state?revision=' + (S?.revision || 0));
  if (req < reqNo) return;
  const old = S?.revision,
    wasConfirming = S?.confirming;
  S = { ...S, ...d };
  if (d.rows) {
    R = Object.fromEntries(d.rows.map((r) => [r.code, r]));
    details = {};
  }
  if (!selected || !R[selected]) selected = S.picks[0]?.code || S.rows[0]?.code || '';
  header();
  const counter = $('#fableStatus');
  if (counter && S.fable) counter.textContent = modelStatus(S.fable);
  if (wasConfirming && !S.confirming && S.confirm_note) tip(S.confirm_note);
  if (
    render ||
    (old !== S.revision &&
      ['home', 'stock', 'scan'].includes(current) &&
      !$('input:focus,select:focus,textarea:focus'))
  )
    draw();
  else if (!render && ['book', 'alerts'].includes(current) && !$('#modal').open && !$('input:focus')) draw();
}
function go(page, code = '') {
  if (page === 'stock' && code) {
    selected = code;
    mode = 'day';
    extraTab = 'notices';
  }
  current = page;
  $('#search').value = '';
  $('#hits').hidden = true;
  if (page !== 'stock' && page !== 'home') mode = 'day';
  history.replaceState(null, '', '#' + page + (page === 'stock' ? '/' + selected : ''));
  header();
  draw();
  window.scrollTo(0, 0);
}
function draw() {
  const page = $('#page');
  token++;
  if (!S.rows.length && ['home', 'scan', 'stock'].includes(current)) {
    page.innerHTML = empty('没有可显示的行情', '请检查网络或稍后刷新', act('refresh', '刷新'));
    return;
  }
  page.innerHTML = { home, stock: research, scan, book, paper, log, alerts, settings, chat: conversation }[
    current
  ]();
  if (current === 'home' || current === 'stock') loadDetail(token);
  if (current === 'stock') loadExtra(token);
  if (current === 'scan') table();
  if (current === 'chat') {
    const box = $('#messages');
    const last = box.lastElementChild;
    box.scrollTop = last?.offsetHeight > box.clientHeight
      ? box.scrollTop + last.getBoundingClientRect().top - box.getBoundingClientRect().top - 10
      : box.scrollHeight;
    if (window.innerWidth > 760) $('#question').focus({ preventScroll: true });
  }
}
function metric(title, v, sub) {
  return `<div class="metric"><div>${title}</div><strong>${v}</strong><div class="muted">${sub}</div></div>`;
}
function heat() {
  const groups = S.sectors.filter((s) => s.count >= 3);
  const seen = new Set();
  return (
    [
      ...groups.slice(0, 3),
      ...groups
        .slice()
        .sort((a, b) => a.pct - b.pct)
        .slice(0, 3),
    ]
      .filter((a) => !seen.has(a.name) && seen.add(a.name))
      .map((s) => {
        const bg = s.pct >= 0 ? '236,87,85' : '23,198,157';
        return `<button class="tile ${s.pct < 0 ? 'neg' : ''}" style="--tile:rgba(${bg},${0.09 + Math.min(0.22, Math.abs(s.pct) * 0.047)})" data-do="industry" data-arg="${esc(s.name)}">${esc(s.name)}<strong class="${tone(s.pct)}">${rate(s.pct)}</strong><small>上涨 ${s.up} / ${s.count} 家</small></button>`;
      })
      .join('') || '行业样本不足'
  );
}
function home() {
  const m = S.stats,
    n = m.eligible || 1,
    group = S.coverage?.matches || {};
  const count = S.rows.filter((r) => r.limit_up > 0 && r.price === r.limit_up && !r.st).length;
  const fall = S.rows.filter((r) => r.limit_down > 0 && r.price === r.limit_down && !r.st).length;
  const hasLimit = S.rows.some((r) => r.limit_up > 0);
  return `<div class="grid">${ribbon()}<div class="metrics">
 ${metric('主板涨跌分布', `${color(1, num(m.up, 0))} <em>涨 / </em> ${color(-1, num(m.down, 0))} <em>跌</em>`, `<div class="bar"><b style="width:${(m.up / n) * 100}%"></b><b style="width:${(m.down / n) * 100}%"></b></div>`)}
 ${metric('样本成交额', num(m.amount / 1e8, 1) + ' <em>亿</em>', `沪深主板 · ${num(m.eligible, 0)} 只入样`)}
 ${metric('涨跌幅中位数', color(m.median), `上涨占比 ${num((m.up / n) * 100, 1)}%　平盘 ${m.flat} 只`)}
 ${metric('涨停 / 跌停', hasLimit ? `${color(1, count)} <em>/</em> ${color(-1, fall)} <em>只</em>` : '—', '按报价上下限统计 · 除 ST')}
 </div>
 <div class="split"><div class="panel quote">${chartPanel()}<div class="foot"><small id="chartSource">前复权日线</small>${act('stock', '查看个股研究　→', 'text', selected)}</div></div>
 <div class="panel picks"><div class="between"><h2>策略观察</h2>${act('scan', '全部筛选　→', 'text')}</div>
 <div class="list">${
   S.picks
     .slice(0, 6)
     .map((p) => {
       const r = R[p.code];
       return `<button class="pick ${p.code === selected ? 'sel' : ''}" data-do="pick" data-arg="${p.code}"><div><b>${esc(r.name)}</b>　<small>${r.code}</small></div>${pill(kindtext[p.kind], p.kind)}<span class="pct ${tone(r.pct)}">${rate(r.pct)}</span></button>`;
     })
     .join('') || empty('暂未触发观察条件')
 }</div>
 <div class="foot"><small>初筛 · 追强 ${group.strong || 0}　回踩 ${group.pullback || 0}</small>${act('confirm', S.confirming ? '核验中…' : '核验日线', 'small')}</div></div></div>
 <div class="panel"><div class="between"><div class="group"><h2>行业温度</h2><small>等权涨跌 · 至少 3 只样本</small></div>${act('sectors', '查看全部行业　→', 'text')}</div><div class="tiles">${heat()}</div></div>
 </div>`;
}
function chartPanel() {
  const r = updated(selected) || stock(selected);
  if (!r.price) return empty('暂时没有报价');
  return `<div class="between"><div class="group"><h2>${esc(r.name)}</h2><small>${r.code}</small>${pill(r.sector)}
 ${act('watch', S.book[r.code] ? '★ 已自选' : '☆ 自选', 'plain ' + (S.book[r.code] ? 'lime' : ''), r.code)}</div>
 ${tabs('mode', { trend: '分时', day: '日 K', week: '周 K' }, mode)}</div>
 <div class="between"><div class="group"><span class="chartprice ${tone(r.pct)}">${num(r.price)}</span>${color(r.pct)}<small>${esc(r.asof?.slice(11))}</small></div>
 <small>成交 ${yi(r.amount)}　换手 ${num(r.turnover)}%</small></div>
 <div class="legend" id="legend"></div><div class="chart" id="chart">${empty('加载行情中…')}</div>`;
}
async function loadDetail(id) {
  const code = selected,
    m = mode;
  const key = code + '-' + S.revision + '-' + (S.hot[code]?.asof || '');
  const quote = stock(code);
  if (!quote.price) return;
  const daily = details[key]
    ? Promise.resolve(details[key])
    : api('detail?code=' + code).then((d) => (details[key] = d));
  const waiting = m === 'trend' ? api('trend?code=' + code) : daily.then((d) => d.bars);
  waiting
    .then((points) => {
      if (id !== token || !$('#chart')) return;
      const text =
        m === 'trend'
          ? '分时价格 · 成交量'
          : `<b style="color:#f7c36a">MA5</b><b style="color:#b49afa">MA10</b><b style="color:#76b4ff">MA20</b><span>成交量 · 股</span>`;
      $('#legend').innerHTML = text;
      if (!points.length) {
        $('#chart').innerHTML = empty('没有可用的行情数据', '请稍后刷新');
        return;
      }
      if ($('#chartSource'))
        $('#chartSource').textContent =
          `${points.at(-1).source || ''} · ${m === 'trend' ? '分时' : '前复权'} · ${points.at(-1).time || points.at(-1).date}`;
      $('#chart').innerHTML = '';
      window.paintChart($('#chart'), points, m, quote.prev);
    })
    .catch((err) => {
      if (token === id) $('#chart').innerHTML = empty(err.message, '', act('mode', '返回日线', 'small', 'day'));
    });
  try {
    const d = await daily;
    if (token !== id || current !== 'stock') return;
    const s = d.study;
    $('#study').innerHTML =
      `<div class="between"><h2>形态核验</h2>${pill(d.picks.some((p) => p.confirmed) ? '日线匹配' : '按日线观察', 'blue')}</div>
   ${d.warning ? `<p class="alert">${esc(d.warning)}</p>` : ''}<div class="copy"><p>${esc(s.summary)}</p><div class="facts">${fact('前期低点', num(s.support))}${fact('前期高点', num(s.resistance))}${fact('MA5', num(s.ma5))}${fact('MA20', num(s.ma20))}</div>
   <p><span class="lime">继续观察　</span>${esc(s.watch)}</p><p><span class="gold">失效情形　</span>${esc(s.invalid)}</p></div>
   <div class="foot"><small>参照日线截至 ${s.through || '—'}</small>${act('calc', '盈亏测算', '', code)}</div>`;
    $('#samples').innerHTML =
      `<div class="between"><h2>历史形态样本</h2><small>近 ${d.bars.length} 根 · 前复权</small></div>
   ${
     d.backtest.length
       ? gridTable(
           ['形态', '间隔', '样本', '上涨占比', '中位数', '最低', '最高'],
           d.backtest.map(
             (s) =>
               `<tr><td>${pill(kindtext[s.kind], s.kind)}</td><td>${s.days} 日</td><td>${s.n}</td><td>${num(s.win, 1)}%</td><td>${color(s.median)}</td><td>${color(s.worst)}</td><td>${color(s.best)}</td></tr>`
           )
         )
       : empty('没有满足条件的完整样本')
   }
   <div class="desc padded">按形态出现当日收盘与后续交易日收盘对比。样本可能重叠，未套用行业筛选、费用或成交限制，不等于策略实盘收益。</div>`;
  } catch (err) {
    if (id === token && $('#study')) $('#study').innerHTML = empty(err.message);
  }
}
const fact = (k, v) => `<div><small>${k}</small><b>${v}</b></div>`;
const gridTable = (labels, lines) =>
  `<div class="scroll"><table><thead><tr>${labels.map((t) => '<th>' + t + '</th>').join('')}</tr></thead><tbody>${lines.join('')}</tbody></table></div>`;
function research() {
  const r = stock(selected);
  if (!r.price) return empty('快照缺少此股', '', act('home', '返回总览'));
  return `<div class="grid"><div class="between"><div class="group">${act('home', '← 返回总览', 'plain')}<small>${esc(r.sector)} · 上市 ${esc(r.listed || '未知')}</small></div><div class="group">${S.fable?.ready ? act('stockreview', 'Fable 研判', 'model-btn', selected) : ''}${act('note', '写日志', '', selected)}${act('edit', '计划与提醒', 'accent', selected)}</div></div>
 <div class="split"><div class="panel quote">${chartPanel()}<div class="facts">${fact('开盘', num(r.open))}${fact('最高', color(r.high - r.prev, num(r.high)))}${fact('最低', color(r.low - r.prev, num(r.low)))}${fact('总市值', yi(r.cap))}</div><small id="chartSource"></small></div>
 <div class="grid"><div class="panel" id="study">${empty('正在核验日线…')}</div><div class="panel"><h2>个股工具</h2><div class="group padded">${act('ask', '核验现价', '', '核验 ' + selected)}${act('ask', '情景分析', '', '情景 ' + selected)}${act('virtual', '模拟记账', '', selected)}</div></div></div></div>
 ${replayPanel()}<div class="panel" id="samples">${empty('统计历史样本…')}</div><div class="panel"><div class="between"><h2>公司披露</h2>${tabs('extra', { notices: '公告索引', fundamentals: '财务指标' }, extraTab)}</div><div id="extra"></div></div></div>`;
}
async function loadExtra(id) {
  const t = extraTab;
  if (!$('#extra')) return;
  $('#extra').innerHTML = empty('加载中…');
  try {
    const x = await api(t + '?code=' + selected);
    if (token !== id || t !== extraTab) return;
    const list =
      t === 'notices'
        ? x.items
            .map(
              (a) =>
                `<div class="line"><small>${esc(a.date)}</small>　${a.flag ? pill(a.flag, 'red') : ''} <a href="${esc(a.url)}" target="_blank" rel="noreferrer">${esc(a.title)} ↗</a></div>`
            )
            .join('')
        : gridTable(
            ['报告期', '披露日', '营业收入', '归母净利', '净利同比', '加权 ROE', '经营现金流'],
            x.items.map(
              (a) =>
                `<tr><td>${esc(a.date)}</td><td>${esc(a.disclosed || '—')}</td><td>${yi(a.revenue)}</td><td>${yi(a.profit)}</td><td>${color(a.growth)}</td><td>${a.roe == null ? '—' : num(a.roe) + '%'}</td><td>${yi(a.cash)}</td></tr>`
            )
          );
    $('#extra').innerHTML =
      (x.error ? `<div class="alert">${esc(x.error)}</div>` : '') +
      (x.items.length ? list : empty('暂无可展示记录')) +
      `<p class="desc padded">东方财富 · 获取时间 ${esc(x.time || '—')} · ${t === 'notices' ? '按标题匹配关键词，请核对公告原文' : '累计值从年初计算至报告期末，各季度绝对值不宜直接比较'}</p>`;
  } catch (err) {
    if (id === token && $('#extra')) $('#extra').innerHTML = empty(err.message);
  }
}

function scan() {
  const menu = { all: '主板行情', strong: '热点追强', pullback: '强势回踩', sectors: '行业排名' };
  return `<div class="grid"><div class="panel">
 <div class="between">${tabs('filter', menu, filters.kind)}<div class="group">${act('guide', '筛选口径', 'plain')}${act('confirm', S.confirming ? '核验中…' : '核验精选日线', 'accent')}</div></div>
 ${S.confirm_note ? `<p class="desc">${esc(S.confirm_note)}</p>` : ''}
 ${
   filters.kind === 'all'
     ? `<div class="filters"><select id="sector" aria-label="行业"><option value="">全部行业</option>${S.sectors.map((s) => `<option ${filters.sector === s.name ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select>
 ${[
   ['pct', '涨幅 ≥', '%'],
   ['cap', '市值 ≤', '亿'],
   ['money', '成交 ≥', '亿'],
 ]
   .map(
     ([id, k, u]) =>
       `<label class="group">${k}<input type="number" value="${esc(filters[id])}" step="any" id="${id}">${u}</label>`
   )
   .join('')}
 <label class="check"><input id="safe" type="checkbox" ${filters.safe ? 'checked' : ''}>排除 ST</label>${act('reset', '重置', 'plain')}</div>`
     : ''
 }
 <div id="rows"></div></div></div>`;
}
function table() {
  const t = $('#rows');
  if (!t) return;
  if (filters.kind === 'sectors') {
    t.innerHTML = gridTable(
      ['行业', '平均涨跌', '上涨 / 样本', '总成交额', '领涨股', ''],
      S.sectors.map(
        (s) =>
          `<tr><td>${esc(s.name)} ${s.hot ? pill('活跃', 'red') : ''}</td><td>${color(s.pct)}</td><td>${s.up} / ${s.count}</td><td>${yi(s.amount)}</td><td>${act('stock', esc(s.leader), 'plain', s.leader_code)}</td><td>${act('industry', '看成分股', '', s.name)}</td></tr>`
      )
    );
    return;
  }
  if (filters.kind !== 'all') {
    const g = S.picks.filter((p) => p.kind === filters.kind);
    t.innerHTML =
      `<p class="desc padded">按成交额及日线状态排序 · 两种策略合计精选不超过 8 只 · 初筛候选需要单独核实日线和公告</p>` +
      (g
        .map((p) => {
          const r = R[p.code];
          return `<div class="line"><div class="between"><div class="group"><button data-do="stock" data-arg="${p.code}">${esc(r.name)}　${r.code}</button>${color(r.pct)} ${pill(r.sector)} ${pill(p.confirmed ? '日线匹配' : '初筛', p.confirmed ? 'blue' : '')}</div>
   <div class="group">${act('edit', '制定计划', 'small', r.code)}${act('stock', '查看个股 →', 'text', r.code)}</div></div>
   <p>${esc(p.reason)}</p><p class="desc">${esc(p.watch)}　·　失效条件　${esc(p.invalid)}</p></div>`;
        })
        .join('') || empty('本批精选中暂无匹配股票'));
    return;
  }
  let a = S.rows.filter(
    (r) =>
      (!filters.safe || !r.st) &&
      (!filters.sector || r.sector === filters.sector) &&
      (!filters.pct || r.pct >= +filters.pct) &&
      (!filters.cap || (r.cap > 0 && r.cap <= +filters.cap * 1e8)) &&
      (!filters.money || r.amount >= +filters.money * 1e8)
  );
  a.sort((x, y) => direction * (x[order] - y[order]));
  const size = 40,
    max = Math.max(0, Math.ceil(a.length / size) - 1);
  const sort = (field, txt) =>
    act('sort', txt + (order === field ? (direction < 0 ? ' ↓' : ' ↑') : ' ↕'), '', field);
  currentPage = Math.max(0, Math.min(max, currentPage));
  t.innerHTML =
    gridTable(
      [
        '股票',
        '行业',
        sort('price', '价格'),
        sort('pct', '涨跌幅'),
        sort('turnover', '换手率'),
        sort('ratio', '量比'),
        sort('amount', '成交额'),
        sort('cap', '总市值'),
        '自选',
      ],
      a
        .slice(currentPage * size, (currentPage + 1) * size)
        .map(
          (r) =>
            `<tr data-code="${r.code}"><td><b>${esc(r.name)}</b>　<small>${r.code}</small></td><td>${esc(r.sector)}</td><td>${num(r.price)}</td><td>${color(r.pct)}</td><td>${num(r.turnover)}%</td><td>${r.ratio ? num(r.ratio) : '—'}</td><td>${yi(r.amount)}</td><td>${r.cap ? yi(r.cap) : '—'}</td><td>${act('watch', S.book[r.code] ? '★' : '☆', 'plain ' + (S.book[r.code] ? 'lime' : ''), r.code)}</td></tr>`
        )
    ) +
    `<div class="foot"><small>${a.length} 只匹配 · 第 ${currentPage + 1} / ${max + 1} 页</small><div class="group">${act('prev', '上一页')}${act('next', '下一页')}</div></div>`;
}
function book() {
  const all = Object.values(S.book),
    pos = all.filter((x) => x.shares);
  const complete = pos.every((p) => updated(p.code)?.price);
  const total = complete ? pos.reduce((s, p) => s + p.shares * updated(p.code).price, 0) : null;
  const cost = pos.reduce((s, p) => s + p.shares * p.cost, 0);
  const pnl = complete ? total - cost : null,
    cap = S.settings.capital;
  const distribution = {};
  for (let p of pos)
    if (updated(p.code))
      distribution[R[p.code]?.sector || '其他'] =
        (distribution[R[p.code]?.sector || '其他'] || 0) + p.shares * updated(p.code).price;
  const big = Object.entries(distribution).sort((a, b) => b[1] - a[1])[0];
  const v = listMode === 'all' ? all : pos;
  return `<div class="grid"><div class="metrics">${metric('当前持仓市值', num(total), pos.length + ' 只持仓 · 人工记录')}
 ${metric('浮动盈亏', color(pnl, num(pnl)), cost && complete ? rate((100 * pnl) / cost) : '缺少数据时不计算')}
 ${metric('持仓 / 账户权益', cap && complete ? num((total / cap) * 100, 1) + '%' : '—', act('settings', cap ? '权益 ' + num(cap, 0) : '设置账户权益 →', 'text'))}
 ${metric('最大行业占比', big && complete ? num((big[1] / total) * 100, 1) + '%' : '—', esc(big ? big[0] + ' · 占持仓市值' : '暂无行业分布'))}</div>
 <div class="panel"><div class="between">${tabs('listmode', { all: '全部自选', held: '持仓' }, listMode)}
 <div class="group">${act('import', '导入 CSV', 'small')}<a class="btn small" href="/api/book.csv" download>导出</a>${act('edit', '＋ 添加记录', 'accent')}</div></div>
 ${
   v.length
     ? gridTable(
         ['股票', '现价 / 涨幅', '成本 / 股数', '浮动盈亏', '计划价', '失效 / 目标', '下沿 / 上沿', '操作'],
         v.map((p) => {
           let r = updated(p.code),
             pl = r && p.shares ? (r.price - p.cost) * p.shares : null;
           return `<tr data-code="${p.code}"><td>${esc(p.name)}　<small>${p.code}</small><br><small>${esc(p.note?.slice(0, 22))}</small></td><td>${r ? num(r.price) + ' ' + color(r.pct) : '缺少报价'}</td><td>${p.shares ? num(p.cost, 3) + ' / ' + num(p.shares, 0) : '—'}</td><td>${color(pl, num(pl))}</td><td>${num(p.entry)}</td><td>${num(p.stop)} / ${num(p.target)}</td><td>${num(p.below)} / ${num(p.above)}</td><td>${act('edit', '编辑', '', p.code)} ${act('calc', '测算', '', p.code)}</td></tr>`;
         })
       )
     : empty(
         '还没有' + (listMode === 'all' ? '自选股票' : '持仓记录'),
         '在顶部搜索股票或导入手工整理的持仓表。',
         act('edit', '添加第一条记录', 'accent')
       )
 }
 <div class="foot"><small>成本与股数由你维护 · 价格触及计划失效价、目标价或提醒区间边界时生成本地消息</small>${act('ask', '持仓压力测试', 'text', '风险')} ${act('calc', '盈亏测算', 'text')}</div></div></div>`;
}
function paper() {
  const p = S.paper;
  if (p.capital == null)
    return `<div class="panel">${empty('创建一个独立的模拟账户', '你可以用虚拟资金记录行情快照下的买卖，观察策略表现。<br>与实际持仓记录完全分开，不连接证券账户。', act('virtual', '设置初始资金', 'accent'))}</div>`;
  return `<div class="grid"><div class="metrics">${metric('模拟总资产', num(p.equity), '按快照估值')}${metric('模拟现金', num(p.cash), '可用于模拟记账')}${metric('累计模拟盈亏', color(p.pnl, num(p.pnl)), '初始 ' + num(p.capital))}${metric('持仓数', p.positions.length + ' <em>只</em>', '按行情交易日限制 T+1')}</div>
 <div class="panel"><div class="between"><h2>模拟持仓</h2>${act('virtual', '＋ 模拟记账', 'accent')}</div>
 ${
   p.positions.length
     ? gridTable(
         ['股票', '数量', '可模拟卖出', '成本', '现价', '盈亏', ''],
         p.positions.map(
           (x) =>
             `<tr data-code="${x.code}"><td>${esc(x.name)} ${x.code}</td><td>${x.shares}</td><td>${x.available}</td><td>${num(x.cost, 3)}</td><td>${num(x.price)}</td><td>${color(x.pnl, num(x.pnl))}</td><td>${act('virtual', '模拟记账', '', x.code)}</td></tr>`
         )
       )
     : empty('尚无模拟持仓')
 }
 <p class="desc padded">${esc(p.label)}。按已知快照模拟，未验证盘口、可成交量和公司行为，不能当作真实成交。</p></div>
 <div class="panel"><h2>模拟流水</h2>${
   p.trades.length
     ? gridTable(
         ['行情时间', '股票', '方向', '价格', '股数', '金额', '备注'],
         p.trades.map(
           (x) =>
             `<tr><td>${esc(x.asof)}</td><td>${esc(x.name)}</td><td>${x.op === 'buy' ? '模拟买入' : '模拟卖出'}</td><td>${num(x.price)}</td><td>${x.shares}</td><td>${num(x.amount)}</td><td>${esc(x.note)}</td></tr>`
         )
       )
     : empty('暂无流水')
 }</div></div>`;
}
function log() {
  return `<div class="panel"><div class="between"><h2>交易与观察笔记</h2>${act('note', '＋ 写日志', 'accent')}</div>${
    S.journal
      .map((j) => {
        let r = updated(j.code),
          chg = r && j.price ? (r.price / j.price - 1) * 100 : null;
        return `<div class="line"><div class="between"><div class="group">${j.code ? act('stock', esc(stock(j.code).name || j.code) + ' ' + j.code, 'small', j.code) : pill('大盘')}<small>${esc(j.time)}</small></div>${j.price ? `<small>记录时 ${num(j.price)}　至当前报价 ${color(chg)}</small>` : ''}</div><p>${esc(j.note)}</p></div>`;
      })
      .join('') ||
    empty(
      '留下当时的判断',
      '记录入选原因、放弃理由或风险条件，回头可看报价如何变化。',
      act('note', '写一条复盘', 'accent')
    )
  }<p class="desc padded">展示最近 200 条。报价按当时可用快照记录，前后原价对比未校正除权除息。</p></div>`;
}
function alerts() {
  return `<div class="panel"><div class="between"><h2>行情与提醒记录</h2>${act('settings', '推送设置　→', 'text')}</div><p class="desc">${esc(S.bot.detail)}　·　主动推送${S.settings.push ? '已开启' : '未启用'}</p>${S.events.map((x) => `<div class="line"><div class="between"><b>${esc(x.content.title)}</b><small>${esc(x.time)}　${esc(x.delivery)}</small></div>${insightPanel(x.content.insight)}<p>${esc(x.content.body)}</p><div class="group">${actions(x.content)}</div></div>`).join('') || empty('暂时没有消息', '交易时段启动服务并设置提醒。没有消息不等于没有风险。', act('book', '管理自选与提醒'))}</div>`;
}
function settings() {
  const u = S.settings;
  return `<div class="split"><section class="grid"><form class="panel grid" id="prefs"><h2>账户与通知</h2>
 <div class="forms">${field('capital', '账户权益（元，可留空）', u.capital, 'number', 'wide')}</div>
 <small>用于计算仓位比例，不读取券商账户。留空时不计算仓位比例。</small>
 ${[
   ['push', '允许向已配对的飞书私聊主动推送'],
   ['briefs', '生成盘前、午间、收盘和晚间观察简报'],
   ['ai', '智能解读 · 提问和定时简报自动使用 Fable 5.2'],
   ['radar', '交易时段生成策略初筛提醒，每类每小时最多一条'],
 ]
   .map(
     ([k, label]) =>
       `<label class="check"><input type="checkbox" name="${k}" ${u[k] ? 'checked' : ''}>${label}</label>`
   )
   .join('')}
 <p class="desc">关闭智能解读后，仍可主动发起研判。到价提醒和公告风险词提示直接由本机生成。开启推送后会发至已配对的飞书单聊。</p>
 <button class="accent">保存偏好</button></form>
 <div class="panel copy"><h2>行情与监控</h2><p>${esc(S.meta.coverage)}<br>${esc(S.meta.source)}　${esc(S.meta.asof)}<br>上次尝试更新　${esc(S.meta.checked || '尚未刷新')}</p><p>交易时段每 5 分钟扫描主板，每分钟核对自选。设备休眠或断网期间无法监控。超过 3 分钟的报价不触发盘中到价判断。</p><p><a href="/strategy" target="_blank">查看策略口径 ↗</a>　<a href="/guide" target="_blank">使用手册 ↗</a></p></div>
 </section>${channelSettings()}</div>`;
}
function actions(x) {
  return (x.actions || []).map((a) => act('ask', esc(a.label), 'small', a.text)).join('');
}
function sourceLinks(rows) {
  const source = (rows || []).filter((a) => /^https:\/\/(?:www\.csrc\.gov\.cn\/csrc\/c\d+\/c\d+\/content\.shtml|data\.eastmoney\.com\/notices\/detail\/(?:00|60)\d{4}\/AN\d+\.html)$/.test(a.url));
  return source.length
    ? `<details class="ref-list"><summary>来源与原文 · ${source.length}</summary>${source.map((a) => `<a href="${esc(a.url)}" target="_blank" rel="noreferrer">${esc(a.label)} ↗</a>`).join('')}</details>` : '';
}
function insightPanel(r) {
  if (!r) return '';
  const details = (r.sections || []).map((s) => `<section class="finding"><h4>${esc(s.name)}</h4><p>${esc(s.text)}</p></section>`).join('');
  return `<section class="findings insight">${r.lead ? `<p class="lead"><b>${r.deep ? '总控判断' : 'Fable 5.2'}</b>${esc(r.lead)}</p>` : ''}
    ${r.screen ? `<div class="screen">程序核验　${esc(r.screen)}</div>` : ''}
    ${r.error ? `<p class="lead fallback">${esc(r.error)}</p>` : ''}
    ${details ? `<details class="ref-list"><summary>查看专项意见 · ${r.sections.length} 项</summary>${details}<small>${esc(r.stamp)}</small></details>` : ''}
    ${sourceLinks(r.sources)}</section>`;
}
function researchResult(x) {
  const r = x.research;
  const rows = r.sections.map((s) => {
    const facts = s.facts.map((v) => `<li>${esc(v)}</li>`).join('');
    return `<section class="finding"><h4>${esc(s.name)}</h4>${s.text ? `<p>${esc(s.text)}</p>` : ''}<ul>${facts}</ul></section>`;
  }).join('');
  const links = sourceLinks(r.sources);
  const overview = r.preview ? '<p class="lead">以下是本次准备提交的公开资料。发送研判时会重新核对快照。</p>'
    : (r.lead ? `<p class="lead"><b>总控</b>${esc(r.lead)}</p>` : '') + (r.error ? `<p class="lead fallback">${esc(r.error)}</p>` : '');
  return `<article class="bubble findings"><div class="between"><h3 class="lime">${esc(x.title)}</h3>${pill(r.preview ? '依据预览' : r.cached ? '复用结果' : r.model ? 'AI 解读' : '规则数据', r.model ? 'blue' : '')}</div>
   <p class="target">${esc(r.target)}${r.direction ? ' · ' + esc(r.direction) : ''}</p><small>${esc(r.stamp)}</small>
   ${overview}
   ${rows}
   ${r.local.length ? `<section class="finding local"><h4>本机补充 · 未发给模型</h4>${r.local.map((v) => `<p>${esc(v)}</p>`).join('')}</section>` : ''}
   ${links}<small class="receipt">${esc(r.footer)}</small><div class="group">${actions(x)}</div></article>`;
}

function researchCommand(text) {
  const compact = text.replace(/[\s:：，,]+/g, '');
  return /^研判(?!菜单|更多|帮助|指令|状态).+/.test(compact) && !/预览|预演/.test(compact);
}
function sendLabel(text) {
  return researchCommand(text) ? '发送研判' : '发送';
}
function modelStatus(a) {
  return (a.busy ? '正在研判' : a.detail) + (current === 'settings' ? ' · 本次启动 ' + num(a.requests,0) + ' 次请求' : '');
}
function bubbles() {
  const msg = chat.at(-1)?.me || '';
  const pending = researchCommand(msg) ? '正在核对公开资料、生成研判…'
    : /预览|预演/.test(msg) ? '正在整理公开资料，未调用模型…' : S.fable?.auto && !/^(?:原始|只看数据|报价|核验|日志|提醒|关注|持仓|自选|股探状态|帮助|研判菜单)/.test(msg) ? '正在核对资料，整理专项意见…' : '正在查询…';
  return chat.map((x) => {
      if (x.me) return `<div class="bubble me">${esc(x.me)}</div>`;
      if (x.research) return researchResult(x);
      return `<div class="bubble"><h3 class="lime">${esc(x.title)}</h3>${insightPanel(x.insight)}${esc(x.body)}<div class="group">${actions(x)}</div></div>`;
    }).join('') + (userBusy ? `<div class="bubble pending">${pending}</div>` : '');
}

function channelSettings() {
  const b = S.bot;
  const how = b.enabled
    ? `<p>仅向已配对的单聊回复。${S.settings.push ? '主动推送已开启，可在左侧调整范围。' : '主动推送已关闭，仍可在飞书提问。'}</p>
      <p>在「股探」单聊发送 <b>股探状态</b> 检查连接，发送 <b>研判菜单</b> 选择角色。设备休眠或断网会中断服务。</p>`
    : `<p>1　新建仅本人可用的飞书应用，添加机器人能力。</p><p>2　退出服务，Windows 打开 windows.cmd 选 2，Mac 双击「配置飞书.command」。</p><p>3　配置事件、卡片回调并发布，私聊发送配对口令。重启后按需开启主动推送。</p>`;
  const ai = S.fable;
  return `<div class="grid"><div class="panel copy"><div class="between"><h2>飞书独立机器人</h2>${pill(b.connected ? '已连接' : '待连接', b.connected ? 'blue' : '')}</div><p>${esc(b.detail)}</p>${how}<div class="foot"><a href="/feishu" target="_blank">完整配置指南 ↗</a><a href="https://open.feishu.cn/app" target="_blank" rel="noreferrer">飞书开发者后台 ↗</a></div></div>
    <div class="panel copy"><div class="between"><h2>Fable 5.2</h2>${pill('总控 + 六个专项', ai?.ready ? 'blue' : '')}</div>
    <p id="fableStatus">${ai ? esc(modelStatus(ai)) : '等待服务更新'}</p>
    ${ai?.last?.usage?.input_tokens != null ? `<p>上次回执　输入 ${num(ai.last.usage.input_tokens, 0)} / 输出 ${num(ai.last.usage.output_tokens, 0)} tokens${ai.last.usage.cost != null ? ' · ' + esc(ai.last.usage.cost) + ' ' + esc(ai.last.usage.currency || '币种未返回') : ' · 费用以服务商账单为准'}</p>` : ''}
    ${Object.keys(ai?.costs || {}).length ? `<p>本次启动回执合计　${Object.entries(ai.costs).map(([unit, val]) => esc(val) + ' ' + esc(unit)).join(' · ')}${ai.unpriced ? '，另有 ' + num(ai.unpriced, 0) + ' 次未返回金额' : ''}</p>` : ''}
    ${ai?.issue ? `<p>最近校验　${esc(ai.issue)}</p>` : ''}
    <p>${esc(ai?.mode || '本地数据')}。智能解读会自动使用 SkyProduction 额度，综合研判由六个专项各自分析后交给总控汇总。用量以服务商账单为准。</p>
    <p>只提交公开资料、分析类别和基于这些资料的专项意见。持仓、成本、日志和消息原文留在本机。${S.model ? '本地研判使用 ' + esc(S.model) : ''}</p>
    <div class="foot">${act('chat', '打开股探助手　→', 'text')}<a href="/feishu" target="_blank">模型与隐私 ↗</a></div></div></div>`;
}

const roleSummary = {market:'指数与涨跌分布', themes:'行业强弱与轮动', picks:'追强与回踩条件', intel:'公告、财报与监管', risk:'波动与风险敞口', review:'样本和观察日志'};
let scopeCode = '', draftText = '', draftPrefix = '';
function validScope() {
  return !scopeCode || (/^(00|60)[0-9]{4}$/.test(scopeCode) && !!R[scopeCode]);
}
function roleCommand() {
  return draftPrefix + (scopeCode ? ' ' + scopeCode : '');
}
function analystPanel() {
  const a = S.fable;
  if (!a?.roles?.length) return '';
  const role = (r) =>
    `<button type="button" class="role ${r.key === 'lead' ? 'coordinator' : ''}" title="${esc(r.task)}" data-do="role" data-arg="${esc(r.key)}"><span><b>${r.key === 'lead' ? '总控 · 综合研判' : esc(r.name)}</b><small>${r.key === 'lead' ? '六个专项独立分析，总控复核分歧' : esc(roleSummary[r.key])}</small></span>${icon('arrow')}</button>`;
  const isStock = !!scopeCode && !!R[scopeCode];
  return `<aside class="panel analyst"><div class="between"><h2><i>${icon('spark')}</i> Fable 5.2</h2>${pill(a.mode, a.ready ? 'blue' : '')}</div>
      <div class="scope"><input id="scopeCode" value="${esc(scopeCode)}" placeholder="股票代码，留空看主板" maxlength="6" inputmode="numeric" autocomplete="off" aria-label="研判股票代码"><span id="scopeName">${isStock ? esc(R[scopeCode].name) : scopeCode ? '待核对' : '主板市场'}</span></div>
      <div class="roles">${a.roles.map(role).join('')}</div>
      <p class="caption">${a.auto ? '直接提问，股探会选择相关专项。' : '选角色填入指令，可预览公开依据。'}私信原文、持仓和日志不发给模型。</p>
      <div class="foot"><small id="fableStatus">${esc(modelStatus(a))}</small>${act('settings','设置','text')}</div>
    </aside>`;
}
function conversation() {
  if (!chat.length)
    chat.push({
      title: '股探 · 个人助手',
      body: '直接输入股票代码、名称，或问「明天哪些票值得关注」。想看六个专项的综合研判，输入「研判 000001」。\n网页和飞书单聊共用指令。「报价 000001」可直接查看快照。',
      actions: ['市场', '追强', '回踩', '持仓', '帮助'].map((text) => ({ text, label: text })),
    });
  const quick = ['观察名单','情景 000001','风险','银行板块','监管动态','公告 600000','财报 002242','回测 002384','股探状态'];
  return `<div class="split chat-layout"><section class="panel dialogue"><div class="between"><h2>和股探对话</h2><div class="group">${pill(S.bot.connected ? '飞书已连接' : '仅网页',S.bot.connected ? 'blue' : '')}${act('clearchat', '清空本页', 'plain')}</div></div>
    <div id="messages" role="log" aria-live="polite" tabindex="0">${bubbles()}</div>
    <form class="group foot" id="ask"><input id="question" name="text" value="${esc(draftText)}" maxlength="500" placeholder="输入股票、问题或指令" autocomplete="off" aria-label="股探问题" required><button class="accent" ${userBusy ? 'disabled' : ''}>${userBusy ? '查询中' : sendLabel(draftText)}</button></form>
    <div class="quick">${S.fable?.roles?.length ? act('showroles', 'Fable 研判 ↓', 'small role-jump') + act('previewResearch', '预览依据', 'small preview-btn') : ''}${quick.map((s) => act('ask', s, 'small', s)).join('')}</div></section>${analystPanel()}</div>`;
}

function draftRole(key) {
  const role = S.fable?.roles.find((r) => r.key === key);
  if (!role) return;
  if (!validScope()) {
    $('#scopeCode')?.focus();
    return tip('请填写行情池内 00 或 60 开头的六位股票代码，或留空看主板');
  }
  draftPrefix = '研判 ' + (key === 'lead' ? '综合' : role.name);
  draftText = roleCommand();
  if (current !== 'chat') go('chat');
  const field = $('#question');
  field.value = draftText;
  field.focus({ preventScroll: true });
  field.setSelectionRange(draftText.length,draftText.length);
  field.scrollIntoView({ block:'nearest' });
  $('#ask button').textContent = '发送研判';
}

function previewResearch() {
  const draft = draftText.trim();
  if (draft && !draft.startsWith('研判') && !/^预览\s*研判/.test(draft) && !/^(?:00|60)[0-9]{4}$/.test(draft)) {
    return tip('请先选择研判角色，或输入六位股票代码');
  }
  if ((!draft || draftPrefix) && !validScope()) return tip('请核对研判股票代码');
  const query = draft.replace(/^(?:预览\s*)?研判(?:\s*预览)?/, '').trim() || scopeCode || '综合';
  return ask('研判预览 ' + query, draftText);
}

async function ask(text, keepDraft = '') {
  if (userBusy || !text.trim()) return;
  if (draftPrefix && text === draftText && !validScope()) return tip('请核对研判股票代码');
  if (!keepDraft) draftPrefix = '';
  draftText = keepDraft;
  if (current !== 'chat') go('chat');
  chat.push({ me: text });
  userBusy = true;
  draw();
  try {
    chat.push(await api('chat', { text }));
    await sync(false);
  } catch (err) {
    chat.push({ title: '查询失败', body: err.message });
  } finally {
    userBusy = false;
    if (current === 'chat') draw();
  }
}

function field(name, title, value = '', type = 'number', cls = '', attr = '') {
  return `<label class="${cls}">${title}<input type="${type}" name="${name}" value="${esc(value)}" ${type === 'number' ? 'step="any" min="0.0001"' : ''} ${attr}></label>`;
}
function modal(title, content, save = '') {
  const box = $('#modal');
  $('#dialog').innerHTML =
    `<div class="between dialogTitle"><h2>${title}</h2>${act('close', `<i>${icon('close')}</i>`, 'icon')}</div><div id="modalError" class="alert" hidden></div>
 <form id="actionForm" class="forms">${content}${save ? `<button class="accent wide">${save}</button>` : ''}</form>`;
  box.showModal();
}
function codeField(c, locked = false) {
  return (
    field(
      'code',
      '主板股票代码',
      c,
      'text',
      'wide',
      'inputmode="numeric" pattern="(00|60)[0-9]{4}" maxlength="6" placeholder="例如 000001" required ' +
        (locked ? 'readonly' : '')
    ) + '<div id="preview" class="wide desc"></div>'
  );
}
function preview() {
  let input = $('#actionForm input[name=code]');
  if (!input || !$('#preview')) return;
  let r = R[input.value];
  $('#preview').textContent = r
    ? `${r.name} · ${num(r.price)} 元 · 行情 ${r.asof}`
    : '请输入当前行情包含的六位股票代码';
}
let op = '';
function openForm(type, c) {
  op = type;
  const p = S.book[c] || {},
    r = stock(c);
  if (op === 'edit') {
    modal(
      c ? esc(r.name) + ' · 自选与计划' : '添加自选与计划',
      codeField(c, !!c) +
        field('cost', '持仓成本（元）', p.cost) +
        field('shares', '持仓数量（股）', p.shares) +
        field('entry', '计划观察价', p.entry) +
        field('target', '目标参考价', p.target) +
        field('stop', '计划失效价', p.stop) +
        `<small>成本和股数同时留空表示仅自选。失效价和目标价会触发提醒。</small>` +
        field('below', '到价提醒 ≤', p.below) +
        field('above', '到价提醒 ≥', p.above) +
        `<label class="wide">计划与依据<textarea name="note" maxlength="500" rows="2">${esc(p.note)}</textarea></label>` +
        (p.code ? act('remove', '移除本条记录', 'plain wide', c) : ''),
      '保存到本地'
    );
  } else if (op === 'calc') {
    modal(
      '盈亏情景测算',
      field('entry', '参考价（元）', p.entry || p.cost || r.price) +
        field('shares', '数量（股）', p.shares) +
        field('stop', '失效价（元）', p.stop) +
        field('target', '目标价（元）', p.target) +
        field('capital', '模拟账户权益（元，可选）', S.settings.capital, 'number', 'wide') +
        '<div id="result" class="wide"></div><small class="wide">忽略交易成本、跳空和无法成交等情况，亏损可能超过测算值。</small>',
      '计算情景'
    );
  } else if (op === 'note') {
    modal(
      '写复盘日志',
      field('code', '关联股票代码（可选）', c, 'text', 'wide', 'maxlength="6"') +
        `<label class="wide">记录<textarea name="note" required rows="5" maxlength="1500" placeholder="当时为什么关注它？什么情况下判断会失效？"></textarea></label>`,
      '保存笔记'
    );
  } else if (op === 'virtual') {
    if (S.paper.capital == null) {
      modal(
        '初始化模拟账户',
        field('capital', '虚拟资金（元）', null, 'number', 'wide', 'required') +
          '<small class="wide">首次设置后固定，以保持模拟表现可比。创建后不会自动添加股票。</small>',
        '创建模拟账户'
      );
    } else {
      modal(
        '模拟记账',
        codeField(c) +
          `<label>模拟方向<select name="op"><option value="buy">模拟买入</option><option value="sell">模拟卖出</option></select></label>` +
          field('shares', '模拟股数', null, 'number', '', 'required') +
          field('note', '模拟理由', null, 'text', 'wide', 'maxlength="200"') +
          '<small class="wide">按显示的行情快照记账，休市时也是历史价格。模拟账户独立运行，不连接券商。</small>',
        '确认模拟记账'
      );
    }
  } else if (op === 'import') {
    modal(
      '导入持仓表',
      `<div class="wide copy"><p>选择 UTF-8 编码的 CSV，第一行需有 code、cost、shares 三列，或证券代码、成本价、持仓数量。</p><p>同代码字段会覆盖原记录，建议先导出备份。只导入持仓汇总，每只股票一行。</p></div><input class="wide" type="file" required name="csv" accept=".csv"><label class="check wide"><input type="checkbox" required> 确认按股票代码更新本机记录</label>`,
      '导入并合并'
    );
  } else if (op === 'guide') {
    modal(
      '筛选口径',
      `<div class="wide copy"><p>策略限定主板普通 A 股，排除风险警示、停牌、无有效成交和已知上市不足 30 天的股票，候选成交额至少 1 亿元。</p><p><b>热点追强</b>　涨幅 4% 至 10.5%，距日高不超过 2%。行业样本足够时，平均涨幅至少 0.8%，上涨占比至少 60%。再用日线核对前 20 日高点。</p><p><b>强势回踩</b>　涨跌幅 −4% 至 2%，日低较昨收至少低 1%，自低点反弹至少 1%。另核验短中期均线上行、回踩并站回均线。</p><p>主板行情的手动筛选与精选策略相互独立。日线核验只代表数据匹配，仍需核对公告与实时价格。</p><p><a href="/strategy" target="_blank">详细说明 ↗</a></p></div>`
    );
  }
  preview();
}
async function submit(form) {
  const d = dataForm(form);
  if (form.id === 'ask') return ask(d.text);
  if (form.id === 'replayForm') return testStrategy(d);
  if (form.id === 'prefs') {
    for (let k of ['push', 'briefs', 'radar', 'ai']) d[k] = form.elements[k].checked;
    await api('settings', d);
    await sync();
    tip('偏好已保存');
    return;
  }
  if (form.id !== 'actionForm') return;
  if (op === 'calc') {
    const x = await api('simulate', d);
    $('#result').innerHTML =
      `<div class="facts">${fact('投入金额', num(x.outlay))}${fact('下行情景', color(-1, '−' + num(x.loss)))}${fact('上行情景', color(1, '+' + num(x.gain)))}${fact('收益 / 风险', num(x.ratio) + ' 倍')}</div><small>权益占比　${x.weight == null ? '未设置权益' : num(x.weight) + '%'}　${esc(x.warnings.join('，'))}</small>`;
    return;
  }
  let message = '已保存';
  if (op === 'edit') {
    if (S.book[d.code] && !form.elements.code.readOnly) throw Error('已有自选记录，请从自选持仓中编辑，避免覆盖');
    await api('book', d);
  }
  if (op === 'note') await api('note', d);
  if (op === 'virtual') {
    if (d.op && d.code && R[d.code]) {
      d.asof = R[d.code].asof;
      d.price = R[d.code].price;
    }
    await api('paper', { op: 'init', ...d });
    message = '模拟账本已更新';
  }
  if (op === 'import') {
    if (d.csv.size > 800000) throw Error('请选择小于 800KB 的 CSV 文件');
    const result = await api('import', { text: await d.csv.text() });
    message = `已更新 ${result.count} 条记录`;
  }
  $('#modal').close();
  await sync();
  if (op === 'virtual') go('paper');
  tip(message);
}
async function click(key, arg = '') {
  if (!S) return;
  if (key === 'close') {
    $('#modal').close();
    return;
  }
  if (key === 'stock' && arg && !R[arg]) return tip('该股当前缺少报价，记录仍已保留');
  if (Object.hasOwn(names, key)) return go(key, arg);
  if (['edit', 'calc', 'note', 'import', 'guide', 'virtual'].includes(key)) return openForm(key, arg);
  if (key === 'pick') {
    selected = arg;
    mode = 'day';
    draw();
  }
  if (key === 'mode') {
    mode = arg;
    draw();
  }
  if (key === 'extra') {
    extraTab = arg;
    draw();
  }
  if (key === 'showroles') return $('.analyst')?.scrollIntoView({ block: 'center' });
  if (key === 'previewResearch') return previewResearch();
  if (key === 'role') return draftRole(arg);
  if (key === 'stockreview') {
    scopeCode = arg;
    return draftRole('lead');
  }
  if (key === 'ask') return ask(arg);
  if (key === 'clearchat') {
    if (userBusy) return tip('查询结束后可清空本页');
    chat = [];
    draftText = '';
    draftPrefix = '';
    scopeCode = '';
    draw();
  }
  if (key === 'refresh' || key === 'confirm') {
    const b = await api(key, {});
    tip(
      b.started
        ? key === 'confirm'
          ? '正在核验精选日线'
          : '正在更新行情'
        : '更新进行中、刷新过于频繁或数据不可用'
    );
    await sync(true);
  }
  if (key === 'watch') {
    if (S.book[arg]) return openForm('edit', arg);
    await api('book', { code: arg });
    await sync();
    tip('已加入自选');
  }
  if (key === 'remove' && window.confirm('移除本地自选、持仓与计划记录？已写的日志不会被移除。')) {
    await api('remove', { code: arg });
    $('#modal').close();
    await sync();
    tip('已移除本机记录');
  }
  if (key === 'listmode') {
    listMode = arg;
    draw();
  }
  if (['reset', 'industry', 'sectors', 'filter'].includes(key)) {
    filters = {
      kind: key === 'filter' ? arg : key === 'sectors' ? 'sectors' : 'all',
      sector: key === 'industry' ? arg : '',
      pct: '',
      cap: '',
      money: '',
      safe: true,
    };
    currentPage = 0;
    go('scan');
  }
  if (key === 'sort') {
    direction = arg === order ? -direction : -1;
    order = arg;
    currentPage = 0;
    table();
  }
  if (key === 'prev' || key === 'next') {
    currentPage += key === 'next' ? 1 : -1;
    table();
    scrollTo(0, 0);
  }
}
document.addEventListener('click', (e) => {
  if (!e.target.closest('.search')) $('#hits').hidden = true;
  let btn = e.target.closest('[data-do]'),
    tr = e.target.closest('tr[data-code]');
  if (btn) {
    e.preventDefault();
    if (btn.disabled) return;
    btn.disabled = true;
    click(btn.dataset.do, btn.dataset.arg)
      .catch((err) => tip(err.message))
      .finally(() => (btn.disabled = false));
  } else if (tr) click('stock', tr.dataset.code).catch((err) => tip(err.message));
});
document.addEventListener('submit', (e) => {
  e.preventDefault();
  const form = e.target,
    b = form.querySelector('button:not([data-do])');
  if (b?.disabled) return;
  if (b) b.disabled = true;
  if ($('#modalError')) $('#modalError').hidden = true;
  submit(form)
    .catch((err) => tip(err.message))
    .finally(() => {
      if (b) b.disabled = false;
    });
});
document.addEventListener('input', (e) => {
  if (e.target.id === 'scopeCode') {
    scopeCode = e.target.value.trim();
    $('#scopeName').textContent = !scopeCode ? '主板市场' : R[scopeCode]?.name || '待核对';
    if (draftPrefix) {
      draftText = roleCommand();
      $('#question').value = draftText;
    }
  }
  if (e.target.id === 'question') {
    draftPrefix = '';
    draftText = e.target.value;
    if (!userBusy) $('#ask button').textContent = sendLabel(draftText);
  }
  if (e.target.name === 'code') preview();
  if (e.target.closest('#actionForm') && $('#result')) $('#result').innerHTML = '';
  if (e.target.closest('.filters')) {
    filters[e.target.id] = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
    currentPage = 0;
    table();
  }
});
function search() {
  const q = $('#search').value.trim().toLowerCase();
  if (!q || !S) {
    $('#hits').hidden = true;
    return;
  }
  const hits = S.rows
    .filter((r) => r.code.includes(q) || r.name.toLowerCase().includes(q))
    .sort((a, b) => Number(b.code.startsWith(q)) - Number(a.code.startsWith(q)))
    .slice(0, 7);
  $('#hits').hidden = false;
  $('#hits').innerHTML =
    hits
      .map((r) => act('stock', `<b>${esc(r.name)}</b><small>${r.code}</small>${color(r.pct)}`, '', r.code))
      .join('') || empty('未匹配主板股票');
}
$('#search').addEventListener('input', search);
$('#search').addEventListener('focus', search);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') $('#hits').hidden = true;
  if (e.key === 'Enter' && e.target.id === 'search') $('#hits button')?.click();
  if (e.key === '/' && !$('#modal').open && !e.target.closest('input,textarea,select')) {
    e.preventDefault();
    $('#search').focus();
  }
});
async function start() {
  await sync(false);
  let [section, code] = location.hash.slice(1).split('/');
  if (section && Object.hasOwn(names, section)) go(section, R[code] ? code : '');
  else draw();
  setInterval(() => {
    if (!S || document.hidden || $('#modal').open) return;
    poll().catch(() => {
      $('#warning').innerHTML =
        '<p class="alert">本地服务连接中断，当前显示上次数据，监控状态未知。请检查股探启动窗口。</p>';
    });
  }, 3500);
}
let lastUpdate = 0;
async function poll() {
  if (!S.meta.busy && !S.confirming && Date.now() - lastUpdate < 12000) return;
  lastUpdate = Date.now();
  await sync(false);
}
start().catch((err) => {
  $('#page').innerHTML = empty('本地页面未能载入', esc(err.message));
  console.error(err);
});

function ribbon() {
  return S.indices?.length
    ? `<div class="ribbon">${S.indices.map((q) => `<div title="腾讯行情 · ${esc(q.asof)}"><span>${esc(q.name)}</span><b>${num(q.price)}</b>${color(q.pct)}</div>`).join('')}</div>`
    : '';
}
function replayPanel() {
  const use = S.picks.find((p) => p.code === selected)?.kind || 'pullback';
  return `<section class="panel"><div class="between"><h2>策略回放</h2><a href="/replay" class="desc" target="_blank">计算口径 ↗</a></div>
 <form id="replayForm" class="filters">
 <label class="group">价格形态<select name="kind"><option value="strong">热点追强</option><option value="pullback" ${use === 'pullback' ? 'selected' : ''}>强势回踩</option></select></label>
 <label class="group">持有期<select name="days">${[1, 3, 5, 10].map((n) => `<option value="${n}" ${n === 5 ? 'selected' : ''}>${n} 日</option>`).join('')}</select></label>
 <label class="group">单边费用<input type="number" name="fee" required value="5" min="0" step="0.1" max="1000">基点</label>
 <label class="group">单边滑点<input type="number" name="slip" required value="5" min="0" step="0.1" max="1000">基点</label>
 <button class="accent">运行回放</button></form>
 <div id="testResults"></div>
 <div class="desc padded">信号出现后下一根日线开盘入场，再过指定交易日收盘退出。1 基点等于 0.01%。使用前复权价格和假定成本，未还原历史行业成分、盘口及实际成交限制。无重叠，按全额复投估计。</div></section>`;
}
async function testStrategy(d) {
  const root = $('#testResults');
  const x = await api('replay', { ...d, code: selected });
  root.innerHTML =
    `<div class="line muted">${esc(x.start)} 至 ${esc(x.end)}　共 ${x.signals} 个形态，跳过 ${x.skipped} 个，延期退出 ${x.deferred} 笔。${esc(x.warning)}</div>` +
    (x.n
      ? `<div class="facts">${fact('完成 / 正收益占比', x.n + ' 笔 / ' + num(x.win, 1) + '%')}${fact('单笔中位数', color(x.median))}${fact('累计模拟净收益', color(x.net))}${fact('最大回撤', num(x.drawdown) + '%')}</div>${gridTable(
          ['信号日', '入场日', '退出日', '估算成本', '退出净价', '收益率'],
          x.trades
            .slice()
            .reverse()
            .map(
              (t) =>
                `<tr><td>${esc(t.signal_date)}</td><td>${esc(t.entry_date)}</td><td>${esc(t.exit_date)}</td><td>${num(t.entry, 3)}</td><td>${num(t.exit, 3)}</td><td>${color(t.pct)}</td></tr>`
            )
        )}`
      : empty('暂无完整样本', '当前区间没有符合全部回放条件的记录。'));
}
