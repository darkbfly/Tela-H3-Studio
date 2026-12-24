/* ============================================================================
 * Tela Studio Core Binding Engine, Action Router, Theme & Sticky/HW Layout
 * ========================================================================== */

import {
  store,
  state,
  VIDEO_SIZES,
  IMAGE_SIZES,
  HW_DOCK_STORAGE_KEY,
} from './store-schema.js';

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

export function numOr(raw, fallback) {
  if (raw === '' || raw === null || raw === undefined) return fallback;
  const n = Number(raw);
  return Number.isNaN(n) ? fallback : n;
}

export function toast(m) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = m;
  el.classList.add('show');
  clearTimeout(window._tt);
  window._tt = setTimeout(() => el.classList.remove('show'), 2600);
}

export function setTxt(id, v) {
  const el = document.getElementById(id);
  if (el) el.textContent = v;
}

export function setFieldHint(id, msg, level = '') {
  const el = document.getElementById(id);
  if (!el) return;
  if (!msg) {
    el.textContent = '';
    el.className = 'field-hint hidden';
  } else {
    el.textContent = msg;
    el.className = 'field-hint' + (level ? ' ' + level : '');
  }
}

export const BindingEngine = {
  // Guard 1: Skip overwriting inputs currently focused by the user
  isFocused(el) {
    return typeof document !== 'undefined' && !!el && document.activeElement === el;
  },

  // Guard 2: Protect <select> values when an option is missing instead of coercing to ""
  setSelectValue(elOrId, val, opts = {}) {
    const el = typeof elOrId === 'string' ? document.getElementById(elOrId) : elOrId;
    if (!el) return false;
    const s = String(val ?? '');
    const options = el.options ? [...el.options] : [];
    if (options.length === 0) {
      if (opts.requireExistingOption) return false;
      el.value = s;
      return true;
    }
    const matched = options.some(o => o.value === s);
    if (matched) {
      el.value = s;
      return true;
    }
    if (opts.injectTransient && typeof document !== 'undefined' && typeof document.createElement === 'function' && typeof el.appendChild === 'function') {
      const opt = document.createElement('option');
      opt.value = s;
      opt.textContent = opts.transientLabel || s;
      opt.dataset = opt.dataset || {};
      opt.dataset.transientPro = '1';
      opt.setAttribute?.('data-transient-pro', '1');
      el.appendChild(opt);
      el.value = s;
      return true;
    }
    if (opts.skipMissing !== false) return false;
    el.value = s;
    return true;
  },

  clearTransientOptions(elOrId) {
    const el = typeof elOrId === 'string' ? document.getElementById(elOrId) : elOrId;
    if (!el || typeof el.querySelectorAll !== 'function') return;
    el.querySelectorAll('option[data-transient-pro]').forEach(opt => opt.remove?.());
  },

  writeInput(elOrId, val, opts = {}) {
    const el = typeof elOrId === 'string' ? document.getElementById(elOrId) : elOrId;
    if (!el) return false;
    if (!opts.force && BindingEngine.isFocused(el)) return false;
    if (el.type === 'checkbox') {
      el.checked = !!val;
      return true;
    }
    if (el.tagName === 'SELECT') {
      return BindingEngine.setSelectValue(el, val, opts);
    }
    el.value = val ?? '';
    return true;
  },

  // Guard 3: Keep custom preset selected while user explicitly edits or when value is non-preset
  syncPresetOrCustom({ selectIds = [], wrapIds = [], inputIds = [], value, presets = [], keepCustom = false }) {
    const strVal = String(value ?? '');
    const isPreset = presets.includes(strVal);
    const customActive = !!keepCustom || !isPreset;
    selectIds.forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = customActive ? 'custom' : strVal;
    });
    wrapIds.forEach(id => {
      document.getElementById(id)?.classList?.toggle('hidden', !customActive);
    });
    if (customActive && value !== undefined && value !== null && !Number.isNaN(Number(value))) {
      inputIds.forEach(id => BindingEngine.writeInput(id, value));
    }
    return customActive;
  },
};

const _actionRegistry = Object.create(null);

