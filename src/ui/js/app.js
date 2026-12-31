// src/ui/js/app.js — Main UI Orchestrator for QueryLens

import {
  fetchDashboard,
  streamQuery,
  executeManualSql,
  downloadExcel,
  uploadDatasetFile,
  connectExternalDatabase,
  connectGoogleSheet,
  fetchConnectorsAndUploads,
  deleteDataSource,
  fetchContextDocs,
  addContextDoc,
  uploadContextFile,
  deleteContextDoc,
  sendReportNotification,
} from './api.js';
import {
  state,
  getWorkspaceShareUrl,
  hydrateRemoteHistory,
  saveSessionToHistory,
  deleteHistoryItem,
  clearHistoryStore,
} from './store.js';
import { initDropdowns } from './dropdowns.js';
import { renderSparkline, renderEvidenceVisual, suggestChartMode } from './charts.js';

let toastTimer = null;
let dropdownCtrl = null;

function showToast(msg) {
  const t = document.getElementById('toast');
  if (!t) return;
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2800);
}

function setMode(mode) {
  state.mode = mode;
  const isWb = mode === 'workbench';
  document.getElementById('appRoot').classList.toggle('in-workbench', isWb);
  document.getElementById('navHome').classList.toggle('active', !isWb);
  document.getElementById('navWb').classList.toggle('active', isWb);

  if (isWb && state.lastResponse) {
    setTimeout(() => renderActiveChart(), 40);
  }
}

function toggleDrawer(open) {
  document.getElementById('historyDrawer').classList.toggle('open', open);
  document.getElementById('drawerBackdrop').classList.toggle('open', open);
}

function renderHistoryDrawer() {
  const list = document.getElementById('drawerList');
  const count = document.getElementById('histCount');
  count.textContent = String(state.history.length);
  list.innerHTML = '';

  if (state.history.length === 0) {
    list.innerHTML =
      '<div style="font-size:12.5px; color:var(--ink-3); padding:12px;">Chưa có phiên phân tích nào được lưu.</div>';
    return;
  }

  state.history.forEach((item) => {
    const row = document.createElement('div');
    row.className = 'drawer-item-row';

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'drawer-item';
    const title = document.createElement('div');
    title.style.cssText = 'font-size:13px; font-weight:700; margin-bottom:4px; word-break:break-word;';
    title.textContent = item.query;

    const meta = document.createElement('div');
    meta.style.cssText = 'font-size:11.5px; color:var(--ink-3);';
    const ms = item.response?.latency_ms ? `${item.response.latency_ms}ms` : 'Guard';
    meta.textContent = `${item.dataset} • ${item.timestamp} • ${ms}`;

    btn.appendChild(title);
    btn.appendChild(meta);
    btn.addEventListener('click', () => {
      state.currentQuery = item.query;
      state.lastResponse = item.response;
      state.threadContext = item.response?.safe_sql
        ? [{ query: item.query, sql: item.response.safe_sql }]
        : [];
      applyQueryResponse(item.query, item.response);
      toggleDrawer(false);
      setMode('workbench');
    });

    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'btn-del-hist-item';
    delBtn.title = 'Xóa mục lịch sử này';
    delBtn.setAttribute('aria-label', 'Xóa mục lịch sử này');
    delBtn.textContent = '✕';
    delBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      deleteHistoryItem(item.id);
      renderHistoryDrawer();
      showToast('Đã xóa 1 mục khỏi lịch sử.');
    });

    row.appendChild(btn);
    row.appendChild(delBtn);
    list.appendChild(row);
  });
}

