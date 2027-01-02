'use strict';

const $ = id => document.getElementById(id);
const items = INDICATOR_GROUPS.flatMap(group => group.items);
const STRESS_KEYS = items.map(item => item.key).filter(key => !['skew', 'nvda', 'dspx'].includes(key));
const cadenceNames = {
  live_intraday: ['LIVE', 'LIVE · 盘中'],
  eod_official: ['EOD', 'EOD 官方'],
  eod_vendor: ['EOD', 'EOD · 日线'],
  bs_chain_live: ['BS', 'BS 期权链'],
  model_proxy: ['PROXY', '模型估算'],
  manual: ['手动', '手动校准'],
  what_if: ['推演', '压力测试'],
  unavailable: ['—', '暂无数据'],
};
const tones = {
  red: ['bg-red-50 border-red-200 text-red-700', 'bg-red-600'],
  amber: ['bg-amber-50 border-amber-200 text-amber-800', 'bg-amber-500'],
  green: ['bg-emerald-50 border-emerald-200 text-emerald-700', 'bg-emerald-600'],
  blue: ['bg-blue-50 border-blue-200 text-blue-900', 'bg-blue-800'],
  slate: ['bg-slate-50 border-slate-200 text-slate-600', 'bg-slate-400'],
};
const stageLabel = {1: '阶段一', 2: '阶段二', 3: '阶段三', 4: '阶段四'};
const format = (value, digits = 2) => Number.isFinite(value) ? value.toFixed(digits) : '—';
const badgeClass = 'metric-badge text-[11px] font-semibold px-2 py-0.5 rounded border';
const staticDataUrl = document.documentElement.dataset.staticApi || '';
const isStaticSite = Boolean(staticDataUrl);
const LOCAL_OVERRIDES_KEY = 'us_options_monitor_overrides_v1';
let dashboard = {live: null, history: [], overrides: {}};
let rawDashboard = null;
let selectedDate = null;
let draft = {};
let trend = 'stress';
let activeScenarioKey = null;
let manualChecklistState = {};
let termChart, flowChart, trendChart;
let historySignature = '';
let trendSignature = '';
let pending = false;
let requestError = '';
let currentRecord = null;

function showToast(message) {
  const toast = document.createElement('div');
  toast.className = 'toast-anim bg-slate-900 text-white text-xs font-medium px-3.5 py-2 rounded-md shadow-lg';
  toast.textContent = message;
  $('toast-container').replaceChildren(toast);
  setTimeout(() => toast.remove(), 2800);
}

function sourceChip(element, cadence, verbose = false) {
  element.dataset.cadence = cadence;
  element.textContent = (cadenceNames[cadence] || cadenceNames.unavailable)[Number(verbose)];
}

function newElement(tag, text, className = '') {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function setBadge(node, label, color) {
  node.textContent = label;
  node.className = `${badgeClass} ${tones[color][0]}`;
}

function timestamp(value, timeZone) {
  if (!value) return '—';
  if (value.length === 10) return value;
  const when = new Date(value);
  if (!Number.isFinite(when.getTime())) return '—';
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }).format(when);
}

function baseRecord() {
  return selectedDate ? dashboard.history.find(row => row.date === selectedDate) : dashboard.live;
}

function dateInView() {
  return selectedDate || dashboard.live?.trading_date;
}

function whatIf() {
  return Object.keys(draft).length > 0;
}

function displayRecord() {
  const base = baseRecord() || {values: {}, aux: {}, provenance: {}};
  const values = {...base.values, ...draft};
  const provenance = {...base.provenance};
  for (const key of Object.keys(draft)) {
    provenance[key] = {cadence: 'what_if', source: activeScenarioKey ? SCENARIOS[activeScenarioKey].label : '本地压力测试',
      as_of: dateInView(), note: '情景输入，保存后才成为指定交易日的手动校准值。'};
  }
  return {...base, values, provenance, stress_score: whatIf() ? computeStressIndex(values) : base.stress_score,
    regime: whatIf() ? detectRegime(values) : base.regime};
}

function setView(date) {
  if (date && !dashboard.history.some(row => row.date === date)) return;
  selectedDate = date;
  draft = {};
  activeScenarioKey = null;
  manualChecklistState = {};
  render();
}

function applyScenario(key) {
  draft = {...SCENARIOS[key].values};
  activeScenarioKey = key;
  manualChecklistState = {};
  render();
}

function editIndicator(key, value) {
  const input = $(`num-${key}`);
  const item = items.find(candidate => candidate.key === key);
  if (!Number.isFinite(value)) {
    const original = currentRecord?.values[key];
    input.value = Number.isFinite(original) ? format(original, item.decimals) : '';
    return;
  }
  const previous = baseRecord()?.values[key];
  const minimum = Number.isFinite(previous) ? Math.min(item.min, previous) : item.min;
  const maximum = Number.isFinite(previous) ? Math.max(item.max, previous) : item.max;
  const bounded = clamp(value, minimum, maximum);
  if (bounded === previous) delete draft[key];
  else draft[key] = bounded;
  input.value = format(bounded, item.decimals);
  activeScenarioKey = null;
  render();
}

