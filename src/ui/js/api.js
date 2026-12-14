// src/ui/js/api.js — Clean HTTP client for QueryLens FastAPI endpoints

export async function fetchDashboard(dataset = 'olist') {
  const resp = await fetch(`/api/dashboard?dataset=${encodeURIComponent(dataset)}`);
  if (!resp.ok) {
    throw new Error(`Không thể tải dashboard (${resp.status})`);
  }
  return resp.json();
}

export async function postQuery({ query, selectedMetric = null, model = 'gemini', dataset = 'olist' }) {
  const resp = await fetch('/api/query', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      query,
      selected_metric: selectedMetric,
      model,
      dataset,
    }),
  });
  if (!resp.ok) {
    throw new Error(`Lỗi truy vấn API (${resp.status})`);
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