async function loadDashboardData(datasetId = state.dataset) {
  try {
    const data = await fetchDashboard(datasetId);
    state.dataset = data.dataset;

    // Hydrate Dataset Dropdown
    dropdownCtrl?.renderDatasetOptions(data.available_datasets || [], data.dataset);

    // Dynamic Hero Headline & Placeholder
    const heroEl = document.getElementById('heroHeadline');
    heroEl.innerHTML = '';
    const line1 = document.createTextNode(data.hero.line1);
    const br = document.createElement('br');
    const prefix = document.createTextNode('Nhận ');
    const span = document.createElement('span');
    span.textContent = data.hero.highlight;
    const line2 = document.createTextNode(' ' + data.hero.line2);
    heroEl.append(line1, br, prefix, span, line2);

    document.getElementById('cmdInput').placeholder = data.hero.placeholder || '';

    // Dynamic Sample Question Chips (Mỗi lần bấm xoay sang biến thể gợi ý tiếp theo; nhấn đúp để chạy ngay)
    const chipsWrap = document.getElementById('sampleQuestionChips');
    chipsWrap.innerHTML = '';
    (data.sample_questions || []).forEach((sq) => {
      const variants =
        Array.isArray(sq.variants) && sq.variants.length > 0 ? sq.variants : [sq.query];
      let varIdx = 0;

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'quick-tag';
      btn.title =
        variants.length > 1
          ? `Bấm để đổi lần lượt ${variants.length} câu gợi ý`
          : 'Bấm để điền vào ô nhập';
      btn.textContent = sq.label;

      btn.addEventListener('click', () => {
        const picked = variants[varIdx % variants.length];
        const displayIdx = (varIdx % variants.length) + 1;
        varIdx = (varIdx + 1) % variants.length;

        const input = document.getElementById('cmdInput');
        input.value = picked;
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);

        if (variants.length > 1) {
          showToast(`Gợi ý ${displayIdx}/${variants.length} — bấm lại nút này để xem câu khác hoặc Enter để chạy.`);
        } else {
          showToast('Đã điền câu hỏi gợi ý — bạn có thể chỉnh sửa hoặc bấm Chạy phân tích (Enter).');
        }
      });
      chipsWrap.appendChild(btn);
    });

    // Dynamic Bento KPIs
    const { main, sec1, sec2 } = data.kpis;
    document.getElementById('bentoMainLabel').textContent = main.label;
    document.getElementById('bentoMainVal').textContent = main.value;
    const mainDelta = document.getElementById('bentoMainDelta');
    mainDelta.textContent = main.delta;
    mainDelta.className = `delta-pill ${main.delta_positive ? 'dp-up' : 'dp-down'}`;
    renderSparkline(document.getElementById('sparkSvg'), main.trend, main.delta_positive);

    document.getElementById('bentoSec1Label').textContent = sec1.label;
    document.getElementById('bentoSec1Val').textContent = sec1.value;
    const s1Delta = document.getElementById('bentoSec1Delta');
    s1Delta.textContent = sec1.delta;
    s1Delta.className = `delta-pill ${sec1.delta_positive ? 'dp-up' : 'dp-down'}`;
    const s1Bar = document.getElementById('bentoSec1Bar');
    s1Bar.style.width = `${sec1.bar_pct}%`;
    s1Bar.style.background = sec1.bar_color === 'vermilion' ? 'var(--vermilion)' : 'var(--pine)';

    document.getElementById('bentoSec2Label').textContent = sec2.label;
    document.getElementById('bentoSec2Val').textContent = sec2.value;
    const s2Delta = document.getElementById('bentoSec2Delta');
    s2Delta.textContent = sec2.delta;
    s2Delta.className = `delta-pill ${sec2.delta_positive ? 'dp-up' : 'dp-down'}`;
    const s2Bar = document.getElementById('bentoSec2Bar');
    s2Bar.style.width = `${sec2.bar_pct}%`;
    s2Bar.style.background = sec2.bar_color === 'vermilion' ? 'var(--vermilion)' : 'var(--pine)';

    const msText = data.latency_ms ? `${data.latency_ms}ms` : 'READY';
    document.getElementById('bentoGateLatency').textContent = msText;
    document.getElementById('guardLatencyBadge').textContent = `Guard 3/3 • ${msText}`;
  } catch (err) {
    showToast(err.message || 'Không thể tải cấu hình dashboard.');
  }
}

function setLoadingState(loading) {
  state.isRunning = loading;
  const btn = document.getElementById('btnRunQuery');
  const btnFollow = document.getElementById('btnSendFollowup');
  if (btn) {
    btn.disabled = loading;
    btn.innerHTML = loading
      ? '<span class="spinner"></span><span>Đang phân tích...</span>'
      : '<span>Chạy phân tích</span><span class="mono" style="font-size:11px; opacity:0.85;">↵</span>';
  }
  if (btnFollow) {
    btnFollow.disabled = loading;
    btnFollow.textContent = loading ? '...' : 'Gửi';
  }
}

function renderActiveChart() {
  const res = state.lastResponse;
  renderEvidenceVisual({
    chartContainer: document.getElementById('plotlyChart'),
    tableWrap: document.getElementById('evTableWrap'),
    tableEl: document.getElementById('evTable'),
    rows: res?.query_result || [],
    mode: state.chartMode,
    chartConfig: res?.chart_config || {},
    playbooks: res?.python_playbooks || {},
  });
}

function setActiveChartTab(mode) {
  state.chartMode = mode;
  document.querySelectorAll('#chartModeTabs .seg-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.chart === mode);
  });
  renderActiveChart();
}