function renderHeader(record) {
  const live = dashboard.live;
  const date = dateInView();
  const mode = whatIf() ? 'whatif' : selectedDate ? 'replay' : date ? 'live' : 'loading';
  const header = document.querySelector('.monitor-header');
  header.dataset.mode = mode;
  $('mode-status').lastElementChild.textContent =
    {whatif: '压力测试 (What-If)', replay: '历史回放', live: '实时最新', loading: '正在载入'}[mode];
  $('update-et').textContent = '美东 ET ' + timestamp(live?.as_of_et, 'America/New_York');
  $('update-local').textContent = '本地时间 ' + timestamp(live?.as_of_local);
  const notice = requestError || (selectedDate ? '' : live?.warnings?.join(' ')) || '';
  $('data-notice').hidden = !notice;
  $('data-notice').textContent = notice;
  $('whatif-actions').hidden = !whatIf();
  $('btn-save').disabled = !date || pending;
  $('clear-override').hidden = !dashboard.overrides[date] || whatIf();
  $('clear-override').disabled = pending;
  document.querySelectorAll('.scenario-btn').forEach(button => {
    const active = button.dataset.scenario === activeScenarioKey;
    button.setAttribute('aria-pressed', active);
    button.className = 'scenario-btn control ' + (active ? 'active' : '');
  });

  const score = record.stress_score;
  const scoreTone = score == null ? 'slate' : score >= 70 ? 'red' : score >= 40 ? 'amber' : 'green';
  $('stress-score').textContent = format(score, 0);
  $('stress-score').dataset.tone = scoreTone;
  $('stress-bar').style.width = `${score ?? 0}%`;
  $('stress-bar').className = `h-full transition-all duration-300 rounded-full ${tones[scoreTone][1]}`;

  const regime = record.regime;
  const regimeTone = regime?.color || 'slate';
  $('regime-title').textContent = regime?.title || '数据待齐';
  $('regime-title').className = 'text-sm font-bold leading-tight';
  $('regime-badge-box').className = `border rounded-lg px-3.5 py-2 ${tones[regimeTone][0]}`;
  $('regime-dot').className = `w-2 h-2 shrink-0 rounded-full ${tones[regimeTone][1]}`;
  $('macro-defense-pill').classList.toggle('hidden', !regime?.macroDefense);

  document.querySelectorAll('.stage-card').forEach(card => {
    const stage = Number(card.dataset.stage);
    const active = stage === regime?.stage;
    const pill = card.querySelector('.stage-pill');
    card.className = 'stage-card rounded-lg border p-3 transition-all ' +
      (active ? tones[regimeTone][0] : 'border-slate-200 bg-white');
    pill.className = 'stage-pill text-[11px] font-semibold px-2 py-0.5 rounded ' +
      (active ? `${tones[regimeTone][1]} text-white` : 'bg-slate-100 text-slate-500');
    pill.textContent = active ? '当前激活' : regime ? stage < regime.stage ? '已演进' : '观察中' : '待机';
  });
}

function renderIndicators(record) {
  for (const item of items) {
    const {key, decimals, min, max, step} = item;
    const value = record.values[key];
    const valid = Number.isFinite(value);
    const input = $(`num-${key}`);
    if (document.activeElement !== input) input.value = valid ? format(value, decimals) : '';
    const range = $(`range-${key}`);
    range.min = valid ? Math.min(min, value) : min;
    range.max = valid ? Math.max(max, value) : max;
    range.step = step;
    range.value = valid ? value : (min + max) / 2;
    const status = valid ? item.evalStatus(value, record.values) : 'slate';
    const label = {red: '触发红线', amber: '警戒', green: '正常', slate: '暂无'};
    $(`dot-${key}`).className = `w-2 h-2 rounded-full shrink-0 ${tones[status][1]}`;
    setBadge($(`badge-${key}`), label[status], status);
    const meta = record.provenance[key];
    const source = $(`source-${key}`);
    sourceChip(source, meta?.cadence || 'unavailable');
    source.title = meta?.source || '暂无数据';
    source.setAttribute('aria-label', `${item.name} 数据溯源`);
    const asOf = $(`time-${key}`);
    asOf.textContent = meta?.as_of ? timestamp(meta.as_of, 'America/New_York') +
      (meta.as_of.length > 10 ? ' ET' : '') : '—';
    asOf.dateTime = meta?.as_of || '';
  }
}

