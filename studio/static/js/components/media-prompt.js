/* ============================================================================
 * Tela Studio Media & Prompt Components: Prompt Bank/History, File Upload &
 * Drag-Drop, Reference Reorder, Lightbox, @ Autocomplete, & RefMod Manager
 * ========================================================================== */

import {
  state,
  store,
  lastDraftSent,
  refPopState,
  TELA_REF_DRAG_MIME,
} from '../core/store-schema.js';
import {
  esc,
  numOr,
  toast,
  registerActions,
  invokeAction,
  buildThumbUrl,
} from '../core/binding-actions.js';
import { callApiJson, callStartTaskWatch } from '../core/api-stream.js';
import { openModal, closeModal } from '../modals/system-modals.js';
import {
  refreshCompatibilitySelects,
  renderControlUi,
  updateStepSummaries,
} from './shared-panels.js';

function _mpGetI18n() {
  return typeof I18n !== 'undefined' ? I18n : globalThis.I18n;
}

function _mpParseRefmodFallback(raw) {
  const s = String(raw || '').trim();
  const idx = s.lastIndexOf(':');
  if (idx > 0 && idx > s.lastIndexOf('/') && idx > s.lastIndexOf('\\')) {
    const val = Number(s.slice(idx + 1));
    if (!Number.isNaN(val)) return { name: s.slice(0, idx), strength: Math.max(0, Math.min(1, val)) };
  }
  return { name: s, strength: 1.0 };
}

function _mpParseRefmod(raw) {
  return invokeAction('_parseShotRefmodItem', raw) || _mpParseRefmodFallback(raw);
}

/* ================= PROMPT REUSE (TEMP SESSION + SAVED LIBRARY) ================= */

export async function loadPromptBank() {
  try {
    const data = await callApiJson('/api/prompts');
    promptBank = { temp: data.temp || [], saved: data.saved || [] };
    renderPromptHistories();
  } catch {}
}

export function getPromptTextByKind(kind) {
  if (kind === 'video') return (state.video.prompt || '').trim();
  if (kind === 'swap') return (state.swap.customPrompt || '').trim();
  return (state.image.prompt || '').trim();
}

export function applyPromptEntry(kind, text) {
  if (kind === 'video') invokeAction('syncVidField', 'prompt', text);
  else if (kind === 'swap') invokeAction('syncSwapField', 'customPrompt', text);
  else invokeAction('syncImgField', 'prompt', text);
  toast('已一键填入提示词');
}

export async function captureDraftPrompt(kind, rawText) {
  const txt = String(rawText || '').trim();
  if (txt.length < 4 || lastDraftSent[kind] === txt) return;
  lastDraftSent[kind] = txt;
  try {
    const data = await callApiJson('/api/prompts/temp', {
      method: 'POST',
      body: JSON.stringify({ kind, text: txt })
    });
    promptBank = { temp: data.temp || [], saved: data.saved || [] };
    renderPromptHistories();
  } catch {}
}

export async function saveCurrentPrompt(kind, btn) {
  const txt = getPromptTextByKind(kind);
  if (!txt) return toast('请先输入提示词内容再保存');
  try {
    const data = await callApiJson('/api/prompts/saved', {
      method: 'POST',
      body: JSON.stringify({ kind, text: txt })
    });
    promptBank = { temp: data.temp || [], saved: data.saved || [] };
    renderPromptHistories();
    const fold = btn?.closest?.('details.ph-fold');
    if (fold) fold.open = true;
    toast('已永久保存提示词（重启后仍保留）');
  } catch (err) { toast(err.message); }
}

export async function savePromptFromTemp(id) {
  const item = (promptBank.temp || []).find(x => x.id === id);
  if (!item) return;
  try {
    const data = await callApiJson('/api/prompts/saved', {
      method: 'POST',
      body: JSON.stringify({ kind: item.kind, text: item.text })
    });
    promptBank = { temp: data.temp || [], saved: data.saved || [] };
    renderPromptHistories();
    toast('已永久保存提示词（重启后仍保留）');
  } catch (err) { toast(err.message); }
}

export async function deletePromptEntry(scope, id) {
  try {
    const url = scope === 'saved'
      ? '/api/prompts/saved/' + encodeURIComponent(id)
      : '/api/prompts/temp/' + encodeURIComponent(id);
    const data = await callApiJson(url, { method: 'DELETE' });
    promptBank = { temp: data.temp || [], saved: data.saved || [] };
    renderPromptHistories();
    toast(scope === 'saved' ? '已删除已保存提示词' : '已移除临时记录');
  } catch (err) { toast(err.message); }
}

export function fillPromptById(scope, id) {
  const list = scope === 'saved' ? (promptBank.saved || []) : (promptBank.temp || []);
  const item = list.find(x => x.id === id);
  if (item) applyPromptEntry(item.kind, item.text);
}

export function renderPromptHistories() {
  document.querySelectorAll('details.ph-fold[data-prompt-kind]').forEach(fold => {
    const kind = fold.dataset.promptKind || 'video';
    const savedList = (promptBank.saved || []).filter(x => x.kind === kind);
    const savedSet = new Set(savedList.map(x => x.text));
    const tempList = (promptBank.temp || []).filter(x => x.kind === kind);
    const total = savedList.length + tempList.length;
    const cntEl = fold.querySelector('.ph-cnt');
    if (cntEl) {
      cntEl.textContent = total ? `（已保存 ${savedList.length} · 临时 ${tempList.length}）` : '（暂无记录）';
    }
    const body = fold.querySelector('.ph-body');
    if (!body) return;
    if (!total) {
      body.innerHTML = '<div class="ph-note">暂无提示词记录：写完或生成后会自动暂存（下次启动自动清空），点「+ 保存当前」可永久保留。</div>';
      return;
    }
    const rows = [
      '<div class="ph-note">未单独保存的临时记录在下次启动时自动清空；点击内容或「填入」可一键填充。</div>'
    ];
    savedList.forEach(item => {
      rows.push(`<div class="ph-row">
        <span class="ph-tag saved">已保存</span>
        <span class="ph-txt" data-i18n-skip title="${esc(item.text)}" data-scope="saved" data-id="${esc(item.id)}" onclick="fillPromptById(this.dataset.scope, this.dataset.id)">${esc(item.title || item.text)}</span>
        <div class="ph-ops">
          <button type="button" class="btn btn-sm btn-blue" data-scope="saved" data-id="${esc(item.id)}" onclick="fillPromptById(this.dataset.scope, this.dataset.id)">填入</button>
          <button type="button" class="btn btn-sm" title="删除" data-scope="saved" data-id="${esc(item.id)}" onclick="deletePromptEntry(this.dataset.scope, this.dataset.id)">×</button>
        </div>
      </div>`);
    });
    tempList.forEach(item => {
      const alreadySaved = savedSet.has(item.text);
      rows.push(`<div class="ph-row">
        <span class="ph-tag temp">临时</span>
        <span class="ph-txt" data-i18n-skip title="${esc(item.text)}" data-scope="temp" data-id="${esc(item.id)}" onclick="fillPromptById(this.dataset.scope, this.dataset.id)">${esc(item.title || item.text)}</span>
        <div class="ph-ops">
          <button type="button" class="btn btn-sm btn-blue" data-scope="temp" data-id="${esc(item.id)}" onclick="fillPromptById(this.dataset.scope, this.dataset.id)">填入</button>
          ${alreadySaved ? '' : `<button type="button" class="btn btn-sm" data-id="${esc(item.id)}" onclick="savePromptFromTemp(this.dataset.id)">保存</button>`}
          <button type="button" class="btn btn-sm" title="移除临时记录" data-scope="temp" data-id="${esc(item.id)}" onclick="deletePromptEntry(this.dataset.scope, this.dataset.id)">×</button>
        </div>
      </div>`);
    });
    body.innerHTML = rows.join('');
  });
}

/* ================= UNIFIED FILE UPLOAD, DRAG-DROP, LIGHTBOX & REF REORDER ================= */

export function pickFile(target) {
  filePickTarget = target;
  const inp = document.getElementById('globalFileInput');
  inp.value = '';
  const isShotRm = target.startsWith('shotRefmod:');
  inp.multiple = (target === 'vidMulti' || target === 'imgRef' || target === 'swapExtra' || target === 'refmodSrc' || target === 'shotsGlobalRef' || target === 'shotsGlobalAudio' || isShotRm);
  if (target === 'comfyJson') inp.accept = '.json,application/json';
  else if (target === 'swapVid' || target === 'vidCanvas' || target === 'vidDetectCuts' || target === 'vidExtend' || target === 'vidDub') inp.accept = '.mp4,.mov,.mkv,.webm,.avi,.m4v,.mpg,.mpeg,.ts,.mts,.flv,.wmv,video/*';
  else if (target === 'vidMask') inp.accept = 'image/*,video/*';
  else if (target === 'vidAudio' || target === 'shotsGlobalAudio') inp.accept = '.wav,.mp3,.m4a,.flac,.ogg,audio/*';
  else if (target === 'shotsGlobalRef') inp.accept = 'image/*,.wav,.mp3,.m4a,.flac,.ogg,audio/*';
  else if (target === 'upscaleInput' || target === 'vidControl' || target === 'swapControl') inp.accept = 'image/*,video/*';
  else if (target === 'vidMulti' || target === 'refmodSrc' || isShotRm) inp.accept = 'image/*,video/*,.wav,.mp3,.m4a,.flac,.ogg';
  else inp.accept = 'image/*';
  inp.click();
}

export async function onFileInputChange(e) {
  const files = Array.from(e.target.files || []);
  if (!files.length) return;
  await uploadFilesToTarget(filePickTarget, files);
}

export function classifyDroppedFile(f) {
  const mime = (f?.type || '').toLowerCase();
  const name = (f?.name || '').toLowerCase();
  if (name.endsWith('.json') || mime === 'application/json') return 'json';
  if (mime.startsWith('video/') || /\.(mp4|mov|mkv|webm|avi|m4v|mpg|mpeg|ts|mts|flv|wmv)$/.test(name)) return 'video';
  if (mime.startsWith('audio/') || /\.(wav|mp3|m4a|flac|ogg|aac)$/.test(name)) return 'audio';
  if (mime.startsWith('image/') || /\.(png|jpe?g|webp|bmp|gif|tiff?|avif)$/.test(name)) return 'image';
  if (mime.startsWith('text/') || /\.(txt|md|markdown|prompt)$/.test(name)) return 'text';
  return 'other';
}

function _decodeHtmlEntities(str) {
  return String(str || '')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'");
}

function extractDroppedImageUrl(dt) {
  if (!dt) return '';
  const html = dt.getData?.('text/html') || '';
  if (html) {
    const m = html.match(/<img[^>]+src=["']([^"']+)["']/i);
    if (m && m[1]) return _decodeHtmlEntities(m[1]).trim();
  }
  const uriList = dt.getData?.('text/uri-list') || '';
  if (uriList) {
    const line = uriList.split(/\r?\n/).map(s => s.trim()).find(s => s && !s.startsWith('#'));
    if (line && (/^(https?:|data:image\/|blob:|\/)/i.test(line))) return line;
  }
  return '';
}

function _guessImageExtFromMime(mime) {
  const m = String(mime || '').toLowerCase().split(';')[0].trim();
  if (m === 'image/jpeg') return '.jpg';
  if (m === 'image/webp') return '.webp';
  if (m === 'image/gif') return '.gif';
  if (m === 'image/bmp') return '.bmp';
  if (m === 'image/avif') return '.avif';
  if (m === 'image/tiff') return '.tiff';
  return '.png';
}

async function uploadDroppedImageUrlToTarget(target, rawUrl) {
  const url = String(rawUrl || '').trim();
  if (!target || !url) return;
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const mime = (blob.type || '').toLowerCase();
    const isImgMime = mime.startsWith('image/');
    const isInlineUrl = /^(data:|blob:)/i.test(url);
    const pathPart = isInlineUrl ? '' : (() => {
      try { return new URL(url, window.location.href).pathname || ''; } catch { return ''; }
    })();
    const rawName = pathPart ? decodeURIComponent((pathPart.split('/').pop() || '').trim()) : '';
    const hasImgExt = /\.(png|jpe?g|webp|bmp|gif|tiff?|avif)$/i.test(rawName);
    if (!isImgMime && !hasImgExt) {
      toast('拖入的链接不是有效图片');
      return;
    }
    const baseName = rawName || `dropped-image${_guessImageExtFromMime(mime)}`;
    const fileName = /\.[a-z0-9]{2,5}$/i.test(baseName)
      ? baseName
      : `${baseName}${_guessImageExtFromMime(mime)}`;
    const file = new File([blob], fileName, { type: isImgMime ? mime : 'image/png' });
    await uploadFilesToTarget(target, [file]);
  } catch {
    toast('无法直接读取跨站图片，请先保存到本地后再拖入');
  }
}

