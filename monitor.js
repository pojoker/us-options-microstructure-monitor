'use strict';

// 1. 预设情景数据集
const SCENARIOS = {
  current: {
    label: '参考情景（11/19 OPEX 前）',
    values: {
      vixeqVix: 1.60,
      dspx: 37.2,
      nvda: 146.0,
      vix: 28.4,
      vvix: 122.0,
      vixVxv: 1.05,
      vix9dVix: 1.03,
      skew: 141.0,
      pcEquity: 0.72,
      pcTotal: 1.05,
      pcIndex: 1.15,
      spxGex: -100.5,
      dealerGamma: -7.3,
      dixPct: 39.8
    }
  },
  stage1: {
    label: '阶段一：离散繁荣稳态',
    values: {
      vixeqVix: 2.65,
      dspx: 44.5,
      nvda: 178.0,
      vix: 14.2,
      vvix: 84.0,
      vixVxv: 0.86,
      vix9dVix: 0.88,
      skew: 146.0,
      pcEquity: 0.52,
      pcTotal: 0.82,
      pcIndex: 1.05,
      spxGex: 85.0,
      dealerGamma: 4.8,
      dixPct: 46.5
    }
  },
  stage2: {
    label: '阶段二：偏度与个股预警',
    values: {
      vixeqVix: 2.12,
      dspx: 41.0,
      nvda: 162.0,
      vix: 18.8,
      vvix: 102.0,
      vixVxv: 0.96,
      vix9dVix: 0.98,
      skew: 166.0,
      pcEquity: 0.71,
      pcTotal: 1.01,
      pcIndex: 1.12,
      spxGex: 12.0,
      dealerGamma: 0.4,
      dixPct: 44.0
    }
  },
  stage3_ext: {
    label: '阶段三升级：宏观全面防御',
    values: {
      vixeqVix: 1.35,
      dspx: 31.5,
      nvda: 132.0,
      vix: 35.8,
      vvix: 142.0,
      vixVxv: 1.14,
      vix9dVix: 1.11,
      skew: 132.0,
      pcEquity: 0.88,
      pcTotal: 1.34,
      pcIndex: 1.42,
      spxGex: -118.0,
      dealerGamma: -9.1,
      dixPct: 38.6
    }
  },
  stage4: {
    label: '阶段四：OPEX重置/反向Vanna',
    values: {
      vixeqVix: 1.72,
      dspx: 36.0,
      nvda: 151.5,
      vix: 22.6,
      vvix: 101.0,
      vixVxv: 0.96,
      vix9dVix: 0.94,
      skew: 134.0,
      pcEquity: 0.74,
      pcTotal: 1.08,
      pcIndex: 1.22,
      spxGex: -18.0,
      dealerGamma: -1.4,
      dixPct: 45.3
    }
  }
};