function renderCoreCharts({values: s, aux, provenance}) {
  const adjusted = key => ['what_if', 'manual'].includes(provenance[key]?.cadence);
  const vix9dModel = Number.isFinite(s.vix) && Number.isFinite(s.vix9dVix) ? s.vix * s.vix9dVix : null;
  const vix3mModel = Number.isFinite(s.vix) && s.vixVxv > 0 ? s.vix / s.vixVxv : null;
  const vix9d = adjusted('vix') || adjusted('vix9dVix') ? vix9dModel : aux.vix9d ?? vix9dModel;
  const vix3m = adjusted('vix') || adjusted('vixVxv') ? vix3mModel : aux.vix3m ?? vix3mModel;
  const term = [vix9d, s.vix ?? null, vix3m];
  ['calc-vix9d', 'calc-vix30', 'calc-vxv'].forEach((key, index) => $(key).textContent = format(term[index], 1));
  const backwards = vix9d > s.vix || s.vix > vix3m;
  const completeTerm = term.every(Number.isFinite);
  setBadge($('term-structure-badge'), completeTerm ? backwards ? 'Backwardation 倒挂' : 'Contango 升水' : '数据待齐',
    completeTerm ? backwards ? 'red' : 'green' : 'slate');
  if (termChart) {
    const ds = termChart.data.datasets[0];
    ds.data = term;
    ds.borderColor = ds.pointBorderColor = backwards ? '#DC2626' : '#059669';
    ds.backgroundColor = backwards ? 'rgba(220,38,38,.08)' : 'rgba(5,150,105,.08)';
    termChart.update('none');
  }

  const pc = [s.pcEquity, s.pcTotal, s.pcIndex].map(value => value ?? null);
  if (flowChart) {
    flowChart.data.datasets[0].data = pc;
    flowChart.update('none');
  }
  let pattern = ['结构平稳', '个股 Call 拥挤，指数常规对冲', 'green'];
  if (s.pcIndex >= 1.25 && s.pcEquity >= .80) pattern = ['宏观全面防御', '个股与指数防御共振', 'red'];
  else if (s.pcEquity >= .68 || s.pcTotal >= 1) pattern = ['个股率先发力', '防御需求开始抬头', 'amber'];
  else if (pc.some(value => value === null)) pattern = ['数据待齐', '—', 'slate'];
  setBadge($('flow-status-badge'), pattern[0], pattern[2]);
  $('flow-pattern-text').textContent = pattern[1];
  const pill = $('live-spx-pcr');
  pill.hidden = !Number.isFinite(aux.live_spx_pcr);
  pill.dataset.cadence = 'bs_chain_live';
  pill.textContent = `SPX 链 P/C ${format(aux.live_spx_pcr)}`;
  pill.title = aux.bs_raw?.as_of ? `SPX 样本成交量 · ${timestamp(aux.bs_raw.as_of, 'America/New_York')} ET` : '';

  for (const [id, key, limit, digits, unit] of [
    ['dealer', 'dealerGamma', 10, 1, ' $B'],
    ['gex', 'spxGex', 130, 1, ' $B'],
  ]) {
    const value = s[key];
    const valid = Number.isFinite(value);
    const valueNode = $(`gauge-${id}-val`);
    valueNode.textContent = valid ? `${value > 0 ? '+' : ''}${format(value, digits)}${unit}` : '—';
    valueNode.dataset.tone = valid ? value < 0 ? 'red' : 'green' : 'slate';
    valueNode.title = provenance[key]?.source || '';
    const bar = $(`gauge-${id}-bar`);
    const percent = valid ? Math.min(Math.abs(value) / limit, 1) * 50 : 0;
    bar.style.width = `${percent}%`;
    bar.style.left = `${value < 0 ? 50 - percent : 50}%`;
    bar.className = `absolute inset-y-0.5 transition-all duration-300 rounded-sm ${value < 0 ? 'bg-red-600/85' : 'bg-emerald-600/85'}`;
  }
  const dixVal = s.dixPct;
  const dixValid = Number.isFinite(dixVal);
  const dixNode = $('gauge-dix-val');
  if (dixNode) {
    const dpTot = aux.finra_darkpool?.core9_total_usd_b;
    const dpExtra = Number.isFinite(dpTot) ? ` · 核心池 $${format(dpTot, 1)}B` : '';
    dixNode.textContent = dixValid ? `${format(dixVal, 1)}%${dpExtra}` : '—';
    dixNode.dataset.tone = !dixValid ? 'slate' : dixVal < 40.5 ? 'red' : dixVal >= 44.5 ? 'green' : 'slate';
    dixNode.title = provenance.dixPct?.source || '';
  }
  const dixBar = $('gauge-dix-bar');
  if (dixBar) {
    const dixDiff = dixValid ? dixVal - 44.0 : 0;
    const dixPctWidth = dixValid ? Math.min(Math.abs(dixDiff) / 8.0, 1) * 50 : 0;
    dixBar.style.width = `${dixPctWidth}%`;
    dixBar.style.left = `${dixDiff < 0 ? 50 - dixPctWidth : 50}%`;
    dixBar.className = `absolute inset-y-0.5 transition-all duration-300 rounded-sm ${dixDiff < 0 ? (dixVal < 40.5 ? 'bg-red-600/85' : 'bg-amber-500/85') : 'bg-emerald-600/85'}`;
  }
  const gammaValid = Number.isFinite(s.dealerGamma);
  const isPresetGamma = ['what_if', 'manual'].includes(provenance.dealerGamma?.cadence);
  const floorVal = (!isPresetGamma && Number.isFinite(aux.squeezemetrics_gex_min15y_b)) ? aux.squeezemetrics_gex_min15y_b : -8.6;
  const floorAbs = Math.abs(floorVal);
  const floorPct = clamp(50 + (floorVal / 10) * 50, 2, 49);
  const floorLine = $('dealer-floor-line');
  if (floorLine) {
    floorLine.style.left = `${floorPct}%`;
    floorLine.title = isPresetGamma ? `情景预设底线 ${format(floorVal, 1)}B` : `SqueezeMetrics 15年极值 ${format(floorVal, 1)}B`;
  }
  const floorLabel = $('dealer-floor-label');
  if (floorLabel) floorLabel.textContent = isPresetGamma ? `底线 ${format(floorVal, 1)}B` : `15年极值 ${format(floorVal, 1)}B`;
  const bufferLabel = $('dealer-buffer-label');
  if (bufferLabel) bufferLabel.textContent = isPresetGamma ? `距离 ${format(floorVal, 1)}B 预设底线缓冲：` : `距离 ${format(floorVal, 1)}B 15年极值缓冲：`;

  const buffer = gammaValid ? s.dealerGamma + floorAbs : null;
  const pct15y = !isPresetGamma && Number.isFinite(aux.squeezemetrics_gex_pct15y) ? aux.squeezemetrics_gex_pct15y : null;
  const pctSuffix = pct15y !== null ? `（15年 ${format(pct15y, 1)}% 分位）` : '';
  $('dealer-buffer-text').textContent = !gammaValid ? '—' :
    buffer <= 0 ? `已跌穿极值 ${format(Math.abs(buffer), 1)} $B${pctSuffix}` : `+${format(buffer, 1)} $B${pctSuffix}`;
  $('dealer-buffer-text').dataset.tone = gammaValid && buffer < 2 ? 'red' : 'slate';
  setBadge($('dealer-status-badge'), !gammaValid ? '数据待齐' :
    buffer <= 0 ? (isPresetGamma ? '击穿预设底线' : '触及15年极值') :
    s.dealerGamma < 0 ? (pct15y !== null ? `负 Gamma 区 · ${format(pct15y, 1)}%分位` : '负 Gamma 加速区') : '正 Gamma 阻尼区',
    !gammaValid ? 'slate' : buffer <= 0 ? 'red' : s.dealerGamma < 0 ? 'amber' : 'green');
}

const checklistInputs = {
  risk_1: ['pcEquity', 'pcTotal'], risk_2: ['pcIndex'], risk_3: ['dealerGamma'],
  risk_4: ['vix', 'vixVxv', 'vvix'], reset_1: ['spxGex', 'dixPct'],
  reset_2: ['vvix'], reset_3: ['vixVxv', 'vix9dVix'], reset_4: ['vixeqVix', 'vix'],
};