function applyPromptTextToTextarea(ta, text, { sourceName = '', mode = 'replace' } = {}) {
  if (!ta) return;
  const cleaned = String(text || '').replace(/^\uFEFF/, '');
  const nextVal = sourceName ? cleaned.trim() : cleaned;
  if (mode === 'insert') {
    const cur = ta.value || '';
    if (!cur.trim()) {
      ta.value = nextVal.trim();
    } else {
      const start = typeof ta.selectionStart === 'number' ? ta.selectionStart : cur.length;
      const end = typeof ta.selectionEnd === 'number' ? ta.selectionEnd : cur.length;
      ta.value = cur.slice(0, start) + nextVal + cur.slice(end);
    }
  } else {
    ta.value = nextVal;
  }
  ta.dispatchEvent(new Event('input', { bubbles: true }));
  if (ta.id === 'bVidPrompt' || ta.id === 'pVidPrompt') {
    updateDialogueHint();
    refreshDialogueHighlights();
  }
  if (sourceName) toast(`已拖入提示词：${sourceName}`);
}

export function acceptDroppedFile(target, f) {
  const kind = classifyDroppedFile(f);
  if (target === 'comfyJson') return kind === 'json' ? '' : '请拖入工作流配置文件';
  if (target === 'swapVid' || target === 'vidCanvas' || target === 'vidDetectCuts' || target === 'vidExtend' || target === 'vidDub') return kind === 'video' ? '' : '该上传框仅支持视频文件';
  if (target === 'vidAudio' || target === 'shotsGlobalAudio') return kind === 'audio' ? '' : '该上传框仅支持音频文件';
  if (target === 'shotsGlobalRef') return (kind === 'image' || kind === 'audio') ? '' : '该上传框仅支持图片或音频文件';
  if (target === 'vidMask' || target === 'upscaleInput' || target === 'vidControl' || target === 'swapControl') return (kind === 'image' || kind === 'video') ? '' : '该上传框仅支持图片或视频文件';
  if (target === 'vidMulti' || target === 'refmodSrc' || target.startsWith('shotRefmod:')) return (kind === 'image' || kind === 'video' || kind === 'audio') ? '' : '请拖入图片或音视频文件';
  return kind === 'image' ? '' : '该上传框仅支持图片文件';
}

export async function uploadFilesToTarget(target, fileList) {
  const raw = Array.from(fileList || []);
  if (!target || !raw.length) return;
  if (target === 'comfyJson') {
    const err = acceptDroppedFile(target, raw[0]);
    if (err) { toast(err); return; }
    const txt = await raw[0].text();
    document.getElementById('comfyJsonInput').value = txt;
    invokeAction('parseComfyJson');
    return;
  }
  const isShotRm = target.startsWith('shotRefmod:');
  const allowMulti = isShotRm || ['vidMulti', 'imgRef', 'swapExtra', 'refmodSrc', 'shotsGlobalRef', 'shotsGlobalAudio'].includes(target);
  let files = allowMulti ? raw : [raw[0]];
  if (target === 'swapExtra') {
    const curLen = Array.isArray(state.swap.extraRefs) ? state.swap.extraRefs.length : 0;
    const remain = Math.max(0, 6 - curLen);
    if (remain <= 0) {
      toast('最多支持 6 张追加参考图');
      return;
    }
    if (files.length > remain) {
      toast(`最多保留前 ${remain} 张参考图`);
      files = files.slice(0, remain);
    }
  }
  const batchShotRm = [];
  for (const f of files) {
    const typeErr = acceptDroppedFile(target, f);
    if (typeErr) { toast(typeErr); continue; }
    try {
      const fd = new FormData();
      fd.append('file', f);
      const resp = await fetch('/api/upload', { method: 'POST', body: fd });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || '上传失败');
      if (isShotRm) {
        batchShotRm.push({ path: data.path, url: data.url, name: data.orig_name, media_type: data.media_type });
      } else {
        applyUploadedFile(target, data);
      }
    } catch (err) {
      toast(err.message);
    }
  }
  if (isShotRm && batchShotRm.length) {
    const shotIdx = Number(target.split(':')[1]);
    openRefmodModal('video', { shotIdx, prefillRefs: batchShotRm });
  }
}

export function getActivePromptTextarea() {
  const expand = document.getElementById('promptExpandTextarea');
  const expandMask = expand?.closest?.('.mask');
  if (expand && (!expandMask || !expandMask.classList.contains('hidden'))) return expand;
  const isPro = store.mode === 'pro';
  const task = store.task || 'video';
  if (task === 'image') return document.getElementById(isPro ? 'pImgPrompt' : 'bImgPrompt');
  if (task === 'swap') return document.getElementById(isPro ? 'pSwapCustomPrompt' : 'bSwapEditPrompt');
  return document.getElementById(isPro ? 'pVidPrompt' : 'bVidPrompt');
}

function resolveAutoMediaTarget(kind, count = 1) {
  const task = store.task || 'video';
  if (kind === 'json') {
    const inp = document.getElementById('comfyJsonInput');
    const mask = inp?.closest?.('.mask');
    if (inp && (!mask || !mask.classList.contains('hidden'))) return 'comfyJson';
    return '';
  }
  if (kind === 'image') {
    if (task === 'image') return 'imgRef';
    if (task === 'swap') return state.swap.rolePath ? 'swapExtra' : 'swapRole';
    if (task === 'upscale') return 'upscaleInput';
    const sub = state.video.submode || 'standard';
    if (sub === 'multiref') return 'vidMulti';
    if (sub === 'fl2va') return state.video.firstPath ? 'vidLast' : 'vidFirst';
    if (sub === 'shots') return 'shotsGlobalRef';
    if (sub === 'inpaint') return state.video.reframeMode === 'replace' ? 'reframeRef' : 'vidMask';
    if (sub === 'standard' && count > 1) {
      invokeAction('setVidSubmode', 'multiref');
      return 'vidMulti';
    }
    return 'vidSingle';
  }
  if (kind === 'video') {
    if (task === 'swap') return 'swapVid';
    if (task === 'upscale') return 'upscaleInput';
    const sub = state.video.submode || 'standard';
    if (sub === 'extend') return 'vidExtend';
    if (sub === 'dub') return 'vidDub';
    if (sub === 'inpaint') return 'vidCanvas';
    if (sub === 'multiref') return 'vidMulti';
    return '';
  }
  if (kind === 'audio') {
    const sub = state.video.submode || 'standard';
    if (sub === 'multiref') return 'vidMulti';
    if (sub === 'shots') return 'shotsGlobalAudio';
    return 'vidAudio';
  }
  return '';
}

function ensureGlobalDropOverlay() {
  let el = document.getElementById('globalDropOverlay');
  if (el) return el;
  el = document.createElement('div');
  el.id = 'globalDropOverlay';
  el.setAttribute('aria-hidden', 'true');
  el.innerHTML = '<div class="gdo-box"><div class="gdo-title">松开即可自动导入</div><div class="gdo-sub">图片 / 音视频 → 参考素材 · .txt / .md → 提示词</div></div>';
  document.body.appendChild(el);
  return el;
}

async function handleAutoDroppedFiles(files) {
  const list = Array.from(files || []);
  if (!list.length) return;
  const textFiles = [];
  const imgFiles = [];
  const vidFiles = [];
  const audFiles = [];
  const jsonFiles = [];
  const otherFiles = [];
  for (const f of list) {
    const k = classifyDroppedFile(f);
    if (k === 'text') textFiles.push(f);
    else if (k === 'image') imgFiles.push(f);
    else if (k === 'video') vidFiles.push(f);
    else if (k === 'audio') audFiles.push(f);
    else if (k === 'json') jsonFiles.push(f);
    else otherFiles.push(f);
  }
  let handled = false;
  if (textFiles.length) {
    const ta = getActivePromptTextarea();
    if (ta) {
      try {
        const txt = await textFiles[0].text();
        applyPromptTextToTextarea(ta, txt, { sourceName: textFiles[0].name, mode: 'replace' });
        handled = true;
      } catch (err) {
        toast(`读取提示词文件失败：${err?.message || err}`);
      }
    } else {
      toast('当前页面没有可填入的提示词框');
    }
  }
  if (imgFiles.length) {
    if ((store.task || 'video') === 'video' && state.video.submode === 'fl2va' && imgFiles.length >= 2) {
      await uploadFilesToTarget('vidFirst', [imgFiles[0]]);
      await uploadFilesToTarget('vidLast', [imgFiles[1]]);
    } else {
      const target = resolveAutoMediaTarget('image', imgFiles.length);
      if (target) {
        await uploadFilesToTarget(target, imgFiles);
        if (target === 'vidMulti' && (store.task || 'video') === 'video' && imgFiles.length > 1) {
          toast(`已自动导入 ${imgFiles.length} 张参考图`);
        }
      }
    }
    handled = true;
  }
  if (vidFiles.length) {
    const target = resolveAutoMediaTarget('video', vidFiles.length);
    if (target) {
      await uploadFilesToTarget(target, vidFiles);
      handled = true;
    } else {
      toast('当前模式不支持直接拖入视频，请切换到多图锁脸 / 视频续写 / 无损配音 / 局部重绘');
    }
  }
  if (audFiles.length) {
    const target = resolveAutoMediaTarget('audio', audFiles.length);
    if (target) {
      await uploadFilesToTarget(target, audFiles);
      handled = true;
    }
  }
  if (jsonFiles.length) {
    const target = resolveAutoMediaTarget('json', 1);
    if (target) {
      await uploadFilesToTarget(target, jsonFiles);
      handled = true;
    } else {
      toast('请先打开 ComfyUI 导入框后再拖入 .json 文件');
    }
  }
  if (!handled && otherFiles.length) {
    toast('不支持该文件类型，请拖入图片、音视频或 .txt / .md 提示词文件');
  }
}