// 2. 五大维度指标元数据配置
const INDICATOR_GROUPS = [
  {
    id: 'dispersion',
    title: '一、离散与相关性',
    subtitle: '衡量权重股分化与离散交易平仓压力',
    items: [
      {
        key: 'vixeqVix',
        name: 'VIXEQ / VIX 比值',
        unit: 'x',
        min: 1.0, max: 3.5, step: 0.05, decimals: 2,
        thresholdText: '红线 < 2.00（高位断崖回落）',
        evalStatus: (v) => v < 1.85 ? 'red' : (v < 2.15 ? 'amber' : 'green')
      },
      {
        key: 'dspx',
        name: 'DSPX 官方离散度指数',
        unit: '',
        min: 15, max: 60, step: 0.5, decimals: 1,
        thresholdText: '相关性飙升时高位回落',
        evalStatus: (v, s) => (v < 35 && s.vix > 25) ? 'red' : (v < 39 ? 'amber' : 'green')
      },
      {
        key: 'nvda',
        name: 'NVIDIA 股价风向标',
        unit: '$',
        min: 90, max: 220, step: 0.5, decimals: 1,
        thresholdText: '上升通道考验位 ~150',
        evalStatus: (v) => v < 148 ? 'red' : (v < 160 ? 'amber' : 'green')
      }
    ]
  },
  {
    id: 'volatility',
    title: '二、波动率与流动性挤兑',
    subtitle: '监测基准恐慌与对冲工具爆炒红灯',
    items: [
      {
        key: 'vix',
        name: '30天基准 VIX',
        unit: '',
        min: 10, max: 55, step: 0.2, decimals: 1,
        thresholdText: '红线 > 28.0（触发 Vanna）',
        evalStatus: (v) => v >= 28.0 ? 'red' : (v >= 20.0 ? 'amber' : 'green')
      },
      {
        key: 'vvix',
        name: 'VVIX（波动率的波动率）',
        unit: '',
        min: 70, max: 170, step: 1, decimals: 1,
        thresholdText: '红线 110 ~ 120（流动性挤兑）',
        evalStatus: (v) => v >= 115 ? 'red' : (v >= 100 ? 'amber' : 'green')
      }
    ]
  },
  {
    id: 'term_skew',
    title: '三、期限结构与结构性偏度',
    subtitle: '近远端倒挂斜率与尾部保护成本',
    items: [
      {
        key: 'vixVxv',
        name: 'VIX / VXV（近远端倒挂比率）',
        unit: 'x',
        min: 0.75, max: 1.35, step: 0.01, decimals: 2,
        thresholdText: '红线 > 1.00（Backwardation）',
        evalStatus: (v) => v > 1.00 ? 'red' : (v >= 0.95 ? 'amber' : 'green')
      },
      {
        key: 'vix9dVix',
        name: 'VIX9D / VIX（短端爆发斜率）',
        unit: 'x',
        min: 0.75, max: 1.35, step: 0.01, decimals: 2,
        thresholdText: '红线 > 1.00（超短端反超）',
        evalStatus: (v) => v > 1.00 ? 'red' : (v >= 0.95 ? 'amber' : 'green')
      },
      {
        key: 'skew',
        name: 'CBOE SKEW 偏度指数',
        unit: '',
        min: 115, max: 185, step: 1, decimals: 1,
        thresholdText: '警戒区 160~170；见顶回落切入去杠杆',
        evalStatus: (v, s) => {
          if (v >= 160) return 'amber';
          if (s.vix >= 25 && v < 150) return 'red';
          return 'green';
        }
      }
    ]
  },
  {
    id: 'order_flow',
    title: '四、期权流量（CBOE Put/Call）',
    subtitle: '追踪防御需求从个股向全市场扩散',
    items: [
      {
        key: 'pcEquity',
        name: '个股 P/C（灰线）',
        unit: '',
        min: 0.35, max: 1.20, step: 0.01, decimals: 2,
        thresholdText: '红线 > 0.80（2022式个股去杠杆）',
        evalStatus: (v) => v >= 0.80 ? 'red' : (v >= 0.68 ? 'amber' : 'green')
      },
      {
        key: 'pcTotal',
        name: '全市场综合 P/C（橙线）',
        unit: '',
        min: 0.60, max: 1.60, step: 0.01, decimals: 2,
        thresholdText: '红线 > 1.25（全市场扩散）',
        evalStatus: (v) => v >= 1.25 ? 'red' : (v >= 1.00 ? 'amber' : 'green')
      },
      {
        key: 'pcIndex',
        name: '指数 P/C（蓝线）',
        unit: '',
        min: 0.70, max: 1.80, step: 0.01, decimals: 2,
        thresholdText: '红线 > 1.25 站稳（宏观全面防御）',
        evalStatus: (v) => v >= 1.25 ? 'red' : (v >= 1.12 ? 'amber' : 'green')
      }
    ]
  },
  {
    id: 'dealer_flow',
    title: '五、做市商敞口（Hedging Flow）',
    subtitle: '监控 Gamma Flip 翻转与机械抛压极值',
    items: [
      {
        key: 'spxGex',
        name: 'SPX GEX 敞口',
        unit: ' $B',
        min: -130, max: 130, step: 0.5, decimals: 1,
        thresholdText: '零轴翻转（参考极值 -$97B~-$104B）',
        evalStatus: (v) => v <= -50 ? 'red' : (v < 0 ? 'amber' : 'green')
      },
      {
        key: 'dealerGamma',
        name: 'SPX Dealer Agg Gamma',
        unit: ' $B',
        min: -10.0, max: 10.0, step: 0.1, decimals: 1,
        thresholdText: '15年同口径极值 -7.5 $B（情景预设 -8.6 $B）',
        evalStatus: (v) => v <= -5.0 ? 'red' : (v < 0 ? 'amber' : 'green')
      },
      {
        key: 'dixPct',
        name: 'SqueezeMetrics DIX 暗池买盘占比',
        unit: '%',
        min: 35.0, max: 52.0, step: 0.1, decimals: 1,
        thresholdText: '44% 均衡中枢（<40.5% 买盘枯竭 / ≥45% 机构吸筹）',
        evalStatus: (v) => v < 40.5 ? 'red' : (v < 43.5 ? 'amber' : 'green')
      }
    ]
  }
];