function renderChecklists(s) {
  for (const [list, key, title, color] of [
    [CHECKLIST_RISK, 'risk', '风险触发', 'red'], [CHECKLIST_RESET, 'reset', '修复触发', 'green'],
  ]) {
    let count = 0;
    for (const item of list) {
      const ready = checklistInputs[item.id].every(name => Number.isFinite(s[name]));
      const triggered = ready && item.checkAuto(s);
      count += Number(triggered);
      $(`chk-${item.id}`).checked = manualChecklistState[item.id] ?? triggered;
      $(`row-${item.id}`).className = 'flex items-start gap-2.5 p-2.5 rounded-md border cursor-pointer transition-colors ' +
        (triggered ? tones[color][0] : 'bg-white border-slate-200 hover:bg-slate-50');
      setBadge($(`auto-${item.id}`), !ready ? '数据待齐' : triggered ?
        (key === 'risk' ? '指标已触发' : '条件满足') : '未触发', triggered ? color : 'slate');
    }
    $(`checklist-${key}-count`).textContent = `${title} ${count}/${list.length}`;
  }
}

function rebuildHistory(rows) {
  const selection = $('replay-date');
  const live = new Option('实时最新', '');
  selection.replaceChildren(live, ...rows.slice().reverse().map(row => new Option(row.date, row.date)));
  const body = $('daily-rows');
  body.replaceChildren();
  for (const row of rows.slice().reverse()) {
    const tr = newElement('tr');
    tr.dataset.date = row.date;
    const day = newElement('button', row.date, 'date-link');
    day.title = `回放 ${row.date}${row.has_override ? ' · 含手动校准' : ''}`;
    const first = newElement('td');
    first.append(day);
    if (row.has_override) first.append(newElement('span', '手动', 'table-override'));
    tr.append(first, newElement('td', format(row.stress_score, 0)));
    const cell = newElement('td');
    const badge = newElement('span');
    setBadge(badge, stageLabel[row.regime?.stage] || '—', row.regime?.color || 'slate');
    if (row.regime) badge.title = row.regime.title;
    cell.append(badge);
    tr.append(cell);
    for (const [key, digits] of [['vix', 2], ['vixVxv', 2], ['pcEquity', 2], ['pcIndex', 2], ['dealerGamma', 2]]) {
      tr.append(newElement('td', format(row.values[key], digits)));
    }
    tr.append(newElement('td', format(row.aux.spx, 2)));
    tr.addEventListener('click', () => setView(row.date));
    body.append(tr);
  }
  $('table-count').textContent = rows.length ? `· ${rows.length} 个交易日` : '';
}

function renderReplay(record) {
  const rows = dashboard.history;
  const dates = rows.map(row => row.date);
  const index = dates.indexOf(selectedDate);
  $('active-date').textContent = selectedDate ? `当前查看：${selectedDate}（历史回放${whatIf() ? ' · 压力测试' : ''}）` :
    dashboard.live?.trading_date ? `当前查看：实时最新（${dashboard.live.trading_date} ${Object.values(dashboard.live.provenance)
      .some(meta => meta.cadence === 'live_intraday') ? '盘中' : '最近数据'}${whatIf() ? ' · 压力测试' : ''}）` :
    '当前查看：正在载入';
  if (record.has_override) $('active-date').textContent += ' · 已校准';
  $('history-span').textContent = dates.length ? `${dates.length} 个交易日 · ${dates[0]} 至 ${dates.at(-1)}` : '等待日频数据';
  $('range-start').textContent = dates[0]?.slice(5) || '—';
  $('range-end').textContent = dates.length ? '实时' : '—';
  $('replay-date').disabled = !dates.length;
  $('replay-date').value = selectedDate || '';
  $('replay-range').disabled = !dates.length;
  $('replay-range').max = dates.length;
  $('replay-range').value = index < 0 ? dates.length : index;
  $('replay-range').setAttribute('aria-valuetext', selectedDate || '实时最新');
  $('previous-date').disabled = dates.length === 0 || index === 0;
  $('next-date').disabled = index < 0;
  $('go-live').disabled = !selectedDate && !whatIf();
  document.querySelectorAll('#daily-rows tr').forEach(row => {
    if (row.dataset.date === selectedDate) row.setAttribute('aria-current', 'date');
    else row.removeAttribute('aria-current');
  });
}

const chartViews = {
  stress: {axes: {y: ['压力指数', 0, 100], alt: ['SPX']}, series: [
    ['综合压力指数', r => r.stress_score, '#1e3a8a'],
    ['SPX', r => r.aux.spx, '#0f766e', 'alt'],
    ['警戒参考 40', () => 40, '#d97706', 'y', true],
    ['高压参考 70', () => 70, '#dc2626', 'y', true],
  ]},
  vol: {axes: {y: ['指数'], alt: ['期限比值']}, series: [
    ['VIX', r => r.values.vix, '#1e3a8a'], ['VVIX', r => r.values.vvix, '#7c3aed'],
    ['VIX / VIX3M', r => r.values.vixVxv, '#0f766e', 'alt'],
    ['VIX9D / VIX', r => r.values.vix9dVix, '#d97706', 'alt'],
    ['倒挂参考 1.00', () => 1, '#dc2626', 'alt', true],
  ]},
  disp: {axes: {y: ['指数 / 美元'], alt: ['比值']}, series: [
    ['VIXEQ / VIX', r => r.values.vixeqVix, '#7c3aed', 'alt'],
    ['DSPX', r => r.values.dspx, '#1e3a8a'],
    ['NVDA ($)', r => r.values.nvda, '#0f766e'],
  ]},
  pc: {axes: {y: ['Put / Call']}, series: [
    ['Equity P/C', r => r.values.pcEquity, '#475569'],
    ['Total P/C', r => r.values.pcTotal, '#ea580c'],
    ['Index P/C', r => r.values.pcIndex, '#1d4ed8'],
    ['个股红线 0.80', () => .8, '#d97706', 'y', true],
    ['全市场 / 指数红线 1.25', () => 1.25, '#dc2626', 'y', true],
  ]},
  dealer: {axes: {y: ['敞口 ($B)'], alt: ['暗池买盘 DIX (%)']}, series: [
    ['Dealer Agg Gamma · SqueezeMetrics ($B)', r => r.values.dealerGamma, '#1e3a8a'],
    ['SPX 全链 GEX · SquawkFlow ($B)', r => r.aux.squawkflow_gex?.net_gex_b ?? (r.provenance?.spxGex?.cadence === 'eod_official' ? r.values.spxGex : null), '#7c3aed'],
    ['SqueezeMetrics DIX 暗池买盘比 (%)', r => r.values.dixPct ?? (r.aux.dix == null ? null : r.aux.dix * 100), '#0f766e', 'alt'],
    ['DIX 吸筹参考 45%', () => 45, '#059669', 'alt', true],
  ]},
  leaders: {axes: {y: ['暗池买盘占比 (%)', 20, 75], alt: ['七巨头暗池总成交 ($B)']}, series: [
    ['SPY 大盘暗池买盘比 (%)', r => r.aux.finra_darkpool?.spy_buy_pct ?? null, '#1e3a8a'],
    ['七巨头 (Mag 7) 加权买盘比 (%)', r => r.aux.finra_darkpool?.mag7?.buy_pct ?? null, '#7c3aed'],
    ['NVDA 暗池买盘比 (%)', r => r.aux.finra_darkpool?.nvda_buy_pct ?? null, '#dc2626'],
    ['七巨头暗池总成交额 ($B)', r => r.aux.finra_darkpool?.mag7?.total_usd_b ?? null, '#0f766e', 'alt'],
    ['机构吸筹线 45%', () => 45, '#059669', 'y', true],
  ]},
};