export function registerActions(fnMap) {
  if (!fnMap || typeof fnMap !== 'object') return _actionRegistry;
  for (const [name, fn] of Object.entries(fnMap)) {
    if (typeof fn === 'function') {
      _actionRegistry[name] = fn;
      globalThis[name] = fn;
    }
  }
  return _actionRegistry;
}

export function invokeAction(name, ...args) {
  const fn = globalThis[name] || _actionRegistry[name];
  if (typeof fn === 'function') return fn(...args);
  return undefined;
}

export function dispatchAction(name, el, event) {
  const fn = _actionRegistry[name] || globalThis[name];
  if (typeof fn !== 'function') return undefined;
  const rawArgs = el?.getAttribute?.('data-action-args');
  if (rawArgs) {
    try {
      const parsed = JSON.parse(rawArgs);
      if (Array.isArray(parsed)) return fn(...parsed, el, event);
      return fn(parsed, el, event);
    } catch {}
  }
  return fn(el, event);
}

let _delegationBound = false;
export function initActionDelegation() {
  if (_delegationBound || typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
  _delegationBound = true;
  document.addEventListener('click', (e) => {
    const el = e?.target?.closest?.('[data-action]');
    if (!el) return;
    const name = el.getAttribute?.('data-action');
    if (name) dispatchAction(name, el, e);
  });
  document.addEventListener('change', (e) => {
    const el = e?.target?.closest?.('[data-change-action]');
    if (!el) return;
    const name = el.getAttribute?.('data-change-action');
    if (name) dispatchAction(name, el, e);
  });
  document.addEventListener('input', (e) => {
    const el = e?.target?.closest?.('[data-input-action]');
    if (!el) return;
    const name = el.getAttribute?.('data-input-action');
    if (name) dispatchAction(name, el, e);
  });
}

export const ActionRouter = {
  registerActions,
  invokeAction,
  dispatchAction,
  initActionDelegation,
  get registry() { return _actionRegistry; },
};

export function secToFrames(sec) {
  const s = Math.max(0.5, Number(sec) || 5);
  return Math.max(1, Math.round((s * 24 - 5) / 17)) * 17 + 5;
}

export function getVideoSize(asp, mp) {
  return (VIDEO_SIZES[mp] && VIDEO_SIZES[mp][asp]) || '1312x736';
}

export function getImageSize(asp, mp) {
  if (asp === 'source' || mp === 'source') return '';
  return IMAGE_SIZES[`${asp}|${mp}`] || '1536x2720';
}

export function align32Js(v, minSide = 256, maxSide = 2560) {
  const n = Number(v);
  const clamped = Math.max(minSide, Math.min(maxSide, Number.isFinite(n) ? n : minSide));
  const maxAl = Math.max(minSide, Math.floor(maxSide / 32) * 32);
  return Math.min(maxAl, Math.max(minSide, Math.round(clamped / 32) * 32));
}

export function _parseSizePairJs(rawSize, maxSide = 2560) {
  const m = String(rawSize || '').trim().match(/^(\d{2,5})\s*[x×*]\s*(\d{2,5})$/i);
  if (!m) return null;
  return [align32Js(m[1], 256, maxSide), align32Js(m[2], 256, maxSide)];
}

export function getActiveCanvasSize(kind) {
  const st = state[kind] || {};
  const maxSide = kind === 'image' ? 6144 : 2560;
  if (st.aspect === 'custom') {
    const defW = kind === 'video' ? 1280 : (kind === 'image' ? 1536 : 736);
    const defH = kind === 'video' ? 736 : (kind === 'image' ? 2720 : 1312);
    return `${align32Js(st.customW ?? defW, 256, maxSide)}x${align32Js(st.customH ?? defH, 256, maxSide)}`;
  }
  if (kind === 'image') {
    if (st.aspect === 'source' || st.mp === 'source') return '跟随参考图比例/像素';
    return getImageSize(st.aspect || '9:16', st.mp || '4mp');
  }
  if (kind === 'video') return getVideoSize(st.aspect || '16:9', st.mp || '0.98');
  const aspShow = st.aspect === 'auto' ? (st.vidMeta?.suggested_aspect || '9:16') : (st.aspect || '9:16');
  return getVideoSize(aspShow, st.mp || '0.98');
}

function _refreshMpSelectOptions(selId, isSource, isCustom, resolver) {
  const sel = document.getElementById(selId);
  if (!sel) return;
  const opts = Array.from(sel.options || sel.querySelectorAll?.('option') || []);
  opts.forEach(opt => {
    const val = opt.value ?? '';
    if (!opt._baseResText) {
      opt._baseResText = (opt.dataset?.baseLabel || opt.textContent || '').trim();
      if (opt.dataset) opt.dataset.baseLabel = opt._baseResText;
    }
    const base = opt._baseResText;
    if (val === 'source') {
      opt.textContent = base;
    } else if (isCustom) {
      opt.textContent = base;
    } else if (isSource) {
      opt.textContent = `${base} · 按原图`;
    } else {
      const sz = resolver(val);
      opt.textContent = sz ? `${base} (${sz.replace('x', '×')})` : base;
    }
  });
}

export function refreshResolutionLabels() {
  const imgAsp = state.image?.aspect || '9:16';
  const imgIsCustom = imgAsp === 'custom';
  const imgIsSource = imgAsp === 'source';
  ['bImgMp', 'pImgMp'].forEach(id => _refreshMpSelectOptions(id, imgIsSource, imgIsCustom, mp => getImageSize(imgAsp, mp)));

  const vidAsp = state.video?.aspect || '16:9';
  ['bVidMp', 'pVidMp'].forEach(id => _refreshMpSelectOptions(id, false, vidAsp === 'custom', mp => getVideoSize(vidAsp, mp)));

  const swRawAsp = state.swap?.aspect || 'auto';
  const swAsp = swRawAsp === 'auto' ? (state.swap?.vidMeta?.suggested_aspect || '9:16') : swRawAsp;
  ['bSwapMp', 'pSwapMp'].forEach(id => _refreshMpSelectOptions(id, false, swRawAsp === 'custom', mp => getVideoSize(swAsp, mp)));
}

export function _refreshCustomSizeUi(kind) {
  const st = state[kind] || {};
  const isCustom = st.aspect === 'custom';
  const maxSide = kind === 'image' ? 6144 : 2560;
  const wVal = align32Js(st.customW ?? (kind === 'video' ? 1280 : (kind === 'image' ? 1536 : 736)), 256, maxSide);
  const hVal = align32Js(st.customH ?? (kind === 'video' ? 736 : (kind === 'image' ? 2720 : 1312)), 256, maxSide);
  const mpTxt = ((wVal * hVal) / 1000000).toFixed(2);
  const map = {
    swap: { rows: ['bSwapCustomSizeRow', 'pSwapCustomSizeRow'], w: ['bSwapCustomW', 'pSwapCustomW'], h: ['bSwapCustomH', 'pSwapCustomH'], lbls: ['bSwapCustomSizeLbl', 'pSwapCustomSizeLbl'] },
    video: { rows: ['bVidCustomSizeRow', 'pVidCustomSizeRow'], w: ['bVidCustomW', 'pVidCustomW'], h: ['bVidCustomH', 'pVidCustomH'], lbls: ['bVidCustomSizeLbl', 'pVidCustomSizeLbl'] },
    image: { rows: ['bImgCustomSizeRow', 'pImgCustomSizeRow'], w: ['bImgCustomW', 'pImgCustomW'], h: ['bImgCustomH', 'pImgCustomH'], lbls: ['bImgCustomSizeLbl', 'pImgCustomSizeLbl'] }
  }[kind];
  if (!map) return;
  map.rows.forEach(id => document.getElementById(id)?.classList.toggle('hidden', !isCustom));
  map.w.forEach(id => BindingEngine.writeInput(id, wVal));
  map.h.forEach(id => BindingEngine.writeInput(id, hVal));
  map.lbls.forEach(id => { const el = document.getElementById(id); if (el) el.textContent = `${wVal}x${hVal} · ${mpTxt}MP`; });
}

export function syncCustomSize(kind, axis, rawVal, opts = {}) {
  const st = state[kind];
  if (!st) return;
  const maxSide = kind === 'image' ? 6144 : 2560;
  const parsed = Number(rawVal);
  if (Number.isFinite(parsed) && (parsed >= 256 || opts.align)) {
    const aligned = align32Js(parsed, 256, maxSide);
    if (axis === 'w') st.customW = aligned;
    else st.customH = aligned;
  }
  const curW = st.customW ?? (kind === 'video' ? 1280 : (kind === 'image' ? 1536 : 736));
  const curH = st.customH ?? (kind === 'video' ? 736 : (kind === 'image' ? 2720 : 1312));
  if (opts.align) {
    st.customW = align32Js(curW, 256, maxSide);
    st.customH = align32Js(curH, 256, maxSide);
    const ids = kind === 'swap'
      ? (axis === 'w' ? ['bSwapCustomW', 'pSwapCustomW'] : ['bSwapCustomH', 'pSwapCustomH'])
      : (kind === 'video'
        ? (axis === 'w' ? ['bVidCustomW', 'pVidCustomW'] : ['bVidCustomH', 'pVidCustomH'])
        : (axis === 'w' ? ['bImgCustomW', 'pImgCustomW'] : ['bImgCustomH', 'pImgCustomH']));
    ids.forEach(id => { const el = document.getElementById(id); if (el) el.value = axis === 'w' ? st.customW : st.customH; });
  }
  _refreshCustomSizeUi(kind);
  if (!opts.silent) {
    if (kind === 'swap') globalThis.syncSwapField?.('customSize', null);
    else if (kind === 'video') globalThis.syncVidField?.('customSize', null);
    else if (kind === 'image') globalThis.syncImgField?.('customSize', null);
  }
}

export function flipCustomSize(kind) {
  const st = state[kind];
  if (!st) return;
  const maxSide = kind === 'image' ? 6144 : 2560;
  const w = align32Js(st.customW ?? (kind === 'video' ? 1280 : (kind === 'image' ? 1536 : 736)), 256, maxSide);
  const h = align32Js(st.customH ?? (kind === 'video' ? 736 : (kind === 'image' ? 2720 : 1312)), 256, maxSide);
  st.customW = h;
  st.customH = w;
  const wIds = kind === 'swap' ? ['bSwapCustomW', 'pSwapCustomW'] : (kind === 'video' ? ['bVidCustomW', 'pVidCustomW'] : ['bImgCustomW', 'pImgCustomW']);
  const hIds = kind === 'swap' ? ['bSwapCustomH', 'pSwapCustomH'] : (kind === 'video' ? ['bVidCustomH', 'pVidCustomH'] : ['bImgCustomH', 'pImgCustomH']);
  wIds.forEach(id => { const el = document.getElementById(id); if (el) el.value = st.customW; });
  hIds.forEach(id => { const el = document.getElementById(id); if (el) el.value = st.customH; });
  _refreshCustomSizeUi(kind);
  if (kind === 'swap') globalThis.syncSwapField?.('customSize', null);
  else if (kind === 'video') globalThis.syncVidField?.('customSize', null);
  else if (kind === 'image') globalThis.syncImgField?.('customSize', null);
}

export function syncLayoutStickyOffsets() {
  const root = document.documentElement;
  if (!root || !root.style) return;
  const tb = document.querySelector('.topbar');
  const rail = document.getElementById('proRail');
  const tbH = (tb && typeof tb.getBoundingClientRect === 'function')
    ? Math.max(0, Math.round(tb.getBoundingClientRect().height))
    : 54;
  let railH = 0;
  if (rail && store.mode === 'pro' && typeof rail.getBoundingClientRect === 'function') {
    const pv = document.getElementById('proView');
    if (!pv?.classList?.contains('hidden')) railH = Math.max(0, Math.round(rail.getBoundingClientRect().height));
  }
  root.style.setProperty('--topbar-h', `${tbH || 54}px`);
  root.style.setProperty('--hwbar-h', '0px');
  root.style.setProperty('--rail-h', `${railH}px`);
}

export function initLayoutStickyObserver() {
  syncLayoutStickyOffsets();
  if (typeof ResizeObserver === 'function' && !store._layoutStickyObserver) {
    store._layoutStickyObserver = new ResizeObserver(() => syncLayoutStickyOffsets());
    ['.topbar', '#proRail'].forEach(sel => {
      const el = document.querySelector(sel);
      if (el) store._layoutStickyObserver.observe(el);
    });
  }
  if (!window._layoutStickyResizeBound) {
    window._layoutStickyResizeBound = true;
    window.addEventListener('resize', syncLayoutStickyOffsets);
  }
}

const HW_DOCK_POS_STORAGE_KEY = 'tela.ui.hwDockPos.v1';
let _hwDockSuppressToggleClick = false;

function _syncHwDockArrow() {
  const dock = document.getElementById('hwDock');
  const arrow = document.getElementById('hwDockArrow');
  if (!dock || !arrow) return;
  const collapsed = dock.classList?.contains('collapsed');
  const onLeft = dock.classList?.contains('dock-left');
  if (onLeft) {
    arrow.textContent = collapsed ? '›' : '‹';
  } else {
    arrow.textContent = collapsed ? '‹' : '›';
  }
}

function _clampHwDockTop(rawTop, dock) {
  const vh = Number(typeof window !== 'undefined' ? window.innerHeight : 900) || 900;
  const minTop = 8;
  const rectH = dock && typeof dock.getBoundingClientRect === 'function' ? dock.getBoundingClientRect().height : 0;
  const maxTop = Math.max(minTop, vh - Math.max(rectH, 76) - 8);
  const num = Number(rawTop);
  if (!Number.isFinite(num)) return null;
  return Math.round(Math.min(maxTop, Math.max(minTop, num)));
}

function _readHwDockPos() {
  try {
    const raw = localStorage.getItem(HW_DOCK_POS_STORAGE_KEY);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (!obj || typeof obj !== 'object') return null;
    return {
      side: obj.side === 'left' ? 'left' : 'right',
      top: Number.isFinite(Number(obj.top)) ? Number(obj.top) : null,
    };
  } catch {
    return null;
  }
}

function _saveHwDockPos(side, top) {
  try {
    localStorage.setItem(HW_DOCK_POS_STORAGE_KEY, JSON.stringify({
      side: side === 'left' ? 'left' : 'right',
      top: Math.round(Number(top)),
    }));
  } catch {}
}

function _applyHwDockPos(pos) {
  const dock = document.getElementById('hwDock');
  if (!dock || !pos) return;
  const side = pos.side === 'left' ? 'left' : 'right';
  dock.classList?.toggle('dock-left', side === 'left');
  dock.style.left = '';
  dock.style.right = '';
  if (pos.top !== null) {
    const clamped = _clampHwDockTop(pos.top, dock);
    if (clamped !== null) dock.style.top = `${clamped}px`;
  }
  _syncHwDockArrow();
}

function _bindHwDockDrag() {
  const dock = document.getElementById('hwDock');
  if (!dock || dock._hwDragBound) return;
  dock._hwDragBound = true;

  const toggle = document.getElementById('hwDockToggle');
  const hd = dock.querySelector?.('.hw-dock-hd');

  const attachHandle = (handle, isToggleBtn) => {
    if (!handle || typeof handle.addEventListener !== 'function') return;
    handle.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 && e.pointerType === 'mouse') return;
      if (!isToggleBtn && e.target && e.target.closest?.('button')) return;

      const startX = e.clientX;
      const startY = e.clientY;
      const startRect = dock.getBoundingClientRect();
      let dragging = false;
      const pointerId = e.pointerId;

      const onMove = (ev) => {
        if (ev.pointerId !== pointerId) return;
        const dx = ev.clientX - startX;
        const dy = ev.clientY - startY;
        if (!dragging && Math.hypot(dx, dy) < 5) return;
        if (!dragging) {
          dragging = true;
          dock.classList.add('is-dragging');
          try { handle.setPointerCapture?.(pointerId); } catch {}
        }
        const vw = Number(window.innerWidth || 1280);
        const curW = dock.getBoundingClientRect().width || startRect.width || 258;
        const rawLeft = startRect.left + dx;
        const clampedLeft = Math.min(Math.max(0, vw - curW), Math.max(0, rawLeft));
        const clampedTop = _clampHwDockTop(startRect.top + dy, dock);
        dock.style.right = 'auto';
        dock.style.left = `${Math.round(clampedLeft)}px`;
        if (clampedTop !== null) dock.style.top = `${clampedTop}px`;
      };

      const onEnd = (ev) => {
        if (ev.pointerId !== pointerId) return;
        window.removeEventListener('pointermove', onMove);
        window.removeEventListener('pointerup', onEnd);
        window.removeEventListener('pointercancel', onEnd);
        if (!dragging) return;
        dock.classList.remove('is-dragging');
        const rect = dock.getBoundingClientRect();
        const vw = Number(window.innerWidth || 1280);
        const side = (rect.left + rect.width / 2) < (vw / 2) ? 'left' : 'right';
        const finalTop = _clampHwDockTop(rect.top, dock);
        _applyHwDockPos({ side, top: finalTop });
        _saveHwDockPos(side, finalTop !== null ? finalTop : rect.top);
        if (isToggleBtn) {
          _hwDockSuppressToggleClick = true;
          setTimeout(() => { _hwDockSuppressToggleClick = false; }, 60);
        }
      };

      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onEnd);
      window.addEventListener('pointercancel', onEnd);
    });
  };

  attachHandle(toggle, true);
  attachHandle(hd, false);
}