// 3. 每日复盘 Checklist 配置
const CHECKLIST_RISK = [
  {
    id: 'risk_1',
    text: '个股 P/C 突破 0.80 且全市场 P/C 冲击 1.25',
    sub: '确认高估值/拥挤个股去杠杆向全市场扩散',
    checkAuto: (s) => s.pcEquity >= 0.80 && s.pcTotal >= 1.25
  },
  {
    id: 'risk_2',
    text: '指数 P/C 放量站稳 1.25 上方（机构全面宏观防御）',
    sub: '蓝线突破基准线，标志宏观恐慌对冲全面打满',
    checkAuto: (s) => s.pcIndex >= 1.25
  },
  {
    id: 'risk_3',
    text: 'SPX Dealer Agg Gamma 有效跌穿 -8.6B 历史底线',
    sub: '做市商流动性缓冲彻底击穿历史极值区间',
    checkAuto: (s) => s.dealerGamma <= -8.6
  },
  {
    id: 'risk_4',
    text: 'VIX > 28、VIX/VXV > 1.00 且 VVIX 拒绝跌回 110 下方',
    sub: 'Vanna 螺旋持续强化，对冲工具维持挤兑状态',
    checkAuto: (s) => s.vix > 28.0 && s.vixVxv > 1.00 && s.vvix >= 110
  }
];

const CHECKLIST_RESET = [
  {
    id: 'reset_1',
    text: '月度 OPEX 交割日落地，GEX 负值收窄且暗池 DIX 买盘回暖',
    sub: 'SPX GEX 收窄至 -30B 以上且 DIX 暗池买盘占比回升至 43.5% 上方',
    checkAuto: (s) => s.spxGex > -30 && s.dixPct >= 43.5
  },
  {
    id: 'reset_2',
    text: 'VVIX 率先跌回 110 红线下方（尾部挤兑降温）',
    sub: '对 VIX 看涨期权的非理性抢筹退潮',
    checkAuto: (s) => s.vvix < 110
  },
  {
    id: 'reset_3',
    text: 'VIX/VXV 与 VIX9D/VIX 双双回落至 1.00 以下（解除 Vanna 倒挂条件）',
    sub: '波动率期限结构由 Backwardation 恢复至 Contango',
    checkAuto: (s) => s.vixVxv < 1.00 && s.vix9dVix < 1.00
  },
  {
    id: 'reset_4',
    text: 'VIXEQ/VIX 在 1.6 附近止跌企稳，隐含相关性停止飙升',
    sub: '离散交易平仓止血（VIXEQ/VIX >= 1.70 且 VIX < 25）',
    checkAuto: (s) => s.vixeqVix >= 1.70 && s.vix < 25.0
  }
];

// 工具函数：数值限幅
function clamp(val, min, max) {
  return Math.min(Math.max(val, min), max);
}