const replayMarker = {
  id: 'replayMarker',
  afterDatasetsDraw(chart) {
    const index = chart.data.labels.indexOf(selectedDate);
    if (index < 0) return;
    const {ctx, chartArea: {top, bottom}} = chart;
    const x = chart.scales.x.getPixelForValue(index);
    ctx.save();
    ctx.strokeStyle = '#1e3a8a';
    ctx.lineWidth = 1.5;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, top);
    ctx.lineTo(x, bottom);
    ctx.stroke();
    ctx.restore();
  },
};

function renderTrend() {
  if (typeof Chart === 'undefined') return;
  const signature = `${trend}:${historySignature}`;
  if (trendChart && trendSignature === signature) {
    trendChart.draw();
    return;
  }
  trendSignature = signature;
  trendChart?.destroy();
  const labels = dashboard.history.map(row => row.date);
  const view = chartViews[trend];
  const datasets = view.series.map(([label, value, color, axis = 'y', dashed = false]) => ({
    label, data: dashboard.history.map(value), borderColor: color, backgroundColor: color,
    yAxisID: axis, borderWidth: dashed ? 1.25 : 2, borderDash: dashed ? [5, 5] : [],
    pointRadius: dashed ? 0 : 2, pointHoverRadius: dashed ? 0 : 4, tension: .17,
  }));
  const scales = {x: {grid: {display: false}, ticks: {maxTicksLimit: 8, maxRotation: 0,
    callback(index) { return this.getLabelForValue(index).slice(5); }}}};
  for (const [id, [title, min, max]] of Object.entries(view.axes)) {
    scales[id] = {axis: 'y', position: id === 'y' ? 'left' : 'right', min, max,
      title: {display: true, text: title}, grid: {color: '#f1f5f9', drawOnChartArea: id === 'y'}};
  }
  trendChart = new Chart($('history-chart'), {
    type: 'line', data: {labels, datasets}, plugins: [replayMarker],
    options: {
      animation: false, responsive: true, maintainAspectRatio: false, scales,
      interaction: {mode: 'index', intersect: false},
      plugins: {legend: {position: 'bottom', labels: {boxWidth: 14, font: {size: 11}}},
        tooltip: {filter: item => !item.dataset.borderDash.length}},
      onHover(event, _, chart) {
        chart.canvas.style.cursor = chart.isPointInArea(event) && labels.length ? 'pointer' : 'default';
      },
      onClick(event, _, chart) {
        if (!chart.isPointInArea(event) || !labels.length) return;
        const index = clamp(Math.round(chart.scales.x.getValueForPixel(event.x)), 0, labels.length - 1);
        setView(labels[index]);
      },
    },
  });
  $('trend-note').textContent = trend === 'dealer' ?
    '点击任意交易日回放。Dealer Gamma 采用 SqueezeMetrics 同口径序列，SPX GEX 采用 SquawkFlow 全链结算序列，DIX 为真实暗池买盘占比。' :
    trend === 'leaders' ?
    '点击任意交易日回放当日 9 大核心标的暗池账单。源自美国 FINRA Reg SHO 官方每日场外真实股数 × 收盘价。' :
    '点击图中任意交易日回放，也可使用上方日期控件。';
}