export function setHwDockCollapsed(collapsed, persist = false) {
  const dock = document.getElementById('hwDock');
  const toggle = document.getElementById('hwDockToggle');
  const c = !!collapsed;
  if (dock) dock.classList?.toggle('collapsed', c);
  _syncHwDockArrow();
  if (toggle) {
    toggle.setAttribute?.('aria-expanded', c ? 'false' : 'true');
    toggle.title = c ? '展开硬件监控（可拖动左右/上下调整位置）' : '折叠硬件监控（可拖动左右/上下调整位置）';
  }
  if (persist) {
    try { localStorage.setItem(HW_DOCK_STORAGE_KEY, c ? '1' : '0'); } catch {}
  }
}

export function toggleHwDock() {
  if (_hwDockSuppressToggleClick) return;
  const dock = document.getElementById('hwDock');
  setHwDockCollapsed(!(dock && dock.classList?.contains('collapsed')), true);
}

function _hwDockAutoCollapseNeeded() {
  if (typeof window === 'undefined') return false;
  const vw = Number(window.innerWidth || 0);
  if (vw <= 0) return false;
  if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
    const view = document.querySelector('#beginnerView:not(.hidden), #proView:not(.hidden)');
    if (view && typeof view.getBoundingClientRect === 'function') {
      const rect = view.getBoundingClientRect();
      if (rect && rect.width > 0) {
        return (vw - rect.right) < 264;
      }
    }
  }
  return vw < 1840;
}