// 4. 计算综合压力指数 (0 - 100)
function computeStressIndex(s) {
  if (STRESS_KEYS.some(key => !Number.isFinite(s[key]))) return null;
  // 波动率与挤兑 (25分)
  const vixScore = clamp(((s.vix - 14) / (36 - 14)) * 15, 0, 15);
  const vvixScore = clamp(((s.vvix - 85) / (135 - 85)) * 10, 0, 10);

  // 期限结构倒挂 (15分)
  const termScore1 = clamp(((s.vixVxv - 0.88) / (1.12 - 0.88)) * 9, 0, 9);
  const termScore2 = clamp(((s.vix9dVix - 0.88) / (1.12 - 0.88)) * 6, 0, 6);

  // 做市商负敞口与暗池买盘枯竭 (30分)
  const gexScore = clamp(((20 - s.spxGex) / 140) * 12, 0, 12);
  const dealerScore = clamp(((1 - s.dealerGamma) / 10) * 10, 0, 10);
  const deltaScore = clamp(((45.5 - s.dixPct) / (45.5 - 38.5)) * 8, 0, 8);

  // 离散平仓 (15分)
  const dispScore = clamp(((2.5 - s.vixeqVix) / (2.5 - 1.35)) * 15, 0, 15);

  // 期权流量扩散 (15分)
  const pcEqScore = clamp(((s.pcEquity - 0.50) / (0.90 - 0.50)) * 6, 0, 6);
  const pcTotScore = clamp(((s.pcTotal - 0.80) / (1.35 - 0.80)) * 5, 0, 5);
  const pcIdxScore = clamp(((s.pcIndex - 1.00) / (1.40 - 1.00)) * 4, 0, 4);

  const total = vixScore + vvixScore + termScore1 + termScore2 + gexScore + dealerScore + deltaScore + dispScore + pcEqScore + pcTotScore + pcIdxScore;
  return Math.round(clamp(total, 0, 100));
}

// 5. 自动判定当前所处四阶段
function detectRegime(s) {
  // Keep partial-input scenarios consistent with data_engine/scoring.py.
  const test = (value, predicate) => Number.isFinite(value) ? predicate(value) : null;
  const every = (...terms) => terms.includes(false) ? false : terms.includes(null) ? null : true;
  const either = (...terms) => terms.includes(true) ? true : terms.includes(null) ? null : false;
  const crisis = either(
    every(test(s.vix, x => x >= 26), either(test(s.vixVxv, x => x >= 1), test(s.vvix, x => x >= 110))),
    every(test(s.dealerGamma, x => x <= -4.5), test(s.spxGex, x => x <= -50))
  );
  if (crisis === null) return null;
  if (crisis) {
    const macroDefense = either(every(test(s.pcIndex, x => x >= 1.25), test(s.pcEquity, x => x >= .8)),
                                test(s.dealerGamma, x => x <= -8.6));
    return {
      stage: 3,
      title: macroDefense
        ? '阶段三升级：Vanna 踩踏与宏观全面防御'
        : '阶段三：负反馈翻转与 Vanna 踩踏加速期',
      color: 'red',
      macroDefense
    };
  }

  // 阶段一：正 Gamma 稳态、低波、低流量防御
  const stable = every(test(s.dealerGamma, x => x >= 1.5), test(s.spxGex, x => x >= 25),
                       test(s.vix, x => x < 18), test(s.skew, x => x < 158));
  if (stable === null) return null;
  if (stable) {
    return {
      stage: 1,
      title: '阶段一：缩圈与离散稳态期',
      color: 'green',
      macroDefense: false
    };
  }

  // 阶段四：OPEX 重置与反向 Vanna 修复（倒挂解除、VVIX 回落至 110 下方、暗池 DIX 买盘回暖至 43.5% 上方且 GEX 已从深度负值收敛）
  const recovery = every(test(s.vixVxv, x => x < 1), test(s.vvix, x => x < 110),
                         test(s.skew, x => x < 155), test(s.dixPct, x => x >= 43.5),
                         test(s.spxGex, x => x < 25), test(s.vixeqVix, x => x < 2));
  if (recovery === null) return null;
  if (recovery) {
    return {
      stage: 4,
      title: '阶段四：极端出清与反向 Vanna 修复期',
      color: 'blue',
      macroDefense: false
    };
  }

  // 阶段二：偏度飙升预警 / 个股 P/C 率先抬头 / 临近 Gamma Flip
  return {
    stage: 2,
    title: '阶段二：拥挤见顶与先遣撤退期',
    color: 'amber',
    macroDefense: false
  };
}