export function bindDropZones() {
  if (window._dropZonesBound) return;
  window._dropZonesBound = true;
  let activeDrop = null;
  let overlay = null;
  const setOverlay = (show) => {
    if (!overlay && show) overlay = ensureGlobalDropOverlay();
    if (overlay) overlay.classList.toggle('show', !!show);
  };
  const clearDrop = () => {
    if (activeDrop) { activeDrop.classList.remove('dragover', 'drag-over'); activeDrop = null; }
    setOverlay(false);
  };
  const findPromptDropTarget = (node, { includeCard = false } = {}) => {
    const el = (node && (node.nodeType === 1 || typeof node.closest === 'function')) ? node : node?.parentElement;
    if (!el || activeRefDrag) return null;
    const expandTa = el.closest?.('#promptExpandTextarea');
    if (expandTa) return { drop: expandTa, ta: expandTa, cls: 'dragover', kind: 'prompt' };
    const bWrap = el.closest?.('#bVidPromptHighlightWrap');
    if (bWrap) {
      const ta = document.getElementById('bVidPrompt');
      return ta ? { drop: bWrap, ta, cls: 'dragover', kind: 'prompt' } : null;
    }
    const pWrap = el.closest?.('#pVidPromptHighlightWrap');
    if (pWrap) {
      const ta = document.getElementById('pVidPrompt');
      return ta ? { drop: pWrap, ta, cls: 'dragover', kind: 'prompt' } : null;
    }
    if (includeCard) {
      const bCard = el.closest?.('#bVidPromptCard');
      if (bCard) {
        const box = document.getElementById('bVidPromptHighlightWrap') || document.getElementById('bVidPrompt');
        const ta = document.getElementById('bVidPrompt');
        return (box && ta) ? { drop: box, ta, cls: 'dragover', kind: 'prompt' } : null;
      }
      const pCard = el.closest?.('#pVidPromptWrap');
      if (pCard) {
        const box = document.getElementById('pVidPromptHighlightWrap') || document.getElementById('pVidPrompt');
        const ta = document.getElementById('pVidPrompt');
        return (box && ta) ? { drop: box, ta, cls: 'dragover', kind: 'prompt' } : null;
      }
    }
    return null;
  };
  const findDropTarget = (node) => {
    const el = (node && (node.nodeType === 1 || typeof node.closest === 'function')) ? node : node?.parentElement;
    if (!el || activeRefDrag) return null;
    const swapExtraDrop = el.closest?.('#bSwapExtraWrap, #pSwapExtraWrap');
    if (swapExtraDrop) return { drop: swapExtraDrop, target: 'swapExtra', cls: 'drag-over' };
    const shotsGlobalDrop = el.closest?.('#bShotsGlobalRefsBox, #pShotsGlobalRefsBox');
    if (shotsGlobalDrop) return { drop: shotsGlobalDrop, target: 'shotsGlobalRef', cls: 'drag-over' };
    const vidMultiList = el.closest?.('#bVidMultiList, #pVidMultiList');
    if (vidMultiList) return { drop: vidMultiList, target: 'vidMulti', cls: 'drag-over' };
    const drop = el.closest?.('.drop[onclick*="pickFile("]');
    if (drop) {
      const m = (drop.getAttribute('onclick') || '').match(/pickFile\('([^']+)'\)/);
      return m ? { drop, target: m[1], cls: 'dragover' } : null;
    }
    const rfDrop = el.closest?.('.rf-canvas-wrap')
      || el.closest?.('.rf-panel')
      || ((state.video.reframeMode === 'outpaint' || state.video.reframeMode === 'erase') ? el.closest?.('#bv-inp-box, #pv-inp-box') : null);
    if (rfDrop) return { drop: rfDrop, target: 'vidCanvas', cls: 'dragover' };
    return null;
  };
  const hasFiles = (dt) => !activeRefDrag && !!dt && (
    Array.from(dt.types || []).some(t => t === 'Files' || t === 'application/x-moz-file')
    || Array.from(dt.items || []).some(it => it?.kind === 'file')
  );
  const hasDroppedText = (dt) => !activeRefDrag && !!dt && (
    Array.from(dt.types || []).some(t => t === 'text/plain' || t === 'text/uri-list' || t === 'text/html')
  );
  const hasDroppedUrlOrHtml = (dt) => !activeRefDrag && !!dt && (
    Array.from(dt.types || []).some(t => t === 'text/uri-list' || t === 'text/html')
  );
  const hasTelaPromptPayload = (dt) => !activeRefDrag && !!dt && (
    Array.from(dt.types || []).some(t => t === 'application/x-tela-prompt')
  );

  document.addEventListener('dragenter', (e) => {
    const dt = e.dataTransfer;
    if (hasTelaPromptPayload(dt)) {
      e.preventDefault();
      const hit = findPromptDropTarget(e.target, { includeCard: true });
      if (activeDrop && activeDrop !== hit?.drop) {
        activeDrop.classList.remove('dragover', 'drag-over');
        activeDrop = null;
      }
      if (hit) {
        activeDrop = hit.drop;
        activeDrop.classList.add(hit.cls);
        setOverlay(false);
      } else {
        setOverlay(true);
      }
      return;
    }
    if (hasFiles(dt)) {
      e.preventDefault();
      const hit = findPromptDropTarget(e.target, { includeCard: true }) || findDropTarget(e.target);
      if (activeDrop && activeDrop !== hit?.drop) {
        activeDrop.classList.remove('dragover', 'drag-over');
        activeDrop = null;
      }
      if (hit) {
        activeDrop = hit.drop;
        activeDrop.classList.add(hit.cls);
        setOverlay(false);
      } else {
        setOverlay(true);
      }
      return;
    }
    if (!activeRefDrag) {
      const pHit = findPromptDropTarget(e.target);
      if (pHit && hasDroppedText(dt)) {
        if (e.target !== pHit.ta) e.preventDefault();
        if (activeDrop && activeDrop !== pHit.drop) {
          activeDrop.classList.remove('dragover', 'drag-over');
          activeDrop = null;
        }
        activeDrop = pHit.drop;
        activeDrop.classList.add(pHit.cls);
        setOverlay(false);
        return;
      }
      const mHit = findDropTarget(e.target);
      if (mHit && hasDroppedUrlOrHtml(dt)) {
        e.preventDefault();
        if (activeDrop && activeDrop !== mHit.drop) {
          activeDrop.classList.remove('dragover', 'drag-over');
          activeDrop = null;
        }
        activeDrop = mHit.drop;
        activeDrop.classList.add(mHit.cls);
        setOverlay(false);
        return;
      }
      if (hasDroppedUrlOrHtml(dt)) {
        e.preventDefault();
        setOverlay(true);
      }
    }
  });
  document.addEventListener('dragover', (e) => {
    const dt = e.dataTransfer;
    if (hasTelaPromptPayload(dt)) {
      e.preventDefault();
      dt.dropEffect = 'copy';
      const hit = findPromptDropTarget(e.target, { includeCard: true });
      if (activeDrop && activeDrop !== hit?.drop) {
        activeDrop.classList.remove('dragover', 'drag-over');
        activeDrop = null;
      }
      if (hit) {
        activeDrop = hit.drop;
        activeDrop.classList.add(hit.cls);
        setOverlay(false);
      } else {
        setOverlay(true);
      }
      return;
    }
    if (hasFiles(dt)) {
      e.preventDefault();
      dt.dropEffect = 'copy';
      const hit = findPromptDropTarget(e.target, { includeCard: true }) || findDropTarget(e.target);
      if (activeDrop && activeDrop !== hit?.drop) {
        activeDrop.classList.remove('dragover', 'drag-over');
        activeDrop = null;
      }
      if (hit) {
        activeDrop = hit.drop;
        activeDrop.classList.add(hit.cls);
        setOverlay(false);
      } else {
        setOverlay(true);
      }
      return;
    }
    if (!activeRefDrag) {
      const pHit = findPromptDropTarget(e.target);
      if (pHit && hasDroppedText(dt)) {
        if (e.target !== pHit.ta) e.preventDefault();
        dt.dropEffect = 'copy';
        if (activeDrop && activeDrop !== pHit.drop) {
          activeDrop.classList.remove('dragover', 'drag-over');
          activeDrop = null;
        }
        activeDrop = pHit.drop;
        activeDrop.classList.add(pHit.cls);
        setOverlay(false);
        return;
      }
      const mHit = findDropTarget(e.target);
      if (mHit && hasDroppedUrlOrHtml(dt)) {
        e.preventDefault();
        dt.dropEffect = 'copy';
        if (activeDrop && activeDrop !== mHit.drop) {
          activeDrop.classList.remove('dragover', 'drag-over');
          activeDrop = null;
        }
        activeDrop = mHit.drop;
        activeDrop.classList.add(mHit.cls);
        setOverlay(false);
        return;
      }
      if (hasDroppedUrlOrHtml(dt)) {
        e.preventDefault();
        dt.dropEffect = 'copy';
        setOverlay(true);
      }
    }
  });
  document.addEventListener('dragleave', (e) => {
    if (!e.relatedTarget) {
      clearDrop();
    } else if (activeDrop && !activeDrop.contains(e.relatedTarget)) {
      activeDrop.classList.remove('dragover', 'drag-over');
      activeDrop = null;
    }
  });
  document.addEventListener('dragend', clearDrop);
  document.addEventListener('drop', async (e) => {
    const dt = e.dataTransfer;
    const telaPromptMode = hasTelaPromptPayload(dt);
    const filesMode = hasFiles(dt);
    const pHit = findPromptDropTarget(e.target, { includeCard: filesMode || telaPromptMode });
    const mHit = findDropTarget(e.target);
    clearDrop();
    if (telaPromptMode) {
      e.preventDefault();
      e.stopPropagation();
      const txt = dt.getData?.('application/x-tela-prompt') || dt.getData?.('text/plain') || '';
      const ta = pHit?.ta || getActivePromptTextarea();
      if (ta && txt.trim()) {
        applyPromptTextToTextarea(ta, txt, { sourceName: 'Auto-Prompt', mode: 'replace' });
      } else if (!ta) {
        toast('当前页面没有可填入的提示词框');
      }
      return;
    }
    if (filesMode) {
      e.preventDefault();
      e.stopPropagation();
      const files = Array.from(dt?.files || []);
      if (!files.length) return;
      if (pHit) {
        const txtFile = files.find(f => classifyDroppedFile(f) === 'text');
        if (!txtFile) {
          // Dropped image/media over prompt area -> smart fallback to auto media target
          await handleAutoDroppedFiles(files);
          return;
        }
        try {
          const text = await txtFile.text();
          applyPromptTextToTextarea(pHit.ta, text, { sourceName: txtFile.name, mode: 'replace' });
        } catch (err) {
          toast(`读取提示词文件失败：${err?.message || err}`);
        }
        const rest = files.filter(f => f !== txtFile);
        if (rest.length) await handleAutoDroppedFiles(rest);
        return;
      }
      if (mHit) {
        const textFiles = files.filter(f => classifyDroppedFile(f) === 'text');
        const otherFiles = files.filter(f => classifyDroppedFile(f) !== 'text');
        if (otherFiles.length) await uploadFilesToTarget(mHit.target, otherFiles);
        if (textFiles.length) await handleAutoDroppedFiles(textFiles);
        return;
      }
      await handleAutoDroppedFiles(files);
      return;
    }
    if (!activeRefDrag) {
      if (pHit && hasDroppedText(dt)) {
        if (e.target !== pHit.ta) {
          e.preventDefault();
          e.stopPropagation();
          const txt = dt.getData?.('text/plain') || '';
          if (txt.trim()) applyPromptTextToTextarea(pHit.ta, txt, { mode: 'insert' });
        } else {
          setTimeout(() => {
            if (pHit.ta.id === 'bVidPrompt' || pHit.ta.id === 'pVidPrompt') {
              updateDialogueHint();
              refreshDialogueHighlights();
            }
          }, 0);
        }
        return;
      }
      if (mHit && hasDroppedUrlOrHtml(dt)) {
        const imgUrl = extractDroppedImageUrl(dt);
        if (imgUrl) {
          e.preventDefault();
          e.stopPropagation();
          await uploadDroppedImageUrlToTarget(mHit.target, imgUrl);
        }
        return;
      }
      if (hasDroppedUrlOrHtml(dt)) {
        const imgUrl = extractDroppedImageUrl(dt);
        if (imgUrl) {
          e.preventDefault();
          e.stopPropagation();
          const target = resolveAutoMediaTarget('image', 1);
          if (target) await uploadDroppedImageUrlToTarget(target, imgUrl);
          return;
        }
        const plain = dt.getData?.('text/plain') || '';
        const inEditable = e.target?.closest?.('input, textarea, [contenteditable="true"]');
        if (plain.trim() && !inEditable) {
          const ta = getActivePromptTextarea();
          if (ta) {
            e.preventDefault();
            e.stopPropagation();
            applyPromptTextToTextarea(ta, plain, { mode: 'replace' });
            toast('已自动填入提示词');
          }
        }
      }
    }
  });
}

export function _classifyRatioJs(w, h) {
  if (!w || !h) return '';
  const r = w / h;
  if (r >= 2.05) return '21:9';
  if (r >= 1.55) return '16:9';
  if (r >= 1.15) return '4:3';
  if (r <= 0.65) return '9:16';
  if (r <= 0.88) return '3:4';
  return '1:1';
}

export function applySuggestedMediaAspect(kind, meta, fallbackUrl = '') {
  const applyAsp = (asp, w, h) => {
    if (!asp) return;
    if (kind === 'video') {
      if (state.video.aspect !== 'custom' && state.video.aspect !== asp) {
        invokeAction('syncVidField', 'aspect', asp);
        toast(`已按素材尺寸${w && h ? ` (${w}×${h})` : ''} 自动切换视频比例为 ${asp}`);
      }
    } else if (kind === 'image') {
      if (state.image.aspect !== 'custom' && state.image.aspect !== asp) invokeAction('syncImgField', 'aspect', asp);
    }
  };
  if (meta && meta.probed && meta.suggested_aspect) {
    applyAsp(meta.suggested_aspect, meta.width, meta.height);
    return;
  }
  if (fallbackUrl && typeof Image === 'function') {
    const img = new Image();
    img.onload = () => {
      const w = img.naturalWidth || 0;
      const h = img.naturalHeight || 0;
      const asp = _classifyRatioJs(w, h);
      if (asp) applyAsp(asp, w, h);
    };
    img.src = fallbackUrl;
  }
}

