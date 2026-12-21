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
      conversation_history: conversationHistory,
    }),
  });
  if (!resp.ok || !resp.body) {
    return postQuery({ query, selectedMetric, model, dataset, conversationHistory });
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
