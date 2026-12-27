// src/ui/js/store.js — Frontend state + Zero-Login Cross-Device Workspace Sync (localStorage + SQLite)

import {
  fetchWorkspaceSessions,
  pushWorkspaceSession,
  deleteRemoteWorkspaceSession,
  clearRemoteWorkspaceSessions,
} from './api.js';

const HISTORY_KEY = 'querylens_sessions_v1';
const WS_KEY = 'querylens_workspace_id_v1';
const MAX_HISTORY = 30;

function resolveWorkspaceId() {
  const params = new URLSearchParams(window.location.search);
  const fromUrl = (params.get('ws') || '').trim();
  if (/^[a-zA-Z0-9_-]{4,32}$/.test(fromUrl)) {
    try {
      localStorage.setItem(WS_KEY, fromUrl);
    } catch {}
    return fromUrl;
  }

  let saved = '';
  try {
    saved = localStorage.getItem(WS_KEY) || '';
  } catch {}
  if (/^[a-zA-Z0-9_-]{4,32}$/.test(saved)) {
    syncUrlWorkspaceParam(saved);
    return saved;
  }

  const generated = 'ql-' + Math.random().toString(36).slice(2, 8);
  try {
    localStorage.setItem(WS_KEY, generated);
  } catch {}
  syncUrlWorkspaceParam(generated);
  return generated;
}

function syncUrlWorkspaceParam(wsId) {
  try {
    const url = new URL(window.location.href);
    url.searchParams.set('ws', wsId);
    window.history.replaceState({}, '', url.toString());
  } catch {}
}

function loadLocalHistory() {
  try {
    const raw = localStorage.getItem(HISTORY_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch {
    return [];
  }
}

function saveLocalHistory(items) {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(items));
  } catch {}
}

export const state = {
  workspaceId: resolveWorkspaceId(),
  dataset: 'olist',
  model: 'gemini',
  marketSearchEnabled: false,
  mode: 'home', // 'home' | 'workbench'
  chartMode: 'bar', // 'bar' | 'line' | 'donut' | 'scatter' | 'table'
  isRunning: false,
  currentQuery: '',
  lastResponse: null,
  threadContext: [], // [{ query, sql }] cho Multi-Turn Follow-up
  history: loadLocalHistory(),
};

export function getWorkspaceShareUrl() {
  const url = new URL(window.location.href);
  url.searchParams.set('ws', state.workspaceId);
  return url.toString();
}

export async function hydrateRemoteHistory() {
  try {
    const remote = await fetchWorkspaceSessions(state.workspaceId);
    if (remote.length > 0) {
      state.history = remote.slice(0, MAX_HISTORY);
      saveLocalHistory(state.history);
    }
  } catch {
    // Offline fallback: keep localStorage history
  }
  return state.history;
}

export function saveSessionToHistory(query, response, dataset) {
  const entry = {
    id: Date.now().toString(36),
    timestamp: new Date().toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' }),
    dataset,
    query,
    response,
  };
  state.history = [entry, ...state.history.filter((h) => h.query !== query)].slice(0, MAX_HISTORY);
  saveLocalHistory(state.history);

  // Đồng bộ nền lên SQLite theo workspaceId để mở được trên điện thoại / máy khác
  pushWorkspaceSession(state.workspaceId, entry).catch(() => {});
  return state.history;
}

export function deleteHistoryItem(sessionId) {
  state.history = state.history.filter((h) => h.id !== sessionId);
  saveLocalHistory(state.history);
  deleteRemoteWorkspaceSession(state.workspaceId, sessionId).catch(() => {});
  return state.history;
}

export function clearHistoryStore() {
  state.history = [];
  try {
    localStorage.removeItem(HISTORY_KEY);
  } catch {}
  clearRemoteWorkspaceSessions(state.workspaceId).catch(() => {});
}