function buildIndicatorPanels(onEdit) {
  const container = document.getElementById('indicators-grid');
  container.innerHTML = '';

  INDICATOR_GROUPS.forEach((group) => {
    const card = document.createElement('div');
    card.className = 'bg-white border border-slate-200 rounded-lg p-4 flex flex-col justify-between';

    let itemsHtml = '';
    group.items.forEach((item) => {
      itemsHtml += `
        <div class="py-2.5 border-t border-slate-100 first:border-t-0 first:pt-0 last:pb-0">
          <div class="indicator-row flex items-start justify-between gap-2 mb-1.5">
            <div class="min-w-0">
              <div class="flex items-center gap-1.5">
                <span id="dot-${item.key}" class="w-2 h-2 rounded-full shrink-0 bg-slate-300"></span>
                <label for="num-${item.key}" class="text-xs font-semibold text-slate-800">${item.name}</label>
              </div>
              <div class="text-[11px] text-slate-400 mt-0.5">${item.thresholdText}</div>
            </div>
            <div class="flex items-center gap-1.5 shrink-0">
              <input
                id="num-${item.key}"
                data-key="${item.key}"
                type="number"
                step="any"
                placeholder="—"
                class="indicator-num w-16 sm:w-20 text-right text-xs font-bold tabular-nums px-2 py-1 rounded border border-slate-200 bg-slate-50 focus:bg-white focus:border-blue-800 focus:outline-none text-slate-900"
              />
              ${item.unit ? `<span class="text-[11px] font-medium text-slate-500 w-6">${item.unit.trim()}</span>` : '<span class="w-1"></span>'}
              <span id="badge-${item.key}" class="text-[10px] font-semibold px-1.5 py-0.5 rounded border whitespace-nowrap w-14 text-center">--</span>
            </div>
          </div>
          <div class="indicator-source">
            <button type="button" id="source-${item.key}" data-source-key="${item.key}" class="source-chip">—</button>
            <time id="time-${item.key}"></time>
          </div>
          <input
            aria-label="${item.name}"
            id="range-${item.key}"
            data-key="${item.key}"
            type="range"
            min="${item.min}"
            max="${item.max}"
            step="${item.step}"
            class="indicator-range inst-slider"
          />
        </div>
      `;
    });

    card.innerHTML = `
      <div>
        <div class="mb-3">
          <h3 class="text-xs font-bold text-slate-900 tracking-wide">${group.title}</h3>
          <p class="text-[11px] text-slate-400 mt-0.5">${group.subtitle}</p>
        </div>
        <div>${itemsHtml}</div>
      </div>
    `;
    container.appendChild(card);
  });

  container.querySelectorAll('.indicator-range').forEach(el => {
    el.addEventListener('input', () => onEdit(el.dataset.key, el.valueAsNumber));
  });
  container.querySelectorAll('.indicator-num').forEach(el => {
    el.addEventListener('change', () => onEdit(el.dataset.key, el.valueAsNumber));
  });
}

// 7. 初始化 Checklist DOM
function buildChecklists() {
  const renderList = (containerId, list) => {
    const box = document.getElementById(containerId);
    box.innerHTML = '';
    list.forEach((item) => {
      const row = document.createElement('label');
      row.id = `row-${item.id}`;
      row.className = 'flex items-start gap-2.5 p-2.5 rounded-md border bg-white border-slate-200 cursor-pointer transition-colors hover:bg-slate-50';
      row.innerHTML = `
        <input type="checkbox" id="chk-${item.id}" data-id="${item.id}" class="mt-0.5 h-4 w-4 rounded border-slate-300 text-blue-900 focus:ring-blue-800 cursor-pointer" />
        <div class="flex-1 min-w-0">
          <div class="flex flex-wrap items-center justify-between gap-1.5">
            <span class="text-xs font-semibold text-slate-800 leading-snug">${item.text}</span>
            <span id="auto-${item.id}" class="text-[10px] font-semibold px-1.5 py-0.5 rounded border shrink-0">未触发</span>
          </div>
          <div class="text-[11px] text-slate-500 mt-0.5">${item.sub}</div>
        </div>
      `;
      box.appendChild(row);

      const chk = row.querySelector('input[type="checkbox"]');
      chk.addEventListener('change', (e) => {
        manualChecklistState[item.id] = e.target.checked;
      });
    });
  };

  renderList('checklist-risk', CHECKLIST_RISK);
  renderList('checklist-reset', CHECKLIST_RESET);
}