export function applyUploadedFile(target, d) {
  if (target === 'swapRole') {
    state.swap.rolePath = d.path; state.swap.roleUrl = d.url; state.swap.roleThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.swap.roleName = d.orig_name;
    invokeAction('renderSwapDrops');
    invokeAction('renderSwapAiInputsSummary');
    invokeAction('updateSwapPinsHint');
    if (state.swap.engine !== 'viggle_edit' && appStatus?.llm_enabled && appStatus?.config?.llm_auto_analyze) invokeAction('aiAnalyzeSwap', 'role');
  } else if (target === 'swapVid') {
    state.swap.vidPath = d.path; state.swap.vidUrl = d.url; state.swap.vidThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.swap.vidName = d.orig_name; state.swap.vidMeta = d.meta;
    const vDur = Number(d.meta?.duration || 0);
    if (vDur > 0) {
      if (vDur <= 5.5) invokeAction('syncSwapField', 'start', 0);
      else if ((state.swap.startSec || 0) + 5.17 > vDur) invokeAction('syncSwapField', 'start', Math.max(0, Math.floor((vDur - 5.2) * 2) / 2));
    }
    state.swap.lastCutInfo = null;
    invokeAction('renderSwapDrops');
    invokeAction('bwOnSwapVideoUploaded');
    invokeAction('renderSwapAiInputsSummary');
    invokeAction('syncSwapField', 'aspect', state.swap.aspect);
    if (state.swap.engine !== 'viggle_edit' && appStatus?.llm_enabled && appStatus?.config?.llm_auto_analyze) invokeAction('aiAnalyzeSwap', 'video');
  } else if (target === 'swapExtra') {
    if (state.swap.extraRefs.length < 6) {
      state.swap.extraRefs.push({
        path: d.path,
        url: d.url,
        thumbUrl: d.thumb_url || buildThumbUrl(d.url, '', 360),
        name: d.orig_name,
        role: 'outfit',
        customRole: '',
      });
    } else {
      toast('最多支持 6 张追加参考图');
    }
    renderSwapExtras();
  } else if (target === 'swapMask') {
    state.swap.maskPath = d.path; state.swap.maskName = d.orig_name;
    document.getElementById('psMaskBtn').textContent = d.orig_name;
    document.getElementById('psMaskClr').classList.remove('hidden');
  } else if (target === 'vidSingle') {
    state.video.singlePath = d.path; state.video.singleUrl = d.url; state.video.singleThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.singleName = d.orig_name; state.video.singleMeta = d.meta || null;
    invokeAction('renderVidDrops');
    applySuggestedMediaAspect('video', d.meta, d.url);
    invokeAction('renderBeginnerPresetDocks');
    invokeAction('schedulePreview', true);
  } else if (target === 'vidMulti') {
    const imgCount = state.video.multiItems.filter(x => x.media_type === 'image').length;
    const vidCount = state.video.multiItems.filter(x => x.media_type === 'video').length;
    const audCount = state.video.multiItems.filter(x => x.media_type === 'audio').length;
    if (d.media_type === 'image' && imgCount >= 9) { toast('多参模式最多支持 9 张参考图片'); return; }
    if (d.media_type === 'video' && vidCount >= 16) { toast('多视频参考上限为 16 个视频'); return; }
    if (d.media_type === 'audio' && audCount >= 16) { toast('多参模式最多 16 个参考音频'); return; }
    state.video.multiItems.push({ path: d.path, url: d.url, thumbUrl: d.thumb_url || buildThumbUrl(d.url, '', 360), name: d.orig_name, media_type: d.media_type });
    invokeAction('renderVidMultiList');
  } else if (target === 'vidFirst') {
    const hadFirst = !!state.video.firstPath;
    state.video.firstPath = d.path; state.video.firstUrl = d.url; state.video.firstThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.firstName = d.orig_name; state.video.firstMeta = d.meta || null;
    invokeAction('renderVidDrops');
    if (!hadFirst || !state.video.lastPath) applySuggestedMediaAspect('video', d.meta, d.url);
    if (state.video.submode === 'shots') invokeAction('renderShotCards');
  } else if (target === 'vidLast') {
    state.video.lastPath = d.path; state.video.lastUrl = d.url; state.video.lastThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.lastName = d.orig_name; state.video.lastMeta = d.meta || null;
    invokeAction('renderVidDrops');
    if (!state.video.firstPath) applySuggestedMediaAspect('video', d.meta, d.url);
  } else if (target === 'shotsGlobalRef' || target === 'shotsGlobalAudio') {
    if (!Array.isArray(state.video.shotsRefs)) state.video.shotsRefs = [];
    const mType = d.media_type === 'audio' || target === 'shotsGlobalAudio' ? 'audio' : 'image';
    const isAudItem = (x) => x?.media_type === 'audio' || /\.(wav|mp3|m4a|flac|ogg|aac)$/i.test(x?.path || x?.name || '');
    const imgCnt = state.video.shotsRefs.filter(x => !isAudItem(x)).length;
    const audCnt = state.video.shotsRefs.filter(isAudItem).length;
    if (mType === 'image' && imgCnt >= 9) return toast('全局参考图最多支持 9 张');
    if (mType === 'audio' && audCnt >= 16) return toast('全局音色参考最多支持 16 条');
    state.video.shotsRefs.push({ path: d.path, url: d.url, name: d.orig_name, media_type: mType, sizeMode: '', promptOnly: false });
    invokeAction('renderShotsGlobalRefs');
    refreshCompatibilitySelects();
    updateStepSummaries();
  } else if (target.startsWith('shotRef:')) {
    const idx = Number(target.split(':')[1]);
    const sh = (state.video.shots || [])[idx];
    if (sh) {
      if (!Array.isArray(sh.ref)) sh.ref = sh.ref ? [String(sh.ref)] : [];
      if (!Array.isArray(sh.refMeta)) sh.refMeta = [];
      if (sh.ref.length >= 9) return toast('单镜参考图最多支持 9 张');
      sh.ref.push(d.path);
      sh.refMeta.push({ path: d.path, url: d.url, name: d.orig_name });
      invokeAction('renderShotCards');
      refreshCompatibilitySelects();
      updateStepSummaries();
    }
  } else if (target.startsWith('shotFirst:') || target.startsWith('shotLast:')) {
    const idx = Number(target.split(':')[1]);
    const sh = (state.video.shots || [])[idx];
    if (sh) {
      if (target.startsWith('shotFirst:')) {
        sh.first_frame = d.path; sh.first_url = d.url; sh.first_name = d.orig_name;
        if (idx > 0 && sh.chain !== false) {
          sh.chain = false;
          toast('已指定首帧图，自动关闭承接上一镜');
        }
      } else {
        sh.last_frame = d.path; sh.last_url = d.url; sh.last_name = d.orig_name;
      }
      invokeAction('renderShotCards');
      updateStepSummaries();
    }
  } else if (target === 'vidAudio') {
    state.video.audioPath = d.path; state.video.audioName = d.orig_name;
    document.getElementById('pvAudioBtn').textContent = d.orig_name;
  } else if (target === 'reframeRef') {
    state.video.reframeRefImagePath = d.path;
    state.video.reframeRefImageUrl = d.url;
    state.video.reframeRefImageThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360);
    state.video.reframeRefImageName = d.orig_name;
    invokeAction('onReframeReplaceRefChanged');
  } else if (target === 'vidCanvas') {
    state.video.canvasPath = d.path; state.video.canvasUrl = d.url; state.video.canvasThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.canvasName = d.orig_name;
    invokeAction('renderInpaintDrops', 'video');
    invokeAction('onReframeCanvasChanged');
    if (!(state.video.submode === 'inpaint' && state.video.reframeMode === 'outpaint')) {
      applySuggestedMediaAspect('video', d.meta, d.url);
    }
  } else if (target === 'vidMask') {
    state.video.maskPath = d.path; state.video.maskUrl = d.url; state.video.maskThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.maskName = d.orig_name;
    invokeAction('renderInpaintDrops', 'video');
  } else if (target === 'vidExtend') {
    state.video.extendPath = d.path; state.video.extendUrl = d.url; state.video.extendThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.extendName = d.orig_name; state.video.extendMeta = d.meta || null;
    invokeAction('renderVidDrops');
    applySuggestedMediaAspect('video', d.meta, '');
  } else if (target === 'vidDub') {
    state.video.dubPath = d.path; state.video.dubUrl = d.url; state.video.dubThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.video.dubName = d.orig_name; state.video.dubMeta = d.meta || null;
    invokeAction('renderVidDrops');
  } else if (target === 'imgCanvas') {
    state.image.canvasPath = d.path; state.image.canvasUrl = d.url; state.image.canvasThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.image.canvasName = d.orig_name;
    invokeAction('renderInpaintDrops', 'image');
  } else if (target === 'imgMask') {
    state.image.maskPath = d.path; state.image.maskUrl = d.url; state.image.maskThumbUrl = d.thumb_url || buildThumbUrl(d.url, '', 360); state.image.maskName = d.orig_name;
    invokeAction('renderInpaintDrops', 'image');
  } else if (target === 'refmodSrc') {
    refmodDraftRefs.push({ path: d.path, url: d.url, thumbUrl: d.thumb_url || buildThumbUrl(d.url, '', 360), name: d.orig_name, media_type: d.media_type });
    renderRefmodDraftList();
  } else if (target === 'imgRef') {
    if (state.image.refs.length < 9) state.image.refs.push({ path: d.path, url: d.url, thumbUrl: d.thumb_url || buildThumbUrl(d.url, '', 360), name: d.orig_name });
    invokeAction('renderImgRefList');
  } else if (target === 'vidControl' || target === 'swapControl') {
    const kind = target === 'vidControl' ? 'video' : 'swap';
    state[kind].controlMedia = d.path; state[kind].controlName = d.orig_name;
    if (!state[kind].controlnet || state[kind].controlnet === 'off') state[kind].controlnet = 'auto';
    renderControlUi(kind);
    invokeAction('schedulePreview');
  } else if (target === 'vidDetectCuts') {
    invokeAction('applyDetectedCutsFromVideo', d.path);
    return;
  } else if (target === 'upscaleInput') {
    invokeAction('setUpscaleInput', {
      path: d.path,
      url: d.url,
      thumbUrl: d.thumb_url || buildThumbUrl(d.url, '', 360),
      name: d.orig_name,
      mediaType: d.media_type || (/\.(mp4|mov|mkv|webm|avi)$/i.test(d.orig_name || '') ? 'video' : 'image'),
      meta: d.meta || null,
    });
  }
  invokeAction('updateCli');
}

const _lb = { scale: 1, x: 0, y: 0, dragging: false, startX: 0, startY: 0, origX: 0, origY: 0 };

function _applyLbTransform() {
  const img = document.getElementById('imgLightboxImg');
  const lbl = document.getElementById('imgLightboxZoomLbl');
  if (img && img.style) {
    img.style.transform = `translate(${_lb.x.toFixed(1)}px, ${_lb.y.toFixed(1)}px) scale(${_lb.scale.toFixed(3)})`;
  }
  if (lbl) lbl.textContent = Math.abs(_lb.scale - 1) < 0.01 ? '1:1' : `${Math.round(_lb.scale * 100)}%`;
}

export function lbResetZoom() {
  _lb.scale = 1;
  _lb.x = 0;
  _lb.y = 0;
  _lb.dragging = false;
  document.getElementById('imgLightboxStage')?.classList?.remove('is-panning');
  _applyLbTransform();
}

export function lbZoomBy(factor) {
  const next = Math.max(0.5, Math.min(8, _lb.scale * (Number(factor) || 1)));
  _lb.scale = next;
  if (next <= 1.001 && Math.abs(next - 1) < 0.05) {
    _lb.scale = 1;
    _lb.x = 0;
    _lb.y = 0;
  }
  _applyLbTransform();
}

