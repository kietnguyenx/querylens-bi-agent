// src/ui/js/app.js — Main UI Orchestrator for QueryLens

import {
  fetchDashboard,
  streamQuery,
  executeManualSql,
  downloadExcel,
  uploadDatasetFile,
} from './api.js';
import {
  state,
  getWorkspaceShareUrl,
  hydrateRemoteHistory,
  saveSessionToHistory,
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
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'drawer-item';
    const title = document.createElement('div');
    title.style.cssText = 'font-size:13px; font-weight:700; margin-bottom:4px;';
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
      applyQueryResponse(item.query, item.response);
      toggleDrawer(false);
      setMode('workbench');
    });
    list.appendChild(btn);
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

    // Dynamic Sample Question Chips
    const chipsWrap = document.getElementById('sampleQuestionChips');
    chipsWrap.innerHTML = '';
    (data.sample_questions || []).forEach((sq) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'quick-tag';
      btn.textContent = sq.label;
      btn.addEventListener('click', () => {
        document.getElementById('cmdInput').value = sq.query;
        executeQuery(sq.query);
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

  // HITL Clarification Box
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

  // Guardrail Trace Pills
  const traceEl = document.getElementById('traceList');
  traceEl.innerHTML = '';
  const steps = res.trace_steps || [];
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

async function executeQuery(queryText, selectedMetric = null, isFollowup = false) {
  const q = (queryText || '').trim();
  if (!q || state.isRunning) return;

  if (!isFollowup && !selectedMetric) {
    state.threadContext = [];
  }

  setLoadingState(true);
  state.currentQuery = q;
  document.getElementById('wbQueryTitle').textContent = q;
  setMode('workbench');

  // Khởi tạo bảng live streaming steps ngay lập tức trên cột phải
  const traceEl = document.getElementById('traceList');
  traceEl.innerHTML = '<div class="trace-pill live">⏳ Đang kết nối LangGraph Streaming Pipeline...</div>';

  try {
    const res = await streamQuery({
      query: q,
      selectedMetric,
      model: state.model,
      dataset: state.dataset,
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
    showToast(err.message || 'Lỗi kết nối tới server FastAPI.');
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

  // Follow-up Input (Multi-Turn Context enabled)
  const followInp = document.getElementById('followupInput');
  const sendFollow = () => {
    const text = followInp.value.trim();
    if (!text) return;
    followInp.value = '';
    executeQuery(text, null, true);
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
    dzSub.textContent = 'Chuyển đổi Parquet ZSTD, đọc Schema & đăng ký DuckDB View...';
    try {
      const meta = await uploadDatasetFile(file);
      closeUploadModal();
      await loadDashboardData(meta.id);
      setMode('home');
      showToast(`Đã nạp ${meta.name}: ${meta.row_count.toLocaleString('vi-VN')} dòng • ${meta.columns.length} cột!`);
    } catch (err) {
      showToast(err.message || 'Không thể nạp file dữ liệu.');
    } finally {
      dropzone.classList.remove('uploading');
      dzTitle.textContent = 'Kéo thả file .csv hoặc .parquet vào đây';
      dzSub.textContent = 'Hoặc bấm vào khung này để chọn file từ máy (tối đa 25 MB)';
      fileInput.value = '';
    }
  }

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