// 8. 初始化 Chart.js 图表
function initCharts() {
  try {
    // 图表 1：波动率期限结构曲线
    const ctx1 = document.getElementById('termStructureChart').getContext('2d');
    termChart = new Chart(ctx1, {
      type: 'line',
      data: {
        labels: ['VIX9D (9天超短端)', 'VIX (30天基准)', 'VXV (3个月季度端)'],
        datasets: [
          {
            label: '当前期限结构',
            data: [null, null, null],
            borderColor: '#DC2626',
            backgroundColor: 'rgba(220, 38, 38, 0.08)',
            borderWidth: 2.5,
            pointRadius: 5,
            pointHoverRadius: 6,
            pointBackgroundColor: '#FFFFFF',
            pointBorderColor: '#DC2626',
            pointBorderWidth: 2,
            fill: true,
            tension: 0.18
          },
          {
            label: 'Vanna 触发阈值 (28.0)',
            data: [28.0, 28.0, 28.0],
            borderColor: '#94A3B8',
            borderWidth: 1.5,
            borderDash: [5, 4],
            pointRadius: 0,
            fill: false
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: {
            display: true,
            position: 'bottom',
            labels: {
              boxWidth: 12,
              font: { size: 11, family: 'Inter, Noto Sans SC' },
              color: '#475569'
            }
          },
          tooltip: {
            backgroundColor: '#0F172A',
            titleFont: { size: 11 },
            bodyFont: { size: 11 },
            padding: 8
          }
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: { font: { size: 11 }, color: '#475569' }
          },
          y: {
            suggestedMin: 10,
            suggestedMax: 40,
            grid: { color: '#F1F5F9' },
            ticks: { font: { size: 11 }, color: '#64748B' }
          }
        }
      }
    });

    // 图表 2：期权流量扩散对比柱状图
    const ctx2 = document.getElementById('orderFlowChart').getContext('2d');
    flowChart = new Chart(ctx2, {
      type: 'bar',
      data: {
        labels: ['个股 P/C (灰线)', '全市场 P/C (橙线)', '指数 P/C (蓝线)'],
        datasets: [
          {
            label: '当前数值',
            data: [null, null, null],
            backgroundColor: ['#64748B', '#EA580C', '#1D4ED8'],
            borderRadius: 4,
            barPercentage: 0.65,
            categoryPercentage: 0.65
          },
          {
            label: '红线阈值',
            data: [0.80, 1.25, 1.25],
            backgroundColor: ['rgba(220,38,38,0.16)', 'rgba(220,38,38,0.16)', 'rgba(220,38,38,0.16)'],
            borderColor: ['#DC2626', '#DC2626', '#DC2626'],
            borderWidth: 1.5,
            borderDash: [3, 3],
            borderRadius: 4,
            barPercentage: 0.65,
            categoryPercentage: 0.65
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            display: true,
            position: 'bottom',
            labels: {
              boxWidth: 12,
              font: { size: 11, family: 'Inter, Noto Sans SC' },
              color: '#475569'
            }
          },
          tooltip: {
            backgroundColor: '#0F172A',
            titleFont: { size: 11 },
            bodyFont: { size: 11 },
            padding: 8
          }
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: { font: { size: 11 }, color: '#475569' }
          },
          y: {
            min: 0,
            suggestedMax: 1.6,
            grid: { color: '#F1F5F9' },
            ticks: { font: { size: 11 }, color: '#64748B' }
          }
        }
      }
    });
  } catch (err) {
    showToast('图表暂时无法载入');
  }
}