export function initLightboxControls() {
  const stage = document.getElementById('imgLightboxStage');
  if (!stage || stage.dataset?.lbBound || typeof stage.addEventListener !== 'function') return;
  if (stage.dataset) stage.dataset.lbBound = '1';
  stage.addEventListener('wheel', (e) => {
    e.preventDefault?.();
    lbZoomBy(e.deltaY < 0 ? 1.15 : 1 / 1.15);
  }, { passive: false });
  stage.addEventListener('dblclick', () => {
    if (_lb.scale > 1.05) lbResetZoom();
    else { _lb.scale = 2; _applyLbTransform(); }
  });
  stage.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault?.();
    _lb.dragging = true;
    _lb.startX = e.clientX;
    _lb.startY = e.clientY;
    _lb.origX = _lb.x;
    _lb.origY = _lb.y;
    stage.classList?.add('is-panning');
  });
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('mousemove', (e) => {
      if (!_lb.dragging) return;
      _lb.x = _lb.origX + (e.clientX - _lb.startX);
      _lb.y = _lb.origY + (e.clientY - _lb.startY);
      _applyLbTransform();
    });
    window.addEventListener('mouseup', () => {
      if (!_lb.dragging) return;
      _lb.dragging = false;
      document.getElementById('imgLightboxStage')?.classList?.remove('is-panning');
    });
  }
}

export function previewBySrc(src, name) {
  if (!src) return;
  initLightboxControls();
  lbResetZoom();
  const img = document.getElementById('imgLightboxImg');
  const nm = document.getElementById('imgLightboxName');
  const box = document.getElementById('imgLightbox');
  if (img) img.src = src;
  if (nm) nm.textContent = name || '';
  box?.classList?.add('show');
}

export function thumbAttrs(url, name, thumbUrl = '') {
  const tUrl = thumbUrl || buildThumbUrl(url, '', 360) || url;
  return `loading="lazy" src="${esc(tUrl)}" data-full-src="${esc(url)}" data-fallback-src="${esc(url)}" data-nm="${esc(name || '')}" onerror="onThumbImgError(this)" onclick="event.stopPropagation();previewBySrc(this.dataset.fullSrc||this.src,this.dataset.nm)" title="点击查看大图"`;
}

export function closePreview() {
  const box = document.getElementById('imgLightbox');
  if (!box || !box.classList.contains('show')) return;
  box.classList.remove('show');
  lbResetZoom();
  const img = document.getElementById('imgLightboxImg');
  if (img) img.src = '';
}

export function reorderRefList(group, fromIdx, toIdx) {
  const map = {
    swapExtra: { list: () => state.swap.extraRefs, render: () => { invokeAction('renderSwapExtraList'); invokeAction('updateCli'); } },
    vidMulti: { list: () => state.video.multiItems, render: () => { invokeAction('renderVidMultiList'); invokeAction('updateCli'); } },
    imgRef: { list: () => state.image.refs, render: () => { invokeAction('renderImgRefList'); invokeAction('updateCli'); } },
    refmodDraft: { list: () => refmodDraftRefs, render: () => renderRefmodDraftList() },
  };
  const cfg = map[group];
  if (!cfg) return;
  const arr = cfg.list();
  if (!Array.isArray(arr) || fromIdx < 0 || toIdx < 0 || fromIdx >= arr.length || toIdx >= arr.length || fromIdx === toIdx) return;
  const [moved] = arr.splice(fromIdx, 1);
  arr.splice(toIdx, 0, moved);
  cfg.render();
}

export function attachRefReorderHandlers(containerIds, group) {
  for (const id of containerIds) {
    const el = document.getElementById(id);
    if (!el || el.dataset.dragBound === '1' || typeof el.addEventListener !== 'function') continue;
    el.dataset.dragBound = '1';
    el.addEventListener('dragstart', (e) => {
      const chip = e.target?.closest?.('.ref-chip[data-ref-idx]');
      if (!chip || chip.dataset.refGroup !== group) return;
      if (['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(e.target?.tagName || '')) {
        e.preventDefault();
        return;
      }
      const index = Number(chip.dataset.refIdx);
      if (Number.isNaN(index)) return;
      activeRefDrag = { group, index };
      chip.classList.add('dragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData(TELA_REF_DRAG_MIME, JSON.stringify({ group, index }));
      }
    });
    el.addEventListener('dragover', (e) => {
      if (!activeRefDrag || activeRefDrag.group !== group) return;
      const chip = e.target?.closest?.('.ref-chip[data-ref-idx]');
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      el.querySelectorAll('.ref-chip.drag-over').forEach(n => { if (n !== chip) n.classList.remove('drag-over'); });
      if (chip && chip.dataset.refGroup === group && Number(chip.dataset.refIdx) !== activeRefDrag.index) {
        chip.classList.add('drag-over');
      }
    });
    el.addEventListener('dragleave', (e) => {
      const chip = e.target?.closest?.('.ref-chip[data-ref-idx]');
      if (chip && !chip.contains(e.relatedTarget)) chip.classList.remove('drag-over');
    });
    el.addEventListener('drop', (e) => {
      if (!activeRefDrag || activeRefDrag.group !== group) return;
      e.preventDefault();
      e.stopPropagation();
      const chip = e.target?.closest?.('.ref-chip[data-ref-idx]');
      let fromIdx = activeRefDrag.index;
      try {
        const raw = e.dataTransfer?.getData(TELA_REF_DRAG_MIME);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (parsed?.group === group && typeof parsed.index === 'number') fromIdx = parsed.index;
        }
      } catch {}
      const toIdx = chip ? Number(chip.dataset.refIdx) : -1;
      activeRefDrag = null;
      el.querySelectorAll('.ref-chip.dragging,.ref-chip.drag-over').forEach(n => n.classList.remove('dragging', 'drag-over'));
      if (!Number.isNaN(toIdx) && toIdx >= 0 && toIdx !== fromIdx) {
        reorderRefList(group, fromIdx, toIdx);
      }
    });
    el.addEventListener('dragend', () => {
      activeRefDrag = null;
      el.querySelectorAll('.ref-chip.dragging,.ref-chip.drag-over').forEach(n => n.classList.remove('dragging', 'drag-over'));
    });
  }
}

export function _refChipOrdHtml(group, i, len) {
  return len > 1
    ? `<span class="ref-ord-btns"><button type="button" class="btn btn-sm" style="padding:1px 5px;font-size:11px;" ${i === 0 ? 'disabled' : ''} onclick="event.stopPropagation();reorderRefList('${group}',${i},${i - 1})" title="上移">↑</button><button type="button" class="btn btn-sm" style="padding:1px 5px;font-size:11px;" ${i === len - 1 ? 'disabled' : ''} onclick="event.stopPropagation();reorderRefList('${group}',${i},${i + 1})" title="下移">↓</button></span>`
    : '';
}

export function _dropDimPill(meta) {
  return (meta && meta.probed && meta.width && meta.height)
    ? `<span class="drop-meta-pill">${meta.width}×${meta.height} · ${esc(meta.suggested_aspect || '')}</span>`
    : '';
}

export function _parseRefItemModifiers(raw) {
  let rem = String(raw || '').trim();
  if (!rem) return { path: '', sizeMode: '', promptOnly: false };
  let sizeMode = '';
  let promptOnly = false;
  while (rem) {
    const low = rem.toLowerCase();
    if (low.endsWith(':prompt') && rem.length > 7) {
      promptOnly = true;
      rem = rem.slice(0, -7);
      continue;
    }
    if (low.endsWith(':match') && rem.length > 6) {
      sizeMode = 'match';
      rem = rem.slice(0, -6);
      continue;
    }
    if (low.endsWith(':max') && rem.length > 4) {
      sizeMode = 'max';
      rem = rem.slice(0, -4);
      continue;
    }
    break;
  }
  return { path: rem.trim(), sizeMode, promptOnly };
}

export function _formatRefWithModifiers(it) {
  if (!it || !it.path) return '';
  let out = _parseRefItemModifiers(it.path).path;
  if (!out) return '';
  const sz = String(it.sizeMode || '').trim().toLowerCase();
  if (sz === 'match' || sz === 'max') out += ':' + sz;
  if (it.promptOnly) out += ':prompt';
  return out;
}

function _mpRefreshRefGroup(group) {
  if (group === 'vidMulti') invokeAction('renderVidMultiList');
  else if (group === 'imgRef') invokeAction('renderImgRefList');
  else invokeAction('renderSwapExtraList');
  invokeAction('schedulePreview');
}

export function setRefItemMod(group, idx, field, val) {
  const arr = group === 'vidMulti' ? state.video.multiItems : (group === 'imgRef' ? state.image.refs : state.swap.extraRefs);
  if (!arr || !arr[idx]) return;
  if (field === 'sizeMode') arr[idx].sizeMode = String(val || '');
  _mpRefreshRefGroup(group);
}

export function toggleRefPromptOnly(group, idx) {
  const arr = group === 'vidMulti' ? state.video.multiItems : (group === 'imgRef' ? state.image.refs : state.swap.extraRefs);
  if (!arr || !arr[idx]) return;
  arr[idx].promptOnly = !arr[idx].promptOnly;
  _mpRefreshRefGroup(group);
}

/* ================= @ REFERENCE AUTOCOMPLETE POPOVER ================= */

export function getRefCandidatesForInput(el) {
  let shotIdx = -1;
  if (el?.id === 'promptExpandTextarea') {
    if (Number.isInteger(store._promptExpandShotIdx) && store._promptExpandShotIdx >= 0) {
      shotIdx = store._promptExpandShotIdx;
    } else if (store._promptExpandTarget) {
      el = store._promptExpandTarget;
    }
  }
  if (shotIdx < 0 && el?.dataset?.shotIdx !== undefined && el.dataset.shotIdx !== '') {
    shotIdx = Number(el.dataset.shotIdx);
  }
  const id = el?.id || '';
  const out = [];
  const add = (tag, name, url, kind = 'image') => out.push({ tag, name: name || '', url: url || '', kind });
  if (shotIdx >= 0) {
    const v = state.video || {};
    const sh = (v.shots || [])[shotIdx] || {};
    let p = 0, au = 0;
    const gRefs = Array.isArray(v.shotsGlobalRefs) ? v.shotsGlobalRefs : (Array.isArray(v.shotsRefs) ? v.shotsRefs : []);
    gRefs.forEach(x => {
      if (x?.media_type === 'audio' || /\.(wav|mp3|m4a|flac|ogg|aac)$/i.test(x?.path || x?.name || '')) {
        add(`<Audio ${++au}>`, `全局音色 · ${x?.name || '音频'}`, '', 'audio');
      } else {
        add(`<Picture ${++p}>`, `全局 · ${x?.name || '参考图'}`, x?.url || '', 'image');
      }
    });
    if (Array.isArray(sh.refs) && sh.refs.length) {
      sh.refs.forEach(x => add(`<Picture ${++p}>`, x?.name || '本镜参考图', x?.url || '', 'image'));
    } else {
      const refMetas = Array.isArray(sh.refMeta) ? sh.refMeta : [];
      const rawRefs = Array.isArray(sh.ref) ? sh.ref : (typeof sh.ref === 'string' && sh.ref.trim() ? [sh.ref.trim()] : []);
      const n = Math.max(refMetas.length, rawRefs.length);
      for (let i = 0; i < n; i++) {
        const rm = refMetas[i] || {};
        const fallbackNm = String(rawRefs[i] || '').split(/[/\\]/).pop() || '本镜参考图';
        add(`<Picture ${++p}>`, rm.name || fallbackNm, rm.url || '', 'image');
      }
    }
    const fUrl = sh.firstUrl || sh.first_url || '';
    const lUrl = sh.lastUrl || sh.last_url || '';
    if (fUrl) add(`<Picture ${++p}>`, `首帧 · ${sh.first_name || '首帧图'}`, fUrl, 'image');
    if (lUrl) add(`<Picture ${++p}>`, `尾帧 · ${sh.last_name || '尾帧图'}`, lUrl, 'image');
    return out;
  }
  if (id === 'bVidPrompt' || id === 'pVidPrompt') {
    const v = state.video;
    if (v.submode === 'multiref') {
      let p = 0, vi = 0, au = 0;
      (v.multiItems || []).forEach(it => {
        if (it.media_type === 'video') add(`<Video ${++vi}>`, it.name, '', 'video');
        else if (it.media_type === 'audio') add(`<Audio ${++au}>`, it.name, '', 'audio');
        else add(`<Picture ${++p}>`, it.name, it.url, 'image');
      });
    } else if (v.submode === 'fl2va') {
      if (v.firstUrl) add('<Picture 1>', '首帧 · ' + v.firstName, v.firstUrl, 'image');
      if (v.lastUrl) add('<Picture 2>', '尾帧 · ' + v.lastName, v.lastUrl, 'image');
    } else if (v.submode === 'inpaint') {
      const inpUrl = v.inpImgUrl || v.canvasUrl || v.singleUrl;
      const inpName = v.canvasName || v.singleName || '待修底图';
      if (inpUrl) add('<Picture 1>', inpName, inpUrl, 'image');
    } else if (v.submode === 'extend') {
      const extUrl = v.extendVidUrl || v.extendUrl;
      if (extUrl) add('<Video 1>', '续写视频 · ' + (v.extendName || ''), '', 'video');
    } else if (v.submode === 'dub') {
      const dubUrl = v.dubVidUrl || v.dubUrl;
      if (dubUrl) add('<Video 1>', '配音原片 · ' + (v.dubName || ''), '', 'video');
    } else if (v.singleUrl) {
      add('<Picture 1>', v.singleName, v.singleUrl, 'image');
    }
  } else if (id === 'bSwapEditPrompt' || id === 'pSwapCustomPrompt' || id === 'bSwapSceneNote' || id === 'pSwapSceneNote') {
    if (state.swap.roleUrl) add('<Picture 1>', state.swap.roleName || '角色图', state.swap.roleUrl, 'image');
    (state.swap.extraRefs || []).forEach((x, i) => add(`<Picture ${i + 2}>`, x.name, x.url, 'image'));
    if (state.swap.vidUrl) add('<Video 1>', state.swap.vidName || '原视频', '', 'video');
  } else if (id === 'bImgPrompt' || id === 'pImgPrompt') {
    let p = 0;
    const inpUrl = state.image.submode === 'inpaint' ? (state.image.inpImgUrl || state.image.canvasUrl || '') : '';
    if (inpUrl) add(`<Picture ${++p}>`, `底图 · ${state.image.canvasName || '待修改底图'}`, inpUrl, 'image');
    (state.image.refs || []).forEach(x => add(`<Picture ${++p}>`, x.name, x.url, 'image'));
  }
  return out;
}

