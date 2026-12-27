// src/ui/js/api.js — Clean HTTP & SSE Streaming client for QueryLens FastAPI endpoints

export async function fetchDashboard(dataset = 'olist') {
  const resp = await fetch(`/api/dashboard?dataset=${encodeURIComponent(dataset)}`);
  if (!resp.ok) {
    throw new Error(`Không thể tải dashboard (${resp.status})`);
  }
  return resp.json();
}

export async function postQuery({
  query,
  selectedMetric = null,
  model = 'gemini',
  dataset = 'olist',
  workspaceId = null,
  costApproved = false,
  enableMarketSearch = false,
  conversationHistory = [],
}) {
  const resp = await fetch('/api/query', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      query,
      selected_metric: selectedMetric,
      model,
      dataset,
      workspace_id: workspaceId,
      cost_approved: costApproved,
      enable_market_search: enableMarketSearch,
      conversation_history: conversationHistory,
    }),
  });
  if (!resp.ok) {
    throw new Error(`Lỗi truy vấn API (${resp.status})`);
  }
  return resp.json();
}

export async function streamQuery({
  query,
  selectedMetric = null,
  model = 'gemini',
  dataset = 'olist',
  workspaceId = null,
  costApproved = false,
  enableMarketSearch = false,
  conversationHistory = [],
  onStep,
}) {
  const resp = await fetch('/api/query/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      query,
      selected_metric: selectedMetric,
      model,
      dataset,
      workspace_id: workspaceId,
      cost_approved: costApproved,
      enable_market_search: enableMarketSearch,
      conversation_history: conversationHistory,
    }),
  });
  if (!resp.ok || !resp.body) {
    return postQuery({
      query,
      selectedMetric,
      model,
      dataset,
      workspaceId,
      costApproved,
      enableMarketSearch,
      conversationHistory,
    });
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let finalResult = null;

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const blocks = buffer.split('\n\n');
    buffer = blocks.pop() || '';

    for (const block of blocks) {
      let eventType = 'message';
      const dataLines = [];
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) {
          eventType = line.slice(6).trim();
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (!dataLines.length) continue;
      try {
        const parsed = JSON.parse(dataLines.join('\n'));
        if (eventType === 'step') {
          onStep?.(parsed);
        } else if (eventType === 'result') {
          finalResult = parsed;
        }
      } catch {
        // Ignore malformed SSE chunk
      }
    }
  }

  if (finalResult) return finalResult;
  throw new Error('Luồng SSE kết thúc mà không nhận được kết quả.');
}

export async function executeManualSql({ sql, dataset = 'olist' }) {
  const resp = await fetch('/api/sql/execute', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sql, dataset }),
  });
  if (!resp.ok) {
    throw new Error(`Lỗi thực thi SQL (${resp.status})`);
  }
  return resp.json();
}

export async function downloadExcel({ rows, userQuery, safeSql, latencyMs, traceSteps }) {
  const resp = await fetch('/api/export/excel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      rows,
      user_query: userQuery,
      safe_sql: safeSql,
      latency_ms: latencyMs,
      trace_steps: traceSteps,
    }),
  });
  if (!resp.ok) {
    throw new Error(`Lỗi xuất Excel (${resp.status})`);
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'QueryLens_Audit_Report.xlsx';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function fetchWorkspaceSessions(workspaceId) {
  const resp = await fetch(`/api/sessions/${encodeURIComponent(workspaceId)}`);
  if (!resp.ok) return [];
  const data = await resp.json();
  return data.sessions || [];
}

export async function pushWorkspaceSession(workspaceId, entry) {
  await fetch(`/api/sessions/${encodeURIComponent(workspaceId)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(entry),
  });
}

export async function deleteRemoteWorkspaceSession(workspaceId, sessionId) {
  await fetch(`/api/sessions/${encodeURIComponent(workspaceId)}/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}

export async function clearRemoteWorkspaceSessions(workspaceId) {
  await fetch(`/api/sessions/${encodeURIComponent(workspaceId)}`, {
    method: 'DELETE',
  });
}

export async function uploadDatasetFile(file) {
  const form = new FormData();
  form.append('file', file);
  const resp = await fetch('/api/datasets/upload', {
    method: 'POST',
    body: form,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Lỗi tải lên (${resp.status})`);
  }
  return data.dataset;
}

export async function connectExternalDatabase({ name, dbType, connectionUri }) {
  const resp = await fetch('/api/connectors/database', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name,
      db_type: dbType,
      connection_uri: connectionUri,
    }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Không thể kết nối DB (${resp.status})`);
  }
  return data.dataset;
}

export async function connectGoogleSheet({ name, sheetUrl }) {
  const resp = await fetch('/api/connectors/gsheet', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, sheet_url: sheetUrl }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Không thể tải Google Sheet (${resp.status})`);
  }
  return data.dataset;
}

export async function fetchConnectorsAndUploads() {
  const resp = await fetch('/api/connectors');
  if (!resp.ok) return { connectors: [], uploads: [] };
  return resp.json();
}

export async function deleteDataSource(sourceId) {
  const resp = await fetch(`/api/connectors/${encodeURIComponent(sourceId)}`, { method: 'DELETE' });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Không thể xóa nguồn dữ liệu (${resp.status})`);
  }
  return data;
}

export async function fetchContextDocs() {
  const resp = await fetch('/api/context');
  if (!resp.ok) return [];
  const data = await resp.json();
  return data.docs || [];
}

export async function addContextDoc({ title, content }) {
  const resp = await fetch('/api/context', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title, content }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Không thể lưu bối cảnh KPI (${resp.status})`);
  }
  return data.doc;
}

export async function uploadContextFile(file) {
  const form = new FormData();
  form.append('file', file);
  const resp = await fetch('/api/context/upload', {
    method: 'POST',
    body: form,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Không thể tải file bối cảnh (${resp.status})`);
  }
  return data.doc;
}

export async function deleteContextDoc(docId) {
  await fetch(`/api/context/${encodeURIComponent(docId)}`, { method: 'DELETE' });
}

export async function sendReportNotification({
  channel,
  query,
  dataset,
  insightSummary,
  strategyBrief,
  pythonPlaybooks,
  latencyMs,
}) {
  const resp = await fetch('/api/integrations/notify', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      channel,
      query,
      dataset,
      insight_summary: insightSummary,
      strategy_brief: strategyBrief,
      python_playbooks: pythonPlaybooks,
      latency_ms: latencyMs,
    }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Không thể gửi báo cáo (${resp.status})`);
  }
  return data;
}