function applyQueryResponse(query, res) {
  document.getElementById('wbQueryTitle').textContent = query;

  // Guardrail badge
  const guardBadge = document.getElementById('wbGuardBadge');
  if (res.is_blocked || res.last_error) {
    guardBadge.className = 'guard-blocked';
    guardBadge.textContent = res.is_blocked ? '🛡️ Đã chặn bởi Guardrail' : '⚠️ Đã chặn / Lỗi thực thi';
  } else if (res.needs_clarification) {
    guardBadge.className = 'guard-ok';
    guardBadge.textContent = '⚡ Chờ xác nhận HITL';
  } else if (res.cache_hit) {
    guardBadge.className = 'guard-ok';
    guardBadge.textContent = `⚡ Cache Hit • ${res.latency_ms}ms`;
  } else {
    guardBadge.className = 'guard-ok';
    guardBadge.textContent = `✓ 3/3 Guardrails • ${res.latency_ms}ms`;
  }

  // Alert box (blocked or runtime error)
  const alertEl = document.getElementById('wbAlertCard');
  if (res.is_blocked || res.last_error) {
    alertEl.textContent = res.is_blocked ? res.block_reason : res.last_error;
    alertEl.classList.add('show');
  } else {
    alertEl.classList.remove('show');
  }

  // HITL Clarification Box (Metric Ambiguity hoặc Soft Cost-Gate Approval)
  const hitlBox = document.getElementById('hitlBox');
  const hitlButtons = document.getElementById('hitlButtons');
  if (res.needs_clarification && res.clarification_options?.length) {
    document.getElementById('hitlQuestion').textContent = res.clarification_question || '';
    hitlButtons.innerHTML = '';
    res.clarification_options.forEach((opt) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'hitl-btn';
      btn.textContent = opt.display_name || opt.key;
      btn.addEventListener('click', () => executeQuery(query, opt.key));
      hitlButtons.appendChild(btn);
    });
    hitlBox.classList.add('show');
  } else if (res.needs_cost_approval) {
    document.getElementById('hitlQuestion').textContent =
      res.cost_approval_message || 'Truy vấn quét dữ liệu lớn — xác nhận để tiếp tục chạy?';
    hitlButtons.innerHTML = '';
    const approveBtn = document.createElement('button');
    approveBtn.type = 'button';
    approveBtn.className = 'hitl-btn';
    approveBtn.textContent = 'Xác nhận chạy truy vấn này';
    approveBtn.addEventListener('click', () => executeQuery(query, null, false, true));
    hitlButtons.appendChild(approveBtn);
    hitlBox.classList.add('show');
  } else {
    hitlBox.classList.remove('show');
  }

  // SQL Audit Card (Editable Textarea)
  const sqlEl = document.getElementById('sqlCodeBlock');
  sqlEl.value = res.safe_sql || res.generated_sql || '-- Không sinh SQL do câu hỏi bị chặn hoặc đang chờ HITL.';
  const sqlStatus = document.getElementById('sqlStatusBadge');
  sqlStatus.textContent =
    res.retry_count > 0 ? `Self-Healed (${res.retry_count}x)` : res.safe_sql ? 'AST + EXPLAIN Verified' : 'No Execution';

  // Chart Meta & Auto Mode
  const rowCount = res.query_result?.length || 0;
  const tables = res.referenced_tables?.length ? res.referenced_tables.join(', ') : 'DuckDB';
  document.getElementById('chartCardMeta').textContent = `Nguồn: ${tables} • ${rowCount} dòng • ${res.latency_ms || 0}ms`;
  const suggested = suggestChartMode(res.query_result || [], res.chart_config || {});
  setActiveChartTab(suggested);

  // Analyst Narrative Callouts
  const narBody = document.getElementById('narrativeBody');
  narBody.innerHTML = '';
  const items = [
    {
      cls: res.is_blocked || res.last_error ? 'di-red' : 'di-pine',
      num: '01 / TÓM TẮT PHÂN TÍCH',
      head: res.is_blocked
        ? 'Truy vấn bị từ chối để bảo vệ dữ liệu'
        : res.needs_clarification
        ? 'Cần xác nhận công thức KPI trước khi chạy'
        : `Hoàn tất truy vấn trong ${res.latency_ms || 0} ms`,
      body:
        res.insight_summary ||
        (res.is_blocked
          ? res.block_reason
          : res.last_error
          ? res.last_error
          : `Đã trích xuất ${rowCount} dòng kết quả chuẩn xác từ tầng dữ liệu ${tables}.`),
    },
    {
      cls: 'di-ochre',
      num: '02 / NGUỒN DỮ LIỆU & CHI PHÍ',
      head: `Bảng tham chiếu: ${tables}`,
      body: `Ước lượng EXPLAIN Cost-Gate: ~${(res.estimated_rows || 0).toLocaleString('vi-VN')} dòng • Số lần tự sửa SQL (Self-Healing): ${res.retry_count || 0}.`,
    },
  ];

  items.forEach((it) => {
    const div = document.createElement('div');
    div.className = `driver-item ${it.cls}`;
    div.innerHTML = `
      <span class="di-num"></span>
      <div class="di-head"></div>
      <div class="di-body"></div>
    `;
    div.querySelector('.di-num').textContent = it.num;
    div.querySelector('.di-head').textContent = it.head;
    div.querySelector('.di-body').textContent = it.body;
    narBody.appendChild(div);
  });

  // Unified Conclusion, Python Playbooks & Marketing Strategy Section
  renderStrategyBrief(res, res.strategy_brief, res.python_playbooks || {});

  // Guardrail Trace Pills (tự động cập nhật dòng tóm tắt & thu gọn gọn gàng sau khi chạy xong)
  const traceEl = document.getElementById('traceList');
  const traceSummaryMeta = document.getElementById('traceSummaryMeta');
  const traceDetails = document.getElementById('traceDetails');
  traceEl.innerHTML = '';
  const steps = res.trace_steps || [];
  if (traceSummaryMeta) {
    const costStr =
      res.telemetry?.estimated_cost_usd != null ? ` • $${res.telemetry.estimated_cost_usd.toFixed(5)}` : '';
    const statusLabel = res.is_blocked ? 'Đã chặn bởi Guardrail' : `${res.latency_ms || 0} ms`;
    traceSummaryMeta.textContent = `${steps.length} bước kiểm định • ${statusLabel}${costStr} — Bấm để xem chi tiết`;
  }
  if (traceDetails && !res.is_blocked && !res.last_error) {
    traceDetails.open = false;
  }
  if (steps.length === 0) {
    traceEl.innerHTML = '<div class="trace-pill">Không có nhật ký thực thi.</div>';
  } else {
    steps.forEach((s) => {
      const p = document.createElement('div');
      p.className = 'trace-pill';
      p.textContent = s;
      traceEl.appendChild(p);
    });
  }
}

