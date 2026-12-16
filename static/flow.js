// ── Curlix Flows — n8n-style request workflow canvas ────────────────────────
//
// Two node types only: "request" (full HTTP request) and "setvar" (static or
// derived {{VAR}} assignment). Running a flow calls POST /api/flows/run which
// executes the chain server-side on a single requests.Session so cookies and
// extracted variables carry from one node to the next automatically.

// ── Tiny helpers (kept local — this page does not load app.js) ─────────────

function escHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

async function apiFetch(url, opts = {}) {
  const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
  return fetch(url, { ...opts, headers });
}

function showToast(msg, type) {
  let container = document.getElementById('toast-container');
  if (!container) {
    container = document.createElement('div');
    container.id = 'toast-container';
    document.body.appendChild(container);
  }
  const toast = document.createElement('div');
  toast.className = 'toast toast-' + (type || 'info');
  toast.textContent = msg;
  container.appendChild(toast);
  setTimeout(() => toast.remove(), 3000);
}

// ── Env vars reader (reads same localStorage key as main app page) ──────────

function getEnvVarsMap() {
  try {
    const env = JSON.parse(localStorage.getItem('curlix:env') || '[]');
    const map = {};
    env.forEach(e => { if (e.k) map[e.k] = e.v || ''; });
    return map;
  } catch {
    return {};
  }
}

// ── Encrypted env vars decrypt (same AES-GCM scheme as main app) ────────────

async function bufToB64(buf) {
  const b = new Uint8Array(buf);
  let s = '';
  for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
  return btoa(s);
}

async function b64ToBuf(b64) {
  const s = atob(b64);
  const u8 = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) u8[i] = s.charCodeAt(i);
  return u8;
}

let _flowEnvKey = null;

async function loadFlowEnvKey() {
  if (_flowEnvKey) return _flowEnvKey;
  localStorage.removeItem('curlix:env-key'); // Never read or keep raw master key in localStorage
  let b64 = sessionStorage.getItem('curlix:env-key');
  if (!b64) return null;
  try {
    _flowEnvKey = await crypto.subtle.importKey('raw', await b64ToBuf(b64), { name: 'AES-GCM' }, false, ['decrypt']);
    return _flowEnvKey;
  } catch {
    return null;
  }
}

async function decryptStr(key, ivB64, valueB64) {
  const iv = await b64ToBuf(ivB64);
  const val = await b64ToBuf(valueB64);
  const pt = await crypto.subtle.decrypt({ name: 'AES-GCM', iv }, key, val);
  return new TextDecoder().decode(pt);
}

let _flowEnvVars = null;

async function fetchServerEnvVars() {
  if (!loggedIn) return getEnvVarsMap();
  const key = await loadFlowEnvKey();
  if (!key) return getEnvVarsMap();
  try {
    const r = await apiFetch('/api/env-vars');
    if (!r.ok) return getEnvVarsMap();
    const data = await r.json();
    const map = { ...getEnvVarsMap() };
    for (const e of data) {
      try {
        if (e.iv && e.value) {
          map[e.key] = await decryptStr(key, e.iv, e.value);
        } else if (e.value) {
          map[e.key] = e.value;
        }
      } catch (err) {
        console.error('[flow] env decrypt failed for', e.key, err);
      }
    }
    _flowEnvVars = map;
    return map;
  } catch (err) {
    console.error('[flow] env fetch failed:', err);
    return getEnvVarsMap();
  }
}

let _envVarsPromise = null;
function getEnvVarsMapAsync() {
  if (!_envVarsPromise) _envVarsPromise = fetchServerEnvVars();
  return _envVarsPromise;
}

// Case-insensitive header key lookup (mirrors static/app.js).
function findHeaderKey(headers, name) {
  const lower = name.toLowerCase();
  return Object.keys(headers || {}).find(k => k.toLowerCase() === lower);
}

// Decide whether a response looks like a downloadable file rather than
// plain text/JSON/HTML meant to be read inline (mirrors static/app.js).
function isDownloadableContentType(contentType, contentDisposition) {
  if (contentDisposition && /attachment/i.test(contentDisposition)) return true;
  if (!contentType) return false;
  const ct = contentType.toLowerCase().split(';')[0].trim();
  const textyExceptions = ['application/json', 'application/xml', 'application/javascript', 'application/x-www-form-urlencoded'];
  if (textyExceptions.includes(ct)) return false;
  if (ct.startsWith('text/')) return false;
  return ct.startsWith('application/') || ct.startsWith('image/') || ct.startsWith('audio/') ||
         ct.startsWith('video/') || ct.startsWith('font/');
}

// Best-effort filename: Content-Disposition > URL path segment > generic name.
function filenameFromResponse(url, contentType, contentDisposition) {
  if (contentDisposition) {
    const m = /filename\*?=(?:UTF-8'')?"?([^;"]+)"?/i.exec(contentDisposition);
    if (m && m[1]) return decodeURIComponent(m[1].trim());
  }
  try {
    const path = new URL(url).pathname;
    const last = path.split('/').filter(Boolean).pop();
    if (last && last.includes('.')) return last;
  } catch (_) {}
  const extMap = {
    'application/pdf': '.pdf', 'application/zip': '.zip', 'application/octet-stream': '.bin',
    'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp',
    'image/svg+xml': '.svg', 'audio/mpeg': '.mp3', 'video/mp4': '.mp4',
  };
  const ct = (contentType || '').toLowerCase().split(';')[0].trim();
  return 'download' + (extMap[ct] || '');
}