function renderProvenance() {
  const {aux, values, provenance} = currentRecord;
  $('provenance-context').textContent = $('active-date').textContent;
  const list = $('provenance-list');
  list.replaceChildren();
  for (const item of items) {
    const meta = provenance[item.key] || {};
    const row = newElement('article', undefined, 'provenance-row');
    row.id = `prov-${item.key}`;
    const head = newElement('div', undefined, 'provenance-row-head');
    head.append(newElement('h3', item.name), newElement('strong', values[item.key] == null ?
      '—' : `${values[item.key]}${item.unit ? ' ' + item.unit.trim() : ''}`, 'tabular-nums'));
    const chip = newElement('span', undefined, 'source-chip');
    sourceChip(chip, meta.cadence || 'unavailable', true);
    const source = meta.url ? newElement('a', meta.source) : newElement('span', meta.source || '等待数据源');
    if (meta.url) {
      source.href = meta.url;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
    }
    const line = newElement('div', undefined, 'provenance-line');
    line.append(chip, source, newElement('time', `${timestamp(meta.as_of, 'America/New_York')}${meta.as_of?.length > 10 ? ' ET' : ''}`));
    row.append(head, line);
    if (meta.note) row.append(newElement('p', meta.note, 'provenance-note'));
    list.append(row);
  }
  if (aux.squawkflow_gex) {
    const sq = aux.squawkflow_gex;
    const sqRow = newElement('div', undefined, 'provenance-row');
    sqRow.append(
      newElement('h3', 'SquawkFlow SPX 全链 GEX 关键点位'),
      newElement('p', `全链 GEX ${format(sq.net_gex_b)} $B · 覆盖 ${sq.contracts ?? '—'} 个合约 · 结算 OI 日期 ${sq.oi_settle_date || '—'}`),
      newElement('p', `Gamma Flip ${format(sq.gamma_flip, 0)} · Put Wall ${format(sq.put_wall, 0)} · Call Wall ${format(sq.call_wall, 0)}`, 'provenance-note')
    );
    list.append(sqRow);
  }
  if (aux.bs_raw) {
    const bs = aux.bs_raw;
    const detail = newElement('div', undefined, 'provenance-row');
    const splitText = Number.isFinite(bs.bs_0dte_gex_b)
      ? ` · 分期限毛GEX：0DTE ${format(bs.bs_0dte_gex_b)} $B / 近7日 ${format(bs.bs_near_7d_gex_b)} $B / 远月 ${format(bs.bs_far_gex_b)} $B`
      : '';
    detail.append(newElement('h3', 'SPX 盘中期权链辅助透视（不覆盖核心水位条）'),
      newElement('p', `${bs.used_expirations.length}/${bs.requested_expirations.length} 个到期日 · ${bs.oi_contracts ?? bs.contracts}/${bs.contracts} 个有效 OI 合约 · 盘中成交 P/C ${format(bs.live_spx_pcr)}`),
      newElement('p', `到期日 ${bs.used_expirations.join('、')}${splitText}`, 'provenance-note'));
    const unavailable = Object.keys(bs.failed_expirations || {});
    if (unavailable.length) detail.append(newElement('p', `缺失到期日 ${unavailable.join('、')}`, 'provenance-note'));
    list.append(detail);
  }
}

function computeTickerMedians() {
  const bySym = {};
  for (const row of dashboard.history || []) {
    const tickers = row.aux?.finra_darkpool?.tickers;
    if (!tickers) continue;
    for (const [sym, info] of Object.entries(tickers)) {
      if (Number.isFinite(info?.buy_pct)) {
        (bySym[sym] ||= []).push(info.buy_pct);
      }
    }
  }
  const medians = {};
  for (const [sym, arr] of Object.entries(bySym)) {
    const sorted = arr.slice().sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    medians[sym] = sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  }
  return medians;
}

function scaleDpGauge(pct) {
  // Map 15%..75% to 0%..100% so differences across 25%..60% stand out clearly
  return clamp(((pct - 15) / 60) * 100, 2, 98);
}