export function initHwDock() {
  const pos = _readHwDockPos();
  if (pos) _applyHwDockPos(pos);
  let saved = null;
  try { saved = localStorage.getItem(HW_DOCK_STORAGE_KEY); } catch {}
  if (saved === '1' || saved === '0') {
    setHwDockCollapsed(saved === '1', false);
  } else {
    setHwDockCollapsed(_hwDockAutoCollapseNeeded(), false);
  }
  _bindHwDockDrag();
  if (typeof window !== 'undefined' && !window._hwDockResizeBound && typeof window.addEventListener === 'function') {
    window._hwDockResizeBound = true;
    window.addEventListener('resize', () => {
      const curPos = _readHwDockPos();
      if (curPos) _applyHwDockPos(curPos);
      let pref = null;
      try { pref = localStorage.getItem(HW_DOCK_STORAGE_KEY); } catch {}
      if (pref !== '1' && pref !== '0') {
        setHwDockCollapsed(_hwDockAutoCollapseNeeded(), false);
      }
    });
  }
}

export async function refreshHw() {
  if (typeof document !== 'undefined' && document.hidden) return;
  try {
    const fetchJson = typeof apiJson === 'function' ? apiJson : globalThis.apiJson;
    if (typeof fetchJson !== 'function') return;
    const d = await fetchJson('/api/hw');
    if (!d || d.ok === false) return;
    const g = d.gpu || {};
    const gpuEl = document.getElementById('hwGpu');
    const vramEl = document.getElementById('hwVram');
    const cpuEl = document.getElementById('hwCpu');
    const ramEl = document.getElementById('hwRam');
    const runEl = document.getElementById('hwRun');
    const miniEl = document.getElementById('hwDockMini');
    const dotEl = document.getElementById('hwDockDot');
    const setBar = (barId, val) => {
      const pct = Math.max(0, Math.min(100, Number.isFinite(Number(val)) ? Number(val) : 0));
      const bar = document.getElementById(barId);
      if (bar) {
        if (bar.style) bar.style.width = `${pct.toFixed(1)}%`;
        if (bar.dataset) bar.dataset.lvl = pct >= 90 ? 'hot' : (pct >= 75 ? 'warn' : 'ok');
      }
      return pct;
    };
    const gpuPct = setBar('hwGpuBar', g.ok ? Number(g.util || 0) : 0);
    if (gpuEl) {
      if (g.ok) {
        const parts = [`${Math.round(Number(g.util || 0))}%`];
        if (g.temp != null) parts.push(`${Math.round(Number(g.temp))}°C`);
        if (g.power != null) parts.push(`${Math.round(Number(g.power))}W`);
        gpuEl.textContent = parts.join(' · ');
        gpuEl.title = g.device || '';
      } else {
        gpuEl.textContent = 'N/A';
      }
    }
    if (miniEl) miniEl.textContent = g.ok ? `${Math.round(gpuPct)}%` : '--';
    const vramPctRaw = (g.ok && Number(g.mem_total_gb || 0) > 0)
      ? (Number(g.mem_used_gb || 0) * 100 / Number(g.mem_total_gb))
      : 0;
    const vramPct = setBar('hwVramBar', vramPctRaw);
    if (vramEl) {
      vramEl.textContent = g.ok && g.mem_total_gb
        ? `${Number(g.mem_used_gb || 0).toFixed(1)}/${Number(g.mem_total_gb).toFixed(1)}G`
        : '--';
    }
    const cpuVal = (d.cpu && d.cpu.pct != null) ? Number(d.cpu.pct) : 0;
    setBar('hwCpuBar', cpuVal);
    if (cpuEl) {
      cpuEl.textContent = (d.cpu && d.cpu.pct != null) ? `${Math.round(cpuVal)}%` : '--';
    }
    const r = d.ram || {};
    const ramVal = (r.pct != null)
      ? Number(r.pct)
      : (Number(r.total_gb || 0) > 0 ? Number(r.used_gb || 0) * 100 / Number(r.total_gb) : 0);
    setBar('hwRamBar', ramVal);
    if (ramEl) {
      ramEl.textContent = r.total_gb ? `${Number(r.used_gb || 0).toFixed(1)}/${Number(r.total_gb).toFixed(1)}G` : '--';
    }
    if (dotEl) {
      dotEl.classList?.toggle('warn', vramPct >= 85 || gpuPct >= 90);
    }
    if (runEl) {
      const rInfo = d.run || {};
      const txt = String(rInfo.text || '');
      const i18nObj = typeof I18n !== 'undefined' ? I18n : globalThis.I18n;
      const translate = (s) => (i18nObj && typeof i18nObj.text === 'function') ? i18nObj.text(s) : s;
      runEl.textContent = txt ? translate(txt) : '';
      runEl.title = rInfo.detail ? translate(String(rInfo.detail)) : (txt ? translate(txt) : '');
      runEl.classList?.toggle('empty', !txt);
    }
  } catch {}
  syncLayoutStickyOffsets();
}