function renderStrategyBrief(res, brief, playbooks) {
  const headlineEl = document.getElementById('strategyHeadline');
  const actionsWrap = document.getElementById('strategyActions');
  const section = document.getElementById('strategySection');
  const pbWrap = document.getElementById('playbookBadges');
  const findingsEl = document.getElementById('strategyFindings');
  const listEl = document.getElementById('strategyList');
  if (!section || !headlineEl) return;

  if (res.is_blocked) {
    headlineEl.textContent = 'Truy vấn bị từ chối bởi hệ thống Guardrails';
  } else if (res.needs_clarification) {
    headlineEl.textContent = 'Cần chọn định nghĩa KPI trước khi tổng hợp kết luận';
  } else if (brief?.executive_headline) {
    headlineEl.textContent = brief.executive_headline;
  } else {
    headlineEl.textContent = res.insight_summary || 'Kết quả phân tích dữ liệu';
  }

  const hasStrategy = Boolean(brief && (brief.key_findings?.length || brief.marketing_strategies?.length));
  if (actionsWrap) {
    actionsWrap.style.display = hasStrategy || res.query_result?.length ? 'flex' : 'none';
  }

  pbWrap.innerHTML = '';
  if (playbooks?.pareto) {
    const b = document.createElement('span');
    b.className = 'pb-badge';
    b.textContent = `Pareto: Top ${playbooks.pareto.top_20_pct_count} nhóm = ${playbooks.pareto.top_20_pct_share}%`;
    pbWrap.appendChild(b);
  }
  if (playbooks?.anomalies?.anomalies_found) {
    const b = document.createElement('span');
    b.className = 'pb-badge';
    b.textContent = `Z-Score: ${playbooks.anomalies.anomalies_found} điểm bất thường`;
    pbWrap.appendChild(b);
  }
  if (playbooks?.forecast) {
    const f = playbooks.forecast;
    const sign = f.growth_per_period_pct > 0 ? '+' : '';
    const b = document.createElement('span');
    b.className = 'pb-badge';
    b.textContent = `Dự báo: ${sign}${f.growth_per_period_pct}%/kỳ (R²=${f.r2})`;
    pbWrap.appendChild(b);
  }
  if (playbooks?.rfm) {
    const b = document.createElement('span');
    b.className = 'pb-badge';
    b.textContent = `RFM: ${playbooks.rfm.total_customers.toLocaleString('vi-VN')} khách`;
    pbWrap.appendChild(b);
  }
  if (playbooks?.what_if?.scenarios?.length) {
    const sc = playbooks.what_if.scenarios[0];
    const sign = sc.delta_pct > 0 ? '+' : '';
    const b = document.createElement('span');
    b.className = 'pb-badge';
    b.textContent = `What-If: ${sign}${sc.delta_pct}% tác động`;
    pbWrap.appendChild(b);
  }

  if (!hasStrategy) {
    section.classList.remove('show');
    return;
  }
  section.classList.add('show');

  findingsEl.innerHTML = '';
  const findings = brief?.key_findings || [];
  if (findings.length) {
    findingsEl.style.display = 'flex';
    findings.forEach((f) => {
      const div = document.createElement('div');
      div.textContent = `• ${f}`;
      findingsEl.appendChild(div);
    });
  } else {
    findingsEl.style.display = 'none';
  }

  // What-If Scenario Simulator Cards
  const whatIfEl = document.getElementById('whatIfGrid');
  if (whatIfEl) {
    whatIfEl.innerHTML = '';
    const scenarios = playbooks?.what_if?.scenarios || [];
    if (scenarios.length) {
      whatIfEl.style.display = 'grid';
      scenarios.forEach((sc) => {
        const card = document.createElement('div');
        card.className = 'whatif-card';
        const sign = sc.delta_pct > 0 ? '+' : '';
        card.innerHTML = '<div class="whatif-name"></div><div class="whatif-delta"></div><div class="whatif-sub"></div>';
        card.querySelector('.whatif-name').textContent = sc.name;
        card.querySelector('.whatif-delta').textContent = `${sign}${Number(sc.delta_value).toLocaleString('vi-VN')} (${sign}${sc.delta_pct}%)`;
        card.querySelector('.whatif-sub').textContent = sc.assumption;
        whatIfEl.appendChild(card);
      });
    } else {
      whatIfEl.style.display = 'none';
    }
  }

  // Market Context Web Grounding Citations
  const mktEl = document.getElementById('marketGroundingBox');
  if (mktEl) {
    mktEl.innerHTML = '';
    const mkt = brief?.market_context;
    if (mkt && (mkt.summary || mkt.sources?.length)) {
      mktEl.style.display = 'flex';
      const hdr = document.createElement('div');
      hdr.className = 'market-grounding-hdr';
      hdr.textContent = mkt.sources?.length
        ? 'BỐI CẢNH THỊ TRƯỜNG (WEB SEARCH GROUNDING)'
        : 'BỐI CẢNH THỊ TRƯỜNG & MÙA VỤ (MACRO CONTEXT)';
      mktEl.appendChild(hdr);
      if (mkt.summary) {
        const body = document.createElement('div');
        body.className = 'market-grounding-body';
        body.textContent = mkt.summary;
        mktEl.appendChild(body);
      }
      if (mkt.sources?.length) {
        const links = document.createElement('div');
        links.className = 'market-sources';
        mkt.sources.forEach((s) => {
          const a = document.createElement('a');
          a.href = s.uri;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.className = 'market-source-pill';
          a.textContent = s.title || s.uri;
          links.appendChild(a);
        });
        mktEl.appendChild(links);
      }
    } else {
      mktEl.style.display = 'none';
    }
  }

  listEl.innerHTML = '';
  (brief?.marketing_strategies || []).forEach((st) => {
    const item = document.createElement('div');
    item.className = 'strat-item';
    const isMed = (st.priority || '').toLowerCase() === 'medium';
    item.innerHTML = `
      <div class="strat-top">
        <span class="strat-title"></span>
        <span class="strat-prio ${isMed ? 'medium' : ''}"></span>
      </div>
      <div class="strat-meta"></div>
      <div class="strat-action"></div>
      <div class="strat-impact"></div>
    `;
    item.querySelector('.strat-title').textContent = st.title || '';
    item.querySelector('.strat-prio').textContent = st.priority || 'High';
    item.querySelector('.strat-meta').textContent = `Mục tiêu: ${st.target_segment || '—'} • Kênh: ${st.channel || '—'}`;
    item.querySelector('.strat-action').textContent = st.action || '';
    item.querySelector('.strat-impact').textContent = `Tác động kỳ vọng: ${st.expected_impact || ''}`;
    listEl.appendChild(item);
  });
}