function renderDarkpoolLeaders(record) {
  const tbody = $('dp-leader-rows');
  if (!tbody) return;
  const dp = record.aux?.finra_darkpool;
  tbody.replaceChildren();
  if (!dp || !dp.tickers) {
    $('dp-asof-chip').textContent = 'FINRA 暂无';
    setBadge($('dp-spread-badge'), '暗池明细待齐', 'slate');
    $('dp-core-total').textContent = '—';
    $('dp-core-sub').textContent = '买盘侧总额 —';
    $('dp-etf-summary').textContent = '—';
    $('dp-etf-sub').textContent = '暗池总成交 —';
    $('dp-mag7-summary').textContent = '—';
    $('dp-mag7-sub').textContent = '暗池总成交 —';
    const tr = newElement('tr');
    const td = newElement('td', '该交易日暂无 FINRA 场外成交明细（如美股休市日）。', 'text-slate-400 py-2');
    td.colSpan = 9;
    tr.append(td);
    tbody.append(tr);
    return;
  }

  $('dp-asof-chip').textContent = `FINRA · ${dp.as_of}`;
  const spread = dp.spread_vs_spy_pct;
  if (Number.isFinite(spread)) {
    const sign = spread > 0 ? '+' : '';
    const tone = spread <= -8 ? 'red' : spread <= -3 ? 'amber' : spread >= 2 ? 'green' : 'blue';
    const desc = spread <= -8 ? '指数稳 · 龙头明显派发' : spread <= -3 ? '龙头买盘弱于大盘' : spread >= 2 ? '大资金优先吸筹龙头' : '指数与龙头大体同步';
    setBadge($('dp-spread-badge'), `龙头−SPY 剪刀差 ${sign}${format(spread, 1)}% · ${desc}`, tone);
  } else {
    setBadge($('dp-spread-badge'), '剪刀差待齐', 'slate');
  }

  $('dp-core-total').textContent = Number.isFinite(dp.core9_total_usd_b) ? `$${format(dp.core9_total_usd_b, 2)} B` : '—';
  $('dp-core-sub').textContent = Number.isFinite(dp.core9_buy_usd_b) ? `买盘侧总额 $${format(dp.core9_buy_usd_b, 2)} B` : '买盘侧总额 —';

  const etf = dp.etf || {};
  $('dp-etf-summary').textContent = Number.isFinite(etf.buy_pct) ? `买盘比 ${format(etf.buy_pct, 1)}%` : '—';
  $('dp-etf-sub').textContent = Number.isFinite(etf.total_usd_b)
    ? `暗池成交 $${format(etf.total_usd_b, 2)} B（买盘侧 $${format(etf.buy_usd_b, 2)} B）` : '暗池总成交 —';

  const mag7 = dp.mag7 || {};
  $('dp-mag7-summary').textContent = Number.isFinite(mag7.buy_pct) ? `买盘比 ${format(mag7.buy_pct, 1)}%` : '—';
  $('dp-mag7-sub').textContent = Number.isFinite(mag7.total_usd_b)
    ? `暗池成交 $${format(mag7.total_usd_b, 2)} B（买盘侧 $${format(mag7.buy_usd_b, 2)} B）` : '暗池总成交 —';

  const medians = computeTickerMedians();
  const entries = Object.values(dp.tickers);
  const maxUsd = Math.max(1, ...entries.map(r => r.total_usd_b || 0));
  const etfs = entries.filter(r => r.group === 'etf').sort((a, b) => (b.total_usd_b || 0) - (a.total_usd_b || 0));
  const leaders = entries.filter(r => r.group !== 'etf').sort((a, b) => (b.total_usd_b || 0) - (a.total_usd_b || 0));

  [...etfs, ...leaders].forEach((item, idx) => {
    const tr = newElement('tr', undefined, idx === etfs.length ? 'dp-group-divider' : '');
    const symCell = newElement('td');
    symCell.append(newElement('strong', item.symbol, 'font-bold text-slate-900'));
    const grpCell = newElement('td', item.group === 'etf' ? '大盘 ETF' : '七巨头龙头',
      item.group === 'etf' ? 'text-blue-900 font-semibold' : 'text-slate-600');
    const priceCell = newElement('td', Number.isFinite(item.price) ? `$${format(item.price, 2)}` : '—', 'tabular-nums');

    const totCell = newElement('td', undefined, 'dp-vol-cell tabular-nums');
    const totLabel = newElement('div', Number.isFinite(item.total_usd_b) ? `$${format(item.total_usd_b, 2)} B` : '—', 'font-semibold text-slate-900');
    const volTrack = newElement('div', undefined, 'dp-vol-bar');
    const volFill = newElement('div', undefined, 'dp-vol-bar-fill');
    volFill.style.width = `${Number.isFinite(item.total_usd_b) ? clamp((item.total_usd_b / maxUsd) * 100, 3, 100) : 0}%`;
    if (item.group !== 'etf') volFill.style.background = '#475569';
    volTrack.append(volFill);
    totCell.append(totLabel, volTrack);

    const buyCell = newElement('td', Number.isFinite(item.buy_usd_b) ? `$${format(item.buy_usd_b, 2)} B` : '—', 'tabular-nums');

    const pct = item.buy_pct;
    const med = Number.isFinite(medians[item.symbol]) ? medians[item.symbol] : 45.0;
    const delta = pct - med;

    const fillColor = delta >= 3.0 ? '#059669' : delta <= -8.0 ? '#dc2626' : delta <= -3.5 ? '#d97706' : '#3b82f6';
    const gapColor = delta >= 0 ? 'rgba(16, 185, 129, 0.28)' : 'rgba(220, 38, 38, 0.24)';

    const ratioCell = newElement('td', undefined, 'dp-gauge-cell');
    const rowWrap = newElement('div', undefined, 'dp-gauge-row');
    const numSpan = newElement('span', `${format(pct, 1)}%`, 'dp-pct-num tabular-nums');
    const track = newElement('div', undefined, 'dp-gauge');
    const fill = newElement('div', undefined, 'dp-gauge-fill');
    const pctPos = scaleDpGauge(pct);
    const medPos = scaleDpGauge(med);
    fill.style.width = `${pctPos}%`;
    fill.style.background = fillColor;

    const gap = newElement('div', undefined, 'dp-gauge-gap');
    gap.style.left = `${Math.min(pctPos, medPos)}%`;
    gap.style.width = `${Math.abs(pctPos - medPos)}%`;
    gap.style.background = gapColor;

    const medMarker = newElement('div', undefined, 'dp-gauge-median');
    medMarker.style.left = `${medPos}%`;
    medMarker.title = `${item.symbol} 近45日常态中位数 ${format(med, 1)}%`;

    track.append(fill, gap, medMarker);
    rowWrap.append(numSpan, track);
    ratioCell.append(rowWrap);

    const medCell = newElement('td', `${format(med, 1)}%`, 'tabular-nums text-slate-500');
    const deltaSign = delta > 0 ? '+' : '';
    const deltaClass = delta >= 3.0 ? 'dp-delta-pos' : delta <= -8.0 ? 'dp-delta-neg-strong' : delta <= -3.5 ? 'dp-delta-neg-mild' : 'dp-delta-flat';
    const deltaCell = newElement('td', `${deltaSign}${format(delta, 1)}%`, `tabular-nums ${deltaClass}`);

    const statusCell = newElement('td');
    const stBadge = newElement('span');
    const [stLabel, stTone] = delta >= 3.0
      ? ['逆势吸筹', 'green']
      : delta <= -8.0
      ? ['异常失血', 'red']
      : delta <= -3.5
      ? ['较常态降温', 'amber']
      : ['贴近常态', 'slate'];
    setBadge(stBadge, stLabel, stTone);
    statusCell.append(stBadge);

    tr.append(symCell, grpCell, priceCell, totCell, buyCell, ratioCell, medCell, deltaCell, statusCell);
    tbody.append(tr);
  });
}

function render() {
  const signature = JSON.stringify(dashboard.history);
  if (signature !== historySignature) {
    historySignature = signature;
    rebuildHistory(dashboard.history);
  }
  currentRecord = displayRecord();
  renderHeader(currentRecord);
  renderReplay(currentRecord);
  renderIndicators(currentRecord);
  renderCoreCharts(currentRecord);
  renderDarkpoolLeaders(currentRecord);
  renderChecklists(currentRecord.values);
  renderTrend();
  if ($('provenance-dialog').open) renderProvenance();
}