export function startHwWatch() {
  refreshHw();
  if (store._hwTimer) clearInterval(store._hwTimer);
  store._hwTimer = setInterval(refreshHw, 3000);
}

export function getThemePref() {
  try { return localStorage.getItem('tela.ui.theme') || 'light'; } catch { return 'light'; }
}

export function resolveEffectiveTheme(pref) {
  if (pref === 'dark' || pref === 'light') return pref;
  return (typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
}

export function syncThemeControls(pref = getThemePref()) {
  const effective = resolveEffectiveTheme(pref);
  const root = document.documentElement;
  if (root) {
    root.classList?.add('theme-switching');
    if (effective === 'dark') root.setAttribute?.('data-theme', 'dark');
    else root.removeAttribute?.('data-theme');
    void root.offsetHeight;
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => root.classList?.remove('theme-switching'));
    } else {
      root.classList?.remove('theme-switching');
    }
  }
  document.getElementById('icoSun')?.classList?.toggle('hidden', effective !== 'dark');
  document.getElementById('icoMoon')?.classList?.toggle('hidden', effective === 'dark');
  document.querySelectorAll('#cfgThemeSeg .seg-item').forEach(b => b.classList.toggle('active', b.dataset.val === pref));
}

export function setTheme(pref) {
  const clean = ['auto', 'light', 'dark'].includes(pref) ? pref : 'light';
  try { localStorage.setItem('tela.ui.theme', clean); } catch {}
  syncThemeControls(clean);
}