function exportExecutiveMemo() {
  const res = state.lastResponse;
  if (!res) {
    showToast('Chưa có báo cáo để xuất Executive Memo.');
    return;
  }
  const brief = res.strategy_brief;
  const lines = [
    `# QueryLens Executive & Marketing Memo`,
    `- **Câu hỏi:** ${state.currentQuery}`,
    `- **Nguồn dữ liệu:** ${state.dataset}`,
    `- **Thời gian thực thi DuckDB:** ${res.latency_ms || 0} ms`,
    ``,
    `## 1. Kết luận quản trị`,
    brief?.executive_headline || res.insight_summary || '—',
    ``,
  ];
  if (brief?.key_findings?.length) {
    lines.push('## 2. Phát hiện định lượng (Grounded in SQL & Python)');
    brief.key_findings.forEach((f) => lines.push(`- ${f}`));
    lines.push('');
  }
  if (brief?.marketing_strategies?.length) {
    lines.push('## 3. Phương án Chiến lược Marketing & Hành động');
    brief.marketing_strategies.forEach((s, i) => {
      lines.push(`### ${i + 1}. ${s.title} [${s.priority}]`);
      lines.push(`- **Nhóm mục tiêu:** ${s.target_segment}`);
      lines.push(`- **Kênh triển khai:** ${s.channel}`);
      lines.push(`- **Hành động:** ${s.action}`);
      lines.push(`- **Tác động kỳ vọng:** ${s.expected_impact}`);
      lines.push('');
    });
  }
  lines.push('## 4. SQL Audit Lineage', '```sql', res.safe_sql || res.generated_sql || '', '```');

  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'QueryLens_Executive_Memo.md';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  showToast('Đã xuất QueryLens_Executive_Memo.md!');
}

async function executeQuery(queryText, selectedMetric = null, isFollowup = false, costApproved = false) {
  const q = (queryText || '').trim();
  if (!q || state.isRunning) return;

  if (!isFollowup && !selectedMetric && !costApproved) {
    state.threadContext = [];
  }

  setLoadingState(true);
  state.currentQuery = q;
  document.getElementById('wbQueryTitle').textContent = q;
  setMode('workbench');

  // Khởi tạo bảng live streaming steps ngay lập tức trên cột phải (tự mở khi đang chạy)
  const traceEl = document.getElementById('traceList');
  const traceDetails = document.getElementById('traceDetails');
  const traceSummaryMeta = document.getElementById('traceSummaryMeta');
  if (traceDetails) traceDetails.open = true;
  if (traceSummaryMeta) traceSummaryMeta.textContent = 'Đang chạy đường ống kiểm định & phân tích...';
  traceEl.innerHTML = '<div class="trace-pill live">⏳ Đang kết nối LangGraph Streaming Pipeline...</div>';

  try {
    const res = await streamQuery({
      query: q,
      selectedMetric,
      model: state.model,
      dataset: state.dataset,
      workspaceId: state.workspaceId,
      costApproved,
      enableMarketSearch: state.marketSearchEnabled,
      conversationHistory: isFollowup ? state.threadContext.slice(-3) : [],
      onStep: (stepData) => {
        if (traceEl.firstChild?.textContent?.includes('Đang kết nối')) {
          traceEl.innerHTML = '';
        }
        const p = document.createElement('div');
        p.className = 'trace-pill live';
        p.textContent = stepData.message || stepData.node;
        traceEl.appendChild(p);
      },
    });
    state.lastResponse = res;
    if (!res.is_blocked && !res.needs_clarification && !res.last_error && res.safe_sql) {
      state.threadContext.push({ query: q, sql: res.safe_sql });
      state.threadContext = state.threadContext.slice(-3);
    }
    applyQueryResponse(q, res);
    saveSessionToHistory(q, res, state.dataset);
    renderHistoryDrawer();
  } catch (err) {
    showToast(err.message || 'Không thể kết nối tới máy chủ. Vui lòng thử lại sau.');
  } finally {
    setLoadingState(false);
  }
}

async function runManualSqlEdit() {
  const sqlEl = document.getElementById('sqlCodeBlock');
  const sql = (sqlEl?.value || '').trim();
  if (!sql || sql.startsWith('--') || state.isRunning) {
    showToast('Vui lòng nhập câu lệnh SELECT hợp lệ trước khi chạy.');
    return;
  }
  setLoadingState(true);
  try {
    const res = await executeManualSql({ sql, dataset: state.dataset });
    state.lastResponse = res;
    applyQueryResponse(state.currentQuery || 'Manual SQL Execution', res);
    if (!res.is_blocked && !res.last_error) {
      showToast(`Đã chạy lại SQL an toàn: ${res.query_result.length} dòng trong ${res.latency_ms} ms!`);
    }
  } catch (err) {
    showToast(err.message || 'Lỗi khi chạy lại SQL.');
  } finally {
    setLoadingState(false);
  }
}

