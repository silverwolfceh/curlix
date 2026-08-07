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
  let b64 = sessionStorage.getItem('curlix:env-key') || localStorage.getItem('curlix:env-key');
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

function addNode(type) {
  const id = 'n' + (++_nodeIdCounter);
  const idx = currentGraph.nodes.length;
  const node = {
    id, type,
    x: 60 + (idx % 5) * 240, y: 60 + Math.floor(idx / 5) * 160,
    title: type === 'request' ? 'New Request' : 'Set Variables',
  };
  if (type === 'request') {
    node.request = { method: 'GET', url: '', headers: {}, cookies: {}, body: '' };
    node.extract = [];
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
  const badge = node.type === 'request' ? 'Request' : 'Set Var';
  div.querySelector('.flow-node-title').textContent = node.title || badge;
  const preview = node.type === 'request'
    ? (node.request?.method || 'GET') + ' ' + (node.request?.url || '(no url)')
    : ((node.vars || []).map(v => v.key).filter(Boolean).join(', ') || 'no variables');
  div.querySelector('.flow-node-body').textContent = preview;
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

  const menu = document.createElement('div');
  menu.id = 'node-context-menu';
  menu.className = 'flow-context-menu';
  menu.innerHTML = `
    <button data-action="duplicate">⧉ Duplicate</button>
    <button data-action="delete">🗑 Delete</button>
  `;
  document.body.appendChild(menu);

  // Position within viewport bounds.
  const maxX = window.innerWidth - menu.offsetWidth - 8;
  const maxY = window.innerHeight - menu.offsetHeight - 8;
  menu.style.left = Math.min(e.clientX, Math.max(0, maxX)) + 'px';
  menu.style.top = Math.min(e.clientY, Math.max(0, maxY)) + 'px';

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

function buildExtractEditor(container, rules, onUpdate) {
  container.innerHTML = '';
  function addRow(r) {
    const row = document.createElement('div');
    row.className = 'insp-row';
    row.innerHTML = `
      <input placeholder="VAR_NAME" style="flex:1" />
      <select style="max-width:74px">
        <option value="body">body</option>
        <option value="header">header</option>
        <option value="regex">regex</option>
        <option value="status">status</option>
      </select>
      <input placeholder="expr e.g. $.token" style="flex:1.4" />
      <button class="btn-remove" title="Remove">&times;</button>
    `;
    const inputs = row.querySelectorAll('input');
    const sel = row.querySelector('select');
    inputs[0].value = r.var || '';
    sel.value = r.from || 'body';
    inputs[1].value = r.expr || '';
    const sync = () => onUpdate(collect());
    inputs[0].addEventListener('input', sync);
    sel.addEventListener('change', sync);
    inputs[1].addEventListener('input', sync);
    row.querySelector('.btn-remove').addEventListener('click', () => { row.remove(); onUpdate(collect()); });
    container.appendChild(row);
  }
  function collect() {
    const out = [];
    container.querySelectorAll('.insp-row').forEach(row => {
      const inputs = row.querySelectorAll('input');
      const sel = row.querySelector('select');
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
  const insp = document.getElementById('inspector');
  const node = currentGraph.nodes.find(n => n.id === selectedNodeId);
  if (!node) {
    insp.innerHTML = '<div class="inspector-empty">Select a node to edit it.</div>';
    return;
  }
  if (node.type === 'request') renderRequestInspector(insp, node);
  else renderSetvarInspector(insp, node);
}

function renderRequestInspector(insp, node) {
  node.request = node.request || { method: 'GET', url: '', headers: {}, cookies: {}, body: '' };
  node.extract = node.extract || [];
  const methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];

  insp.innerHTML = `
    <div class="insp-label">Title</div>
    <input id="insp-title" />
    <div class="insp-label">Method &amp; URL</div>
    <div class="insp-row">
      <select id="insp-method" style="max-width:96px">
        ${methods.map(m => `<option value="${m}">${m}</option>`).join('')}
      </select>
      <input id="insp-url" placeholder="https://... or {{BASE}}/path" />
    </div>
    <div class="insp-label">Headers</div>
    <div id="insp-headers"></div>
    <button class="btn-small insp-add-btn" id="insp-add-header">+ Header</button>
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

  const methodSel = document.getElementById('insp-method');
  methodSel.value = node.request.method || 'GET';
  methodSel.addEventListener('change', () => { node.request.method = methodSel.value; refreshNodeCard(node.id); });

  const urlInput = document.getElementById('insp-url');
  urlInput.value = node.request.url || '';
  urlInput.addEventListener('input', () => { node.request.url = urlInput.value; refreshNodeCard(node.id); });

  const headersContainer = document.getElementById('insp-headers');
  buildKvEditor(headersContainer, node.request.headers, (obj) => { node.request.headers = obj; });
  document.getElementById('insp-add-header').addEventListener('click', () => headersContainer._addRow());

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
    <div class="insp-label">Variables</div>
    <div id="insp-vars"></div>
    <button class="btn-small insp-add-btn" id="insp-add-var">+ Variable</button>
    <button class="btn-danger" id="insp-delete-node" style="margin-top:16px;width:100%">Delete node</button>
  `;

  const titleInput = document.getElementById('insp-title');
  titleInput.value = node.title || '';
  titleInput.addEventListener('input', () => { node.title = titleInput.value; refreshNodeCard(node.id); });

  const varsContainer = document.getElementById('insp-vars');
  buildVarListEditor(varsContainer, node.vars, (list) => { node.vars = list; refreshNodeCard(node.id); });
  document.getElementById('insp-add-var').addEventListener('click', () => varsContainer._addRow());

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
  if (r.type === 'setvar') { tagText = 'VAR'; tagClass = 'r-tag-var'; }
  else if (r.error) { tagText = 'ERR'; tagClass = 'r-tag-fail'; }
  else { tagText = String(r.status); tagClass = r.ok ? 'r-tag-ok' : 'r-tag-fail'; }

  const statusEl = document.getElementById('node-status-' + r.id);
  if (statusEl) {
    statusEl.textContent = tagText;
    statusEl.className = 'flow-node-status ' + tagClass;
    statusEl.title = 'Click node to view details';
  }

  lastRunResults[r.id] = r;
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
  if (result.type === 'setvar') {
    bodyHtml = `<div class="insp-label">Variables set</div><pre class="resp-dialog-body">${escHtml(JSON.stringify(result.vars || {}, null, 2))}</pre>`;
  } else if (result.error) {
    bodyHtml = `<div class="insp-label">Error</div><pre class="resp-dialog-body">${escHtml(result.error)}</pre>`;
  } else {
    const headerLines = Object.entries(result.response_headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
    let bodyDisplay = result.response_body || '';
    try { bodyDisplay = JSON.stringify(JSON.parse(bodyDisplay), null, 2); } catch (_) {}
    bodyHtml = `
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
      const reqUrl = (node && node.request && node.request.url) || '';
      const filename = filenameFromResponse(reqUrl, contentType, contentDisposition);
      saveInfo = { b64: result.response_body_b64, contentType, filename };
      saveButtonHtml = `<button class="btn-small resp-dialog-save" id="resp-dialog-save-btn" title="Save response body to a file">💾 Save file</button>`;
    }
  }

  const statusBadge = result.type === 'request'
    ? (result.error ? 'Error' : (result.status + ' ' + (result.reason || '')))
    : 'Set Variable';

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

async function runFlow() {
  if (!loggedIn) return;
  const btn = document.getElementById('run-btn');
  btn.disabled = true;
  btn.textContent = 'Running…';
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
    if (!streamed) await runFlowFallback(payload);
  } catch (e) {
    showToast('Run failed: ' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerHTML = '&#9654; Run';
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
    const finish = (ok) => { if (!settled) { settled = true; resolve(ok); } };

    let ws;
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(proto + '//' + location.host + '/api/flows/run-ws');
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
  const r = await apiFetch('/api/flows/run', { method: 'POST', body: JSON.stringify(payload) });
  if (!r.ok) {
    const detail = await r.text();
    throw new Error(detail);
  }
  const data = await r.json();
  await animateRunResults(data.results || []);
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