export const applyTheme = setTheme;

export function toggleTheme() {
  const curEffective = resolveEffectiveTheme(getThemePref());
  setTheme(curEffective === 'dark' ? 'light' : 'dark');
}

export function buildThumbUrl(url, ver = '', w = 360) {
  const u = String(url || '').trim();
  if (!u) return '';
  if (u.startsWith('data:') || u.startsWith('blob:') || u.startsWith('/api/thumb')) return u;
  const width = Math.max(64, Math.min(1280, Number(w) || 360));
  let qs = `/api/thumb?src=${encodeURIComponent(u)}&w=${width}`;
  if (ver !== '' && ver !== undefined && ver !== null) {
    qs += `&v=${encodeURIComponent(String(ver))}`;
  }
  return qs;
}

export function onThumbImgError(imgEl) {
  if (!imgEl) return;
  try { imgEl.onerror = null; } catch {}
  const fb = imgEl.getAttribute?.('data-fallback-src') || imgEl.dataset?.fallbackSrc || '';
  if (fb && !imgEl.dataset?.thumbFallbackUsed) {
    if (imgEl.dataset) imgEl.dataset.thumbFallbackUsed = '1';
    if (imgEl.getAttribute?.('src') !== fb && imgEl.src !== fb) {
      imgEl.src = fb;
    }
  }
}