function bindEvents() {
  document.getElementById('brandHome').addEventListener('click', () => setMode('home'));
  document.getElementById('navHome').addEventListener('click', () => setMode('home'));
  document.getElementById('navWb').addEventListener('click', () => setMode('workbench'));
  document.getElementById('navHistory').addEventListener('click', () => toggleDrawer(true));
  document.getElementById('btnBackHome').addEventListener('click', () => setMode('home'));

  document.getElementById('btnCloseDrawer').addEventListener('click', () => toggleDrawer(false));
  document.getElementById('drawerBackdrop').addEventListener('click', () => toggleDrawer(false));
  document.getElementById('btnClearHistory').addEventListener('click', () => {
    clearHistoryStore();
    renderHistoryDrawer();
    showToast('Đã xóa lịch sử của phiên đồng bộ này.');
  });

  document.getElementById('btnCopySyncLink').addEventListener('click', () => {
    const link = getWorkspaceShareUrl();
    navigator.clipboard?.writeText(link);
    showToast(`Đã copy link đồng bộ (${state.workspaceId}) — mở trên điện thoại để xem tiếp!`);
  });

  document.getElementById('btnToggleQr').addEventListener('click', (e) => {
    const panel = document.getElementById('qrPanel');
    const box = document.getElementById('qrBox');
    const btn = e.currentTarget;
    const isOpen = panel.classList.toggle('show');
    btn.classList.toggle('active', isOpen);
    btn.textContent = isOpen ? 'Ẩn mã QR' : 'Hiện mã QR';

    if (isOpen && typeof window.qrcode === 'function') {
      const qr = window.qrcode(0, 'M');
      qr.addData(getWorkspaceShareUrl());
      qr.make();
      box.innerHTML = qr.createSvgTag({ scalable: true, margin: 0 });
    }
  });

  document.getElementById('guardStatusChip').addEventListener('click', () => {
    showToast('DuckDB Read-Only • 3/3 Lớp Guardrails đang hoạt động');
  });

  // Home Command Bar
  const cmdInput = document.getElementById('cmdInput');
  document.getElementById('btnRunQuery').addEventListener('click', () => executeQuery(cmdInput.value));
  cmdInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      executeQuery(cmdInput.value);
    }
  });

  // Follow-up / Fresh Query Input (tự động nối ngữ cảnh nếu đã có phiên hiện tại)
  const followInp = document.getElementById('followupInput');
  const sendFollow = () => {
    const text = followInp.value.trim();
    if (!text) return;
    followInp.value = '';
    executeQuery(text, null, Boolean(state.lastResponse));
  };
  document.getElementById('btnSendFollowup').addEventListener('click', sendFollow);
  followInp.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      sendFollow();
    }
  });

  // Interactive SQL Editor Re-run (0-token LLM)
  document.getElementById('btnRunManualSql').addEventListener('click', runManualSqlEdit);
  document.getElementById('sqlCodeBlock').addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      runManualSqlEdit();
    }
  });

  // Multi-Chart Tabs
  document.querySelectorAll('#chartModeTabs .seg-btn').forEach((btn) => {
    btn.addEventListener('click', () => setActiveChartTab(btn.dataset.chart));
  });

  // Copy SQL
  document.getElementById('btnCopySql').addEventListener('click', () => {
    const sql = (document.getElementById('sqlCodeBlock')?.value || '').trim();
    if (!sql || sql.startsWith('--')) {
      showToast('Chưa có câu lệnh SQL để sao chép.');
      return;
    }
    navigator.clipboard?.writeText(sql);
    showToast('Đã sao chép câu lệnh SQL vào clipboard!');
  });

  // Export Excel
  document.getElementById('btnExportExcel').addEventListener('click', async () => {
    if (!state.lastResponse?.query_result?.length) {
      showToast('Chưa có dữ liệu truy vấn để xuất Excel.');
      return;
    }
    try {
      await downloadExcel({
        rows: state.lastResponse.query_result,
        userQuery: state.currentQuery,
        safeSql: state.lastResponse.safe_sql || state.lastResponse.generated_sql || '',
        latencyMs: state.lastResponse.latency_ms || 0,
        traceSteps: state.lastResponse.trace_steps || [],
      });
      showToast('Đã tải xuống QueryLens_Audit_Report.xlsx!');
    } catch (err) {
      showToast(err.message || 'Lỗi khi xuất file Excel.');
    }
  });

  // Upload CSV / Parquet Modal & Drag-and-Drop
  const modalBackdrop = document.getElementById('uploadModalBackdrop');
  const dropzone = document.getElementById('uploadDropzone');
  const fileInput = document.getElementById('uploadFileInput');
  const dzTitle = document.getElementById('dzTitle');
  const dzSub = document.getElementById('dzSub');

  const closeUploadModal = () => modalBackdrop.classList.remove('open');

  document.getElementById('btnCloseUploadModal').addEventListener('click', closeUploadModal);
  modalBackdrop.addEventListener('click', (e) => {
    if (e.target === modalBackdrop) closeUploadModal();
  });

  async function handleSelectedFile(file) {
    if (!file) return;
    dropzone.classList.add('uploading');
    dzTitle.textContent = `Đang nạp ${file.name}...`;
    dzSub.textContent = 'Chuyển đổi Parquet ZSTD, khóa cột PII tại DuckDB View & chạy Value Profiling...';
    try {
      const meta = await uploadDatasetFile(file);
      closeUploadModal();
      await loadDashboardData(meta.id);
      setMode('home');
      const countLabel = meta.tables
        ? `${meta.tables.length} bảng • Auto-PII: ${Object.keys(meta.pii_columns || {}).length} cột`
        : `${(meta.columns || []).length} cột • Auto-PII: ${Object.keys(meta.pii_columns || {}).length}`;
      showToast(`Đã nạp ${meta.name}: ${(meta.row_count || 0).toLocaleString('vi-VN')} dòng • ${countLabel}!`);
    } catch (err) {
      showToast(err.message || 'Không thể nạp file dữ liệu.');
    } finally {
      dropzone.classList.remove('uploading');
      dzTitle.textContent = 'Kéo thả .CSV, Excel .XLSX (nhiều sheet) hoặc .Parquet';
      dzSub.textContent = 'Hoặc bấm chọn file từ máy (tối đa 25 MB • Tự động khóa PII tại View)';
      fileInput.value = '';
    }
  }

  async function refreshHubManagementLists() {
    const ctxList = document.getElementById('contextDocsList');
    const srcList = document.getElementById('connectedSourcesList');
    if (ctxList) {
      const docs = await fetchContextDocs().catch(() => []);
      ctxList.innerHTML = '';
      if (!docs.length) {
        ctxList.innerHTML = '<div class="hub-row-sub">Chưa có tài liệu bối cảnh KPI nào.</div>';
      } else {
        docs.forEach((d) => {
          const row = document.createElement('div');
          row.className = 'hub-row';
          row.innerHTML = '<div><div class="hub-row-title"></div><div class="hub-row-sub"></div></div><button type="button" class="btn-del-src">Xóa</button>';
          row.querySelector('.hub-row-title').textContent = d.title;
          row.querySelector('.hub-row-sub').textContent = `${(d.content || '').slice(0, 72)}...`;
          row.querySelector('.btn-del-src').addEventListener('click', async () => {
            await deleteContextDoc(d.id);
            showToast('Đã xóa tài liệu bối cảnh KPI.');
            refreshHubManagementLists();
          });
          ctxList.appendChild(row);
        });
      }
    }
    if (srcList) {
      const data = await fetchConnectorsAndUploads().catch(() => ({ connectors: [], uploads: [] }));
      const all = [...(data.connectors || []), ...(data.uploads || [])];
      srcList.innerHTML = '';
      if (!all.length) {
        srcList.innerHTML = '<div class="hub-row-sub">Chưa có nguồn dữ liệu công ty nào được nạp.</div>';
      } else {
        all.forEach((s) => {
          const row = document.createElement('div');
          row.className = 'hub-row';
          row.innerHTML = '<div><div class="hub-row-title"></div><div class="hub-row-sub"></div></div><button type="button" class="btn-del-src">Gỡ</button>';
          row.querySelector('.hub-row-title').textContent = s.name;
          row.querySelector('.hub-row-sub').textContent = s.subtitle || `${s.row_count || 0} dòng`;
          row.querySelector('.btn-del-src').addEventListener('click', async () => {
            try {
              await deleteDataSource(s.id);
              showToast(`Đã gỡ nguồn dữ liệu: ${s.name}`);
              if (state.dataset === s.id) {
                await loadDashboardData('olist');
              } else {
                await loadDashboardData(state.dataset);
              }
              refreshHubManagementLists();
            } catch (err) {
              showToast(err.message || 'Lỗi khi gỡ nguồn dữ liệu.');
            }
          });
          srcList.appendChild(row);
        });
      }
    }
  }

  async function handleNotify(channel) {
    const res = state.lastResponse;
    if (!res) {
      showToast('Chưa có kết quả phân tích để gửi.');
      return;
    }
    try {
      const out = await sendReportNotification({
        channel,
        query: state.currentQuery,
        dataset: state.dataset,
        insightSummary: res.insight_summary || '',
        strategyBrief: res.strategy_brief || null,
        pythonPlaybooks: res.python_playbooks || null,
        latencyMs: res.latency_ms || 0,
      });
      showToast(out.message || `Đã gửi báo cáo lên ${channel}!`);
    } catch (err) {
      showToast(err.message || 'Kênh thông báo này chưa được kích hoạt trên hệ thống.');
    }
  }

  document.getElementById('btnExportMemo')?.addEventListener('click', exportExecutiveMemo);
  document.getElementById('btnSendTelegram')?.addEventListener('click', () => handleNotify('telegram'));
  document.getElementById('btnSendSlack')?.addEventListener('click', () => handleNotify('slack'));

  // Hub Modal Tabs (File / Google Sheets / DB / Bối cảnh KPI & Quản lý)
  document.querySelectorAll('#hubModalTabs .seg-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.hub;
      document.querySelectorAll('#hubModalTabs .seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
      document.getElementById('hubFilePane').style.display = target === 'file' ? 'block' : 'none';
      document.getElementById('hubGsheetPane').style.display = target === 'gsheet' ? 'flex' : 'none';
      document.getElementById('hubDbPane').style.display = target === 'db' ? 'flex' : 'none';
      document.getElementById('hubContextPane').style.display = target === 'context' ? 'flex' : 'none';
      if (target === 'context') {
        refreshHubManagementLists();
      }
    });
  });

  document.getElementById('hubGsheetPane')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = document.getElementById('btnConnectGsheet');
    const name = document.getElementById('gsNameInput').value.trim();
    const sheetUrl = document.getElementById('gsUrlInput').value.trim();
    if (!name || !sheetUrl) return;
    btn.disabled = true;
    btn.textContent = 'Đang đồng bộ Google Sheet...';
    try {
      const meta = await connectGoogleSheet({ name, sheetUrl });
      closeUploadModal();
      await loadDashboardData(meta.id);
      setMode('home');
      showToast(`Đã đồng bộ ${meta.name}: ${(meta.row_count || 0).toLocaleString('vi-VN')} dòng!`);
    } catch (err) {
      showToast(err.message || 'Không thể tải Google Sheet.');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Đồng bộ Google Sheet Read-Only';
    }
  });

  document.getElementById('btnToggleMarketSearch')?.addEventListener('click', (e) => {
    state.marketSearchEnabled = !state.marketSearchEnabled;
    const btn = e.currentTarget;
    btn.classList.toggle('active', state.marketSearchEnabled);
    btn.setAttribute('aria-pressed', String(state.marketSearchEnabled));
    showToast(
      state.marketSearchEnabled
        ? 'Đã bật Web Grounding — đối chiếu bối cảnh thị trường kèm nguồn trích dẫn URL.'
        : 'Đã tắt Web Grounding — chế độ OLAP nội bộ siêu nhanh.'
    );
  });

  const ctxFileInput = document.getElementById('ctxFileInput');
  document.getElementById('btnUploadContextFile')?.addEventListener('click', () => ctxFileInput?.click());
  ctxFileInput?.addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const doc = await uploadContextFile(file);
      showToast(`Đã nạp tài liệu bối cảnh "${doc.title}" (${doc.char_count} ký tự)!`);
      refreshHubManagementLists();
    } catch (err) {
      showToast(err.message || 'Không thể đọc file tài liệu bối cảnh.');
    } finally {
      ctxFileInput.value = '';
    }
  });

  document.getElementById('contextDocForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const titleEl = document.getElementById('ctxTitleInput');
    const contentEl = document.getElementById('ctxContentInput');
    const title = titleEl.value.trim();
    const content = contentEl.value.trim();
    if (!title || !content) return;
    try {
      await addContextDoc({ title, content });
      titleEl.value = '';
      contentEl.value = '';
      showToast('Đã lưu bối cảnh KPI — AI sẽ tự đối chiếu trong mọi kết luận!');
      refreshHubManagementLists();
    } catch (err) {
      showToast(err.message || 'Không thể lưu bối cảnh.');
    }
  });

  document.getElementById('hubDbPane')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = document.getElementById('btnConnectDb');
    const name = document.getElementById('dbNameInput').value.trim();
    const dbType = document.getElementById('dbTypeSelect').value;
    const connectionUri = document.getElementById('dbUriInput').value.trim();
    if (!name || !connectionUri) return;
    btn.disabled = true;
    btn.textContent = 'Đang kết nối Read-Only & Quét Schema...';
    try {
      const meta = await connectExternalDatabase({ name, dbType, connectionUri });
      closeUploadModal();
      await loadDashboardData(meta.id);
      setMode('home');
      showToast(`Đã kết nối ${meta.name}: ${meta.tables.length} bảng • Auto-PII: ${Object.keys(meta.pii_columns || {}).length} cột!`);
    } catch (err) {
      showToast(err.message || 'Kết nối cơ sở dữ liệu thất bại.');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Kết nối Read-Only & Quét Schema';
    }
  });

  dropzone.addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', (e) => handleSelectedFile(e.target.files?.[0]));

  ['dragenter', 'dragover'].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.add('dragover');
    });
  });
  ['dragleave', 'drop'].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.remove('dragover');
    });
  });
  dropzone.addEventListener('drop', (e) => {
    const file = e.dataTransfer?.files?.[0];
    handleSelectedFile(file);
  });
}

// Bootstrap Application
document.addEventListener('DOMContentLoaded', () => {
  dropdownCtrl = initDropdowns({
    onDatasetSelect: (id, name) => {
      loadDashboardData(id);
      showToast(`Đã chuyển bộ dữ liệu: ${name}`);
    },
    onDatasetDelete: async (id, name) => {
      try {
        await deleteDataSource(id);
        showToast(`Đã gỡ nguồn dữ liệu: ${name}`);
        const nextDs = state.dataset === id ? 'olist' : state.dataset;
        await loadDashboardData(nextDs);
      } catch (err) {
        showToast(err.message || 'Không thể gỡ nguồn dữ liệu.');
      }
    },
    onModelSelect: (val, label) => {
      state.model = val;
      showToast(`Đã chọn LLM Router: ${label}`);
    },
    onOpenUpload: () => {
      document.getElementById('uploadModalBackdrop')?.classList.add('open');
    },
  });

  bindEvents();
  const wsBadge = document.getElementById('workspaceIdBadge');
  if (wsBadge) wsBadge.textContent = state.workspaceId;
  renderHistoryDrawer();
  hydrateRemoteHistory().then(() => renderHistoryDrawer());
  loadDashboardData(state.dataset);
});