export function hideRefPop() {
  const box = document.getElementById('refPop');
  if (box) box.classList.remove('show');
  refPopState.el = null; refPopState.items = []; refPopState.idx = 0;
}

export function renderRefPop() {
  const box = document.getElementById('refPop');
  if (!box || !refPopState.el) return;
  const items = refPopState.items;
  const head = items[0]?.off ? '' : '<div class="rh">插入素材引用 · ↑↓ 选择，Enter 确认，Esc 取消</div>';
  box.innerHTML = head + items.map((it, i) => {
    if (it.off) return `<div class="ri off"><span class="nm">${esc(it.name)}</span></div>`;
    const sw = it.url
      ? `<img src="${esc(it.url)}" alt="" />`
      : `<div class="swatch" style="min-width:26px;height:26px;padding:0 5px;font-size:10px;background:${it.kind === 'video' ? '#0EA5E9' : '#7C3AED'};">${it.kind === 'video' ? '视频' : '音频'}</div>`;
    return `<div class="ri${i === refPopState.idx ? ' on' : ''}" data-i="${i}">${sw}<span class="tg mono" data-i18n-skip>${esc(it.tag)}</span><span class="nm" data-i18n-skip>${esc(it.name)}</span></div>`;
  }).join('');
  box.classList.add('show');
  const r = typeof refPopState.el.getBoundingClientRect === 'function'
    ? refPopState.el.getBoundingClientRect()
    : { left: 20, top: 80, bottom: 120 };
  const bh = Math.min(box.offsetHeight || 160, 260);
  const bw = Math.min(box.offsetWidth || 320, 380);
  const winW = (typeof window !== 'undefined' && window.innerWidth) || 1280;
  const winH = (typeof window !== 'undefined' && window.innerHeight) || 720;
  box.style.left = Math.round(Math.max(10, Math.min(r.left + 8, winW - bw - 12))) + 'px';
  const below = r.bottom + 5;
  const topPos = (below + bh + 10 <= winH) ? below : Math.max(64, r.top - bh - 5);
  box.style.top = Math.round(topPos) + 'px';
  box.querySelectorAll('.ri[data-i]').forEach(node => {
    node.addEventListener('mousedown', ev => { ev.preventDefault(); pickRefItem(Number(node.dataset.i)); });
  });
}

export function updateRefPop(ta) {
  const val = String(ta?.value || '');
  const pos = ta?.selectionStart ?? val.length;
  const m = val.slice(0, pos).match(/(^|[^\w@＠])[@＠]([^\s\n@＠]{0,20})$/u);
  if (!m) { hideRefPop(); return; }
  const at = pos - m[2].length - 1;
  const all = getRefCandidatesForInput(ta);
  const q = m[2].toLowerCase();
  let items = q ? all.filter(x => (x.tag + ' ' + x.name).toLowerCase().includes(q)) : all.slice();
  if (!all.length) items = [{ tag: '', name: '当前尚未上传参考素材，请先在上方添加图片或视频', url: '', off: true }];
  else if (!items.length) { hideRefPop(); return; }
  refPopState.el = ta; refPopState.at = at; refPopState.items = items; refPopState.idx = 0;
  renderRefPop();
}

export function pickRefItem(i) {
  const it = refPopState.items[i], ta = refPopState.el;
  if (!it || it.off || !ta) return;
  const at = refPopState.at, pos = ta.selectionStart ?? ta.value.length;
  const txt = ta.value.slice(0, at) + it.tag + ' ' + ta.value.slice(pos);
  hideRefPop();
  ta.value = txt;
  if (ta.id === 'bVidPrompt' || ta.id === 'pVidPrompt') {
    invokeAction('syncVidField', 'prompt', txt);
    updateDialogueHint();
    refreshDialogueHighlights();
  } else if (ta.id === 'bSwapEditPrompt' || ta.id === 'pSwapCustomPrompt') {
    invokeAction('syncSwapField', 'customPrompt', txt);
  } else if (ta.id === 'bSwapSceneNote' || ta.id === 'pSwapSceneNote') {
    invokeAction('syncSwapField', 'sceneNote', txt);
  } else if (ta.id === 'bImgPrompt' || ta.id === 'pImgPrompt') {
    invokeAction('syncImgField', 'prompt', txt);
  } else if (ta.id === 'promptExpandTextarea') {
    invokeAction('onPromptExpandInput');
  } else if (ta.dataset?.shotIdx !== undefined && ta.dataset.shotIdx !== '') {
    invokeAction('syncShotField', Number(ta.dataset.shotIdx), 'prompt', txt);
  }
  ta.focus?.();
  const np = at + it.tag.length + 1;
  ta.setSelectionRange?.(np, np);
}

export function bindRefAutocomplete(ta) {
  if (!ta || ta.dataset?.refAcBound) return;
  if (ta.dataset) ta.dataset.refAcBound = '1';
  ta.addEventListener('input', () => updateRefPop(ta));
  ta.addEventListener('click', () => updateRefPop(ta));
  ta.addEventListener('compositionend', () => updateRefPop(ta));
  ta.addEventListener('keydown', e => {
    const box = document.getElementById('refPop');
    if (!box?.classList.contains('show') || refPopState.el !== ta) return;
    if (refPopState.items[0]?.off) { if (e.key === 'Escape') { e.preventDefault(); hideRefPop(); } return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const n = refPopState.items.length;
      refPopState.idx = (refPopState.idx + (e.key === 'ArrowDown' ? 1 : n - 1)) % n;
      renderRefPop();
    } else if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault(); pickRefItem(refPopState.idx);
    } else if (e.key === 'Escape') {
      e.preventDefault(); hideRefPop();
    }
  });
  ta.addEventListener('blur', () => {
    const t = setTimeout(() => {
      const active = typeof document !== 'undefined' ? document.activeElement : null;
      if (refPopState.el === ta && active !== ta) hideRefPop();
    }, 150);
    t?.unref?.();
  });
}

/* ================= DIALOGUE HINT & HIGHLIGHT OVERLAY (PR #54) ================= */

export function insertDialogueTemplate(targetId = '') {
  const tid = (typeof targetId === 'string' && targetId)
    ? targetId
    : (store.mode === 'pro' ? 'pVidPrompt' : 'bVidPrompt');
  const ta = document.getElementById(tid) || document.getElementById('bVidPrompt') || document.getElementById('pVidPrompt');
  if (!ta) return;
  const val = String(ta.value || '');
  const s = ta.selectionStart ?? val.length;
  const e = ta.selectionEnd ?? val.length;
  const spIdx = val.includes('(S1)') ? 2 : 1;
  const snippet = `(S${spIdx}) says: <d>[Chinese] 在这里写一句短台词</d>`;
  const before = val.slice(0, s);
  const after = val.slice(e);
  const padL = before && !/[\s\n]$/.test(before) ? '\n' : '';
  const padR = after && !/^[\s\n]/.test(after) ? '\n' : '';
  const txt = before + padL + snippet + padR + after;
  ta.value = txt;
  invokeAction('syncVidField', 'prompt', txt);
  updateDialogueHint();
  refreshDialogueHighlights();
  ta.focus?.();
  const innerStart = before.length + padL.length + snippet.indexOf('在这里写一句短台词');
  const innerEnd = innerStart + '在这里写一句短台词'.length;
  ta.setSelectionRange?.(innerStart, innerEnd);
}

export function updateDialogueHint() {
  const p = String(state.video?.prompt || '');
  const hasDialSyntax = /<\/?d>|\(S\d+\)\s*says\s*:/i.test(p);
  const hints = ['bVidDialogueHint', 'pVidDialogueHint'].map(id => document.getElementById(id)).filter(Boolean);
  if (!hints.length) return;
  if (!hasDialSyntax) {
    hints.forEach(el => { el.classList?.add('hidden'); el.textContent = ''; });
    return;
  }
  const openCnt = (p.match(/<d>/gi) || []).length;
  const closeCnt = (p.match(/<\/d>/gi) || []).length;
  const blocks = [...p.matchAll(/<d>([\s\S]*?)<\/d>/gi)];
  const sec = Number(state.video?.seconds) || 5;
  const maxCjk = Math.max(6, Math.round(sec * 3.8));
  let msg = '';
  if (openCnt !== closeCnt) {
    msg = `⚠ 检测到未闭合的 <d>...</d> 标签（<d> ×${openCnt}，</d> ×${closeCnt}），请补齐标签否则台词可能漏音或串台。`;
  } else if (!blocks.length) {
    msg = '提示：使用 (S1) says: <d>[Chinese] 台词内容</d> 即可让指定说话人开口。';
  } else {
    const missingLang = blocks.some(b => !/^\s*\[[^\]]+\]/.test(b[1] || ''));
    const plainLen = blocks.reduce((acc, b) => acc + String(b[1] || '').replace(/^\s*\[[^\]]+\]\s*/, '').trim().length, 0);
    const baseTip = `已识别 ${blocks.length} 句台词（约 ${plainLen} 字符 · ${sec}s 建议 ≤ ${maxCjk} 中文字）`;
    msg = missingLang
      ? `${baseTip}；建议在 <d> 内以 [Chinese] / [English] 标注语种。`
      : `${baseTip} · 支持多个说话人 (S1) / (S2)。`;
  }
  hints.forEach(el => {
    el.textContent = msg;
    el.classList?.remove('hidden');
  });
}

function _buildDialogueHighlightHtml(text) {
  const src = String(text || '');
  const tokRe = /(\(S(\d+)\)\s*(?:says\s*:)?|<d>[\s\S]*?<\/d>)/gi;
  let out = '';
  let last = 0;
  let curSp = 1;
  let m;
  while ((m = tokRe.exec(src)) !== null) {
    if (m.index > last) out += esc(src.slice(last, m.index));
    const tok = m[1];
    if (m[2]) {
      curSp = ((Math.max(1, Number(m[2])) - 1) % 4) + 1;
      out += `<span class="dh-seg dh-s${curSp}">${esc(tok)}</span>`;
    } else {
      const inner = tok.slice(3, -4);
      const langM = inner.match(/^(\s*\[[^\]]+\])([\s\S]*)$/);
      const bodyHtml = langM
        ? `<span class="dh-tag">${esc(langM[1])}</span>${esc(langM[2])}`
        : esc(inner);
      out += `<span class="dh-seg dh-s${curSp}"><span class="dh-tag">&lt;d&gt;</span>${bodyHtml}<span class="dh-tag">&lt;/d&gt;</span></span>`;
    }
    last = tokRe.lastIndex;
  }
  if (last < src.length) out += esc(src.slice(last));
  return out + (src.endsWith('\n') ? '\n ' : '');
}