export function releaseVideoEl(v) {
  if (!v) return;
  if (typeof document !== 'undefined' && document.pictureInPictureElement === v) return;
  try { v.pause?.(); } catch {}
  try {
    if (v.hasAttribute?.('src') || v.src) {
      v.removeAttribute?.('src');
      if (v.src) v.src = '';
      v.load?.();
    }
  } catch {}
}

export function releaseVideosIn(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return;
  root.querySelectorAll('video').forEach(releaseVideoEl);
}

registerActions({
  BindingEngine,
  ActionRouter,
  esc,
  numOr,
  toast,
  setTxt,
  setFieldHint,
  registerActions,
  invokeAction,
  dispatchAction,
  initActionDelegation,
  secToFrames,
  getVideoSize,
  getImageSize,
  align32Js,
  _parseSizePairJs,
  getActiveCanvasSize,
  refreshResolutionLabels,
  _refreshCustomSizeUi,
  syncCustomSize,
  flipCustomSize,
  syncLayoutStickyOffsets,
  initLayoutStickyObserver,
  setHwDockCollapsed,
  toggleHwDock,
  initHwDock,
  refreshHw,
  startHwWatch,
  getThemePref,
  resolveEffectiveTheme,
  syncThemeControls,
  setTheme,
  applyTheme,
  toggleTheme,
  buildThumbUrl,
  onThumbImgError,
  releaseVideoEl,
  releaseVideosIn,
});