function saveBase64ToFile(b64, contentType, filename) {
  const bytes = atob(b64);
  const arr = new Uint8Array(bytes.length);
  for (let i = 0; i < bytes.length; i++) arr[i] = bytes.charCodeAt(i);
  const blob = new Blob([arr], { type: contentType || 'application/octet-stream' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

// ── Theme (mirrors static/app.js, kept in sync via the same localStorage key) ─

(function initTheme() {
  const theme = localStorage.getItem('curlix:theme');
  if (theme === 'light') applyTheme('light');
})();

function applyTheme(theme) {
  if (theme === 'light') {
    document.documentElement.setAttribute('data-theme', 'light');
    document.getElementById('theme-toggle').textContent = '☀️';
  } else {
    document.documentElement.removeAttribute('data-theme');
    document.getElementById('theme-toggle').textContent = '🌙';
  }
}

function toggleTheme() {
  const isLight = document.documentElement.getAttribute('data-theme') === 'light';
  const next = isLight ? 'dark' : 'light';
  localStorage.setItem('curlix:theme', next);
  applyTheme(next);
}

// ── State ─────────────────────────────────────────────────────────────────

let loggedIn = false;
let _settings = {};
let currentFlowId = null;
let currentFlowName = 'Untitled Flow';
let currentGraph = { nodes: [], edges: [] };
let selectedNodeId = null;
let _nodeIdCounter = 0;
let lastRunResults = {};

const SVG_NS = 'http://www.w3.org/2000/svg';

// ── Init ──────────────────────────────────────────────────────────────────

async function init() {
  try {
    const me = await fetch('/api/user/me');
    loggedIn = me.ok;
  } catch (e) { loggedIn = false; }

  if (!loggedIn) {
    document.getElementById('login-gate').classList.remove('hidden');
    document.querySelector('.flow-toolbar').style.opacity = '0.5';
    document.querySelector('.flow-toolbar').style.pointerEvents = 'none';
    document.querySelector('.header-actions').style.pointerEvents = 'none';
    return;
  }

  try {
    const r = await apiFetch('/api/settings');
    if (r.ok) _settings = await r.json();
  } catch (e) { console.warn('[flow] settings load failed', e); }

  const list = await loadFlowsList();
  await drainStaging(list);
}

document.addEventListener('DOMContentLoaded', init);

// ── Flow list / CRUD ─────────────────────────────────────────────────────────

async function loadFlowsList() {
  const r = await apiFetch('/api/flows');
  if (!r.ok) return [];
  const list = await r.json();
  const sel = document.getElementById('flow-select');
  const prev = sel.value;
  sel.innerHTML = list.map(f => `<option value="${f.id}">${escHtml(f.name || ('Flow ' + f.id))}</option>`).join('');
  if (prev && list.some(f => String(f.id) === prev)) sel.value = prev;
  return list;
}

async function onFlowSelectChange() {
  const sel = document.getElementById('flow-select');
  if (sel.value) await loadFlow(Number(sel.value));
}

async function loadFlow(id) {
  const r = await apiFetch('/api/flows/' + id);
  if (!r.ok) { showToast('Failed to load flow', 'error'); return; }
  const data = await r.json();
  currentFlowId = data.id;
  currentFlowName = data.name || 'Untitled Flow';
  let graph = data.graph;
  if (typeof graph === 'string') {
    try { graph = JSON.parse(graph); } catch (e) { graph = { nodes: [], edges: [] }; }
  }
  currentGraph = (graph && typeof graph === 'object')
    ? { nodes: graph.nodes || [], edges: graph.edges || [] }
    : { nodes: [], edges: [] };
  selectedNodeId = null;
  bumpNodeIdCounter();
  renderCanvas();
  renderInspector();
  const sel = document.getElementById('flow-select');
  if (sel) sel.value = String(currentFlowId);
}

function bumpNodeIdCounter() {
  let max = 0;
  currentGraph.nodes.forEach(n => {
    const m = /^n(\d+)$/.exec(n.id || '');
    if (m) max = Math.max(max, parseInt(m[1], 10));
  });
  _nodeIdCounter = max;
}

async function newFlow() {
  const name = window.prompt('New flow name:', 'New Flow');
  if (name === null) return;
  const graph = { nodes: [], edges: [] };
  const r = await apiFetch('/api/flows', { method: 'POST', body: JSON.stringify({ name: name.trim() || 'New Flow', graph }) });
  if (!r.ok) { showToast('Failed to create flow', 'error'); return; }
  const data = await r.json();
  await loadFlowsList();
  await loadFlow(data.id);
  showToast('Flow created', 'success');
}

async function renameFlow() {
  if (!currentFlowId) { showToast('Save the flow first', 'error'); return; }
  const name = window.prompt('Rename flow:', currentFlowName);
  if (name === null || !name.trim()) return;
  currentFlowName = name.trim();
  await saveFlow();
  await loadFlowsList();
  const sel = document.getElementById('flow-select');
  if (sel) sel.value = String(currentFlowId);
}

async function deleteFlowConfirm() {
  if (!currentFlowId) return;
  if (!window.confirm('Delete this flow? This cannot be undone.')) return;
  await apiFetch('/api/flows/' + currentFlowId, { method: 'DELETE' });
  currentFlowId = null;
  currentGraph = { nodes: [], edges: [] };
  currentFlowName = 'Untitled Flow';
  selectedNodeId = null;
  const list = await loadFlowsList();
  const sel = document.getElementById('flow-select');
  if (list.length) {
    sel.selectedIndex = 0;
    await loadFlow(list[0].id);
  } else {
    renderCanvas();
    renderInspector();
  }
  showToast('Flow deleted', 'success');
}

async function saveFlow() {
  const graph = { nodes: currentGraph.nodes, edges: currentGraph.edges };
  if (!currentFlowId) {
    const r = await apiFetch('/api/flows', { method: 'POST', body: JSON.stringify({ name: currentFlowName, graph }) });
    if (!r.ok) { showToast('Save failed', 'error'); return; }
    const data = await r.json();
    currentFlowId = data.id;
    await loadFlowsList();
    const sel = document.getElementById('flow-select');
    if (sel) sel.value = String(currentFlowId);
  } else {
    const r = await apiFetch('/api/flows/' + currentFlowId, { method: 'PUT', body: JSON.stringify({ name: currentFlowName, graph }) });
    if (!r.ok) { showToast('Save failed', 'error'); return; }
  }
  showToast('Flow saved', 'success');
}

// ── Staging drain (requests added from the main page sidebar) ──────────────

async function drainStaging(flowList) {
  let staged = [];
  try { staged = JSON.parse(localStorage.getItem('curlix:flow-staging') || '[]'); } catch (e) { staged = []; }

  if (!staged.length) {
    if (flowList && flowList.length) await loadFlow(flowList[0].id);
    return;
  }

  if (flowList && flowList.length) {
    await loadFlow(flowList[0].id);
  } else {
    currentGraph = { nodes: [], edges: [] };
    currentFlowName = 'Staged requests';
    currentFlowId = null;
  }

  staged.forEach(req => {
    const id = 'n' + (++_nodeIdCounter);
    const idx = currentGraph.nodes.length;
    currentGraph.nodes.push({
      id, type: 'request',
      x: 60 + (idx % 5) * 240, y: 60 + Math.floor(idx / 5) * 160,
      title: req.name || req.url || 'Request',
      request: {
        method: req.method || 'GET',
        url: req.url || '',
        headers: req.headers || {},
        cookies: req.cookies || {},
        body: req.body || '',
      },
      extract: [],
    });
  });
  localStorage.removeItem('curlix:flow-staging');
  await saveFlow();
  await loadFlowsList();
  renderCanvas();
  renderInspector();
  showToast('Added ' + staged.length + ' request(s) from the main page', 'success');
}

// ── Node CRUD ────────────────────────────────────────────────────────────────

const DEFAULT_CODE_NODE_SNIPPET = `# Allowed imports: json, bs4 (BeautifulSoup). All other imports are blocked.
import json
from bs4 import BeautifulSoup

# 1. READ INJECTED CONTEXT:
# • status: HTTP status code int (e.g. 200)
# • body: Raw response body string
# • json_data: Pre-parsed JSON (dict/list) or None if not JSON
# • headers: Response headers dict (e.g. headers.get('content-type'))
# • cookies: Response and session cookies dict
# • response / resp: Helper with .status_code, .ok, .text, .json(), .soup()
# • variables: Dict of current flow variables (read {{VAR}} or set new ones)

print(f"Status: {status}, Body length: {len(body)}")

# 2. READ PRIOR HEADERS & COOKIES:
content_type = headers.get('content-type', '')
session_token = cookies.get('session_id') or cookies.get('token', '')

# 3. WORK WITH JSON (if prior request returned JSON):
if json_data:
    user_id = json_data.get('id') or json_data.get('user_id', '')
    variables['USER_ID'] = user_id
    print(f"Extracted USER_ID from JSON: {user_id}")

# 4. WORK WITH HTML (using BeautifulSoup):
elif 'html' in content_type or '<html' in body:
    soup = response.soup()  # or BeautifulSoup(body, 'html.parser')
    page_title = soup.title.string.strip() if soup.title else ''
    variables['PAGE_TITLE'] = page_title
    print(f"Extracted PAGE_TITLE from HTML: {page_title}")

# 5. SET / EXPORT VARIABLES FOR DOWNSTREAM NODES:
# Option A: Mutate variables dict directly (exported as {{KEY}} downstream)
variables['STATUS_CODE'] = status

# Option B: Assign to result dict or return a dict
# result = {'TOKEN': session_token}
# return {'TOKEN': session_token}

# Option C: Any newly assigned top-level variable auto-exports
# extracted_val = "example"
`;

function addNode(type) {
  const id = 'n' + (++_nodeIdCounter);
  const idx = currentGraph.nodes.length;
  const node = {
    id, type,
    x: 60 + (idx % 5) * 240, y: 60 + Math.floor(idx / 5) * 160,
    title: type === 'request' ? 'New Request' : (type === 'code' ? 'Python Script' : 'Set Variables'),
  };
  if (type === 'request') {
    node.request = { method: 'GET', url: '', headers: {}, cookies: {}, body: '' };
    node.extract = [];
  } else if (type === 'code') {
    node.code = DEFAULT_CODE_NODE_SNIPPET;
  } else {
    node.vars = [{ key: '', value: '' }];
  }
  currentGraph.nodes.push(node);
  renderCanvas();
  selectNode(id);
}

function deleteNode(id) {
  currentGraph.nodes = currentGraph.nodes.filter(n => n.id !== id);
  currentGraph.edges = currentGraph.edges.filter(e => e.from !== id && e.to !== id);
  if (selectedNodeId === id) selectedNodeId = null;
  renderCanvas();
  renderInspector();
}

function duplicateNode(id) {
  const node = currentGraph.nodes.find(n => n.id === id);
  if (!node) return;
  const clone = JSON.parse(JSON.stringify(node));
  clone.id = 'n' + (++_nodeIdCounter);
  clone.title = (node.title || (node.type === 'request' ? 'Request' : 'Set Variables')) + ' (copy)';
  clone.x = (node.x || 0) + 30;
  clone.y = (node.y || 0) + 30;
  currentGraph.nodes.push(clone);
  renderCanvas();
  selectNode(clone.id);
  showToast('Node duplicated', 'success');
}

function selectNode(id) {
  selectedNodeId = id;
  document.querySelectorAll('.flow-node').forEach(el => {
    el.classList.toggle('selected', el.id === 'node-' + id);
  });
  renderInspector();
}

// ── Edges ─────────────────────────────────────────────────────────────────

function addEdge(from, to) {
  if (from === to) return;
  if (currentGraph.edges.some(e => e.from === from && e.to === to)) return;
  currentGraph.edges.push({ from, to });
  renderEdges();
}

function deleteEdge(idx) {
  currentGraph.edges.splice(idx, 1);
  renderEdges();
}

function bezierPath(x1, y1, x2, y2) {
  const dx = Math.max(40, Math.abs(x2 - x1) / 2);
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}

function renderEdges() {
  const svg = document.getElementById('edges-svg');
  svg.innerHTML = '';
  const canvas = document.getElementById('canvas');
  const canvasRect = canvas.getBoundingClientRect();

  currentGraph.edges.forEach((edge, idx) => {
    const outPort = document.querySelector(`#node-${edge.from} .flow-port-out`);
    const inPort = document.querySelector(`#node-${edge.to} .flow-port-in`);
    if (!outPort || !inPort) return;
    const r1 = outPort.getBoundingClientRect();
    const r2 = inPort.getBoundingClientRect();
    const x1 = r1.left + r1.width / 2 - canvasRect.left;
    const y1 = r1.top + r1.height / 2 - canvasRect.top;
    const x2 = r2.left + r2.width / 2 - canvasRect.left;
    const y2 = r2.top + r2.height / 2 - canvasRect.top;

    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', bezierPath(x1, y1, x2, y2));
    svg.appendChild(path);

    const mx = (x1 + x2) / 2;
    const my = (y1 + y2) / 2;
    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('class', 'flow-edge-del');
    g.setAttribute('transform', `translate(${mx},${my})`);
    const circle = document.createElementNS(SVG_NS, 'circle');
    circle.setAttribute('r', '8');
    const text = document.createElementNS(SVG_NS, 'text');
    text.textContent = '×';
    g.appendChild(circle);
    g.appendChild(text);
    g.addEventListener('click', () => deleteEdge(idx));
    svg.appendChild(g);
  });
}

function startConnect(e, fromId) {
  e.preventDefault();
  e.stopPropagation();
  const canvas = document.getElementById('canvas');
  const svg = document.getElementById('edges-svg');
  const fromPort = document.querySelector(`#node-${fromId} .flow-port-out`);
  if (!fromPort) return;

  const tempPath = document.createElementNS(SVG_NS, 'path');
  tempPath.setAttribute('stroke-dasharray', '4 3');
  svg.appendChild(tempPath);

  const canvasRect = canvas.getBoundingClientRect();
  const fRect = fromPort.getBoundingClientRect();
  const x1 = fRect.left + fRect.width / 2 - canvasRect.left;
  const y1 = fRect.top + fRect.height / 2 - canvasRect.top;

  function onMove(ev) {
    const cRect = canvas.getBoundingClientRect();
    const x2 = ev.clientX - cRect.left;
    const y2 = ev.clientY - cRect.top;
    tempPath.setAttribute('d', bezierPath(x1, y1, x2, y2));
  }

  function onUp(ev) {
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
    tempPath.remove();
    const el = document.elementFromPoint(ev.clientX, ev.clientY);
    const portIn = el && el.closest ? el.closest('.flow-port-in') : null;
    if (portIn && portIn.dataset.node) addEdge(fromId, portIn.dataset.node);
  }

  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
}

function startDragNode(e, node) {
  e.preventDefault();
  const startX = e.clientX;
  const startY = e.clientY;
  const origX = node.x || 0;
  const origY = node.y || 0;

  function onMove(ev) {
    node.x = origX + (ev.clientX - startX);
    node.y = origY + (ev.clientY - startY);
    const el = document.getElementById('node-' + node.id);
    if (el) { el.style.left = node.x + 'px'; el.style.top = node.y + 'px'; }
    renderEdges();
  }
  function onUp() {
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
  }
  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
}

// ── Canvas rendering ─────────────────────────────────────────────────────────

function refreshNodeCard(id) {
  const node = currentGraph.nodes.find(n => n.id === id);
  const div = document.getElementById('node-' + id);
  if (!node || !div) return;
  div.classList.toggle('node-disabled', !!node.disabled);
  const badge = node.type === 'request' ? 'Request' : (node.type === 'code' ? 'Code' : 'Set Var');
  const badgeEl = div.querySelector('.flow-node-badge');
  badgeEl.textContent = (node.disabled ? '🚫 ' : '') + badge;
  badgeEl.className = 'flow-node-badge type-' + node.type;
  div.querySelector('.flow-node-title').textContent = node.title || badge;
  let preview = '';
  if (node.type === 'request') {
    preview = (node.request?.method || 'GET') + ' ' + (node.request?.url || '(no url)');
  } else if (node.type === 'code') {
    const lines = (node.code || '').trim().split('\n');
    const firstLine = lines.find(l => l.trim() && !l.trim().startsWith('#'));
    preview = firstLine ? firstLine.trim().slice(0, 40) : 'Python script';
  } else {
    preview = (node.vars || []).map(v => v.key).filter(Boolean).join(', ') || 'no variables';
  }
  div.querySelector('.flow-node-body').textContent = (node.disabled ? '[DISABLED] ' : '') + preview;
}

function renderCanvas() {
  const canvas = document.getElementById('canvas');
  canvas.innerHTML = '';

  currentGraph.nodes.forEach(node => {
    const div = document.createElement('div');
    div.className = 'flow-node' + (node.id === selectedNodeId ? ' selected' : '');
    div.id = 'node-' + node.id;
    div.style.left = (node.x || 40) + 'px';
    div.style.top = (node.y || 40) + 'px';
    div.innerHTML = `
      <div class="flow-node-header">
        <span class="flow-node-badge type-${node.type}"></span>
        <span class="flow-node-title"></span>
        <span class="flow-node-status" id="node-status-${node.id}"></span>
        <button class="flow-node-del" title="Delete node">&times;</button>
      </div>
      <div class="flow-node-body"></div>
      <div class="flow-port flow-port-in" data-node="${node.id}" title="Input"></div>
      <div class="flow-port flow-port-out" data-node="${node.id}" title="Drag to connect"></div>
    `;
    div.querySelector('.flow-node-badge').textContent = node.type === 'request' ? 'Request' : 'Set Var';
    canvas.appendChild(div);
    refreshNodeCard(node.id);

    div.querySelector('.flow-node-header').addEventListener('mousedown', e => {
      if (e.target.closest('.flow-node-del') || e.target.closest('.flow-node-status')) return;
      startDragNode(e, node);
    });
    div.querySelector('.flow-node-body').addEventListener('click', () => selectNode(node.id));
    div.querySelector('.flow-node-del').addEventListener('click', e => { e.stopPropagation(); deleteNode(node.id); });
    div.querySelector('.flow-node-status').addEventListener('click', e => { e.stopPropagation(); showNodeResultDialog(node.id); });
    div.querySelector('.flow-port-out').addEventListener('mousedown', e => startConnect(e, node.id));
    div.addEventListener('contextmenu', e => { e.preventDefault(); showNodeContextMenu(e, node.id); });
    div.addEventListener('dblclick', e => {
      if (e.target.closest('.flow-node-del')) return;
      showNodeResultDialog(node.id);
    });
  });

  renderEdges();
}

// ── Node context menu (right-click: duplicate / delete) ─────────────────────

function closeNodeContextMenu() {
  const menu = document.getElementById('node-context-menu');
  if (menu) menu.remove();
  document.removeEventListener('mousedown', onOutsideContextMenuClick);
}

function onOutsideContextMenuClick(e) {
  if (!e.target.closest('#node-context-menu')) closeNodeContextMenu();
}

function showNodeContextMenu(e, nodeId) {
  closeNodeContextMenu();
  selectNode(nodeId);

  const node = currentGraph.nodes.find(n => n.id === nodeId);
  const isDis = !!(node && node.disabled);

  const menu = document.createElement('div');
  menu.id = 'node-context-menu';
  menu.className = 'flow-context-menu';
  menu.innerHTML = `
    <button data-action="run-node">▶ Run this node (keep session)</button>
    <button data-action="run-from">⏩ Run from here (keep session)</button>
    <button data-action="toggle-disabled">${isDis ? '✓ Enable node' : '🚫 Disable node'}</button>
    <button data-action="duplicate">⧉ Duplicate</button>
    <button data-action="delete">🗑 Delete</button>
  `;
  document.body.appendChild(menu);

  // Position within viewport bounds.
  const maxX = window.innerWidth - menu.offsetWidth - 8;
  const maxY = window.innerHeight - menu.offsetHeight - 8;
  menu.style.left = Math.min(e.clientX, Math.max(0, maxX)) + 'px';
  menu.style.top = Math.min(e.clientY, Math.max(0, maxY)) + 'px';

  menu.querySelector('[data-action="run-node"]').addEventListener('click', () => {
    closeNodeContextMenu();
    runSingleNode(nodeId);
  });
  menu.querySelector('[data-action="run-from"]').addEventListener('click', () => {
    closeNodeContextMenu();
    runFlowFromNode(nodeId);
  });
  menu.querySelector('[data-action="toggle-disabled"]').addEventListener('click', () => {
    if (node) {
      node.disabled = !node.disabled;
      refreshNodeCard(node.id);
      renderInspector();
      showToast(node.disabled ? 'Node disabled (will skip during run)' : 'Node enabled', 'info');
    }
    closeNodeContextMenu();
  });
  menu.querySelector('[data-action="duplicate"]').addEventListener('click', () => {
    duplicateNode(nodeId);
    closeNodeContextMenu();
  });
  menu.querySelector('[data-action="delete"]').addEventListener('click', () => {
    deleteNode(nodeId);
    closeNodeContextMenu();
  });

  setTimeout(() => document.addEventListener('mousedown', onOutsideContextMenuClick), 0);
}


// ── Inspector: key/value + extract-rule editors ─────────────────────────────

function buildKvEditor(container, initialObj, onUpdate) {
  container.innerHTML = '';
  function addRow(k, v) {
    const row = document.createElement('div');
    row.className = 'insp-row';
    row.innerHTML = `<input placeholder="key" /><input placeholder="value" /><button class="btn-remove" title="Remove">&times;</button>`;
    const [ki, vi] = row.querySelectorAll('input');
    ki.value = k; vi.value = v;
    const sync = () => onUpdate(collect());
    ki.addEventListener('input', sync);
    vi.addEventListener('input', sync);
    row.querySelector('.btn-remove').addEventListener('click', () => { row.remove(); onUpdate(collect()); });
    container.appendChild(row);
  }
  function collect() {
    const out = {};
    container.querySelectorAll('.insp-row').forEach(row => {
      const [ki, vi] = row.querySelectorAll('input');
      const k = ki.value.trim();
      if (k) out[k] = vi.value;
    });
    return out;
  }
  const entries = Object.entries(initialObj || {});
  (entries.length ? entries : [['', '']]).forEach(([k, v]) => addRow(k, v));
  container._addRow = () => addRow('', '');
}

function buildVarListEditor(container, list, onUpdate) {
  container.innerHTML = '';
  function addRow(v) {
    const row = document.createElement('div');
    row.className = 'insp-row';
    row.innerHTML = `<input placeholder="NAME" /><input placeholder="value ({{OTHER}} ok)" /><button class="btn-remove" title="Remove">&times;</button>`;
    const [ki, vi] = row.querySelectorAll('input');
    ki.value = v.key || ''; vi.value = v.value || '';
    const sync = () => onUpdate(collect());
    ki.addEventListener('input', sync);
    vi.addEventListener('input', sync);
    row.querySelector('.btn-remove').addEventListener('click', () => { row.remove(); onUpdate(collect()); });
    container.appendChild(row);
  }
  function collect() {
    const out = [];
    container.querySelectorAll('.insp-row').forEach(row => {
      const [ki, vi] = row.querySelectorAll('input');
      const k = ki.value.trim();
      if (k) out.push({ key: k, value: vi.value });
    });
    return out;
  }
  (list && list.length ? list : [{ key: '', value: '' }]).forEach(addRow);
  container._addRow = () => addRow({ key: '', value: '' });
}

function escapeRegExp(s) {
  return String(s ?? '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function extractJsonPathClient(obj, expr) {
  expr = (expr || '').trim();
  if (expr.startsWith('$')) expr = expr.slice(1);
  if (expr.startsWith('.')) expr = expr.slice(1);
  if (!expr) return obj;
  let cur = obj;
  for (const part of expr.split('.')) {
    const m = part.match(/^([^\[\]]*)((?:\[\d+\])*)$/);
    if (!m) return null;
    const name = m[1];
    const idxPart = m[2];
    if (name) {
      if (cur && typeof cur === 'object' && name in cur) {
        cur = cur[name];
      } else {
        return null;
      }
    }
    if (idxPart) {
      const indices = idxPart.match(/\[(\d+)\]/g) || [];
      for (const idxStr of indices) {
        const i = parseInt(idxStr.replace(/[\[\]]/g, ''), 10);
        if (Array.isArray(cur) && i < cur.length) {
          cur = cur[i];
        } else {
          return null;
        }
      }
    }
  }
  return cur;
}

function evaluateExtractRule(rule, result) {
  if (!result) return { ok: false, error: 'No response available. Run the flow or test the request first.' };
  const source = rule.from || 'body';
  const expr = (rule.expr || '').trim();
  let value = null;

  try {
    if (source === 'status') {
      value = String(result.status ?? '');
    } else if (source === 'header') {
      if (!expr) return { ok: false, error: 'Enter a header name to extract' };
      const k = findHeaderKey(result.response_headers, expr);
      if (k && result.response_headers[k] !== undefined) {
        value = result.response_headers[k];
      }
    } else if (source === 'cookie') {
      if (!expr) return { ok: false, error: 'Enter a cookie name to extract (e.g. JSESSIONID)' };
      // 1. Direct or case-insensitive check in response_cookies
      if (result.response_cookies && result.response_cookies[expr] !== undefined) {
        value = result.response_cookies[expr];
      } else if (result.response_cookies) {
        const lower = expr.toLowerCase();
        for (const [ck, cv] of Object.entries(result.response_cookies)) {
          if (ck.toLowerCase() === lower) { value = cv; break; }
        }
      }
      // 2. Parse from Set-Cookie header if not found
      if (value === null) {
        for (const [hk, hv] of Object.entries(result.response_headers || {})) {
          if (hk.toLowerCase() === 'set-cookie') {
            const re = new RegExp('(?:^|[;,]\\s*)' + escapeRegExp(expr) + '=([^;,\\s]+)', 'i');
            const m = String(hv).match(re);
            if (m) {
              let v = m[1].trim();
              if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
                v = v.slice(1, -1);
              }
              value = v;
              break;
            }
          }
        }
      }
    } else if (source === 'regex') {
      if (!expr) return { ok: false, error: 'Enter a regular expression' };
      const re = new RegExp(expr);
      let m = (result.response_body || '').match(re);
      if (!m) {
        const headersStr = Object.entries(result.response_headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
        m = headersStr.match(re);
      }
      if (m) {
        value = m[1] !== undefined ? m[1] : m[0];
      }
    } else if (source === 'body') {
      if (!expr) return { ok: false, error: 'Enter a JSONPath expression (e.g. $.token)' };
      let parsed = null;
      try { parsed = JSON.parse(result.response_body || 'null'); } catch (_) {}
      value = extractJsonPathClient(parsed, expr);
    }
  } catch (err) {
    return { ok: false, error: 'Extraction error: ' + err.message };
  }

  if (value === null || value === undefined) {
    return { ok: false, value: null, message: `No match found for "${expr}" in ${source}` };
  }
  return { ok: true, value: String(value) };
}

function resolveVarsWith(str, vars) {
  if (typeof str !== 'string') return str;
  return str.replace(/\{\{(\w+)\}\}/g, (_, name) => vars[name] !== undefined ? vars[name] : `{{${name}}}`);
}

function resolveDictWith(dict, vars) {
  const out = {};
  for (const [k, v] of Object.entries(dict || {})) {
    out[resolveVarsWith(k, vars)] = resolveVarsWith(v, vars);
  }
  return out;
}

async function testCurrentNodeRequest(node, showNotification = true) {
  if (!node) return;
  await runSingleNode(node.id);
}

function buildExtractEditor(container, rules, onUpdate) {
  container.innerHTML = '';
  function addRow(r) {
    const wrap = document.createElement('div');
    wrap.className = 'insp-extract-item';
    wrap.innerHTML = `
      <div class="insp-row" style="margin-bottom:4px;">
        <input placeholder="VAR_NAME" style="flex:1;min-width:65px;" title="Variable name to assign" />
        <select style="max-width:76px" title="Extract source">
          <option value="body">body</option>
          <option value="header">header</option>
          <option value="cookie">cookie</option>
          <option value="regex">regex</option>
          <option value="status">status</option>
        </select>
        <input placeholder="expr e.g. $.token" style="flex:1.4;min-width:85px;" />
        <button type="button" class="btn-small insp-test-rule-btn" style="padding:2px 7px;font-size:11px;flex-shrink:0;" title="Test this extraction rule">Test</button>
        <button type="button" class="btn-remove" title="Remove">&times;</button>
      </div>
      <div class="insp-extract-preview"></div>
    `;
    const inputs = wrap.querySelectorAll('input');
    const sel = wrap.querySelector('select');
    const testBtn = wrap.querySelector('.insp-test-rule-btn');
    const removeBtn = wrap.querySelector('.btn-remove');
    const previewEl = wrap.querySelector('.insp-extract-preview');

    function updatePlaceholder() {
      if (sel.value === 'cookie') inputs[1].placeholder = 'cookie name (e.g. JSESSIONID)';
      else if (sel.value === 'header') inputs[1].placeholder = 'header (e.g. Content-Type)';
      else if (sel.value === 'regex') inputs[1].placeholder = 'regex (e.g. JSESSIONID=([^;]+))';
      else if (sel.value === 'status') inputs[1].placeholder = '(no expr needed)';
      else inputs[1].placeholder = 'JSONPath e.g. $.token';
    }

    inputs[0].value = r.var || '';
    sel.value = r.from || 'body';
    inputs[1].value = r.expr || '';
    updatePlaceholder();

    const sync = () => {
      updatePlaceholder();
      onUpdate(collect());
    };
    inputs[0].addEventListener('input', sync);
    sel.addEventListener('change', sync);
    inputs[1].addEventListener('input', sync);
    removeBtn.addEventListener('click', () => { wrap.remove(); onUpdate(collect()); });

    testBtn.addEventListener('click', async () => {
      const varName = inputs[0].value.trim();
      const fromVal = sel.value;
      const exprVal = inputs[1].value.trim();

      const node = currentGraph.nodes.find(n => n.id === selectedNodeId);
      if (!node) return;

      let resObj = lastRunResults[node.id];
      if (!resObj) {
        if (node.type === 'request' && node.request && node.request.url) {
          testBtn.textContent = '…';
          testBtn.disabled = true;
          previewEl.style.display = 'block';
          previewEl.className = 'insp-extract-preview';
          previewEl.style.color = 'var(--text-dim)';
          previewEl.textContent = 'Sending test request to fetch response…';
          await testCurrentNodeRequest(node, false);
          testBtn.textContent = 'Test';
          testBtn.disabled = false;
          resObj = lastRunResults[node.id];
        }
      }

      if (!resObj) {
        previewEl.style.display = 'block';
        previewEl.className = 'insp-extract-preview r-fail';
        previewEl.textContent = '⚠ No response available. Click "▶ Test" on this node or run the flow first.';
        return;
      }

      const evalRes = evaluateExtractRule({ var: varName, from: fromVal, expr: exprVal }, resObj);
      previewEl.style.display = 'block';
      if (evalRes.ok) {
        previewEl.className = 'insp-extract-preview r-ok';
        previewEl.textContent = `✓ ${varName || 'value'} = ${JSON.stringify(evalRes.value)}`;
      } else {
        previewEl.className = 'insp-extract-preview r-fail';
        previewEl.textContent = `⚠ ${evalRes.error || evalRes.message || 'No match'}`;
      }
    });

    container.appendChild(wrap);
  }

  function collect() {
    const out = [];
    container.querySelectorAll('.insp-extract-item').forEach(wrap => {
      const inputs = wrap.querySelectorAll('input');
      const sel = wrap.querySelector('select');
      const v = inputs[0].value.trim();
      if (!v) return;
      out.push({ var: v, from: sel.value, expr: inputs[1].value });
    });
    return out;
  }
  (rules || []).forEach(addRow);
  container._addRow = () => addRow({});
}

// ── Inspector rendering ──────────────────────────────────────────────────────

function renderInspector() {
  const content = document.getElementById('inspector-content') || document.getElementById('inspector');
  const titleEl = document.getElementById('insp-header-title');
  const node = currentGraph.nodes.find(n => n.id === selectedNodeId);
  if (!node) {
    if (titleEl) titleEl.textContent = 'Properties';
    content.innerHTML = '<div class="inspector-empty">Select a node to edit it.</div>';
    return;
  }
  const typeLabel = node.type === 'request' ? 'Request' : (node.type === 'code' ? 'Code' : 'Set Variable');
  if (titleEl) titleEl.textContent = `${typeLabel}: ${node.title || node.id}`;
  if (node.type === 'request') renderRequestInspector(content, node);
  else if (node.type === 'code') renderCodeInspector(content, node);
  else renderSetvarInspector(content, node);
}

function renderRequestInspector(insp, node) {
  node.request = node.request || { method: 'GET', url: '', headers: {}, cookies: {}, body: '' };
  node.extract = node.extract || [];
  const methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];

  const lastRun = lastRunResults[node.id];
  let resolvedHeadersHtml = '';
  if (lastRun && lastRun.request_headers) {
    const lines = Object.entries(lastRun.request_headers).map(([k, v]) => `${k}: ${v}`).join('\n');
    resolvedHeadersHtml = `
      <div class="insp-resolved-section" style="margin-top:6px;margin-bottom:8px;">
        <div class="insp-label" style="display:flex;justify-content:space-between;align-items:center;">
          <span>Resolved Headers (Last Run)</span>
          <button type="button" id="insp-view-result" style="font-size:11px;color:var(--accent);background:none;border:none;cursor:pointer;padding:0;" title="Open response details">View response &rarr;</button>
        </div>
        <pre class="resp-dialog-headers" style="max-height:100px;font-size:11px;margin:0;">${escHtml(lines) || '(none)'}</pre>
      </div>
    `;
  }

  insp.innerHTML = `
    <div class="insp-label">Title</div>
    <input id="insp-title" />
    <label class="insp-checkbox-label" style="display:flex;align-items:center;gap:6px;font-size:12px;margin:8px 0 10px;cursor:pointer;color:var(--text);">
      <input type="checkbox" id="insp-disabled" ${node.disabled ? 'checked' : ''} />
      <span>Disable node (skip during run)</span>
    </label>
    <div class="insp-label">Method &amp; URL</div>
    <div class="insp-row">
      <select id="insp-method" style="max-width:96px">
        ${methods.map(m => `<option value="${m}">${m}</option>`).join('')}
      </select>
      <input id="insp-url" placeholder="https://... or {{BASE}}/path" />
      <button type="button" class="btn-small" id="insp-test-step-btn" title="Run only this node using preserved session and variables" style="flex-shrink:0;">&#9654; Run node</button>
    </div>
    <div class="insp-label">Headers</div>
    <div id="insp-headers"></div>
    <button class="btn-small insp-add-btn" id="insp-add-header">+ Header</button>
    ${resolvedHeadersHtml}
    <div class="insp-label">Cookies</div>
    <div id="insp-cookies"></div>
    <button class="btn-small insp-add-btn" id="insp-add-cookie">+ Cookie</button>
    <div class="insp-label">Body</div>
    <textarea id="insp-body" placeholder="raw body, {{VAR}} supported"></textarea>
    <div class="insp-label">Extract variables from response</div>
    <div id="insp-extract"></div>
    <button class="btn-small insp-add-btn" id="insp-add-extract">+ Extract rule</button>
    <button class="btn-danger" id="insp-delete-node" style="margin-top:16px;width:100%">Delete node</button>
  `;

  const titleInput = document.getElementById('insp-title');
  titleInput.value = node.title || '';
  titleInput.addEventListener('input', () => { node.title = titleInput.value; refreshNodeCard(node.id); });

  const disInput = document.getElementById('insp-disabled');
  if (disInput) {
    disInput.addEventListener('change', () => {
      node.disabled = !!disInput.checked;
      refreshNodeCard(node.id);
      showToast(node.disabled ? 'Node disabled (will skip during run)' : 'Node enabled', 'info');
    });
  }

  const methodSel = document.getElementById('insp-method');
  methodSel.value = node.request.method || 'GET';
  methodSel.addEventListener('change', () => { node.request.method = methodSel.value; refreshNodeCard(node.id); });

  const urlInput = document.getElementById('insp-url');
  urlInput.value = node.request.url || '';
  urlInput.addEventListener('input', () => { node.request.url = urlInput.value; refreshNodeCard(node.id); });

  const testStepBtn = document.getElementById('insp-test-step-btn');
  if (testStepBtn) {
    testStepBtn.addEventListener('click', () => runSingleNode(node.id));
  }

  const headersContainer = document.getElementById('insp-headers');
  buildKvEditor(headersContainer, node.request.headers, (obj) => { node.request.headers = obj; });
  document.getElementById('insp-add-header').addEventListener('click', () => headersContainer._addRow());

  const viewResultBtn = document.getElementById('insp-view-result');
  if (viewResultBtn) {
    viewResultBtn.addEventListener('click', () => showNodeResultDialog(node.id));
  }

  const cookiesContainer = document.getElementById('insp-cookies');
  buildKvEditor(cookiesContainer, node.request.cookies, (obj) => { node.request.cookies = obj; });
  document.getElementById('insp-add-cookie').addEventListener('click', () => cookiesContainer._addRow());

  const bodyInput = document.getElementById('insp-body');
  bodyInput.value = node.request.body || '';
  bodyInput.addEventListener('input', () => { node.request.body = bodyInput.value; });

  const extractContainer = document.getElementById('insp-extract');
  buildExtractEditor(extractContainer, node.extract, (rules) => { node.extract = rules; });
  document.getElementById('insp-add-extract').addEventListener('click', () => extractContainer._addRow());

  document.getElementById('insp-delete-node').addEventListener('click', () => deleteNode(node.id));
}

function renderSetvarInspector(insp, node) {
  node.vars = node.vars || [{ key: '', value: '' }];
  insp.innerHTML = `
    <div class="insp-label">Title</div>
    <input id="insp-title" />
    <label class="insp-checkbox-label" style="display:flex;align-items:center;gap:6px;font-size:12px;margin:8px 0 10px;cursor:pointer;color:var(--text);">
      <input type="checkbox" id="insp-disabled" ${node.disabled ? 'checked' : ''} />
      <span>Disable node (skip during run)</span>
    </label>
    <div class="insp-label">Variables</div>
    <div id="insp-vars"></div>
    <div style="display:flex;gap:6px;margin-top:6px;">
      <button class="btn-small insp-add-btn" id="insp-add-var">+ Variable</button>
      <button type="button" class="btn-small" id="insp-run-setvar-btn" title="Run only this variable node">&#9654; Run node</button>
    </div>
    <button class="btn-danger" id="insp-delete-node" style="margin-top:16px;width:100%">Delete node</button>
  `;

  const titleInput = document.getElementById('insp-title');
  titleInput.value = node.title || '';
  titleInput.addEventListener('input', () => { node.title = titleInput.value; refreshNodeCard(node.id); });

  const disInput = document.getElementById('insp-disabled');
  if (disInput) {
    disInput.addEventListener('change', () => {
      node.disabled = !!disInput.checked;
      refreshNodeCard(node.id);
      showToast(node.disabled ? 'Node disabled (will skip during run)' : 'Node enabled', 'info');
    });
  }

  const varsContainer = document.getElementById('insp-vars');
  buildVarListEditor(varsContainer, node.vars, (list) => { node.vars = list; refreshNodeCard(node.id); });
  document.getElementById('insp-add-var').addEventListener('click', () => varsContainer._addRow());

  const runSetvarBtn = document.getElementById('insp-run-setvar-btn');
  if (runSetvarBtn) {
    runSetvarBtn.addEventListener('click', () => runSingleNode(node.id));
  }

  document.getElementById('insp-delete-node').addEventListener('click', () => deleteNode(node.id));
}

function formatCodeNodeVariablesText(lastRun, nodeCode) {
  if (!lastRun || !lastRun.vars || !Object.keys(lastRun.vars).length) {
    return '(no variables in scope)';
  }

  // Determine modified variables: prefer explicit modified_vars from backend,
  // or fallback to detecting variable names that appear in the node's code.
  let modifiedVars = lastRun.modified_vars;
  if (!modifiedVars) {
    modifiedVars = {};
    const code = nodeCode || '';
    for (const [k, v] of Object.entries(lastRun.vars)) {
      if (code.includes(k)) {
        modifiedVars[k] = v;
      }
    }
  }

  const modEntries = Object.entries(modifiedVars);
  const allKeys = Object.keys(lastRun.vars);
  const unmodifiedKeys = allKeys.filter(k => !(k in modifiedVars));

  const lines = [];
  if (modEntries.length) {
    lines.push(...modEntries.map(([k, v]) => `${k} = ${JSON.stringify(v)}`));
  } else {
    lines.push('(no variables modified in this node)');
  }

  if (unmodifiedKeys.length) {
    lines.push('');
    lines.push('# In scope (unmodified, values hidden):');
    lines.push('# ' + unmodifiedKeys.join(', '));
  }

  return lines.join('\n');
}

function renderCodeInspector(insp, node) {
  node.code = node.code || DEFAULT_CODE_NODE_SNIPPET;

  const lastRun = lastRunResults[node.id];
  let runOutputHtml = '';
  if (lastRun) {
    if (lastRun.error) {
      runOutputHtml += `
        <div class="insp-label" style="color:var(--red);">Error</div>
        <pre class="resp-dialog-body" style="color:var(--red);max-height:160px;font-size:11px;margin-bottom:8px;white-space:pre-wrap;">${escHtml(lastRun.error)}</pre>
      `;
    }
    if (lastRun.output) {
      runOutputHtml += `
        <div class="insp-label">Output / Logs</div>
        <pre class="resp-dialog-body" style="max-height:160px;font-size:11px;margin-bottom:8px;white-space:pre-wrap;">${escHtml(lastRun.output)}</pre>
      `;
    }
    if (lastRun.vars && Object.keys(lastRun.vars).length) {
      const varText = formatCodeNodeVariablesText(lastRun, node.code);
      runOutputHtml += `
        <div class="insp-label">Variables in scope</div>
        <pre class="resp-dialog-headers" style="max-height:120px;font-size:11px;margin-bottom:8px;white-space:pre-wrap;">${escHtml(varText)}</pre>
      `;
    }
  }

  insp.innerHTML = `
    <div class="insp-label">Title</div>
    <input id="insp-title" />
    <label class="insp-checkbox-label" style="display:flex;align-items:center;gap:6px;font-size:12px;margin:8px 0 10px;cursor:pointer;color:var(--text);">
      <input type="checkbox" id="insp-disabled" ${node.disabled ? 'checked' : ''} />
      <span>Disable node (skip during run)</span>
    </label>
    <div class="insp-code-hint">
      <strong>Sandboxed Python Script:</strong><br/>
      &bull; <strong>Allowed imports:</strong> <code>import json</code>, <code>import bs4</code>, <code>from bs4 import BeautifulSoup</code> (other modules blocked).<br/>
      &bull; <strong>Injected Context:</strong><br/>
      &nbsp;&nbsp;&bull; <code>variables</code> <em>(dict)</em>: flow variables (read/write as <code>{{VAR}}</code> downstream)<br/>
      &nbsp;&nbsp;&bull; <code>headers</code> <em>(dict)</em> &amp; <code>cookies</code> <em>(dict)</em>: headers and cookies from prior request<br/>
      &nbsp;&nbsp;&bull; <code>json_data</code>: pre-parsed JSON response object (or <code>None</code>)<br/>
      &nbsp;&nbsp;&bull; <code>body</code> <em>(str)</em> &amp; <code>status</code> <em>(int)</em>: raw response body and HTTP code<br/>
      &nbsp;&nbsp;&bull; <code>response</code> / <code>resp</code>: helper with <code>.status_code</code>, <code>.ok</code>, <code>.text</code>, <code>.json()</code>, <code>.soup()</code><br/>
      &bull; <strong>Set Variables:</strong> <code>variables['KEY'] = val</code>, <code>result = {'KEY': val}</code>, <code>return {'KEY': val}</code>, or top-level <code>var = val</code>
    </div>
    <div class="insp-label" style="display:flex;justify-content:space-between;align-items:center;">
      <span>Python Code</span>
      <button type="button" class="btn-small" id="insp-run-code-btn" title="Run this code using preserved session and variables">&#9654; Run node</button>
    </div>
    <textarea class="insp-code-editor" id="insp-code" spellcheck="false" placeholder="# Complete python file or snippet&#10;import json&#10;..."></textarea>
    ${runOutputHtml}
    <button class="btn-danger" id="insp-delete-node" style="margin-top:16px;width:100%">Delete node</button>
  `;

  const titleInput = document.getElementById('insp-title');
  titleInput.value = node.title || '';
  titleInput.addEventListener('input', () => { node.title = titleInput.value; refreshNodeCard(node.id); });

  const disInput = document.getElementById('insp-disabled');
  if (disInput) {
    disInput.addEventListener('change', () => {
      node.disabled = !!disInput.checked;
      refreshNodeCard(node.id);
      showToast(node.disabled ? 'Node disabled (will skip during run)' : 'Node enabled', 'info');
    });
  }

  const codeArea = document.getElementById('insp-code');
  codeArea.value = node.code || '';
  codeArea.addEventListener('input', () => {
    node.code = codeArea.value;
    refreshNodeCard(node.id);
  });
  codeArea.addEventListener('keydown', (e) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      const start = codeArea.selectionStart;
      const end = codeArea.selectionEnd;
      const val = codeArea.value;
      if (e.shiftKey) {
        // Shift+Tab: dedent selected block
        const lineStart = val.lastIndexOf('\n', start - 1) + 1;
        const lineEnd = val.indexOf('\n', end);
        const effectiveEnd = lineEnd === -1 ? val.length : lineEnd;
        const selectedBlock = val.substring(lineStart, effectiveEnd);
        const dedented = selectedBlock.split('\n').map(line => line.replace(/^ {1,4}/, '')).join('\n');
        codeArea.value = val.substring(0, lineStart) + dedented + val.substring(effectiveEnd);
        codeArea.selectionStart = lineStart;
        codeArea.selectionEnd = lineStart + dedented.length;
      } else if (start !== end && val.substring(start, end).includes('\n')) {
        // Multi-line indent
        const lineStart = val.lastIndexOf('\n', start - 1) + 1;
        const lineEnd = val.indexOf('\n', end);
        const effectiveEnd = lineEnd === -1 ? val.length : lineEnd;
        const selectedBlock = val.substring(lineStart, effectiveEnd);
        const indented = selectedBlock.split('\n').map(line => '    ' + line).join('\n');
        codeArea.value = val.substring(0, lineStart) + indented + val.substring(effectiveEnd);
        codeArea.selectionStart = lineStart;
        codeArea.selectionEnd = lineStart + indented.length;
      } else {
        // Single cursor or single line indent
        codeArea.value = val.substring(0, start) + '    ' + val.substring(end);
        codeArea.selectionStart = codeArea.selectionEnd = start + 4;
      }
      node.code = codeArea.value;
      refreshNodeCard(node.id);
    }
  });

  const runCodeBtn = document.getElementById('insp-run-code-btn');
  if (runCodeBtn) {
    runCodeBtn.addEventListener('click', () => runSingleNode(node.id));
  }

  document.getElementById('insp-delete-node').addEventListener('click', () => deleteNode(node.id));
}

// ── Run ───────────────────────────────────────────────────────────────────

function clearNodeStatusClasses() {
  document.querySelectorAll('.flow-node').forEach(el => el.classList.remove('node-ok', 'node-fail', 'node-running'));
  document.querySelectorAll('.flow-node-status').forEach(el => {
    el.textContent = '';
    el.className = 'flow-node-status';
  });
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

// Apply a finished node's result to the canvas: ok/fail border + status badge,
// and cache it for the double-click detail dialog. Shared by both the
// real-time WebSocket path and the animated HTTP-fallback path.
function applyNodeResult(r) {
  const el = document.getElementById('node-' + r.id);
  if (el) {
    el.classList.remove('node-running');
    el.classList.add(r.ok ? 'node-ok' : 'node-fail');
  }

  let tagText, tagClass;
  if (r.stopped) { tagText = 'STOP'; tagClass = 'r-tag-fail'; }
  else if (r.skipped || r.disabled) { tagText = 'SKIP'; tagClass = 'r-tag-skip'; }
  else if (r.type === 'code') { tagText = r.ok ? 'CODE' : 'ERR'; tagClass = r.ok ? 'r-tag-code' : 'r-tag-fail'; }
  else if (r.type === 'setvar') { tagText = 'VAR'; tagClass = 'r-tag-var'; }
  else if (r.error) { tagText = 'ERR'; tagClass = 'r-tag-fail'; }
  else { tagText = String(r.status); tagClass = r.ok ? 'r-tag-ok' : 'r-tag-fail'; }

  const statusEl = document.getElementById('node-status-' + r.id);
  if (statusEl) {
    statusEl.textContent = tagText;
    statusEl.className = 'flow-node-status ' + tagClass;
    statusEl.title = 'Click node to view details';
  }

  lastRunResults[r.id] = r;
  if (selectedNodeId === r.id && !document.querySelector('#inspector input:focus, #inspector textarea:focus')) {
    renderInspector();
  }
}

function markNodeRunning(nodeId) {
  const el = document.getElementById('node-' + nodeId);
  if (el) {
    el.classList.add('node-running');
    el.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' });
  }
}

// Sequentially highlight each node as "running" before settling on its final
// ok/fail state, in the exact order the backend executed them. Used only as
// a fallback when the real-time WebSocket run isn't available — the run
// itself already finished server-side by the time we get `results`, but this
// still gives a clear step-by-step replay of what ran and in what order.
const RUN_STEP_MS = 450;

async function animateRunResults(results) {
  for (const r of results) {
    markNodeRunning(r.id);
    await sleep(RUN_STEP_MS);
    applyNodeResult(r);
  }
}

// ── Node response viewer dialog (double-click a node, or click a result row) ─

function closeNodeResultDialog() {
  const el = document.getElementById('node-result-dialog');
  if (el) el.remove();
  document.removeEventListener('keydown', onNodeResultDialogKeydown);
}

function onNodeResultDialogKeydown(e) {
  if (e.key === 'Escape') closeNodeResultDialog();
}

function showNodeResultDialog(nodeId) {
  const node = currentGraph.nodes.find(n => n.id === nodeId);
  const result = lastRunResults[nodeId];
  if (!result) {
    showToast('Run the flow first to see a response here', 'info');
    return;
  }
  closeNodeResultDialog();

  const backdrop = document.createElement('div');
  backdrop.id = 'node-result-dialog';
  backdrop.className = 'dialog-backdrop';

  let bodyHtml;
  let saveButtonHtml = '';
  let saveInfo = null;
  if (result.stopped) {
    bodyHtml = `<div class="insp-label">Status</div><pre class="resp-dialog-body">Execution was aborted by Emergency Stop.</pre>`;
  } else if (result.skipped || result.disabled) {
    bodyHtml = `<div class="insp-label">Status</div><pre class="resp-dialog-body">This node was disabled and skipped during execution.</pre>`;
  } else if (result.type === 'code') {
    let out = '';
    if (result.error) {
      out += `<div class="insp-label" style="color:var(--red);">Error</div><pre class="resp-dialog-body" style="color:var(--red);">${escHtml(result.error)}</pre>`;
    }
    if (result.output) {
      out += `<div class="insp-label">Output / Logs</div><pre class="resp-dialog-body">${escHtml(result.output)}</pre>`;
    }
    const varText = formatCodeNodeVariablesText(result, node ? node.code : '');
    out += `<div class="insp-label">Variables in scope</div><pre class="resp-dialog-headers" style="white-space:pre-wrap;">${escHtml(varText)}</pre>`;
    bodyHtml = out;
  } else if (result.type === 'setvar') {
    bodyHtml = `<div class="insp-label">Variables set</div><pre class="resp-dialog-body">${escHtml(JSON.stringify(result.vars || {}, null, 2))}</pre>`;
  } else if (result.error) {
    const reqMethod = result.request_method || (node && node.request && node.request.method) || 'GET';
    const reqUrl = result.request_url || (node && node.request && node.request.url) || '';
    const reqHeaders = result.request_headers || {};
    const reqHeaderLines = Object.entries(reqHeaders).map(([k, v]) => `${k}: ${v}`).join('\n');
    bodyHtml = `
      ${reqUrl ? `
        <div class="insp-label">Request</div>
        <pre class="resp-dialog-headers">${escHtml(reqMethod)} ${escHtml(reqUrl)}</pre>
      ` : ''}
      <div class="insp-label">Request Headers (Resolved)</div>
      <pre class="resp-dialog-headers">${escHtml(reqHeaderLines) || '(none)'}</pre>
      <div class="insp-label">Error</div>
      <pre class="resp-dialog-body">${escHtml(result.error)}</pre>
    `;
  } else {
    const reqMethod = result.request_method || (node && node.request && node.request.method) || 'GET';
    const reqUrl = result.request_url || (node && node.request && node.request.url) || '';
    const reqHeaders = result.request_headers || {};
    const reqHeaderLines = Object.entries(reqHeaders).map(([k, v]) => `${k}: ${v}`).join('\n');
    const headerLines = Object.entries(result.response_headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
    let bodyDisplay = result.response_body || '';
    try { bodyDisplay = JSON.stringify(JSON.parse(bodyDisplay), null, 2); } catch (_) {}

    let wireHtml = '';
    if (result.actual_request_headers && Object.keys(result.actual_request_headers).length) {
      const wireLines = Object.entries(result.actual_request_headers).map(([k, v]) => `${k}: ${v}`).join('\n');
      wireHtml = `
        <details class="resp-dialog-wire-details">
          <summary>All sent headers (wire)</summary>
          <pre class="resp-dialog-headers">${escHtml(wireLines)}</pre>
        </details>
      `;
    }

    bodyHtml = `
      ${reqUrl ? `
        <div class="insp-label">Request</div>
        <pre class="resp-dialog-headers">${escHtml(reqMethod)} ${escHtml(reqUrl)}</pre>
      ` : ''}
      <div class="insp-label">Request Headers (Resolved)</div>
      <pre class="resp-dialog-headers">${escHtml(reqHeaderLines) || '(none)'}</pre>
      ${wireHtml}
      <div class="insp-label">Response Headers</div>
      <pre class="resp-dialog-headers">${escHtml(headerLines) || '(none)'}</pre>
      <div class="insp-label">Response Body</div>
      <pre class="resp-dialog-body">${escHtml(bodyDisplay) || '(empty)'}</pre>
    `;

    const ctKey = findHeaderKey(result.response_headers, 'Content-Type');
    const cdKey = findHeaderKey(result.response_headers, 'Content-Disposition');
    const contentType = ctKey ? result.response_headers[ctKey] : '';
    const contentDisposition = cdKey ? result.response_headers[cdKey] : '';
    if (result.response_body_b64 && isDownloadableContentType(contentType, contentDisposition)) {
      const filename = filenameFromResponse(reqUrl, contentType, contentDisposition);
      saveInfo = { b64: result.response_body_b64, contentType, filename };
      saveButtonHtml = `<button class="btn-small resp-dialog-save" id="resp-dialog-save-btn" title="Save response body to a file">💾 Save file</button>`;
    }
  }

  const statusBadge = result.stopped
    ? 'Stopped'
    : ((result.skipped || result.disabled)
      ? 'Skipped (Disabled)'
      : (result.type === 'code'
        ? (result.error ? 'Code Error' : 'Code OK')
        : (result.type === 'request'
          ? (result.error ? 'Error' : (result.status + ' ' + (result.reason || '')))
          : 'Set Variable')));

  backdrop.innerHTML = `
    <div class="dialog dialog-auth resp-dialog">
      <button class="dialog-close" title="Close">&times;</button>
      <div class="dialog-title">${escHtml((node && node.title) || result.title || nodeId)}</div>
      <div class="dialog-subtitle ${result.ok ? 'r-ok' : 'r-fail'}">${escHtml(statusBadge)} ${saveButtonHtml}</div>
      ${bodyHtml}
    </div>
  `;
  document.body.appendChild(backdrop);

  backdrop.addEventListener('mousedown', e => { if (e.target === backdrop) closeNodeResultDialog(); });
  backdrop.querySelector('.dialog-close').addEventListener('click', closeNodeResultDialog);
  if (saveInfo) {
    backdrop.querySelector('#resp-dialog-save-btn').addEventListener('click', () => {
      saveBase64ToFile(saveInfo.b64, saveInfo.contentType, saveInfo.filename);
    });
  }
  document.addEventListener('keydown', onNodeResultDialogKeydown);
}

// ── Run history dialog (per-flow, persisted server-side) ────────────────────

function closeRunHistoryDialog() {
  const el = document.getElementById('run-history-dialog');
  if (el) el.remove();
  document.removeEventListener('keydown', onRunHistoryDialogKeydown);
}

function onRunHistoryDialogKeydown(e) {
  if (e.key === 'Escape') closeRunHistoryDialog();
}

function formatServerTimestamp(s) {
  if (!s) return '';
  // SQLite `datetime('now')` returns "YYYY-MM-DD HH:MM:SS" in UTC.
  const iso = s.includes('T') ? s : s.replace(' ', 'T') + 'Z';
  const d = new Date(iso);
  return isNaN(d.getTime()) ? s : d.toLocaleString();
}

async function showRunHistoryDialog() {
  if (!currentFlowId) {
    showToast('Save the flow first to keep run history', 'info');
    return;
  }
  const r = await apiFetch('/api/flows/' + currentFlowId + '/runs');
  if (!r.ok) { showToast('Failed to load run history', 'error'); return; }
  const runs = await r.json();

  closeRunHistoryDialog();
  closeNodeResultDialog();

  const backdrop = document.createElement('div');
  backdrop.id = 'run-history-dialog';
  backdrop.className = 'dialog-backdrop';

  const rows = runs.length
    ? runs.map(run => `
        <div class="history-item" data-run-id="${run.id}" title="Click to load this run onto the canvas">
          <span class="history-badge ${run.ok ? 'r-ok' : 'r-fail'}">${run.ok ? 'OK' : 'FAIL'}</span>
          <span class="history-when">${escHtml(formatServerTimestamp(run.started_at))}</span>
        </div>
      `).join('')
    : '<div class="inspector-empty">No runs yet — click Run to execute this flow.</div>';

  backdrop.innerHTML = `
    <div class="dialog dialog-auth history-dialog">
      <button class="dialog-close" title="Close">&times;</button>
      <div class="dialog-title">Run History — ${escHtml(currentFlowName)}</div>
      <div class="history-list">${rows}</div>
      ${runs.length ? '<button class="btn-small history-clear-btn">Clear history</button>' : ''}
    </div>
  `;
  document.body.appendChild(backdrop);

  backdrop.addEventListener('mousedown', e => { if (e.target === backdrop) closeRunHistoryDialog(); });
  backdrop.querySelector('.dialog-close').addEventListener('click', closeRunHistoryDialog);
  backdrop.querySelectorAll('.history-item').forEach(el => {
    el.addEventListener('click', () => loadRunIntoCanvas(Number(el.dataset.runId)));
  });
  const clearBtn = backdrop.querySelector('.history-clear-btn');
  if (clearBtn) {
    clearBtn.addEventListener('click', async () => {
      if (!window.confirm('Delete all run history for this flow?')) return;
      await apiFetch('/api/flows/' + currentFlowId + '/runs', { method: 'DELETE' });
      closeRunHistoryDialog();
      showToast('Run history cleared', 'info');
    });
  }
  document.addEventListener('keydown', onRunHistoryDialogKeydown);
}

async function loadRunIntoCanvas(runId) {
  const r = await apiFetch('/api/flows/' + currentFlowId + '/runs/' + runId);
  if (!r.ok) { showToast('Failed to load run', 'error'); return; }
  const run = await r.json();
  closeRunHistoryDialog();
  clearNodeStatusClasses();
  lastRunResults = {};
  (run.results || []).forEach(applyNodeResult);
  showToast('Loaded run from ' + formatServerTimestamp(run.started_at), 'info');
}

// ── Preserved session & partial/targeted runs ──────────────────────────────

function decodeBase64ToUtf8(b64) {
  if (!b64 || typeof b64 !== 'string') return null;
  try {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new TextDecoder('utf-8', { fatal: false }).decode(bytes);
  } catch {
    return null;
  }
}

function collectPreservedSessionState(targetNodeId) {
  const vars = {};
  const cookies = {};
  const headers = {};
  let body = '';
  let status = 0;

  // If a target node is specified, find its immediate predecessor or closest upstream node
  let preferredRes = null;
  if (targetNodeId && currentGraph && Array.isArray(currentGraph.edges)) {
    const visited = new Set();
    const queue = [targetNodeId];
    while (queue.length > 0 && !preferredRes) {
      const curId = queue.shift();
      const inEdges = currentGraph.edges.filter(e => e.to === curId);
      for (const e of inEdges) {
        if (!visited.has(e.from)) {
          visited.add(e.from);
          const r = lastRunResults[e.from];
          if (r && (r.response_body || r.response_body_b64 || r.type === 'request')) {
            preferredRes = r;
            break;
          }
          queue.push(e.from);
        }
      }
    }
  }

  // 1. Variables accumulated from prior runs
  for (const res of Object.values(lastRunResults)) {
    if (res && res.vars) Object.assign(vars, res.vars);
  }

  // 2. Body and status: prefer upstream predecessor if found, otherwise latest response
  if (preferredRes) {
    if (preferredRes.response_body_b64) {
      const full = decodeBase64ToUtf8(preferredRes.response_body_b64);
      body = (full && full.length >= (preferredRes.response_body || '').length) ? full : (preferredRes.response_body || '');
    } else if (preferredRes.response_body) {
      body = preferredRes.response_body;
    }
    if (preferredRes.status) status = preferredRes.status;
  } else {
    for (const res of Object.values(lastRunResults)) {
      if (res && res.response_body_b64) {
        const full = decodeBase64ToUtf8(res.response_body_b64);
        body = (full && full.length >= (res.response_body || '').length) ? full : (res.response_body || '');
      } else if (res && res.response_body) {
        body = res.response_body;
      }
      if (res && res.status) status = res.status;
    }
  }

  // 3. Cookies accumulated from session_cookies or response_cookies
  for (const res of Object.values(lastRunResults)) {
    if (res && res.session_cookies) {
      Object.assign(cookies, res.session_cookies);
    }
    if (res && res.response_cookies) {
      Object.assign(cookies, res.response_cookies);
    }
    if (res && res.response_headers) {
      for (const [k, v] of Object.entries(res.response_headers)) {
        if (k.toLowerCase() === 'set-cookie') {
          const parts = String(v).split(/[,;]/);
          for (const part of parts) {
            const eq = part.indexOf('=');
            if (eq > 0) {
              const ck = part.slice(0, eq).trim();
              const cv = part.slice(eq + 1).trim();
              if (ck && !['path', 'domain', 'expires', 'max-age', 'samesite', 'secure', 'httponly'].includes(ck.toLowerCase())) {
                cookies[ck] = cv;
              }
            }
          }
        }
      }
    }
  }

  // 4. Persistent session headers (e.g. Authorization, X-API-KEY) and response headers
  const nonPersistent = new Set(['content-type', 'content-length', 'content-md5', 'host', 'transfer-encoding']);
  for (const res of Object.values(lastRunResults)) {
    if (res && res.session_headers) {
      Object.assign(headers, res.session_headers);
    } else if (res && res.request_headers) {
      for (const [k, v] of Object.entries(res.request_headers)) {
        if (!nonPersistent.has(k.toLowerCase())) {
          headers[k] = v;
        }
      }
    }
  }
  const respHeaderSource = preferredRes || Object.values(lastRunResults).reverse().find(r => r && r.response_headers);
  if (respHeaderSource && respHeaderSource.response_headers) {
    Object.assign(headers, respHeaderSource.response_headers);
  }

  return { vars, cookies, headers, body, status };
}

async function runSingleNode(nodeId) {
  if (!loggedIn) return;
  const node = currentGraph.nodes.find(n => n.id === nodeId);
  if (!node) return;

  _flowRunning = true;
  const runBtn = document.getElementById('run-btn');
  const stopBtn = document.getElementById('stop-btn');
  if (runBtn) runBtn.classList.add('hidden');
  if (stopBtn) stopBtn.classList.remove('hidden');

  const preserved = collectPreservedSessionState(nodeId);
  const cCount = Object.keys(preserved.cookies).length;
  const vCount = Object.keys(preserved.vars).length;
  showToast(`Running "${node.title || nodeId}" with preserved session (${cCount} cookies, ${vCount} vars)…`, 'info');

  const payload = {
    graph: { nodes: currentGraph.nodes, edges: currentGraph.edges },
    vars: preserved.vars,
    env_vars: await getEnvVarsMapAsync(),
    initial_cookies: preserved.cookies,
    initial_headers: preserved.headers,
    initial_body: preserved.body,
    initial_status: preserved.status,
    target_node_id: nodeId,
    flow_id: currentFlowId,
    flow_name: currentFlowName,
    use_proxy: document.getElementById('opt-proxy').checked,
    proxy_url: _settings.proxy_url || '',
    proxy_user: _settings.proxy_user || '',
    proxy_pass: _settings.proxy_pass || '',
    use_ntlm: document.getElementById('opt-ntlm').checked,
    ntlm_user: localStorage.getItem('curlix:auth-ntid') || '',
    ntlm_pass: localStorage.getItem('curlix:auth-password') || '',
    use_kerberos: document.getElementById('opt-kerberos').checked,
  };

  markNodeRunning(nodeId);
  try {
    const streamed = await runFlowRealtime(payload);
    if (!streamed && _flowRunning) await runFlowFallback(payload);
    const res = lastRunResults[nodeId];
    if (res) {
      showToast(`Node "${node.title || nodeId}" finished: ${res.ok ? 'OK' : 'FAIL'} ${res.status || ''}`, res.ok ? 'success' : 'error');
    }
  } catch (err) {
    showToast('Failed to run node: ' + err.message, 'error');
  } finally {
    _flowRunning = false;
    _currentFlowWs = null;
    _currentFlowAbort = null;
    if (stopBtn) stopBtn.classList.add('hidden');
    if (runBtn) {
      runBtn.classList.remove('hidden');
      runBtn.disabled = false;
      runBtn.innerHTML = '&#9654; Run';
    }
    const el = document.getElementById('node-' + nodeId);
    if (el) el.classList.remove('node-running');
    if (selectedNodeId === nodeId) renderInspector();
  }
}

async function runFlowFromNode(nodeId) {
  if (!loggedIn) return;
  const node = currentGraph.nodes.find(n => n.id === nodeId);
  if (!node) return;

  const preserved = collectPreservedSessionState(nodeId);
  const cCount = Object.keys(preserved.cookies).length;
  showToast(`Running from "${node.title || nodeId}" with preserved session (${cCount} cookies)…`, 'info');

  const payload = {
    graph: { nodes: currentGraph.nodes, edges: currentGraph.edges },
    vars: preserved.vars,
    env_vars: await getEnvVarsMapAsync(),
    initial_cookies: preserved.cookies,
    initial_headers: preserved.headers,
    initial_body: preserved.body,
    initial_status: preserved.status,
    start_node_id: nodeId,
    flow_id: currentFlowId,
    flow_name: currentFlowName,
    use_proxy: document.getElementById('opt-proxy').checked,
    proxy_url: _settings.proxy_url || '',
    proxy_user: _settings.proxy_user || '',
    proxy_pass: _settings.proxy_pass || '',
    use_ntlm: document.getElementById('opt-ntlm').checked,
    ntlm_user: localStorage.getItem('curlix:auth-ntid') || '',
    ntlm_pass: localStorage.getItem('curlix:auth-password') || '',
    use_kerberos: document.getElementById('opt-kerberos').checked,
  };

  _flowRunning = true;
  const runBtn = document.getElementById('run-btn');
  const stopBtn = document.getElementById('stop-btn');
  if (runBtn) runBtn.classList.add('hidden');
  if (stopBtn) stopBtn.classList.remove('hidden');

  try {
    const streamed = await runFlowRealtime(payload);
    if (!streamed && _flowRunning) await runFlowFallback(payload);
  } catch (err) {
    if (_flowRunning) showToast('Run failed: ' + err.message, 'error');
  } finally {
    _flowRunning = false;
    _currentFlowWs = null;
    _currentFlowAbort = null;
    if (stopBtn) stopBtn.classList.add('hidden');
    if (runBtn) {
      runBtn.classList.remove('hidden');
      runBtn.disabled = false;
      runBtn.innerHTML = '&#9654; Run';
    }
  }
}

let _currentFlowWs = null;
let _currentFlowAbort = null;
let _flowRunning = false;

async function stopFlow() {
  if (!_flowRunning) return;
  _flowRunning = false;
  showToast('Emergency stop requested — halting flow…', 'error');

  if (_currentFlowWs) {
    try {
      _currentFlowWs.send(JSON.stringify({ action: 'stop' }));
      _currentFlowWs.close(1000, 'User stopped');
    } catch (_) {}
    _currentFlowWs = null;
  }
  if (_currentFlowAbort) {
    try { _currentFlowAbort.abort(); } catch (_) {}
    _currentFlowAbort = null;
  }

  const stopUrl = currentFlowId ? ('/api/flows/' + currentFlowId + '/stop') : '/api/flows/stop';
  apiFetch(stopUrl, { method: 'POST' }).catch(() => {});

  document.querySelectorAll('.flow-node.node-running').forEach(el => {
    el.classList.remove('node-running');
    el.classList.add('node-fail');
  });

  const runBtn = document.getElementById('run-btn');
  const stopBtn = document.getElementById('stop-btn');
  if (stopBtn) stopBtn.classList.add('hidden');
  if (runBtn) {
    runBtn.classList.remove('hidden');
    runBtn.disabled = false;
    runBtn.innerHTML = '&#9654; Run';
  }
}

async function runFlow() {
  if (!loggedIn) return;
  _flowRunning = true;
  const runBtn = document.getElementById('run-btn');
  const stopBtn = document.getElementById('stop-btn');
  if (runBtn) runBtn.classList.add('hidden');
  if (stopBtn) stopBtn.classList.remove('hidden');
  clearNodeStatusClasses();
  lastRunResults = {};

  const payload = {
    graph: { nodes: currentGraph.nodes, edges: currentGraph.edges },
    vars: {},
    env_vars: await getEnvVarsMapAsync(),
    flow_id: currentFlowId,
    flow_name: currentFlowName,
    use_proxy: document.getElementById('opt-proxy').checked,
    proxy_url: _settings.proxy_url || '',
    proxy_user: _settings.proxy_user || '',
    proxy_pass: _settings.proxy_pass || '',
    use_ntlm: document.getElementById('opt-ntlm').checked,
    ntlm_user: localStorage.getItem('curlix:auth-ntid') || '',
    ntlm_pass: localStorage.getItem('curlix:auth-password') || '',
    use_kerberos: document.getElementById('opt-kerberos').checked,
  };

  try {
    const streamed = await runFlowRealtime(payload);
    if (!streamed && _flowRunning) await runFlowFallback(payload);
  } catch (e) {
    if (_flowRunning) showToast('Run failed: ' + e.message, 'error');
  } finally {
    _flowRunning = false;
    _currentFlowWs = null;
    _currentFlowAbort = null;
    if (stopBtn) stopBtn.classList.add('hidden');
    if (runBtn) {
      runBtn.classList.remove('hidden');
      runBtn.disabled = false;
      runBtn.innerHTML = '&#9654; Run';
    }
  }
}

// Real-time run over a WebSocket: the server streams `node_start`/`node_done`
// as each node actually executes, so the canvas animation reflects the true
// execution timing instead of a post-hoc replay. Resolves `true` if the
// stream connected and ran (even if the flow itself failed/erred — that's
// still a successful *transport*), or `false` if the socket never connected
// so the caller should fall back to the plain HTTP run.
function runFlowRealtime(payload) {
  return new Promise(resolve => {
    let settled = false;
    let connected = false;
    const finish = (ok) => {
      _currentFlowWs = null;
      if (!settled) { settled = true; resolve(ok); }
    };

    let ws;
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(proto + '//' + location.host + '/api/flows/run-ws');
      _currentFlowWs = ws;
    } catch (e) {
      finish(false);
      return;
    }

    // If the connection doesn't even open promptly (e.g. a corporate proxy
    // blocking WebSocket upgrades), give up and let the caller fall back.
    const connectTimeout = setTimeout(() => { if (!connected) { ws.close(); finish(false); } }, 4000);

    ws.addEventListener('open', () => {
      connected = true;
      clearTimeout(connectTimeout);
      ws.send(JSON.stringify(payload));
    });

    ws.addEventListener('message', ev => {
      if (!_flowRunning) return;
      let evt;
      try { evt = JSON.parse(ev.data); } catch (e) { return; }
      if (evt.event === 'node_start') {
        markNodeRunning(evt.id);
      } else if (evt.event === 'node_done') {
        applyNodeResult(evt);
      } else if (evt.event === 'error') {
        showToast('Run error: ' + (evt.detail || 'unknown error'), 'error');
      } else if (evt.event === 'done') {
        finish(true);
        ws.close();
      }
    });

    ws.addEventListener('close', () => { clearTimeout(connectTimeout); finish(connected); });
    ws.addEventListener('error', () => { clearTimeout(connectTimeout); finish(false); });
  });
}

// HTTP fallback (no WebSocket support/available): run the flow in one shot,
// then replay the results sequentially onto the canvas.
async function runFlowFallback(payload) {
  _currentFlowAbort = new AbortController();
  const r = await fetch('/api/flows/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal: _currentFlowAbort.signal,
  });
  if (!r.ok) {
    const detail = await r.text();
    throw new Error(detail);
  }
  const data = await r.json();
  if (_flowRunning) {
    await animateRunResults(data.results || []);
  }
}

// ── Export / Import ────────────────────────────────────────────────────────

function exportFlow() {
  if (!currentFlowId) {
    showToast('Save the flow first to export it', 'error');
    return;
  }
  apiFetch('/api/flows/export/' + currentFlowId)
    .then(r => r.json())
    .then(data => {
      const json = JSON.stringify(data, null, 2);
      const blob = new Blob([json], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = (data.name || 'flow').replace(/[^a-zA-Z0-9_-]/g, '_') + '.json';
      a.click();
      URL.revokeObjectURL(a.href);
      showToast('Flow exported', 'success');
    })
    .catch(e => showToast('Export failed: ' + e.message, 'error'));
}

function importFlows() {
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.json';
  input.onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const data = JSON.parse(text);
      // Single flow object {flow_id, name, graph} → wrap in array
      if (data.name && data.graph) {
        data = { flows: [data] };
      }
      if (!data.flows || !Array.isArray(data.flows)) {
        showToast('Invalid flow file format', 'error');
        return;
      }
      const r = await apiFetch('/api/flows/import', { method: 'POST', body: JSON.stringify(data) });
      if (!r.ok) { showToast('Import failed', 'error'); return; }
      const result = await r.json();
      await loadFlowsList();
      if (result.imported && result.imported.length) {
        document.getElementById('flow-select').value = String(result.imported[0].id);
        await loadFlow(result.imported[0].id);
      }
      showToast('Imported ' + result.imported.length + ' flow(s)', 'success');
    } catch (err) {
      showToast('Import failed: ' + err.message, 'error');
    }
  };
  input.click();
}