export function refreshDialogueHighlights() {
  const on = store.dialogueHighlight !== false;
  [
    { wrapId: 'bVidPromptHighlightWrap', taId: 'bVidPrompt', chkId: 'bVidDhToggle' },
    { wrapId: 'pVidPromptHighlightWrap', taId: 'pVidPrompt', chkId: 'pVidDhToggle' },
  ].forEach(({ wrapId, taId, chkId }) => {
    const chk = document.getElementById(chkId);
    if (chk) chk.checked = on;
    const wrap = document.getElementById(wrapId);
    const ta = document.getElementById(taId);
    if (!wrap || !ta) return;
    const val = String(ta.value || '');
    const active = on && /<\/?d>|\(S\d+\)\s*says\s*:/i.test(val);
    wrap.classList?.toggle('is-dh-on', active);
    wrap.classList?.toggle('has-val', !!val);
    const inner = wrap.querySelector?.('.prompt-highlight-inner');
    if (inner) {
      inner.innerHTML = active ? _buildDialogueHighlightHtml(val) : '';
      if (inner.style) inner.style.transform = `translate(${-(ta.scrollLeft || 0)}px, ${-(ta.scrollTop || 0)}px)`;
    }
  });
}

export function toggleDialogueHighlight(on) {
  store.dialogueHighlight = !!on;
  try { localStorage?.setItem?.('tela.ui.dialogueHighlight', on ? '1' : '0'); } catch {}
  refreshDialogueHighlights();
}

export function initDialogueHighlight() {
  try {
    const saved = localStorage?.getItem?.('tela.ui.dialogueHighlight');
    if (saved === '0') store.dialogueHighlight = false;
    else if (store.dialogueHighlight === undefined) store.dialogueHighlight = true;
  } catch {}
  ['bVidPrompt', 'pVidPrompt'].forEach(id => {
    const ta = document.getElementById(id);
    if (!ta || ta.dataset?.dhBound || typeof ta.addEventListener !== 'function') return;
    if (ta.dataset) ta.dataset.dhBound = '1';
    const syncScroll = () => {
      const wrap = ta.closest?.('.prompt-highlight-wrap');
      const inner = wrap?.querySelector?.('.prompt-highlight-inner');
      if (inner?.style) inner.style.transform = `translate(${-(ta.scrollLeft || 0)}px, ${-(ta.scrollTop || 0)}px)`;
    };
    ta.addEventListener('scroll', syncScroll);
    ta.addEventListener('input', () => { updateDialogueHint(); refreshDialogueHighlights(); });
    ta.addEventListener('compositionend', () => { updateDialogueHint(); refreshDialogueHighlights(); });
    if (typeof ResizeObserver === 'function') {
      try {
        const ro = new ResizeObserver(() => { syncScroll(); });
        ro.observe(ta);
      } catch {}
    }
  });
  updateDialogueHint();
  refreshDialogueHighlights();
}

/* ================= REFMOD MANAGEMENT & BUILDER MODAL ================= */

export function addRefmodFromSelect(kind, selId) {
  const sel = document.getElementById(selId);
  const name = (sel?.value || '').trim();
  if (!name) return toast('请先选择或新建 RefMod 模块');
  const list = state[kind]?.refmods || [];
  if (list.some(x => x.name === name)) return toast('该 RefMod 已挂载');
  list.push({ name, strength: 1.0, copies: 1 });
  renderRefmodLists(kind);
  invokeAction('schedulePreview');
}

export function _normalizeRefmodItems(list) {
  if (!Array.isArray(list)) return [];
  return list.map(rm => {
    if (rm && typeof rm === 'object') {
      const parsedSt = Number(rm.strength);
      return {
        name: String(rm.name || '').trim(),
        strength: Number.isFinite(parsedSt) ? Math.max(0, Math.min(1, parsedSt)) : 1.0,
        copies: Math.max(1, Number(rm.copies) || 1)
      };
    }
    const p = _mpParseRefmod(rm);
    return { name: p.name, strength: p.strength, copies: 1 };
  }).filter(rm => rm.name);
}

export function setGlobalRefmodStrength(kind, idx, rawVal) {
  const list = state[kind]?.refmods || [];
  if (!list[idx]) return;
  const st = Math.max(0, Math.min(1, numOr(rawVal, 1.0)));
  list[idx].strength = st;
  const map = { swap: ['bsRefmodList', 'psRefmodList'], video: ['bvRefmodList', 'pvRefmodList'], image: ['biRefmodList', 'piRefmodList'] };
  (map[kind] || []).forEach(cid => {
    const inp = document.getElementById(cid)?.querySelectorAll('.rm-str-inp')[idx];
    if (inp && document.activeElement !== inp) inp.value = String(st);
  });
  invokeAction('schedulePreview');
}

export function renderRefmodLists(kind) {
  state[kind].refmods = _normalizeRefmodItems(state[kind]?.refmods || []);
  const list = state[kind].refmods;
  const html = list.map((rm, idx) => `
    <span class="pill active">
      <span class="mono" data-i18n-skip>${esc(rm.name)}</span>
      <input type="number" class="mono rm-str-inp" value="${rm.strength ?? 1.0}" min="0" max="1" step="0.1" title="权重强度 (0~1)" onchange="setGlobalRefmodStrength('${kind}',${idx},this.value)" />
      <span class="pill-del" onclick="state['${kind}'].refmods.splice(${idx},1);renderRefmodLists('${kind}');schedulePreview()">×</span>
    </span>`).join('');
  const map = { swap: ['bsRefmodList', 'psRefmodList'], video: ['bvRefmodList', 'pvRefmodList'], image: ['biRefmodList', 'piRefmodList'] };
  (map[kind] || []).forEach(id => { const el = document.getElementById(id); if (el) el.innerHTML = html; });
  if (kind === 'swap') invokeAction('renderSwapDrops');
}

export function deleteSelectedRefmod(selId) {
  const sel = document.getElementById(selId);
  const name = (sel?.value || '').trim();
  if (!name) return toast('请先在下拉框中选择要删除的 RefMod');
  deleteRefmodByName(name);
}

export async function deleteRefmodByName(rawName) {
  const stem = _mpParseRefmod(rawName).name;
  if (!stem) return;
  const i18n = _mpGetI18n();
  if (!confirm(i18n.text(`确定从磁盘永久删除 RefMod 模块「${i18n.protect(stem)}」？删除后需要重新编译才可使用。`))) return;
  try {
    await callApiJson('/api/refmods/' + encodeURIComponent(stem), { method: 'DELETE' });
    ['swap', 'video', 'image'].forEach(k => {
      if (state[k]?.refmods) {
        state[k].refmods = state[k].refmods.filter(x => String(x.name || '').toLowerCase() !== stem.toLowerCase());
      }
    });
    (state.video.shots || []).forEach(sh => {
      if (!sh) return;
      if (Array.isArray(sh.refmod)) {
        sh.refmod = sh.refmod.filter(x => _mpParseRefmod(x).name.toLowerCase() !== stem.toLowerCase());
      } else if (typeof sh.refmod === 'string' && _mpParseRefmod(sh.refmod).name.toLowerCase() === stem.toLowerCase()) {
        sh.refmod = [];
      }
    });
    ['swap', 'video', 'image'].forEach(k => renderRefmodLists(k));
    if (state.video.submode === 'shots') invokeAction('renderShotCards');
    await invokeAction('loadStatus');
    renderRefmodModalExisting();
    invokeAction('schedulePreview');
    toast(`已从磁盘删除 RefMod：${stem}`);
  } catch (err) {
    toast(err.message);
  }
}

export function renderRefmodModalExisting() {
  const box = document.getElementById('rmExistingList');
  if (!box) return;
  const rms = appStatus?.models?.available_refmods || [];
  if (!rms.length) {
    box.innerHTML = '<div class="sub">暂无已编译的 RefMod 文件</div>';
    return;
  }
  box.innerHTML = rms.map(r => `
    <div class="rm-mgr-row">
      <div style="min-width:0;flex:1;display:flex;align-items:center;gap:7px;">
        <span class="mono" style="font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;" title="${esc(r.name)}" data-i18n-skip>${esc(r.name)}</span>
        <span class="badge b-blue" style="flex-shrink:0;">${esc(r.concept || 'latent')}</span>
        <span class="sub mono" style="flex-shrink:0;">${r.size_mb}M${r.from_fallback ? ' · 只读' : ''}</span>
      </div>
      ${r.from_fallback ? '<span class="sub" style="flex-shrink:0;">外部只读</span>' : `<button type="button" class="btn btn-sm" style="color:var(--red);flex-shrink:0;" onclick="deleteRefmodByName('${esc(r.name)}')">删除文件</button>`}
    </div>`).join('');
}

export function openRefmodModal(defaultKind, opts = {}) {
  const hasTarget = opts && opts.shotIdx != null && !Number.isNaN(Number(opts.shotIdx));
  const shotIdx = hasTarget ? Number(opts.shotIdx) : -1;
  pendingShotRefmodAttach = hasTarget ? { shotIdx, expectedName: '' } : null;
  refmodDraftRefs = Array.isArray(opts?.prefillRefs) ? [...opts.prefillRefs] : [];
  const defaultName = hasTarget ? `shot_${shotIdx + 1}_${String(Math.floor(Date.now() / 1000)).slice(-4)}` : '';
  document.getElementById('rmName').value = opts?.defaultName || defaultName;
  document.getElementById('rmDesc').value = '';
  document.getElementById('rmConcept').value = defaultKind === 'swap' ? 'character' : 'scene';
  const noteEl = document.getElementById('rmAutoTargetNote');
  if (noteEl) {
    noteEl.classList.toggle('hidden', !hasTarget);
    if (hasTarget) noteEl.textContent = `编译完成后将自动挂入：镜头 ${shotIdx + 1}`;
  }
  renderRefmodDraftList();
  renderRefmodModalExisting();
  openModal('refmodModal');
}

export function renderRefmodDraftList() {
  const box = document.getElementById('rmSrcList');
  if (!box) return;
  const len = refmodDraftRefs.length;
  box.innerHTML = refmodDraftRefs.map((it, idx) => `
    <div class="ref-chip" draggable="true" data-ref-group="refmodDraft" data-ref-idx="${idx}" title="可拖动调整参考顺序">
      <div style="display:flex;align-items:center;gap:8px;min-width:0;">
        <span class="ref-drag-handle" data-i18n-skip>⋮⋮</span>
        ${it.url && it.media_type === 'image' ? `<img ${thumbAttrs(it.url, it.name)} />` : `<span class="badge b-blue">${esc(it.media_type || 'file')}</span>`}
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" data-i18n-skip>${esc(it.name)}</span>
      </div>
      <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;">
        ${_refChipOrdHtml('refmodDraft', idx, len)}
        <button type="button" class="btn btn-sm" onclick="event.stopPropagation();refmodDraftRefs.splice(${idx},1);renderRefmodDraftList()">×</button>
      </div>
    </div>`).join('') || '<div class="sub">尚未选择参考素材（支持图片、视频或音频）</div>';
  attachRefReorderHandlers(['rmSrcList'], 'refmodDraft');
}

export async function submitBuildRefmod() {
  const name = document.getElementById('rmName').value.trim();
  if (!name) return toast('请填写模块名称');
  if (!refmodDraftRefs.length) return toast('请先选择至少 1 个参考素材');
  if (pendingShotRefmodAttach) pendingShotRefmodAttach.expectedName = name;
  try {
    await callApiJson('/api/refmod', {
      method: 'POST',
      body: JSON.stringify({
        name,
        ref_items: refmodDraftRefs.map(x => x.path),
        concept: document.getElementById('rmConcept').value,
        retention: document.getElementById('rmRetention').value,
        dtype: document.getElementById('rmDtype').value,
        ref_size_mode: document.getElementById('rmSizeMode')?.value || '1mp',
        description: document.getElementById('rmDesc').value.trim(),
      })
    });
    closeModal('refmodModal');
    callStartTaskWatch();
    toast('开始编译 RefMod：' + name);
  } catch (err) {
    pendingShotRefmodAttach = null;
    toast(err.message);
  }
}