function readLocalOverrides() {
  try {
    const parsed = JSON.parse(localStorage.getItem(LOCAL_OVERRIDES_KEY) || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function writeLocalOverrides(overrides) {
  try {
    localStorage.setItem(LOCAL_OVERRIDES_KEY, JSON.stringify(overrides));
  } catch {
    // Ignore storage quota or private-mode errors.
  }
}

function applyLocalOverrides(source) {
  if (!isStaticSite || !source) return source;
  const localOverrides = readLocalOverrides();
  const applyRow = (row, dateKey) => {
    const patch = row && dateKey ? localOverrides[dateKey] : null;
    if (!patch || !Object.keys(patch).length) return row;
    const values = {...row.values, ...patch};
    const provenance = {...row.provenance};
    for (const key of Object.keys(patch)) {
      provenance[key] = {
        cadence: 'manual',
        source: '浏览器本地手动校准',
        as_of: dateKey,
        note: '仅保存在当前浏览器 localStorage，不影响公开站点其他访客。',
      };
    }
    return {
      ...row,
      values,
      provenance,
      has_override: true,
      stress_score: computeStressIndex(values),
      regime: detectRegime(values),
    };
  };
  return {
    ...source,
    live: applyRow(source.live, source.live?.trading_date),
    history: (source.history || []).map(row => applyRow(row, row.date)),
    overrides: {...(source.overrides || {}), ...localOverrides},
  };
}

async function request(path, options = {}) {
  if (pending) return;
  const manual = options.method === 'POST' || Boolean(options.manual);
  pending = true;
  if (manual) {
    $('refresh').disabled = true;
    $('btn-save').disabled = true;
    $('clear-override').disabled = true;
  }
  try {
    const target = isStaticSite
      ? `${staticDataUrl}${staticDataUrl.includes('?') ? '&' : '?'}t=${Date.now()}`
      : path;
    const fetchOptions = isStaticSite ? {cache: 'no-store'} : {cache: 'no-store', ...options};
    const response = await fetch(target, fetchOptions);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
    if (path === '/api/override') {
      draft = {};
      activeScenarioKey = null;
    }
    rawDashboard = body;
    dashboard = applyLocalOverrides(body);
    if (selectedDate && !dashboard.history.some(row => row.date === selectedDate)) {
      selectedDate = null;
      draft = {};
      activeScenarioKey = null;
      manualChecklistState = {};
    }
    requestError = '';
    if (path === '/api/override') showToast('手动校准已更新');
    else if (manual) showToast(isStaticSite ? '已同步最新云端快照' : '数据已刷新');
  } catch (error) {
    requestError = `连接或刷新失败：${error.message}`;
    if (manual) showToast(requestError);
  } finally {
    pending = false;
    $('refresh').disabled = false;
    render();
  }
}

function saveOverride(clear) {
  const date = dateInView();
  if (!date) return;
  if (isStaticSite) {
    const overrides = readLocalOverrides();
    if (clear) delete overrides[date];
    else overrides[date] = {...(overrides[date] || {}), ...draft};
    writeLocalOverrides(overrides);
    draft = {};
    activeScenarioKey = null;
    dashboard = applyLocalOverrides(rawDashboard || dashboard);
    showToast(clear ? '已清除本地手动校准' : '已保存为当前浏览器本地校准');
    render();
    return;
  }
  request('/api/override', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(clear ? {date, clear: true} : {date, values: {...draft}})});
}

function moveDate(offset) {
  const rows = dashboard.history;
  const index = selectedDate ? rows.findIndex(row => row.date === selectedDate) : rows.length;
  const next = index + offset;
  if (next >= 0 && next <= rows.length) setView(rows[next]?.date || null);
}

function openProvenance(key) {
  renderProvenance();
  $('provenance-dialog').showModal();
  if (key) $(`prov-${key}`).scrollIntoView({block: 'nearest'});
  else $('provenance-list').scrollTop = 0;
}

document.addEventListener('DOMContentLoaded', () => {
  if (typeof Chart !== 'undefined') Chart.defaults.font.family = 'Inter, "Noto Sans SC", system-ui, sans-serif';
  buildIndicatorPanels(editIndicator);
  buildChecklists();
  initCharts();
  $('scenario-buttons').addEventListener('click', event => {
    const key = event.target.closest('[data-scenario]')?.dataset.scenario;
    if (key) applyScenario(key);
  });
  $('btn-reset').addEventListener('click', () => setView(selectedDate));
  $('btn-save').addEventListener('click', () => saveOverride(false));
  $('clear-override').addEventListener('click', () => saveOverride(true));
  $('go-live').addEventListener('click', () => setView(null));
  $('replay-date').addEventListener('change', event => setView(event.target.value || null));
  $('replay-range').addEventListener('input', event => setView(dashboard.history[event.target.valueAsNumber]?.date || null));
  $('previous-date').addEventListener('click', () => moveDate(-1));
  $('next-date').addEventListener('click', () => moveDate(1));
  $('refresh').addEventListener('click', () => request('/api/refresh?include_chain=1', isStaticSite ? {manual: true} : {method: 'POST'}));
  $('open-provenance').addEventListener('click', () => openProvenance());
  $('indicators-grid').addEventListener('click', event => {
    const key = event.target.closest('[data-source-key]')?.dataset.sourceKey;
    if (key) openProvenance(key);
  });
  const tabs = Array.from($('history-tabs').querySelectorAll('[role="tab"]'));
  function selectTab(tab) {
    trend = tab.dataset.trend;
    for (const button of tabs) {
      button.setAttribute('aria-selected', String(button === tab));
      button.tabIndex = button === tab ? 0 : -1;
    }
    $('trend-panel').setAttribute('aria-labelledby', tab.id);
    renderTrend();
  }
  $('history-tabs').addEventListener('click', event => {
    const tab = event.target.closest('[role="tab"]');
    if (tab) selectTab(tab);
  });
  $('history-tabs').addEventListener('keydown', event => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(event.key)) return;
    const index = tabs.indexOf(event.target);
    if (index < 0) return;
    event.preventDefault();
    const next = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs.at(-1) :
      tabs[(tabs.length + index + (event.key === 'ArrowRight' ? 1 : -1)) % tabs.length];
    selectTab(next);
    next.focus();
  });
  const auto = $('auto-refresh');
  let refreshTimer;
  function poll() {
    clearTimeout(refreshTimer);
    if (!auto.checked) return;
    refreshTimer = setTimeout(async () => {
      await request('/api/dashboard');
      poll();
    }, dashboard.history.length ? 60000 : 3500);
  }
  auto.addEventListener('change', poll);
  render();
  request('/api/dashboard').then(poll);
});