// ── Resizable & Undockable Property Inspector ───────────────────────────────

let _isUndocked = false;

function initInspectorDockAndResize() {
  const inspector = document.getElementById('inspector');
  const resizer = document.getElementById('inspector-resizer');
  const dockBtn = document.getElementById('insp-dock-toggle-btn');
  const closeBtn = document.getElementById('insp-close-btn');
  const headerBar = document.getElementById('insp-header-bar');
  if (!inspector || !resizer) return;

  // 1. Restore saved width
  const savedWidth = localStorage.getItem('curlix:flow-insp-width');
  if (savedWidth && Number(savedWidth) >= 260) {
    inspector.style.width = savedWidth + 'px';
  }

  // 2. Restore undocked state
  const savedUndocked = localStorage.getItem('curlix:flow-insp-undocked') === '1';
  if (savedUndocked) {
    setInspectorUndocked(true, false);
    const savedPos = localStorage.getItem('curlix:flow-insp-pos');
    if (savedPos) {
      try {
        const p = JSON.parse(savedPos);
        if (p.x !== undefined && p.y !== undefined) {
          inspector.style.left = Math.max(10, Math.min(window.innerWidth - 100, p.x)) + 'px';
          inspector.style.top = Math.max(10, Math.min(window.innerHeight - 100, p.y)) + 'px';
          inspector.style.right = 'auto';
        }
      } catch (_) {}
    }
    const savedH = localStorage.getItem('curlix:flow-insp-height');
    if (savedH) inspector.style.height = savedH + 'px';
  }

  // 3. Resizer dragging (when docked)
  let isResizing = false;
  let startX, startWidth;

  resizer.addEventListener('mousedown', (e) => {
    if (_isUndocked) return;
    isResizing = true;
    startX = e.clientX;
    startWidth = inspector.getBoundingClientRect().width;
    resizer.classList.add('resizing');
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMouseMove = (ev) => {
      if (!isResizing) return;
      const dx = startX - ev.clientX;
      const newWidth = Math.max(260, Math.min(window.innerWidth * 0.8, startWidth + dx));
      inspector.style.width = newWidth + 'px';
    };

    const onMouseUp = () => {
      if (!isResizing) return;
      isResizing = false;
      resizer.classList.remove('resizing');
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      localStorage.setItem('curlix:flow-insp-width', String(inspector.offsetWidth));
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
    };

    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
  });

  // 4. Dock / Undock toggle
  if (dockBtn) {
    dockBtn.addEventListener('click', () => {
      setInspectorUndocked(!_isUndocked);
    });
  }

  // 5. Close button
  if (closeBtn) {
    closeBtn.addEventListener('click', () => {
      selectNode(null);
    });
  }

  // 6. Window dragging (when undocked)
  if (headerBar) {
    let isDraggingWin = false;
    let dragOffsetX = 0, dragOffsetY = 0;

    headerBar.addEventListener('mousedown', (e) => {
      if (!_isUndocked) return;
      if (e.target.closest('.insp-header-btn')) return;
      isDraggingWin = true;
      const rect = inspector.getBoundingClientRect();
      dragOffsetX = e.clientX - rect.left;
      dragOffsetY = e.clientY - rect.top;

      const onWinMouseMove = (ev) => {
        if (!isDraggingWin) return;
        const newLeft = Math.max(0, Math.min(window.innerWidth - 80, ev.clientX - dragOffsetX));
        const newTop = Math.max(0, Math.min(window.innerHeight - 60, ev.clientY - dragOffsetY));
        inspector.style.left = newLeft + 'px';
        inspector.style.top = newTop + 'px';
        inspector.style.right = 'auto';
      };

      const onWinMouseUp = () => {
        if (!isDraggingWin) return;
        isDraggingWin = false;
        document.removeEventListener('mousemove', onWinMouseMove);
        document.removeEventListener('mouseup', onWinMouseUp);
        localStorage.setItem('curlix:flow-insp-pos', JSON.stringify({
          x: parseInt(inspector.style.left, 10),
          y: parseInt(inspector.style.top, 10),
        }));
      };

      document.addEventListener('mousemove', onWinMouseMove);
      document.addEventListener('mouseup', onWinMouseUp);
    });
  }

  // 7. Track resize in undocked mode to save size
  new ResizeObserver(() => {
    if (_isUndocked && inspector.offsetHeight > 100) {
      localStorage.setItem('curlix:flow-insp-width', String(inspector.offsetWidth));
      localStorage.setItem('curlix:flow-insp-height', String(inspector.offsetHeight));
    }
  }).observe(inspector);
}