export const SWAP_EXTRA_ROLES = [
  { val: 'outfit', label: '服装配饰', en: 'outfit/accessories' },
  { val: 'prop', label: '手持道具', en: 'handheld prop' },
  { val: 'bg', label: '背景环境', en: 'background environment' },
  { val: 'symbol', label: '符号元素', en: 'symbol or badge detail' },
  { val: 'face', label: '角色补充', en: 'supplemental character angle' },
  { val: 'other', label: '通用补充', en: 'supplementary visual detail' },
  { val: 'custom', label: '自定义...', en: 'custom detail' },
];

function _swapExtraRoleLabel(item) {
  const role = String(item?.role || 'outfit');
  if (role === 'custom') return String(item?.customRole || '').trim() || '通用补充';
  return SWAP_EXTRA_ROLES.find(r => r.val === role)?.label || role;
}

export function resolveSwapExtraRoles(refs = state.swap.extraRefs) {
  return (Array.isArray(refs) ? refs : []).map(item => {
    const role = String(item?.role || 'outfit').trim() || 'outfit';
    if (role === 'custom') return String(item?.customRole || '').trim() || 'other';
    return role;
  });
}

export function renderSwapAiInputsSummary() {
  const chips = [
    `<span class="swap-ai-chip"><strong class="mono">&lt;Picture 1&gt;</strong> <span data-i18n-skip>${esc(state.swap.roleName || '未上传')}</span></span>`,
    `<span class="swap-ai-chip"><strong class="mono">&lt;Video 1&gt;</strong> <span data-i18n-skip>${esc(state.swap.vidName || '未上传')}</span></span>`,
  ];
  (state.swap.extraRefs || []).forEach((x, idx) => {
    chips.push(`<span class="swap-ai-chip"><strong class="mono">&lt;Picture ${idx + 2}&gt;</strong> <span>${esc(_swapExtraRoleLabel(x))}</span></span>`);
  });
  if ((state.swap.sceneNote || '').trim()) {
    chips.push(`<span class="swap-ai-chip"><span>场景</span>: <span data-i18n-skip>${esc(state.swap.sceneNote.trim().slice(0, 26))}</span></span>`);
  }
  const cnt = (state.swap.rolePath ? 1 : 0) + (state.swap.vidPath ? 1 : 0) + (state.swap.extraRefs?.length || 0);
  const html = chips.join('');
  ['bSwapAiInputsSummary', 'pSwapAiInputsSummary'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  });
  ['bSwapAiInputsCount', 'pSwapAiInputsCount'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = `${cnt} 项`;
  });
  ['bSwapSceneNote', 'pSwapSceneNote'].forEach(id => {
    const el = document.getElementById(id);
    if (el && el.value !== (state.swap.sceneNote || '')) {
      el.value = state.swap.sceneNote || '';
    }
  });
}

export function syncSwapExtraRole(idx, field, val) {
  const item = state.swap.extraRefs?.[idx];
  if (!item) return;
  if (field === 'role') {
    item.role = String(val || 'outfit');
    renderSwapExtras();
  } else if (field === 'customRole') {
    item.customRole = String(val ?? '');
    renderSwapAiInputsSummary();
    document.querySelectorAll?.(`[data-swap-extra-custom="${idx}"]`).forEach(el => {
      if (el !== document.activeElement && el.value !== item.customRole) el.value = item.customRole;
    });
  }
  invokeAction('updateCli');
}

export function renderSwapExtras() {
  const isRemake = state.swap.engine === 'viggle_swap' || state.swap.engine === 'viggle_edit';
  const len = state.swap.extraRefs.length;
  const html = state.swap.extraRefs.map((x, i) => {
    const roleVal = String(x.role || 'outfit');
    const isCustom = roleVal === 'custom';
    const roleOpts = SWAP_EXTRA_ROLES.map(r => `<option value="${r.val}"${r.val === roleVal ? ' selected' : ''}>${r.label}</option>`).join('');
    return `
    <div class="ref-chip" draggable="true" data-ref-group="swapExtra" data-ref-idx="${i}" title="可拖动调整参考顺序" style="flex-wrap:wrap;gap:6px;">
      <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;">
        <span class="ref-drag-handle" data-i18n-skip>⋮⋮</span>
        <img ${thumbAttrs(x.url, x.name, x.thumbUrl)} /><span class="badge b-blue mono">${isRemake ? 'Ref #' + (i + 2) : '&lt;Picture ' + (i + 2) + '&gt;'}</span>
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" data-i18n-skip>${esc(x.name)}</span>
      </div>
      <div class="ref-role-row">
        <select class="ref-role-sel" onchange="syncSwapExtraRole(${i},'role',this.value)" title="参考用途">${roleOpts}</select>
        ${isCustom ? `<input type="text" class="ref-role-custom" data-swap-extra-custom="${i}" value="${esc(x.customRole || '')}" placeholder="自定义用途" oninput="syncSwapExtraRole(${i},'customRole',this.value)" />` : ''}
        ${!isRemake ? `<select style="width:auto;min-width:66px;padding:2px 4px;font-size:11px;" onchange="setRefItemMod('swapExtra',${i},'sizeMode',this.value)"><option value="">Auto</option><option value="match"${x.sizeMode === 'match' ? ' selected' : ''} data-i18n-skip>:match</option><option value="max"${x.sizeMode === 'max' ? ' selected' : ''} data-i18n-skip>:max</option></select>` : ''}
        ${!isRemake ? `<button type="button" class="btn btn-sm${x.promptOnly ? ' btn-blue' : ''}" style="padding:1px 6px;font-size:11px;" title="纯语义读入提示词（不编码潜空间）" onclick="event.stopPropagation();toggleRefPromptOnly('swapExtra',${i})" data-i18n-skip>:prompt</button>` : ''}
        ${_refChipOrdHtml('swapExtra', i, len)}
        <button class="btn btn-sm" onclick="event.stopPropagation();state.swap.extraRefs.splice(${i},1);renderSwapExtras();updateCli()">×</button>
      </div>
    </div>`;
  }).join('');
  ['bSwapExtraList', 'pSwapExtraList'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  });
  attachRefReorderHandlers(['bSwapExtraList', 'pSwapExtraList'], 'swapExtra');
  renderSwapAiInputsSummary();
  invokeAction('updateSwapPinsHint');
  updateStepSummaries();
}

export function renderSwapExtraList() {
  return renderSwapExtras();
}

export function buildSwapTemplateText({ style, target, role, subjectLead, resolvedRoles, sceneNote, keepBg, keepAudio }) {
  const extraN = resolvedRoles.length;
  const rolePhrase = (r) => SWAP_EXTRA_ROLES.find(p => p.val === r)?.en || String(r || 'supplementary visual detail');
  const extraList = Array.from({ length: extraN }, (_, i) => `<Picture ${i + 2}>`).join(', ');
  const others = keepBg ? 'other people, scene background, camera movement and lighting' : 'other people and camera movement';
  if (style === 'h3_6section') {
    const defs = ['subject_definitions:', `<Subject 1> is ${subjectLead} from <Picture 1>.`];
    for (let i = 0; i < extraN; i++) defs.push(`<Picture ${i + 2}> provides ${rolePhrase(resolvedRoles[i])} for <Subject 1>.`);
    defs.push(`<Subject 2> is ${target} in <Video 1>, the one being replaced.`);
    defs.push(`<Subject 3> is everything else in <Video 1>: the ${others}.`, '<Video 1> is the source reference video.');
    if (keepAudio) defs.push('<Audio 1> is the synchronized audio track of <Video 1> and is reused.');
    const ret = [
      '', 'summary:', `[video editing + reference generation${keepAudio ? ' + audio reuse' : ''}] Replace <Subject 2> in <Video 1> with <Subject 1> while keeping <Subject 3> consistent.`,
      '', 'retention_analysis:',
      '<Subject 1> (appears in [Shot 1]): fully_preserved - face, hairstyle, skin tone, and outfit from <Picture 1>.',
      '<Subject 2> (position and motion): attribute_transfer - exact posture, position, actions, and timing transferred to <Subject 1>.',
      `<Subject 3> (appears in [Shot 1]): fully_preserved - ${others} stay consistent with <Video 1>.`,
    ];
    if (keepAudio) ret.push('<Audio 1>: fully_copy - original synchronized audio track reused 1:1.');
    const noteSentence = sceneNote ? ` Scene & camera guidance: ${sceneNote}.` : '';
    return [
      ...defs, ...ret, '', 'detailed_description:',
      `[Shot 1] In the same framing as <Video 1>, <Subject 1> occupies the exact position of ${target}${extraList ? `, incorporating details from ${extraList},` : ','} performing the same actions and timing while ${others} match <Video 1>.${noteSentence}`,
      '', 'overall_soundscape:', keepAudio ? 'The original synchronized audio of <Audio 1> continues uninterrupted.' : 'Natural ambient sound matching the scene.',
      '', 'non_diegetic_music:', 'N/A',
    ].join('\n');
  }
  const extraParts = Array.from({ length: extraN }, (_, i) => `${rolePhrase(resolvedRoles[i])} from <Picture ${i + 2}>`);
  const extraClause = extraParts.length ? ` (incorporating ${extraParts.join(', ')})` : '';
  const noteClause = sceneNote ? ` Scene guidance: ${sceneNote}.` : '';
  return `Replace ${target} in <Video 1> with ${role} from <Picture 1>${extraClause}, keeping the exact face, hairstyle, skin tone, and clothing from <Picture 1> consistent in every frame, repeating the same actions and timing, and keeping the ${others} from <Video 1>.${noteClause}`;
}

export async function unloadLocalLlmVram(btn = null) {
  const orig = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '释放中...'; }
  const stEl = document.getElementById('cfgLlmStatus');
  try {
    const res = await callApiJson('/api/llm/unload-local', { method: 'POST', body: '{}' });
    const msg = res?.message || '已发送释放显存指令';
    if (stEl) { stEl.style.color = '#059669'; stEl.textContent = msg; }
    toast(msg);
  } catch (err) {
    const msg = `释放失败：${err?.message || err}`;
    if (stEl) { stEl.style.color = '#DC2626'; stEl.textContent = msg; }
    toast(msg);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

registerActions({
  unloadLocalLlmVram,
  loadPromptBank,
  getPromptTextByKind,
  applyPromptEntry,
  captureDraftPrompt,
  saveCurrentPrompt,
  savePromptFromTemp,
  deletePromptEntry,
  fillPromptById,
  renderPromptHistories,
  pickFile,
  onFileInputChange,
  classifyDroppedFile,
  acceptDroppedFile,
  uploadFilesToTarget,
  bindDropZones,
  _classifyRatioJs,
  applySuggestedMediaAspect,
  applyUploadedFile,
  previewBySrc,
  lbZoomBy,
  lbResetZoom,
  initLightboxControls,
  thumbAttrs,
  closePreview,
  reorderRefList,
  attachRefReorderHandlers,
  _refChipOrdHtml,
  _dropDimPill,
  _parseRefItemModifiers,
  _formatRefWithModifiers,
  setRefItemMod,
  toggleRefPromptOnly,
  getRefCandidatesForInput,
  hideRefPop,
  renderRefPop,
  updateRefPop,
  pickRefItem,
  bindRefAutocomplete,
  insertDialogueTemplate,
  updateDialogueHint,
  refreshDialogueHighlights,
  toggleDialogueHighlight,
  initDialogueHighlight,
  addRefmodFromSelect,
  _normalizeRefmodItems,
  setGlobalRefmodStrength,
  renderRefmodLists,
  deleteSelectedRefmod,
  deleteRefmodByName,
  renderRefmodModalExisting,
  openRefmodModal,
  renderRefmodDraftList,
  submitBuildRefmod,
  resolveSwapExtraRoles,
  renderSwapAiInputsSummary,
  syncSwapExtraRole,
  renderSwapExtras,
  renderSwapExtraList,
  buildSwapTemplateText,
});