function setInspectorUndocked(undocked, showNotification = true) {
  _isUndocked = undocked;
  const inspector = document.getElementById('inspector');
  const resizer = document.getElementById('inspector-resizer');
  const dockBtn = document.getElementById('insp-dock-toggle-btn');
  if (!inspector) return;

  if (undocked) {
    inspector.classList.add('undocked');
    if (resizer) resizer.classList.add('hidden');
    if (dockBtn) {
      dockBtn.innerHTML = '&#x2199;';
      dockBtn.title = 'Dock to sidebar';
    }
    if (!inspector.style.left && !inspector.style.top) {
      inspector.style.top = '95px';
      inspector.style.right = '35px';
      inspector.style.left = 'auto';
    }
    localStorage.setItem('curlix:flow-insp-undocked', '1');
    if (showNotification) showToast('Inspector undocked — drag header to move, edge to resize', 'info');
  } else {
    inspector.classList.remove('undocked');
    inspector.style.left = '';
    inspector.style.top = '';
    inspector.style.right = '';
    inspector.style.height = '';
    const savedW = localStorage.getItem('curlix:flow-insp-width');
    inspector.style.width = (savedW && Number(savedW) >= 260) ? (savedW + 'px') : '360px';
    if (resizer) resizer.classList.remove('hidden');
    if (dockBtn) {
      dockBtn.innerHTML = '&#x29c9;';
      dockBtn.title = 'Undock into floating window';
    }
    localStorage.setItem('curlix:flow-insp-undocked', '0');
    if (showNotification) showToast('Inspector docked to sidebar', 'info');
  }
}

initInspectorDockAndResize();
