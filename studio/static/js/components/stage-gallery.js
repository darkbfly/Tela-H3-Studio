/* ============================================================================
 * Tela Studio Shared 4-Stage Media Viewer, X-Ray/PiP Swap Stage,
 * Paginated Output Gallery & Workspace Parameter Replay
 * ========================================================================== */

import {
  state,
  store,
  GAL_PAGE_SIZE,
  SchemaMigrator,
} from '../core/store-schema.js';
import {
  esc,
  toast,
  registerActions,
  invokeAction,
  _parseSizePairJs,
  buildThumbUrl,
  releaseVideoEl,
} from '../core/binding-actions.js';
import { callApiJson } from '../core/api-stream.js';
import {
  inferVideoTargetRoleJs,
  refreshCompatibilitySelects,
  renderDialList,
  renderExtraLoras,
  setTask,
  syncAllSearchSelects,
  syncBatchField,
  syncChainedUpscale,
  syncControlField,
  syncLatentUpscale,
  syncSparkReblockReuse,
  updateImgEngineBadge,
} from './shared-panels.js';
import {
  _classifyRatioJs,
  _normalizeRefmodItems,
  _parseRefItemModifiers,
  applySuggestedMediaAspect,
  renderRefmodLists,
} from './media-prompt.js';
import {
  renderImgRefList,
  renderInpaintDrops,
  renderUpscaleDrops,
  setImgSubmode,
  setUpscaleInput,
  syncImgField,
  syncInpaintField,
  syncUpscaleField,
} from '../workspaces/image-upscale.js';
import {
  _findSameFamilyLoraForRole,
  _shotBaseName,
  applyDualPassReplayParams,
  syncActivePresetFromReplay,
  drawSig,
  onVidDurPreset,
  renderShotsGlobalRefs,
  renderSwapDrops,
  renderSwapExtraList,
  renderVidDrops,
  renderVidMultiList,
  setShotsMode,
  setSwapCharType,
  setSwapEngine,
  setVidSubmode,
  syncExtendField,
  syncShotsFollowFirst,
  syncShotsSplitExport,
  syncSwapField,
  syncVidField,
  updateBeginnerSyncBanner,
} from '../workspaces/video-swap.js';
import { applyReframeReplayParams } from '../workspaces/video-reframe.js';

function _sgGetI18n() {
  return typeof I18n !== 'undefined' ? I18n : globalThis.I18n;
}

function _sgSetIfOpt(id, val, fb) {
  const el = document.getElementById(id);
  if (!el || val == null) return;
  el.value = [...el.options].some(o => o.value === val) ? val : (fb ?? el.value);
}

function _sgApplyChainedUpscaleParams(kind, p, withInterval = true) {
  syncChainedUpscale(kind, 'upscaler', p.upscaler || 'off');
  if (p.upscaler_scale != null) syncChainedUpscale(kind, 'scale', p.upscaler_scale);
  if (p.upscaler_quant != null) syncChainedUpscale(kind, 'quant', p.upscaler_quant);
  if (p.upscaler_detail != null) syncChainedUpscale(kind, 'detail', p.upscaler_detail);
  if (withInterval && p.upscaler_interval != null) syncChainedUpscale(kind, 'interval', p.upscaler_interval);
  if (p.upscaler_color_fix != null) syncChainedUpscale(kind, 'colorFix', p.upscaler_color_fix);
  if (p.upscaler_tile != null) syncChainedUpscale(kind, 'tile', p.upscaler_tile);
}

function _sgApplyLatentUpscaleParams(kind, px, p) {
  syncLatentUpscale(kind, 'latentUpscaler', p.latent_upscaler || 'off');
  _sgSetIfOpt(px + 'LuMode', p.latent_upscaler_mode || 'split', 'split');
  syncLatentUpscale(kind, 'mode', p.latent_upscaler_mode || 'split');
  const s1El = document.getElementById(px + 'LuS1');
  if (s1El) s1El.value = (p.latent_upscaler_s1 && Number(p.latent_upscaler_s1) > 0) ? p.latent_upscaler_s1 : '';
  syncLatentUpscale(kind, 's1', p.latent_upscaler_s1 || 0);
  const s2El = document.getElementById(px + 'LuS2');
  if (s2El) s2El.value = (p.latent_upscaler_s2 && Number(p.latent_upscaler_s2) > 0) ? p.latent_upscaler_s2 : '';
  syncLatentUpscale(kind, 's2', p.latent_upscaler_s2 || 0);
  const spSigVal = p.latent_upscaler_split_sigma ?? '';
  const spSigEl = document.getElementById(px + 'LuSplitSigma');
  if (spSigEl) spSigEl.value = spSigVal;
  syncLatentUpscale(kind, 'splitSigma', spSigVal);
  syncLatentUpscale(kind, 'denoise', p.latent_upscaler_denoise ?? 0.45);
  syncLatentUpscale(kind, 'scaleSel', p.latent_upscaler_size ? 'custom' : (p.latent_upscaler_scale ?? 2));
  syncLatentUpscale(kind, 'size', p.latent_upscaler_size || '');
  const luSteps = [1, 2].includes(Number(p.latent_upscaler_steps)) ? Number(p.latent_upscaler_steps) : 0;
  const stEl = document.getElementById(px + 'LuSteps');
  if (stEl) stEl.value = String(luSteps);
  syncLatentUpscale(kind, 'steps', luSteps);
}

function _sgApplyV0521Fields(px, p) {
  const gEl = document.getElementById(px + 'Guidance');
  if (gEl) {
    const g = String(p.guidance ?? '').trim();
    gEl.value = (g.toLowerCase() === 'off' || g.toLowerCase() === 'none') ? '' : g;
  }
  const sEl = document.getElementById(px + 'Slg');
  if (sEl) {
    const s = String(p.slg ?? '').trim();
    sEl.value = (s.toLowerCase() === 'off' || s.toLowerCase() === 'none') ? '' : s;
  }
  const resVal = String(p.refiner_residency || 'auto');
  const resEl = document.getElementById(px + 'RefinerRes');
  if (resEl) {
    if (resEl.options?.length) _sgSetIfOpt(px + 'RefinerRes', resVal, 'auto');
    else resEl.value = resVal;
  }
  const metaVal = String(p.metadata_mode || 'embed');
  const metaEl = document.getElementById(px + 'MetaMode');
  if (metaEl) {
    if (metaEl.options?.length) _sgSetIfOpt(px + 'MetaMode', metaVal, 'embed');
    else metaEl.value = metaVal;
  }
}

/* ================= GALLERY LOAD & COMPLETION SYNC ================= */

export async function loadGallery() {
  try {
    const qs = galStarredOnly ? '?starred_only=true' : '';
    const data = await callApiJson('/api/gallery' + qs);
    galleryItems = data.items || [];
    renderGallery();
  } catch {}
}

export async function toggleGalleryStarFilter() {
  galStarredOnly = !galStarredOnly;
  galPageByTask[task] = 1;
  document.getElementById('galStarFilterBtn')?.classList?.toggle('active', !!galStarredOnly);
  await loadGallery();
}

export async function toggleGalleryStar(kind, rel, name, ev) {
  if (ev?.stopPropagation) ev.stopPropagation();
  const key = rel || name;
  const item = (galleryItems || []).find(x => x.kind === kind && ((x.rel || x.name) === key || x.name === name));
  const nextStarred = item ? !item.starred : true;
  try {
    const res = await callApiJson('/api/gallery/star', {
      method: 'POST',
      body: JSON.stringify({ kind, rel: key, name: name || rel, starred: nextStarred }),
    });
    if (item) item.starred = !!res.starred;
    if (activeStageItem && activeStageItem.kind === kind && ((activeStageItem.rel || activeStageItem.name) === key || activeStageItem.name === name)) {
      activeStageItem.starred = !!res.starred;
    }
    if (galStarredOnly && !res.starred) {
      galleryItems = (galleryItems || []).filter(x => !(x.kind === kind && ((x.rel || x.name) === key || x.name === name)));
    }
    renderGallery();
  } catch (err) {
    toast(err.message || '操作失败');
  }
}

export async function refreshGallerySafe() {
  if (_galleryReloadPromise) return _galleryReloadPromise;
  _galleryReloadPromise = loadGallery().finally(() => { _galleryReloadPromise = null; });
  return _galleryReloadPromise;
}

export async function syncGalleryForCompletedTask(snap) {
  const rawSeq = snap?.completion_seq;
  if (rawSeq === undefined || rawSeq === null) return;
  const seq = Number(rawSeq) || 0;
  if (seq <= lastSeenCompletionSeq) return;
  lastSeenCompletionSeq = seq;

  const comp = snap?.last_completed || null;
  if (comp && comp.status === 'failed' && snap?.active) {
    toast(_sgGetI18n().text('❌ ' + (comp.error || '队列中有一项任务失败，请查看日志')));
  }
  await refreshGallerySafe();
  if (document.getElementById('taskDrawerModal')?.classList.contains('open')) {
    invokeAction('loadHistoryList');
  }
  if (comp && comp.status === 'done' && ['swap', 'video', 'image', 'upscale'].includes(comp.kind)) {
    const resObj = comp.result || {
      kind: comp.kind,
      name: comp.output_name,
      rel: comp.output_rel || comp.output_name,
      url: comp.result_url,
      orig_url: comp.orig_url || '',
    };
    const found = galleryItems.find(x => (x.rel || x.name) === (resObj.rel || resObj.name)) || resObj;
    if (comp.kind === task && found) {
      activeStageItem = found;
      renderActiveStage();
      renderGallery();
      if (mode === 'beginner') invokeAction('bwOpenResultLightbox', found);
    }
  }
}

/* ================= 4-STAGE VIEWER & PAGINATED GALLERY ================= */

export function syncGalleryActiveCard() {
  const row = document.getElementById('galRow');
  if (!row || typeof row.querySelectorAll !== 'function') return false;
  const actKey = activeStageItem ? (activeStageItem.rel || activeStageItem.name) : '';
  let matched = false;
  row.querySelectorAll('.gal-card[data-rel]').forEach(card => {
    const isAct = !!actKey && card.dataset?.rel === actKey;
    card.classList?.toggle('active', isAct);
    if (isAct) matched = true;
  });
  return matched;
}

export function selectGalleryItem(item) {
  activeStageItem = item;
  if (isStagePreviewCollapsed()) toggleStagePreviewCollapse(false);
  if (item.kind && item.kind !== task) {
    setTask(item.kind);
    return;
  }
  renderActiveStage();
  if (!syncGalleryActiveCard()) renderGallery();
  if (mode === 'beginner') invokeAction('bwOpenResultLightbox', item);
}

const _STAGE_PREVIEW_COLLAPSED_KEY = 'tela.ui.stagePreviewCollapsed';
const _GALLERY_COLLAPSED_KEY = 'tela.ui.galleryCollapsed';

export function isStagePreviewCollapsed() {
  try {
    return typeof localStorage !== 'undefined' && localStorage?.getItem?.(_STAGE_PREVIEW_COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

export function isGalleryCollapsed() {
  try {
    if (typeof localStorage === 'undefined') return true;
    const saved = localStorage?.getItem?.(_GALLERY_COLLAPSED_KEY);
    return saved === null ? true : saved === '1';
  } catch {
    return true;
  }
}

export function applyStageGalleryCollapseState() {
  const stageCol = isStagePreviewCollapsed();
  const galCol = isGalleryCollapsed();
  document.getElementById('stagePreviewWrap')?.classList?.toggle('hidden', stageCol);
  document.getElementById('stageCollapsedBar')?.classList?.toggle('hidden', !stageCol);
  document.getElementById('galBodyWrap')?.classList?.toggle('hidden', galCol);
  document.getElementById('galCollapsedBar')?.classList?.toggle('hidden', !galCol);
  const txtEl = document.getElementById('galCollapseBtnTxt');
  if (txtEl) {
    const rawTxt = galCol ? '展开历史' : '收起历史';
    txtEl.textContent = _sgGetI18n()?.t?.(rawTxt) || rawTxt;
  }
  const btnEl = document.getElementById('galCollapseBtn');
  if (btnEl) btnEl.setAttribute?.('aria-expanded', String(!galCol));
}

export function toggleStagePreviewCollapse(forceCollapse) {
  const next = typeof forceCollapse === 'boolean' ? forceCollapse : !isStagePreviewCollapsed();
  try {
    localStorage?.setItem?.(_STAGE_PREVIEW_COLLAPSED_KEY, next ? '1' : '0');
  } catch {}
  if (next) pauseAllStageVideos();
  applyStageGalleryCollapseState();
  return next;
}

export function toggleGalleryCollapse(forceCollapse) {
  const next = typeof forceCollapse === 'boolean' ? forceCollapse : !isGalleryCollapsed();
  try {
    localStorage?.setItem?.(_GALLERY_COLLAPSED_KEY, next ? '1' : '0');
  } catch {}
  applyStageGalleryCollapseState();
  return next;
}

const _UP_ALL_VIDS = ['vidUpSideOrig', 'vidUpSideOut', 'vidUpCurtOrig', 'vidUpCurtOut', 'vidUpXrayOrig', 'vidUpXrayOut'];
const _UP_ALL_IMGS = ['imgUpSideOrig', 'imgUpSideOut', 'imgUpCurtOrig', 'imgUpCurtOut', 'imgUpXrayOrig', 'imgUpXrayOut'];

const _STAGE_VIDEOS_BY_TASK = {
  swap: ['vidSwapOrig', 'vidSwapOut', 'vidCurtOrig', 'vidCurtOut', 'vidXrayOrig', 'vidXrayOut'],
  video: ['vidMainOut'],
  upscale: ['vidUpOut', ..._UP_ALL_VIDS],
};

export function releaseStageVideos(exceptTask = '') {
  Object.entries(_STAGE_VIDEOS_BY_TASK).forEach(([k, ids]) => {
    if (exceptTask && k === exceptTask) return;
    ids.forEach(id => releaseVideoEl(document.getElementById(id)));
  });
}

export function pauseAllStageVideos() {
  ['vidSwapOrig', 'vidSwapOut', 'vidCurtOrig', 'vidCurtOut', 'vidXrayOrig', 'vidXrayOut', 'vidMainOut', 'vidUpOut', ..._UP_ALL_VIDS].forEach(id => {
    const v = document.getElementById(id);
    if (v) { try { v.pause(); } catch {} }
  });
}

export function clearActiveStage() {
  pauseAllStageVideos();
  activeStageItem = null;
  releaseStageVideos('');
  ['imgUpOut', 'imgMainOut', ..._UP_ALL_IMGS].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    try { el.removeAttribute?.('src'); if ('src' in el) el.src = ''; } catch {}
  });
  ['stSwapMeta', 'stVidMeta', 'stImgMeta', 'stUpMeta'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = '';
  });
  renderActiveStage();
  renderGallery();
}

function _activeUpscaleCompareMode() {
  if (!document.getElementById('up-xray-box')?.classList?.contains('hidden')) return 'xray';
  if (!document.getElementById('up-curt-box')?.classList?.contains('hidden')) return 'curtain';
  return 'side';
}

function _upscalePaneIds(m, isVid) {
  const px = isVid ? 'vidUp' : 'imgUp';
  if (m === 'xray') return [`${px}XrayOut`, `${px}XrayOrig`];
  if (m === 'curtain') return [`${px}CurtOut`, `${px}CurtOrig`];
  return [`${px}SideOut`, `${px}SideOrig`];
}

function _activeSwapCompareMode() {
  if (!document.getElementById('sw-xray-box')?.classList?.contains('hidden')) return 'xray';
  if (!document.getElementById('sw-curt-box')?.classList?.contains('hidden')) return 'curtain';
  return 'side';
}

function _swapPaneIds(m) {
  if (m === 'xray') return ['vidXrayOut', 'vidXrayOrig'];
  if (m === 'curtain') return ['vidCurtOut', 'vidCurtOrig'];
  return ['vidSwapOut', 'vidSwapOrig'];
}

const _STAGE_PROMPT_COLLAPSE_CHARS = 110;
const _STAGE_PROMPT_COLLAPSE_LINES = 2;
const _STAGE_PROMPT_EXPANDED_STORAGE_KEY = 'tela.ui.stagePromptExpanded';
const _PROMPT_ARROW_SVG = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18l6-6-6-6"/></svg>';

function _starSvg(filled, size = 11, isBadge = true) {
  const cls = isBadge ? '' : ' class="star-ico"';
  const fill = filled ? 'currentColor' : 'none';
  const stroke = filled ? 'none' : 'currentColor';
  const sw = filled ? '0' : '1.9';
  return `<svg${cls} width="${size}" height="${size}" viewBox="0 0 24 24" fill="${fill}" stroke="${stroke}" stroke-width="${sw}" stroke-linejoin="round" aria-hidden="true"><path d="M12 2.5l2.92 5.92 6.53.95-4.72 4.6 1.11 6.5L12 17.4l-5.84 3.07 1.11-6.5-4.72-4.6 6.53-.95z"/></svg>`;
}

function _getActiveUiLang() {
  return String(
    globalThis.i18n?.getLanguage?.()
    || globalThis.I18n?.getLanguage?.()
    || globalThis.I18n?.language
    || (typeof document !== 'undefined' ? document.documentElement?.lang : '')
    || 'zh-CN'
  ).trim();
}

export function _formatElapsedCompact(sec, fallbackTxt = '') {
  const sNum = Number(sec);
  if (!Number.isFinite(sNum) || sNum <= 0) return String(fallbackTxt || '').trim();
  const lang = _getActiveUiLang().toLowerCase();
  const isEn = lang.startsWith('en');
  const isTw = lang.startsWith('zh-tw') || lang.startsWith('zh-hant');
  const hUnit = isEn ? 'h' : (isTw ? '\u5c0f\u6642' : '小时');
  const mUnit = isEn ? 'm' : '分';
  const sUnit = isEn ? 's' : '秒';
  const total = Math.round(sNum);
  if (total >= 3600) {
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    return isEn
      ? (m > 0 ? `${h}${hUnit} ${m}${mUnit}` : `${h}${hUnit}`)
      : (m > 0 ? `${h}${hUnit}${m}${mUnit}` : `${h}${hUnit}`);
  }
  if (total >= 60) {
    const m = Math.floor(total / 60);
    const s = total % 60;
    return isEn
      ? (s > 0 ? `${m}${mUnit} ${s}${sUnit}` : `${m}${mUnit}`)
      : (s > 0 ? `${m}${mUnit}${s}${sUnit}` : `${m}${mUnit}`);
  }
  if (sNum < 10) {
    const dec = Number(sNum.toFixed(1));
    return `${dec}${sUnit}`;
  }
  return `${total}${sUnit}`;
}

function _formatStageParamValHtml(val) {
  return esc(val)
    .replace(/([_/\\])/g, '$1<wbr>')
    .replace(/\.(safetensors|gguf|mp4|mov|png|jpg|jpeg|webp)\b/gi, '<wbr>.$1');
}

function _loadStagePromptExpanded() {
  try {
    const raw = localStorage?.getItem?.(_STAGE_PROMPT_EXPANDED_STORAGE_KEY);
    const obj = raw ? JSON.parse(raw) : {};
    return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {};
  } catch {
    return {};
  }
}

function _saveStagePromptExpanded(map) {
  try {
    localStorage?.setItem?.(_STAGE_PROMPT_EXPANDED_STORAGE_KEY, JSON.stringify(map || {}));
  } catch {}
}

function _isStagePromptExpanded(kind) {
  if (!stagePromptExpandedByTask || typeof stagePromptExpandedByTask !== 'object' || !Object.keys(stagePromptExpandedByTask).length) {
    const loaded = _loadStagePromptExpanded();
    if (Object.keys(loaded).length) stagePromptExpandedByTask = loaded;
  }
  return !!stagePromptExpandedByTask?.[kind];
}

export function toggleStagePromptExpand(kind) {
  const cur = { ..._loadStagePromptExpanded(), ...(stagePromptExpandedByTask || {}) };
  const next = !cur[kind];
  cur[kind] = next;
  stagePromptExpandedByTask = cur;
  _saveStagePromptExpanded(cur);
  const fold = document.getElementById(`stParamsFold-${kind}`);
  const toggleBtn = fold?.querySelector?.('.stage-prompt-toggle');
  const textEl = fold?.querySelector?.('.stage-prompt-text');
  if (toggleBtn) {
    toggleBtn.classList?.toggle('expanded', next);
    toggleBtn.setAttribute?.('aria-expanded', String(next));
  }
  if (textEl) {
    textEl.classList?.toggle('expanded', next);
    textEl.classList?.toggle('collapsed', !next);
  }
  if (!toggleBtn || !textEl) {
    if (activeStageItem && activeStageItem.kind === kind) renderStageParamsFold(kind, activeStageItem);
  }
}

export function copyStagePrompt(kind) {
  const it = activeStageItem;
  const p = it?.meta?.params || {};
  const txt = String(p.custom_prompt || p.prompt || it?.meta?.prompt || '').trim();
  if (!txt) { toast('当前作品无提示词'); return; }
  const done = () => toast('已复制提示词');
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(txt).then(done).catch(() => {
      try {
        const ta = document.createElement('textarea');
        ta.value = txt;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand?.('copy');
        ta.remove();
        done();
      } catch {}
    });
  }
}

function _isStageUnset(val) {
  const low = String(val || '').trim().toLowerCase();
  return !low || low === 'off' || low === 'none' || low === 'auto';
}

function _formatStageLoraText(meta, p) {
  const entries = [];
  const pushLora = (rawName, rawStrength) => {
    const name = String(rawName || '').trim();
    if (_isStageUnset(name)) return;
    let suffix = '';
    if (rawStrength !== undefined && rawStrength !== null && String(rawStrength).trim() !== '') {
      const n = Number(rawStrength);
      if (Number.isFinite(n)) {
        const txt = Number.isInteger(n) ? n.toFixed(1) : String(n);
        suffix = ` · (${txt}x)`;
      }
    }
    entries.push(`${name}${suffix}`);
  };
  const mLora = String(meta?.lora || '').trim();
  const primaryLora = !_isStageUnset(mLora) ? mLora : String(p?.lora || '').trim();
  pushLora(primaryLora, p?.lora_strength ?? meta?.lora_strength);
  pushLora(p?.lora2, p?.lora2_strength);
  if (Array.isArray(p?.extra_loras)) {
    p.extra_loras.forEach(item => {
      if (item && typeof item === 'object') pushLora(item.file, item.strength);
    });
  }
  return entries.join(' + ');
}

export function renderStageParamsFold(kind, item) {
  const fold = document.getElementById(`stParamsFold-${kind}`);
  const briefEl = document.getElementById(`stParamsBrief-${kind}`);
  const bodyEl = document.getElementById(`stParamsBody-${kind}`);
  if (!fold || !bodyEl) return;
  if (!item || !item.meta) {
    fold.classList?.add('hidden');
    if (briefEl) briefEl.textContent = '';
    bodyEl.innerHTML = '';
    return;
  }
  const m = item.meta || {};
  const p = m.params || {};
  const promptTxt = String(p.custom_prompt || p.prompt || m.prompt || '').trim();
  const lineCount = promptTxt ? promptTxt.split(/\r?\n/).length : 0;
  const needsCollapse = promptTxt.length > _STAGE_PROMPT_COLLAPSE_CHARS || lineCount > _STAGE_PROMPT_COLLAPSE_LINES;
  const isExpanded = _isStagePromptExpanded(kind);

  const createdTxt = String(m.created_at || item.time_str || '').replace('T', ' ').slice(0, 16).trim();
  const elapsedTxt = _formatElapsedCompact(item.elapsed_sec ?? m.elapsed_sec, item.elapsed_text || '');
  const recordTxt = [createdTxt, elapsedTxt].filter(Boolean).join(' · ');

  const modeLabel = kind === 'swap' ? '换人引擎' : '模式';
  const modeVal = kind === 'swap'
    ? String(p.swap_engine || '').trim()
    : (kind === 'video'
      ? String(p.video_submode || '').trim()
      : (kind === 'image' ? String(p.image_submode || '').trim() : ''));

  const seedRaw = m.seed ?? p.seed;
  const seedTxt = seedRaw != null && String(seedRaw) !== '' ? String(seedRaw) : '';

  const sizeTxt = String(m.size || (p.aspect && p.mp ? `${p.aspect} · ${p.mp}` : (p.aspect && p.megapixels ? `${p.aspect} · ${p.megapixels}` : p.size || ''))).trim();
  const secVal = m.seconds ?? m.duration ?? p.seconds ?? '';
  const durTxt = [secVal ? `${secVal}s` : '', m.frames ? `${m.frames}f` : ''].filter(Boolean).join(' / ');
  const canvasTxt = [sizeTxt, durTxt].filter(Boolean).join(' · ');

  const sampTxt = [
    p.sampler && p.sampler !== 'auto' ? p.sampler : '',
    p.steps ? `${p.steps} steps` : '',
    p.cfg != null ? `CFG ${p.cfg}` : '',
    p.step_cache && p.step_cache !== 'off' ? `cache:${p.step_cache}` : '',
    p.spectral && p.spectral !== 'off' ? `spectral:${p.spectral}` : '',
  ].filter(Boolean).join(' · ');

  const luRaw = String(m.latent_upscaler || p.latent_upscaler || '').trim();
  const luVal = luRaw && !['off', 'none'].includes(luRaw.toLowerCase())
    ? [luRaw, p.latent_upscaler_mode && p.latent_upscaler_mode !== 'split' ? p.latent_upscaler_mode : '', p.latent_upscaler_steps ? `${p.latent_upscaler_steps}步` : ''].filter(Boolean).join(' · ')
    : '';

  const upRaw = String(m.upscaler_family || m.upscaler || p.upscaler || '').trim();
  const upScale = m.scale ?? p.upscaler_scale ?? p.scale;
  const upVal = upRaw && !['off', 'none'].includes(upRaw.toLowerCase())
    ? [upRaw, upScale ? `${upScale}×` : ''].filter(Boolean).join(' · ')
    : '';

  const shortItems = [
    recordTxt ? ['生成记录 / 耗时', recordTxt] : null,
    modeVal ? [modeLabel, modeVal] : null,
    seedTxt ? ['种子', seedTxt] : null,
    canvasTxt ? ['画布', canvasTxt] : null,
    sampTxt ? ['采样', sampTxt] : null,
    luVal ? ['潜空间二采', luVal] : null,
    upVal ? ['像素超分', upVal] : null,
  ].filter(Boolean);

  const ckptRaw = String(m.checkpoint || (p.checkpoint && p.checkpoint !== 'auto' ? p.checkpoint : '') || '').trim();
  const loraTxt = _formatStageLoraText(m, p);
  const teRaw = String(p.text_encoder || m.text_encoder || '').trim();
  const teVal = teRaw && teRaw.toLowerCase() !== 'auto' ? teRaw : '';

  const longItems = [
    ckptRaw ? ['主模型 DiT', ckptRaw] : null,
    loraTxt ? ['LoRA', loraTxt] : null,
    teVal ? ['文本编码器', teVal] : null,
  ].filter(Boolean);

  if (!promptTxt && !shortItems.length && !longItems.length) {
    fold.classList?.add('hidden');
    if (briefEl) briefEl.textContent = '';
    bodyEl.innerHTML = '';
    return;
  }
  fold.classList?.remove('hidden');
  if (briefEl) {
    briefEl.textContent = [sizeTxt, seedTxt ? `seed=${seedTxt}` : '', elapsedTxt].filter(Boolean).join(' · ');
  }
  let promptBlock = '';
  if (promptTxt) {
    const headHtml = needsCollapse
      ? `<div class="stage-prompt-head"><button type="button" class="stage-prompt-toggle${isExpanded ? ' expanded' : ''}" aria-expanded="${isExpanded ? 'true' : 'false'}" onclick="toggleStagePromptExpand('${esc(kind)}')"><span class="stage-prompt-arrow">${_PROMPT_ARROW_SVG}</span><span>Prompt</span><span class="stage-prompt-len" data-i18n-skip>(${promptTxt.length})</span></button><button type="button" class="btn btn-sm stage-prompt-btn" onclick="copyStagePrompt('${esc(kind)}')">复制</button></div>`
      : `<div class="stage-prompt-head"><span style="font-size:11.5px;font-weight:700;color:var(--ink-2);">Prompt</span><button type="button" class="btn btn-sm stage-prompt-btn" onclick="copyStagePrompt('${esc(kind)}')">复制</button></div>`;
    const txtCls = needsCollapse ? (isExpanded ? 'stage-prompt-text expanded' : 'stage-prompt-text collapsed') : 'stage-prompt-text';
    promptBlock = `<div class="stage-param-prompt">${headHtml}<div class="${txtCls}" data-i18n-skip>${esc(promptTxt)}</div></div>`;
  }
  const renderGrid = (items, extraCls = '') => items.length
    ? `<div class="stage-params-grid${extraCls ? ' ' + extraCls : ''}">${items.map(([k, v]) => `<div class="stage-param-item"><div class="sp-k">${esc(k)}</div><div class="sp-v" data-i18n-skip>${_formatStageParamValHtml(v)}</div></div>`).join('')}</div>`
    : '';
  bodyEl.innerHTML = promptBlock + renderGrid(shortItems) + renderGrid(longItems, 'stage-params-models');
}

export function renderActiveStage() {
  pauseAllStageVideos();
  releaseStageVideos(task);
  const it = activeStageItem;
  if (task === 'swap') {
    const has = !!(it && it.kind === 'swap');
    ['stSwapMedia', 'stSwapDl', 'stSwapReveal', 'stSwapLastFrame', 'stSwapToUp', 'stSwapClear'].forEach(id => document.getElementById(id)?.classList.toggle('hidden', !has));
    document.getElementById('stSwapEmpty')?.classList.toggle('hidden', has);
    document.getElementById('stSwapReuse')?.classList.toggle('hidden', !(has && it.meta?.params));
    if (has) {
      const seedTag = (it.meta?.seed != null && Number(it.meta.seed) >= 0) ? `seed=${it.meta.seed}` : '';
      const durTag = it.meta?.duration ? `${it.meta.duration}s` : '';
      document.getElementById('stSwapMeta').textContent = [it.meta?.size || '', durTag, seedTag, it.elapsed_text || '', it.time_str || ''].filter(Boolean).join(' · ');
      const dlEl = document.getElementById('stSwapDl'); if (dlEl && dlEl.tagName === 'A') dlEl.href = it.url;
      const activeMode = _activeSwapCompareMode();
      const [activeOutId, activeOrigId] = _swapPaneIds(activeMode);
      const outEl = document.getElementById(activeOutId);
      const origEl = document.getElementById(activeOrigId);
      if (outEl) outEl.src = it.url;
      if (origEl) origEl.src = it.orig_url || it.url;
      ['vidSwapOut', 'vidSwapOrig', 'vidCurtOut', 'vidCurtOrig', 'vidXrayOut', 'vidXrayOrig'].forEach(id => {
        if (id !== activeOutId && id !== activeOrigId) releaseVideoEl(document.getElementById(id));
      });
      pauseAllStageVideos();
    } else {
      releaseStageVideos('');
    }
    renderStageParamsFold('swap', has ? it : null);
  } else if (task === 'video') {
    const has = !!(it && it.kind === 'video');
    ['stVidMedia', 'stVidDl', 'stVidReveal', 'stVidLastFrame', 'stVidToUp', 'stVidClear'].forEach(id => document.getElementById(id)?.classList.toggle('hidden', !has));
    document.getElementById('stVidEmpty')?.classList.toggle('hidden', has);
    document.getElementById('stVidReuse')?.classList.toggle('hidden', !(has && it.meta?.params));
    const mv = document.getElementById('vidMainOut');
    if (has) {
      const seedTag = (it.meta?.seed != null && Number(it.meta.seed) >= 0) ? `seed=${it.meta.seed}` : '';
      document.getElementById('stVidMeta').textContent = [it.meta?.size || '', it.meta?.seconds ? `${it.meta.seconds}s` : '', seedTag, it.elapsed_text || '', it.size_mb ? `${it.size_mb}MB` : ''].filter(Boolean).join(' · ');
      const dlEl = document.getElementById('stVidDl'); if (dlEl && dlEl.tagName === 'A') dlEl.href = it.url;
      if (mv) {
        mv.src = it.url;
        try { mv.pause(); } catch {}
      }
    } else {
      releaseVideoEl(mv);
    }
    renderStageParamsFold('video', has ? it : null);
  } else if (task === 'upscale') {
    const has = !!(it && it.kind === 'upscale');
    ['stUpMedia', 'stUpDl', 'stUpReveal', 'stUpAgain', 'stUpClear'].forEach(id => document.getElementById(id)?.classList.toggle('hidden', !has));
    document.getElementById('stUpEmpty')?.classList.toggle('hidden', has);
    document.getElementById('stUpReuse')?.classList.toggle('hidden', !(has && it.meta?.params));
    if (has) {
      const seedTag = (it.meta?.seed != null && Number(it.meta.seed) >= 0) ? `seed=${it.meta.seed}` : '';
      document.getElementById('stUpMeta').textContent = [it.meta?.upscaler_family || '超分', `${it.meta?.scale || 2}×`, it.meta?.size || '', seedTag, it.elapsed_text || '', it.size_mb ? `${it.size_mb}MB` : ''].filter(Boolean).join(' · ');
      const dlEl = document.getElementById('stUpDl'); if (dlEl && dlEl.tagName === 'A') dlEl.href = it.url;
    }
    applyUpscaleStageMode(has ? it : null);
    renderStageParamsFold('upscale', has ? it : null);
  } else {
    const has = !!(it && it.kind === 'image');
    document.getElementById('stImgEmpty')?.classList.toggle('hidden', has);
    document.getElementById('stImgMedia')?.classList.toggle('hidden', !has);
    ['stImgToSwap', 'stImgToVid', 'stImgToUp', 'stImgClear', 'stImgDl', 'stImgReveal'].forEach(id => document.getElementById(id)?.classList.toggle('hidden', !has));
    document.getElementById('stImgReuse')?.classList.toggle('hidden', !(has && it.meta?.params));
    if (has) {
      const seedTag = (it.meta?.seed != null && Number(it.meta.seed) >= 0) ? `seed=${it.meta.seed}` : '';
      document.getElementById('stImgMeta').textContent = [it.meta?.size || '', it.meta?.used_h3_image_dit ? 'H3-Image' : '单帧', seedTag, it.elapsed_text || '', it.size_mb ? `${it.size_mb}MB` : ''].filter(Boolean).join(' · ');
      const dlEl = document.getElementById('stImgDl'); if (dlEl && dlEl.tagName === 'A') dlEl.href = it.url;
      document.getElementById('imgMainOut').src = it.url;
    }
    renderStageParamsFold('image', has ? it : null);
  }
}

export async function saveAsMediaItem(opts = {}) {
  const kind = String(opts.kind || '').trim();
  const rel = String(opts.rel || '').trim();
  const url = String(opts.url || '').trim();
  const default_name = String(opts.default_name || opts.name || '').trim();
  if (!url && !rel) return toast('请先选择要保存的成片');
  try {
    const res = await callApiJson('/api/media/save-as', {
      method: 'POST',
      body: JSON.stringify({ kind, rel, url, default_name }),
    });
    if (res?.fallback_download && res?.download_url) {
      const a = document.createElement('a');
      a.href = res.download_url;
      if (res.name || default_name) a.download = res.name || default_name;
      document.body?.appendChild?.(a);
      a.click?.();
      a.remove?.();
      return toast(`已开始下载：${res.name || default_name}`);
    }
    if (res?.canceled) return;
    if (res?.path) toast(`已另存为：${res.path}`);
  } catch (err) {
    toast(err?.message || '另存为失败');
  }
}

export function saveAsActiveStage() {
  if (!activeStageItem || (!activeStageItem.url && !activeStageItem.rel)) return toast('请先选择一个已生成的成片');
  return saveAsMediaItem({
    kind: activeStageItem.kind,
    rel: activeStageItem.rel,
    url: activeStageItem.url,
    name: activeStageItem.name,
  });
}

export async function revealActiveStageFile() {
  if (!activeStageItem || (!activeStageItem.url && !activeStageItem.rel)) return toast('请先选择一个已生成的成片');
  try {
    const res = await callApiJson('/api/media/reveal', {
      method: 'POST',
      body: JSON.stringify({ kind: activeStageItem.kind, rel: activeStageItem.rel, url: activeStageItem.url }),
    });
    if (res?.path) toast(`已定位文件：${res.path}`);
  } catch (err) {
    toast(err?.message || '定位文件失败');
  }
}

export function handoffActiveToUpscale() {
  if (!activeStageItem || !activeStageItem.path) return toast('请先选择一个已生成的成片');
  const name = activeStageItem.name || _shotBaseName(activeStageItem.path);
  setUpscaleInput({
    path: activeStageItem.path,
    url: activeStageItem.url || '',
    thumbUrl: activeStageItem.thumb_url || '',
    name,
    mediaType: /\.(png|jpe?g|webp)$/i.test(name) ? 'image' : 'video',
    meta: (activeStageItem.width && activeStageItem.height) ? { width: activeStageItem.width, height: activeStageItem.height } : null,
  });
  setTask('upscale');
  toast('已载入至「高清超分」，可立即开始 2×/4× 超分');
}

export function selectGalleryByName(rel) {
  const g = (galleryItems || []).find(x => (x.rel || x.name) === rel || x.name === rel);
  if (g) selectGalleryItem(g);
}

export function setGalPage(val, isDelta = false) {
  const cur = galPageByTask[task] || 1;
  galPageByTask[task] = isDelta ? (cur + Number(val || 0)) : Number(val || 1);
  renderGallery();
}

export function renderGallery() {
  const row = document.getElementById('galRow');
  if (!row) return;
  const i18n = _sgGetI18n();
  const pager = document.getElementById('galPager');
  const pInfo = document.getElementById('galPageInfo');
  const pPrev = document.getElementById('galPrevBtn');
  const pNext = document.getElementById('galNextBtn');
  const titles = { swap: '最近换人', video: '最近视频', image: '最近生图', upscale: '最近超分' };
  const empties = {
    swap: '暂无换人作品，生成后会自动展示在这里',
    video: '暂无视频作品，生成后会自动展示在这里',
    image: '暂无生图作品，生成后会自动展示在这里',
    upscale: '暂无超分作品，超分完成后会自动展示在这里'
  };
  const titleEl = document.getElementById('galTitle');
  if (titleEl) {
    const baseT = titles[task] || '最近作品';
    titleEl.textContent = mode === 'beginner'
      ? `之前生成的${baseT.replace(/^最近/, '')}作品（点击任意一张放大观看）`
      : `${baseT}（点击回看 / 复用参数）`;
  }
  const kindItems = (galleryItems || []).filter(g => g.kind === task);
  const starCount = kindItems.filter(g => !!g.starred).length;
  const starFilterBtn = document.getElementById('galStarFilterBtn');
  if (starFilterBtn) {
    starFilterBtn.classList?.toggle('active', !!galStarredOnly);
    starFilterBtn.innerHTML = `${_starSvg(!!galStarredOnly || starCount > 0, 13, false)}<span>仅看收藏</span>${starCount > 0 ? `<span data-i18n-skip> (${starCount})</span>` : ''}`;
  }
  const list = kindItems.filter(g => !galStarredOnly || !!g.starred);
  if (!list.length) {
    const emptyTxt = galStarredOnly ? '暂无已收藏作品' : (empties[task] || '暂无历史作品，生成后会自动展示在这里');
    row.innerHTML = `<div class="sub" style="grid-column:1/-1;text-align:center;padding:14px;">${emptyTxt}</div>`;
    pager?.classList?.add('hidden');
    return;
  }
  const total = list.length;
  const totalPages = Math.max(1, Math.ceil(total / GAL_PAGE_SIZE));
  const curPage = Math.max(1, Math.min(totalPages, Number(galPageByTask[task]) || 1));
  galPageByTask[task] = curPage;
  const slice = list.slice((curPage - 1) * GAL_PAGE_SIZE, curPage * GAL_PAGE_SIZE);
  if (pager) pager.classList?.toggle('hidden', totalPages <= 1);
  if (pInfo) pInfo.textContent = i18n.text(`${curPage} / ${totalPages} · 共 ${total} 项`);
  if (pPrev) pPrev.disabled = curPage <= 1;
  if (pNext) pNext.disabled = curPage >= totalPages;

  const tagMap = { swap: '换人', video: '视频', image: '图片', upscale: '超分' };
  row.innerHTML = slice.map(g => {
    const key = g.rel || g.name;
    const isAct = activeStageItem && ((activeStageItem.rel || activeStageItem.name) === key);
    const orientCls = g.orientation === 'portrait' ? 'gal-portrait' : (g.orientation === 'square' ? 'gal-square' : 'gal-landscape');
    const thumbUrl = g.thumb_url || buildThumbUrl(g.url, g.mtime || '', 360);
    const elTxt = _formatElapsedCompact(g.elapsed_sec ?? g.meta?.elapsed_sec, g.elapsed_text || '');
    return `
    <div class="gal-card ${isAct ? 'active' : ''}${g.starred ? ' starred' : ''}" data-rel="${esc(key)}" onclick="selectGalleryByName(this.dataset.rel)">
      <div class="gal-th ${orientCls}">
        <img loading="lazy" src="${esc(thumbUrl)}" data-fallback-src="${esc(g.url)}" onerror="onThumbImgError(this)" />
        <button type="button" class="gal-star ${g.starred ? 'on' : ''}" title="${g.starred ? '取消收藏' : '收藏'}" data-kind="${esc(g.kind)}" data-rel="${esc(key)}" data-name="${esc(g.name)}" onclick="toggleGalleryStar(this.dataset.kind,this.dataset.rel,this.dataset.name,event)">${_starSvg(!!g.starred, 11, true)}</button>
        ${elTxt ? `<span class="gal-elapsed" data-i18n-skip>${esc(elTxt)}</span>` : ''}
        <span class="gal-t">${tagMap[g.kind] || g.kind}</span>
        <span class="bw-gal-zoom-hint">放大查看</span>
        <button class="gal-x" title="删除作品" data-kind="${esc(g.kind)}" data-name="${esc(g.name)}" data-rel="${esc(key)}" onclick="event.stopPropagation();deleteGallery(this.dataset.kind,this.dataset.name,this.dataset.rel)">×</button>
      </div>
      <div data-i18n-skip class="gal-n mono" title="${esc(key)}">${esc(key)}</div>
    </div>`;
  }).join('');
}

export async function deleteGallery(kind, name, rel = '') {
  const disp = rel || name;
  const i18n = _sgGetI18n();
  if (!confirm(i18n.text('确定删除作品 ' + i18n.protect(disp) + '？'))) return;
  try {
    await callApiJson('/api/gallery/delete', { method: 'POST', body: JSON.stringify({ kind, name, rel: rel || name }) });
    if (activeStageItem && ((activeStageItem.rel || activeStageItem.name) === disp)) activeStageItem = null;
    await loadGallery();
    renderActiveStage();
    toast('已删除');
  } catch (err) { toast(err.message); }
}

export async function extractLastFrameToVideo(kindArg = '', relArg = '') {
  const kind = kindArg || activeStageItem?.kind || '';
  const rel = relArg || activeStageItem?.rel || activeStageItem?.name || '';
  if (!['video', 'swap'].includes(kind) || !rel) {
    return toast('请先选择一个已生成的视频作品');
  }
  try {
    toast('正在提取视频最后一帧...');
    const res = await callApiJson('/api/extract-last-frame', {
      method: 'POST',
      body: JSON.stringify({ kind, rel, name: rel })
    });
    invokeAction('closeTaskDrawer');
    const prevVidLora = state.video.lora;
    const frameMeta = (res.width && res.height)
      ? { probed: true, width: res.width, height: res.height, suggested_aspect: _classifyRatioJs(res.width, res.height) }
      : null;
    state.video.firstPath = res.path;
    state.video.firstUrl = res.url;
    state.video.firstName = res.name;
    state.video.firstMeta = frameMeta;
    state.video.lastPath = ''; state.video.lastUrl = ''; state.video.lastName = ''; state.video.lastMeta = null;
    state.video.singlePath = ''; state.video.singleUrl = ''; state.video.singleName = ''; state.video.singleMeta = null;
    setVidSubmode('fl2va');
    if (prevVidLora && prevVidLora !== 'auto' && prevVidLora !== 'none') {
      const mapped = _findSameFamilyLoraForRole(prevVidLora, 'fl2va');
      if (mapped) syncVidField('lora', mapped, { silent: true });
    }
    setTask('video');
    renderVidDrops();
    applySuggestedMediaAspect('video', frameMeta, res.url);
    if (store.mode === 'beginner') invokeAction('bwOnLastFrameMounted', { ...res, source: 'last_frame' });
    invokeAction('schedulePreview', true);
    toast('已提取视频尾帧并设为首帧（FL2VA 续拍模式）');
  } catch (err) {
    toast(err.message);
  }
}

export function handoffImage(dest) {
  if (!activeStageItem || activeStageItem.kind !== 'image' || !activeStageItem.path) return;
  if (dest === 'swap') {
    state.swap.rolePath = activeStageItem.path;
    state.swap.roleUrl = activeStageItem.url;
    state.swap.roleName = activeStageItem.name;
    renderSwapDrops();
    setTask('swap');
    if (store.mode === 'beginner') invokeAction('bwOnSwapMediaHandoff');
    toast('已将此图直接设为「视频换人」角色图');
  } else {
    const frameMeta = (activeStageItem.width && activeStageItem.height)
      ? { probed: true, width: activeStageItem.width, height: activeStageItem.height, suggested_aspect: activeStageItem.aspect }
      : null;
    state.video.firstPath = activeStageItem.path;
    state.video.firstUrl = activeStageItem.url;
    state.video.firstName = activeStageItem.name;
    state.video.firstMeta = frameMeta;
    state.video.lastPath = ''; state.video.lastUrl = ''; state.video.lastName = ''; state.video.lastMeta = null;
    state.video.singlePath = ''; state.video.singleUrl = ''; state.video.singleName = ''; state.video.singleMeta = null;
    setVidSubmode('fl2va');
    renderVidDrops();
    setTask('video');
    applySuggestedMediaAspect('video', frameMeta, activeStageItem.url);
    if (store.mode === 'beginner') {
      invokeAction('bwOnLastFrameMounted', {
        path: activeStageItem.path,
        url: activeStageItem.url,
        name: activeStageItem.name,
        width: activeStageItem.width,
        height: activeStageItem.height,
        source: 'image_handoff',
      });
    }
    invokeAction('schedulePreview', true);
    toast('已将此图直接设为「视频生成」首帧图');
  }
}

export function reuseActiveStageMeta() {
  const p = activeStageItem?.meta?.params;
  if (!p) return toast('该作品无保存的参数元数据');
  applyMetaParamsToWorkspace(activeStageItem.kind, p);
  toast('已从 .meta.json 完整恢复该作品参数');
}

/* ================= WORKSPACE PARAMETER REPLAY (WITH SCHEMA MIGRATION) ================= */

export function applyMetaParamsToWorkspace(kind, rawParams) {
  const p = SchemaMigrator.migrateWorkspaceObject(rawParams);
  if (!p || !['video', 'image', 'swap', 'upscale'].includes(kind)) return;
  if (task !== kind) setTask(kind);
  const _restoreUploadUrl = (pathStr) => {
    const s = String(pathStr || '').trim();
    const bn = _shotBaseName(s);
    if (!bn) return '';
    if (/[\\/]uploads[\\/]/i.test(s)) return '/outputs/uploads/' + encodeURIComponent(bn);
    const outM = s.match(/[\\/]outputs[\\/](videos|swaps|images|upscales)[\\/](.+)$/i);
    if (outM) return '/outputs/' + outM[1].toLowerCase() + '/' + outM[2].replace(/\\/g, '/').split('/').map(encodeURIComponent).join('/');
    return '';
  };
  const _guessMediaType = (pathStr) => {
    const low = String(pathStr || '').toLowerCase();
    if (/\.(mp4|mov|mkv|webm|avi)$/.test(low)) return 'video';
    if (/\.(wav|mp3|m4a|flac|ogg|aac)$/.test(low)) return 'audio';
    return 'image';
  };
  if (p.out_name != null) syncBatchField('outName', p.out_name);

  if (kind === 'upscale') {
    const prevUpPath = state.upscale.inputPath;
    const nextUpPath = p.input_path || '';
    const nextUpUrl = _restoreUploadUrl(nextUpPath);
    setUpscaleInput({
      path: nextUpPath,
      url: nextUpUrl,
      thumbUrl: nextUpPath && nextUpPath === prevUpPath ? state.upscale.inputThumbUrl : '',
      name: _shotBaseName(nextUpPath),
      mediaType: nextUpPath ? _guessMediaType(nextUpPath) : '',
      meta: nextUpPath && nextUpPath === prevUpPath ? state.upscale.inputMeta : null,
    });
    if (p.upscaler) syncUpscaleField('upscaler', p.upscaler);
    if (p.scale != null) syncUpscaleField('scale', p.scale);
    if (p.quant) syncUpscaleField('quant', p.quant);
    if (p.detail != null) syncUpscaleField('detail', p.detail);
    if (p.interval != null) syncUpscaleField('interval', p.interval);
    if (p.color_fix) syncUpscaleField('colorFix', p.color_fix);
    if (p.batch_size != null) syncUpscaleField('batchSize', p.batch_size);
    if (p.overlap != null) syncUpscaleField('overlap', p.overlap);
    if (p.tile != null) syncUpscaleField('tile', p.tile);
    if (p.tile_overlap != null) syncUpscaleField('tileOverlap', p.tile_overlap);
    if (p.noise != null) syncUpscaleField('noise', p.noise);
    syncUpscaleField('relayvsrChunkMode', p.relayvsr_chunk_mode ?? 'auto');
    syncUpscaleField('relayvsrChunkSec', p.relayvsr_chunk_sec ?? 30);
    syncUpscaleField('relayvsrChunkOverlap', p.relayvsr_chunk_overlap_frames ?? 0);
    if (document.getElementById('puCrf')) document.getElementById('puCrf').value = p.crf ?? 16;
    _sgSetIfOpt('puPixFmt', p.pix_fmt || 'yuv420p', 'yuv420p');
    if (document.getElementById('puSeed')) document.getElementById('puSeed').value = p.seed ?? -1;
    if (document.getElementById('puExtra')) document.getElementById('puExtra').value = p.extra_args ?? '';
    invokeAction('schedulePreview', true);
    return;
  }

  if (kind === 'video') {
    const allowedSubs = ['standard', 'multiref', 'fl2va', 'inpaint', 'shots', 'extend', 'dub'];
    const targetSub = allowedSubs.includes(p.video_submode)
      ? p.video_submode
      : (p.dub_video ? 'dub' : (p.extend_clip ? 'extend' : (p.canvas_path && !p.ref_image ? 'inpaint' : 'standard')));
    const prevS = state.video.singlePath;
    state.video.singlePath = p.ref_image || '';
    state.video.singleName = _shotBaseName(p.ref_image);
    state.video.singleUrl = p.ref_image ? ((p.ref_image === prevS && state.video.singleUrl) ? state.video.singleUrl : _restoreUploadUrl(p.ref_image)) : '';
    if (p.ref_image !== prevS) state.video.singleThumbUrl = '';
    const parsedRefs = Array.isArray(p.ref_items)
      ? p.ref_items.filter(Boolean).map(rp => {
          const parsed = _parseRefItemModifiers(rp);
          const cleanPath = parsed.path;
          const url = _restoreUploadUrl(cleanPath);
          const mType = _guessMediaType(cleanPath);
          return {
            path: cleanPath,
            url,
            thumbUrl: mType === 'audio' ? '' : buildThumbUrl(url, '', 360),
            name: _shotBaseName(cleanPath),
            media_type: mType,
            sizeMode: parsed.sizeMode,
            promptOnly: parsed.promptOnly,
          };
        }).filter(it => it.path)
      : [];
    state.video.shotsRefs = targetSub === 'shots' ? parsedRefs : [];
    state.video.multiItems = targetSub === 'multiref' ? parsedRefs : [];
    renderVidMultiList();
    renderShotsGlobalRefs();
    const prevC = state.video.canvasPath;
    state.video.canvasPath = p.canvas_path || '';
    state.video.canvasName = _shotBaseName(p.canvas_path);
    state.video.canvasUrl = p.canvas_path ? ((p.canvas_path === prevC && state.video.canvasUrl) ? state.video.canvasUrl : _restoreUploadUrl(p.canvas_path)) : '';
    if (p.canvas_path !== prevC) state.video.canvasThumbUrl = '';
    const prevM = state.video.maskPath;
    state.video.maskPath = p.mask_path || '';
    state.video.maskName = _shotBaseName(p.mask_path);
    state.video.maskUrl = p.mask_path ? ((p.mask_path === prevM && state.video.maskUrl) ? state.video.maskUrl : _restoreUploadUrl(p.mask_path)) : '';
    if (p.mask_path !== prevM) state.video.maskThumbUrl = '';
    const prevDub = state.video.dubPath;
    state.video.dubPath = p.dub_video || '';
    state.video.dubName = _shotBaseName(p.dub_video);
    state.video.dubUrl = p.dub_video ? ((p.dub_video === prevDub && state.video.dubUrl) ? state.video.dubUrl : _restoreUploadUrl(p.dub_video)) : '';
    if (p.dub_video !== prevDub) { state.video.dubMeta = null; state.video.dubThumbUrl = ''; }
    const prevExt = state.video.extendPath;
    state.video.extendPath = p.extend_clip || '';
    state.video.extendName = _shotBaseName(p.extend_clip);
    state.video.extendUrl = p.extend_clip ? ((p.extend_clip === prevExt && state.video.extendUrl) ? state.video.extendUrl : _restoreUploadUrl(p.extend_clip)) : '';
    if (p.extend_clip !== prevExt) { state.video.extendMeta = null; state.video.extendThumbUrl = ''; }
    state.video.audioPath = p.audio_file || '';
    state.video.audioName = _shotBaseName(p.audio_file);
    const pvAudBtn = document.getElementById('pvAudioBtn');
    if (pvAudBtn) pvAudBtn.textContent = state.video.audioName || '选择外部音频文件';
    const prevF = state.video.firstPath;
    const nextF = p.first_frame || '';
    state.video.firstPath = nextF;
    state.video.firstName = _shotBaseName(nextF);
    state.video.firstUrl = nextF ? ((nextF === prevF && state.video.firstUrl) ? state.video.firstUrl : _restoreUploadUrl(nextF)) : '';
    if (nextF !== prevF) { state.video.firstThumbUrl = ''; state.video.firstMeta = null; }
    const prevL = state.video.lastPath;
    const nextL = p.last_frame || '';
    state.video.lastPath = nextL;
    state.video.lastName = _shotBaseName(nextL);
    state.video.lastUrl = nextL ? ((nextL === prevL && state.video.lastUrl) ? state.video.lastUrl : _restoreUploadUrl(nextL)) : '';
    if (nextL !== prevL) { state.video.lastThumbUrl = ''; state.video.lastMeta = null; }
    if (p.video_submode != null || p.ref_image != null || p.canvas_path != null || p.dub_video != null || p.extend_clip != null) {
      setVidSubmode(targetSub);
    }
    applyReframeReplayParams(p, _restoreUploadUrl, { canvasChanged: (p.canvas_path || '') !== prevC });
    syncExtendField('frames', p.extend_frames ?? p.extendFrames ?? 0);
    syncExtendField('at', p.extend_at ?? p.extendAt ?? '');
    syncExtendField('noAudio', !!(p.extend_no_audio ?? p.extendNoAudio));
    syncExtendField('soft', !!(p.extend_soft ?? p.extendSoft));
    if (Array.isArray(p.shots) && p.shots.length) {
      state.video.shots = p.shots.map(s => {
        const rawShotRefs = Array.isArray(s.ref) ? s.ref.filter(Boolean) : (typeof s.ref === 'string' && s.ref.trim() ? [s.ref.trim()] : []);
        const refMeta = Array.isArray(s.refMeta) && s.refMeta.length
          ? s.refMeta.map(m => ({ ...m }))
          : rawShotRefs.map(rf => {
              const cp = _parseRefItemModifiers(rf).path;
              return { path: rf, url: _restoreUploadUrl(cp), name: _shotBaseName(cp) };
            });
        return {
          ...s,
          ...(rawShotRefs.length ? { ref: rawShotRefs, refMeta } : {}),
          first_name: s.first_name || _shotBaseName(s.first_frame),
          last_name: s.last_name || _shotBaseName(s.last_frame),
          first_url: s.first_url || _restoreUploadUrl(s.first_frame),
          last_url: s.last_url || _restoreUploadUrl(s.last_frame),
        };
      });
      const hasRm = state.video.shots.some(s => (Array.isArray(s.refmod) && s.refmod.length) || (typeof s.refmod === 'string' && s.refmod.trim()));
      setShotsMode(hasRm ? 'refmod' : 'frames', { silent: true });
    }
    if (typeof p.shots_follow_first === 'boolean') syncShotsFollowFirst(p.shots_follow_first);
    if (typeof p.shots_split_export === 'boolean') syncShotsSplitExport(p.shots_split_export);
    renderVidDrops();
    renderInpaintDrops('video');
    if (p.denoise != null) syncInpaintField('video', 'denoise', p.denoise);
    if (p.mask_grow != null) syncInpaintField('video', 'maskGrow', p.mask_grow);
    if (p.mask_feather != null) syncInpaintField('video', 'maskFeather', p.mask_feather);
    if (p.mask_invert != null) syncInpaintField('video', 'maskInvert', !!p.mask_invert);
    if (p.diff_diffusion != null) syncInpaintField('video', 'diffDiffusion', p.diff_diffusion);
    if (p.facefix != null) syncInpaintField('video', 'facefix', !!p.facefix);
    state.video.refmods = _normalizeRefmodItems(p.refmods || []);
    renderRefmodLists('video');
    if (p.prompt != null) syncVidField('prompt', p.prompt);
    if (p.size) {
      const pair = _parseSizePairJs(p.size, 2560);
      if (pair) { state.video.customW = pair[0]; state.video.customH = pair[1]; }
    }
    if (p.aspect) syncVidField('aspect', p.aspect);
    if (p.mp) syncVidField('mp', p.mp);
    if (p.seconds) {
      const s = String(p.seconds);
      if (['2.5', '3', '5', '10', '15', '20', '30', '45', '60', '90', '120'].includes(s)) onVidDurPreset('p', s);
      else { onVidDurPreset('p', 'custom'); syncVidField('seconds', p.seconds, { keepCustom: true }); }
    }
    if (p.audio_mode) syncVidField('audio', p.audio_mode);
    if (p.keep_raw_prompt != null) document.getElementById('pvKeepRaw').checked = !!p.keep_raw_prompt;
    if (p.prompt_neg != null) document.getElementById('pvNeg').value = p.prompt_neg;
    _sgSetIfOpt('pvCkpt', p.checkpoint || 'auto', 'auto');
    _sgSetIfOpt('pvTextEnc', p.text_encoder || '', '');
    _sgSetIfOpt('pvDitQuant', p.dit_quant || 'auto', 'auto');
    _sgSetIfOpt('pvAttnQuant', p.attn_quant || 'auto', 'auto');
    _sgSetIfOpt('pvVaeEnc', p.vae_enc_quant || 'auto', 'auto');
    _sgSetIfOpt('pvVaeDec', p.vae_dec_quant || 'int8', 'int8');
    _sgSetIfOpt('pvRefCache', p.ref_cache || 'off', 'off');
    _sgSetIfOpt('pvLoraMode', p.lora_mode || 'auto', 'auto');
    _sgSetIfOpt('pvLora2', p.lora2 || '', '');
    if (p.lora2_strength != null) document.getElementById('pvLora2Str').value = p.lora2_strength;
    state.video.extraLoras = Array.isArray(p.extra_loras) ? p.extra_loras.map(x => ({ ...x })) : [];
    renderExtraLoras('video');
    _sgSetIfOpt('pvDwd', p.dwd_adapter || '', '');
    refreshCompatibilitySelects();
    if (p.lora != null) {
      const lEl = document.getElementById('pvLora');
      const okL = !lEl || [...lEl.options].some(o => o.value === p.lora);
      syncVidField('lora', okL ? p.lora : 'auto', { skipAlign: true });
    }
    if (p.lora_strength != null) syncVidField('loraStr', p.lora_strength);
    _sgSetIfOpt('pvSampler', p.sampler || 'auto', 'auto');
    document.getElementById('pvSteps').value = p.knots ? 0 : (p.steps ?? 0);
    document.getElementById('pvKnots').value = p.knots || '';
    document.getElementById('pvShift').value = p.shift || '';
    document.getElementById('pvCfg').value = p.cfg ?? 1.0;
    document.getElementById('pvNegWrap').classList.toggle('hidden', Number(p.cfg || 1) <= 1);
    document.getElementById('pvSpark').value = p.spark_mode || 'auto';
    document.getElementById('pvTau').value = p.spark_tau ?? '';
    document.getElementById('pvWarm').value = p.spark_warmup ?? '';
    document.getElementById('pvMinRows').value = p.spark_min_rows ?? '';
    document.getElementById('pvStepCache').value = p.step_cache || 'off';
    const spVidEl = document.getElementById('pvSpectral');
    if (spVidEl) {
      const spVal = String(p.spectral || 'off');
      if (spVidEl.options?.length) _sgSetIfOpt('pvSpectral', spVal, 'off');
      else spVidEl.value = spVal;
      state.video.spectral = spVidEl.value || 'off';
    }
    const wm = p.window_mode || 'auto';
    document.getElementById('pvWinMode').value = wm;
    document.getElementById('pvWinManualRow').classList.toggle('hidden', wm !== 'manual');
    if (p.window_frames) document.getElementById('pvWinF').value = p.window_frames;
    if (p.window_overlap) document.getElementById('pvWinO').value = p.window_overlap;
    _sgSetIfOpt('pvWinBlend', p.window_blend || 'auto', 'auto');
    _sgSetIfOpt('pvWinRope', p.window_rope || 'local', 'local');
    if (p.crf != null) document.getElementById('pvCrf').value = p.crf;
    _sgSetIfOpt('pvPixFmt', p.pix_fmt || 'yuv420p', 'yuv420p');
    _sgSetIfOpt('pvCudaGraph', p.cuda_graph || 'auto', 'auto');
    _sgSetIfOpt('pvRefVlmDrop', p.ref_vlm_drop || 'auto', 'auto');
    if (p.seed != null) document.getElementById('pvSeed').value = p.seed;
    _sgApplyChainedUpscaleParams('video', p, true);
    _sgApplyLatentUpscaleParams('video', 'pv', p);
    applyDualPassReplayParams('video', p);
    syncSparkReblockReuse('video', p.spark_reblock_reuse || 'on');
    state.video.dials = Array.isArray(p.dials) ? p.dials.map(x => ({ ...x })) : [];
    renderDialList('video');
    state.video.controlMedia = p.control_media || '';
    state.video.controlName = _shotBaseName(p.control_media);
    syncControlField('video', 'strength', p.controlnet_strength ?? 1.0);
    syncControlField('video', 'start', p.controlnet_start ?? 0.0);
    syncControlField('video', 'end', p.controlnet_end ?? 1.0);
    syncControlField('video', 'controlnet', p.controlnet || 'off');
    _sgApplyV0521Fields('pv', p);
    if (p.extra_args != null) document.getElementById('pvExtra').value = p.extra_args;
    syncActivePresetFromReplay('video', p);
    activeRecipeId = '';
    state.video.proCustomized = true;
    invokeAction('renderRecipePills');
    updateBeginnerSyncBanner();
    syncAllSearchSelects();
    drawSig();
    invokeAction('schedulePreview', true);
    return;
  }

  if (kind === 'image') {
    const imgRefs = Array.isArray(p.ref_images) ? p.ref_images.filter(Boolean) : (p.ref_image ? [p.ref_image] : []);
    state.image.refs = imgRefs.map(rp => {
      const parsed = _parseRefItemModifiers(rp);
      const cleanPath = parsed.path;
      const url = _restoreUploadUrl(cleanPath);
      return {
        path: cleanPath,
        url,
        thumbUrl: buildThumbUrl(url, '', 360),
        name: _shotBaseName(cleanPath),
        sizeMode: parsed.sizeMode,
        promptOnly: parsed.promptOnly,
      };
    }).filter(it => it.path);
    renderImgRefList();
    state.image.canvasPath = p.canvas_path || '';
    state.image.canvasName = _shotBaseName(p.canvas_path);
    state.image.canvasUrl = _restoreUploadUrl(p.canvas_path);
    state.image.maskPath = p.mask_path || '';
    state.image.maskName = _shotBaseName(p.mask_path);
    state.image.maskUrl = _restoreUploadUrl(p.mask_path);
    renderInpaintDrops('image');
    if (p.image_submode != null || p.canvas_path != null) {
      setImgSubmode(['standard', 'inpaint'].includes(p.image_submode) ? p.image_submode : 'standard');
    }
    if (p.denoise != null) syncInpaintField('image', 'denoise', p.denoise);
    if (p.mask_grow != null) syncInpaintField('image', 'maskGrow', p.mask_grow);
    if (p.mask_feather != null) syncInpaintField('image', 'maskFeather', p.mask_feather);
    if (p.mask_invert != null) syncInpaintField('image', 'maskInvert', !!p.mask_invert);
    if (p.diff_diffusion != null) syncInpaintField('image', 'diffDiffusion', p.diff_diffusion);
    if (p.facefix != null) syncInpaintField('image', 'facefix', !!p.facefix);
    state.image.refmods = _normalizeRefmodItems(p.refmods || []);
    renderRefmodLists('image');
    if (p.prompt != null) syncImgField('prompt', p.prompt);
    if (p.size) {
      const pair = _parseSizePairJs(p.size, 6144);
      if (pair) { state.image.customW = pair[0]; state.image.customH = pair[1]; }
    }
    if (p.aspect) syncImgField('aspect', p.aspect);
    if (p.megapixels) syncImgField('mp', p.megapixels);
    if (p.keep_raw_prompt != null) document.getElementById('piKeepRaw').checked = !!p.keep_raw_prompt;
    _sgSetIfOpt('piCkpt', p.checkpoint || 'auto', 'auto');
    _sgSetIfOpt('piImgVae', p.image_vae || 'auto', 'auto');
    _sgSetIfOpt('piTextEnc', p.text_encoder || '', '');
    updateImgEngineBadge();
    refreshCompatibilitySelects();
    if (p.lora != null) {
      const lEl = document.getElementById('piLora');
      const okL = !lEl || [...lEl.options].some(o => o.value === p.lora);
      syncImgField('lora', okL ? p.lora : 'none');
    }
    if (p.lora_strength != null) syncImgField('loraStr', p.lora_strength);
    state.image.extraLoras = Array.isArray(p.extra_loras) ? p.extra_loras.map(x => ({ ...x })) : [];
    renderExtraLoras('image');
    if (p.steps != null) document.getElementById('piSteps').value = p.steps;
    if (p.cfg != null) document.getElementById('piCfg').value = p.cfg;
    if (p.seed != null) document.getElementById('piSeed').value = p.seed;
    _sgApplyChainedUpscaleParams('image', p, false);
    syncImgField('colorMatch', p.color_match || 'off');
    _sgApplyV0521Fields('pi', p);
    if (p.extra_args != null) document.getElementById('piExtra').value = p.extra_args;
    syncActivePresetFromReplay('image', p);
    syncAllSearchSelects();
    invokeAction('schedulePreview', true);
    return;
  }

  // swap
  const prevGuide = state.swap.vidPath;
  state.swap.rolePath = p.role_image || '';
  state.swap.roleName = _shotBaseName(p.role_image);
  state.swap.roleUrl = _restoreUploadUrl(p.role_image);
  state.swap.vidPath = p.guide_video || '';
  state.swap.vidName = _shotBaseName(p.guide_video);
  state.swap.vidUrl = _restoreUploadUrl(p.guide_video);
  if (p.guide_video !== prevGuide) state.swap.vidMeta = null;
  const rawExtra = Array.isArray(p.extra_ref_images) ? p.extra_ref_images.filter(Boolean) : [];
  const rawRoles = Array.isArray(p.extra_ref_roles) ? p.extra_ref_roles : [];
  const knownRoles = new Set(['outfit', 'prop', 'bg', 'symbol', 'face', 'other']);
  state.swap.extraRefs = rawExtra.map((rp, idx) => {
    const parsed = _parseRefItemModifiers(rp);
    const cleanPath = parsed.path;
    const r = String(rawRoles[idx] || 'outfit').trim() || 'outfit';
    const isKnown = knownRoles.has(r);
    const url = _restoreUploadUrl(cleanPath);
    return {
      path: cleanPath,
      url,
      thumbUrl: buildThumbUrl(url, '', 360),
      name: _shotBaseName(cleanPath),
      role: isKnown ? r : 'custom',
      customRole: isKnown ? '' : r,
      sizeMode: parsed.sizeMode,
      promptOnly: parsed.promptOnly,
    };
  }).filter(it => it.path);
  state.swap.maskPath = p.ref_mask || '';
  const psMaskBtn = document.getElementById('psMaskBtn');
  if (psMaskBtn) psMaskBtn.textContent = _shotBaseName(p.ref_mask) || '上传黑白遮罩 (可选)';
  document.getElementById('psMaskClr')?.classList.toggle('hidden', !state.swap.maskPath);
  renderSwapDrops();
  renderSwapExtraList();
  if (p.swap_engine != null || p.guide_video != null) {
    const eng = ['ref2va', 'viggle_swap', 'viggle_edit'].includes(p.swap_engine) ? p.swap_engine : 'ref2va';
    setSwapEngine(eng, { preserveCkpt: true, preserveMp: true, silent: true });
  }
  if (p.role_desc != null) syncSwapField('role', p.role_desc);
  if (p.target_desc != null) syncSwapField('target', p.target_desc);
  if (p.custom_prompt != null) syncSwapField('customPrompt', p.custom_prompt);
  syncSwapField('sceneNote', p.swap_scene_note || '');
  if (p.pins != null) syncSwapField('pins', p.pins);
  if (p.keyframe_until != null) syncSwapField('keyframeUntil', p.keyframe_until);
  if (p.size) {
    const pair = _parseSizePairJs(p.size, 2560);
    if (pair) { state.swap.customW = pair[0]; state.swap.customH = pair[1]; }
  }
  if (p.aspect) syncSwapField('aspect', p.aspect);
  if (p.mp) syncSwapField('mp', p.mp);
  if (p.duration_mode) syncSwapField('dur', p.duration_mode);
  if (p.start_sec != null) syncSwapField('start', p.start_sec);
  if (p.is_turnaround != null) syncSwapField('turn', !!p.is_turnaround);
  if (p.char_type) setSwapCharType(p.char_type);
  _sgSetIfOpt('pSwapStyle', p.prompt_style || 'concise', 'concise');
  if (p.keep_bg != null) document.getElementById('psKeepBg').checked = !!p.keep_bg;
  syncSwapField('blur', p.blur_mode || 'none');
  _sgSetIfOpt('psAudio', p.audio_mode || 'auto', 'auto');
  _sgSetIfOpt('psSpark', p.spark_mode || 'auto', 'auto');
  _sgSetIfOpt('psCkpt', p.checkpoint || 'auto', 'auto');
  _sgSetIfOpt('psTextEnc', p.text_encoder || '', '');
  _sgSetIfOpt('psDitQuant', p.dit_quant || 'auto', 'auto');
  _sgSetIfOpt('psAttnQuant', p.attn_quant || 'auto', 'auto');
  _sgSetIfOpt('psVaeDec', p.vae_dec_quant || 'int8', 'int8');
  _sgSetIfOpt('psRefCache', p.ref_cache || 'off', 'off');
  const spSwEl = document.getElementById('psSpectral');
  if (spSwEl) {
    const spVal = String(p.spectral || 'off');
    if (spSwEl.options?.length) _sgSetIfOpt('psSpectral', spVal, 'off');
    else spSwEl.value = spVal;
    state.swap.spectral = spSwEl.value || 'off';
  }
  _sgSetIfOpt('psGuideMp', p.guide_mp || 'auto', 'auto');
  refreshCompatibilitySelects();
  if (p.lora != null) {
    const swLEl = document.getElementById('psLora');
    const swOkL = !swLEl || [...swLEl.options].some(o => o.value === p.lora);
    syncSwapField('lora', swOkL ? p.lora : 'auto');
  }
  if (p.lora_strength != null) syncSwapField('loraStr', p.lora_strength);
  state.swap.extraLoras = Array.isArray(p.extra_loras) ? p.extra_loras.map(x => ({ ...x })) : [];
  renderExtraLoras('swap');
  if (p.ref_tokens) document.getElementById('psRefTokens').value = p.ref_tokens;
  state.swap.refmods = _normalizeRefmodItems(p.refmods || []);
  renderRefmodLists('swap');
  if (p.window_mode) {
    document.getElementById('psWinMode').value = p.window_mode;
    document.getElementById('psWinManualRow').classList.toggle('hidden', p.window_mode !== 'manual');
  }
  if (p.window_frames) document.getElementById('psWinF').value = p.window_frames;
  if (p.window_overlap) document.getElementById('psWinO').value = p.window_overlap;
  _sgSetIfOpt('psWinBlend', p.window_blend || 'auto', 'auto');
  if (p.steps != null) document.getElementById('psSteps').value = p.steps;
  if (p.seed != null) document.getElementById('psSeed').value = p.seed;
  if (p.crf != null) document.getElementById('psCrf').value = p.crf;
  _sgSetIfOpt('psPixFmt', p.pix_fmt || 'yuv420p', 'yuv420p');
  _sgSetIfOpt('psCudaGraph', p.cuda_graph || 'auto', 'auto');
  _sgApplyChainedUpscaleParams('swap', p, true);
  _sgApplyLatentUpscaleParams('swap', 'ps', p);
  applyDualPassReplayParams('swap', p);
  syncSparkReblockReuse('swap', p.spark_reblock_reuse || 'on');
  state.swap.dials = Array.isArray(p.dials) ? p.dials.map(x => ({ ...x })) : [];
  renderDialList('swap');
  state.swap.controlMedia = p.control_media || '';
  state.swap.controlName = _shotBaseName(p.control_media);
  syncControlField('swap', 'strength', p.controlnet_strength ?? 1.0);
  syncControlField('swap', 'start', p.controlnet_start ?? 0.0);
  syncControlField('swap', 'end', p.controlnet_end ?? 1.0);
  syncControlField('swap', 'controlnet', p.controlnet || 'off');
  _sgApplyV0521Fields('ps', p);
  if (p.extra_args != null) document.getElementById('psExtra').value = p.extra_args;
  syncActivePresetFromReplay('swap', p);
  syncAllSearchSelects();
  invokeAction('schedulePreview', true);
}

/* ================= SWAP X-RAY / CURTAIN / PIP / FULLSCREEN STAGE ================= */

export async function toggleSwapPip() {
  if (document.pictureInPictureElement) {
    await document.exitPictureInPicture().catch(() => {});
    return;
  }
  const isXray = !document.getElementById('sw-xray-box')?.classList.contains('hidden');
  const vOrig = document.getElementById(isXray ? 'vidXrayOrig' : 'vidCurtOrig');
  const vOut = document.getElementById(isXray ? 'vidXrayOut' : 'vidCurtOut');
  if (!vOrig || !vOut || !vOut.src) return toast('请先加载对比视频');

  const probeCvs = document.createElement('canvas');
  const probeVid = document.createElement('video');
  if (typeof probeCvs.captureStream !== 'function' || typeof probeVid.requestPictureInPicture !== 'function') {
    return toast('当前浏览器不支持画中画小窗');
  }
  if (!_swapPipState) {
    probeVid.muted = true;
    probeVid.playsInline = true;
    probeVid.addEventListener('leavepictureinpicture', () => {
      if (_swapPipState) _swapPipState.active = false;
    });
    _swapPipState = { cvs: probeCvs, ctx: probeCvs.getContext('2d'), pipVid: probeVid, active: false };
  }
  const { cvs, ctx, pipVid } = _swapPipState;
  cvs.width = vOut.videoWidth || vOrig.videoWidth || 720;
  cvs.height = vOut.videoHeight || vOrig.videoHeight || 1280;
  _swapPipState.active = true;

  const drawLoop = () => {
    if (!_swapPipState || !_swapPipState.active) return;
    const modeXray = !document.getElementById('sw-xray-box')?.classList.contains('hidden');
    const vo = document.getElementById(modeXray ? 'vidXrayOrig' : 'vidCurtOrig');
    const vn = document.getElementById(modeXray ? 'vidXrayOut' : 'vidCurtOut');
    ctx.fillStyle = '#0F172A';
    ctx.fillRect(0, 0, cvs.width, cvs.height);
    if (modeXray) {
      const aOrig = Number(document.getElementById('xrayOrigRange')?.value ?? 100) / 100;
      const aOut = Number(document.getElementById('xrayOutRange')?.value ?? 50) / 100;
      if (vo && vo.readyState >= 2) { ctx.globalAlpha = aOrig; ctx.drawImage(vo, 0, 0, cvs.width, cvs.height); }
      if (vn && vn.readyState >= 2) { ctx.globalAlpha = aOut; ctx.drawImage(vn, 0, 0, cvs.width, cvs.height); }
      ctx.globalAlpha = 1;
    } else {
      if (vo && vo.readyState >= 2) ctx.drawImage(vo, 0, 0, cvs.width, cvs.height);
      const pct = parseFloat(document.getElementById('curtLine')?.style.left || '50') / 100;
      const sx = Math.round(cvs.width * pct);
      if (vn && vn.readyState >= 2 && sx < cvs.width) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(sx, 0, cvs.width - sx, cvs.height);
        ctx.clip();
        ctx.drawImage(vn, 0, 0, cvs.width, cvs.height);
        ctx.restore();
      }
      ctx.fillStyle = '#FFFFFF';
      ctx.fillRect(sx - 1, 0, 2, cvs.height);
    }
    requestAnimationFrame(drawLoop);
  };
  drawLoop();
  if (!pipVid.srcObject) pipVid.srcObject = cvs.captureStream(30);
  await pipVid.play().catch(() => {});
  if (vOut.paused) vOut.play().catch(() => {});
  await pipVid.requestPictureInPicture().catch(err => {
    _swapPipState.active = false;
    toast('小窗打开失败：' + err.message);
  });
}

export function toggleSwapFullscreen() {
  const isXray = !document.getElementById('sw-xray-box')?.classList.contains('hidden');
  const target = isXray
    ? document.querySelector('#sw-xray-box .xray-box')
    : document.getElementById('sw-curt-box');
  if (!target) return;
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else if (target.requestFullscreen) target.requestFullscreen().catch(() => {});
}

export function initSwapSeekSync() {
  [['vidCurtOrig', 'vidCurtOut'], ['vidXrayOrig', 'vidXrayOut']].forEach(([origId, outId]) => {
    const vOrig = document.getElementById(origId);
    const vOut = document.getElementById(outId);
    if (!vOrig || !vOut || vOut._fullSyncBound) return;
    vOut._fullSyncBound = true;
    const syncTime = () => {
      if (Math.abs(vOrig.currentTime - vOut.currentTime) > 0.04) {
        try { vOrig.currentTime = vOut.currentTime; } catch {}
      }
    };
    vOut.addEventListener('play', () => { syncTime(); vOrig.play().catch(() => {}); });
    vOut.addEventListener('pause', () => { vOrig.pause(); syncTime(); });
    vOut.addEventListener('seeking', syncTime);
    vOut.addEventListener('seeked', syncTime);
    vOut.addEventListener('ratechange', () => { vOrig.playbackRate = vOut.playbackRate; });
  });
}

export function setSwapStage(m) {
  const prevMode = _activeSwapCompareMode();
  const prevIds = _swapPaneIds(prevMode);
  let curTime = 0, wasPlaying = false;
  for (const id of prevIds) {
    const v = document.getElementById(id);
    if (v && v.src) {
      if (v.currentTime > 0) curTime = v.currentTime;
      if (!v.paused && !v.ended) wasPlaying = true;
      break;
    }
  }
  pauseAllStageVideos();
  document.getElementById('swm-side')?.classList.toggle('active', m === 'side');
  document.getElementById('swm-curt')?.classList.toggle('active', m === 'curtain');
  document.getElementById('swm-xray')?.classList.toggle('active', m === 'xray');
  document.getElementById('sw-side-box')?.classList.toggle('hidden', m !== 'side');
  document.getElementById('sw-curt-box')?.classList.toggle('hidden', m !== 'curtain');
  document.getElementById('sw-xray-box')?.classList.toggle('hidden', m !== 'xray');
  if (m === 'xray') updateXrayOpacity();
  initSwapSeekSync();
  const nextIds = _swapPaneIds(m);
  const hasSwap = !!(activeStageItem && activeStageItem.kind === 'swap');
  ['vidSwapOut', 'vidSwapOrig', 'vidCurtOut', 'vidCurtOrig', 'vidXrayOut', 'vidXrayOrig'].forEach(id => {
    if (!nextIds.includes(id)) releaseVideoEl(document.getElementById(id));
  });
  nextIds.forEach((id, idx) => {
    const v = document.getElementById(id);
    if (!v) return;
    if (hasSwap) {
      const targetUrl = idx === 0 ? activeStageItem.url : (activeStageItem.orig_url || activeStageItem.url);
      if (targetUrl && v.getAttribute?.('src') !== targetUrl) v.src = targetUrl;
    }
    if (v.src) {
      const applyPos = () => {
        try { if (Number.isFinite(curTime)) v.currentTime = curTime; } catch {}
        if (wasPlaying) v.play?.().catch?.(() => {});
      };
      if (v.readyState >= 1 || curTime <= 0) applyPos();
      else if (typeof v.addEventListener === 'function') v.addEventListener('loadedmetadata', applyPos, { once: true });
    }
  });
}

export function updateXrayOpacity(triggerEl) {
  const root = (triggerEl && triggerEl.closest) ? triggerEl.closest('#sw-xray-box') : document.getElementById('sw-xray-box');
  if (!root) return;
  const origPct = Number(root.querySelector('#xrayOrigRange')?.value ?? 100);
  const outPct = Number(root.querySelector('#xrayOutRange')?.value ?? 50);
  const vOrig = root.querySelector('#vidXrayOrig');
  const vOut = root.querySelector('#vidXrayOut');
  if (vOrig) vOrig.style.opacity = String(origPct / 100);
  if (vOut) vOut.style.opacity = String(outPct / 100);
  ['#xrayOrigVal', '#xrayOrigCap'].forEach(sel => { const el = root.querySelector(sel); if (el) el.textContent = origPct + '%'; });
  ['#xrayOutVal', '#xrayOutCap'].forEach(sel => { const el = root.querySelector(sel); if (el) el.textContent = outPct + '%'; });
}

export function resetXrayOpacity(which, triggerEl) {
  const root = (triggerEl && triggerEl.closest) ? triggerEl.closest('#sw-xray-box') : document.getElementById('sw-xray-box');
  if (!root) return;
  const target = root.querySelector(which === 'orig' ? '#xrayOrigRange' : '#xrayOutRange');
  if (target) target.value = which === 'orig' ? '100' : '50';
  updateXrayOpacity(root);
}

export function dragCurt(e) {
  const boxEl = document.getElementById('sw-curt-box');
  if (!boxEl) return;
  const box = boxEl.getBoundingClientRect();
  if (!box || box.width <= 0) return;
  const cy = e.touches ? e.touches[0].clientY : e.clientY;
  // Ignore pointer/touch events on the native bottom video control bar
  if (Number.isFinite(cy) && (box.bottom - cy) < 54) return;
  const cx = e.touches ? e.touches[0].clientX : e.clientX;
  const p = Math.max(4, Math.min(96, ((cx - box.left) / box.width) * 100));
  document.getElementById('curtTop').style.clipPath = `inset(0 0 0 ${p}%)`;
  document.getElementById('curtLine').style.left = p + '%';
}

export function syncPlaySwap(play) {
  const isCurtain = !document.getElementById('sw-curt-box')?.classList.contains('hidden');
  const isXray = !document.getElementById('sw-xray-box')?.classList.contains('hidden');
  const activeIds = isXray ? ['vidXrayOrig', 'vidXrayOut'] : (isCurtain ? ['vidCurtOrig', 'vidCurtOut'] : ['vidSwapOrig', 'vidSwapOut']);
  ['vidSwapOrig', 'vidSwapOut', 'vidCurtOrig', 'vidCurtOut', 'vidXrayOrig', 'vidXrayOut']
    .filter(id => !activeIds.includes(id))
    .forEach(id => { const v = document.getElementById(id); if (v) { try { v.pause(); } catch {} } });
  activeIds.forEach(id => {
    const v = document.getElementById(id);
    if (v && v.src) { if (play) v.play().catch(() => {}); else v.pause(); }
  });
}

export function syncResetSwap() {
  ['vidSwapOrig', 'vidSwapOut', 'vidCurtOrig', 'vidCurtOut', 'vidXrayOrig', 'vidXrayOut'].forEach(id => {
    const v = document.getElementById(id);
    if (v) { try { v.pause(); v.currentTime = 0; } catch {} }
  });
}

export function applyUpscaleStageMode(it, modeOverride = '') {
  const imgUp = document.getElementById('imgUpOut');
  const vidUp = document.getElementById('vidUpOut');
  const cmpBox = document.getElementById('up-cmp-box');
  const has = !!(it && it.kind === 'upscale');
  const isVid = !!(has && !/\.(png|jpe?g|webp|bmp|gif)$/i.test(it.name || it.url || ''));
  const hasCmp = !!(has && it.source_url && cmpBox);
  if (!hasCmp) {
    cmpBox?.classList?.add('hidden');
    _UP_ALL_VIDS.forEach(id => releaseVideoEl(document.getElementById(id)));
    _UP_ALL_IMGS.forEach(id => {
      const el = document.getElementById(id);
      if (el) { try { el.removeAttribute?.('src'); if ('src' in el) el.src = ''; } catch {} }
    });
    if (!has) {
      imgUp?.classList?.add('hidden');
      vidUp?.classList?.add('hidden');
      releaseVideoEl(vidUp);
      if (imgUp) { try { imgUp.removeAttribute?.('src'); if ('src' in imgUp) imgUp.src = ''; } catch {} }
      return;
    }
    imgUp?.classList?.toggle('hidden', isVid);
    vidUp?.classList?.toggle('hidden', !isVid);
    if (isVid && vidUp) { vidUp.src = it.url; try { vidUp.pause(); } catch {} }
    else {
      releaseVideoEl(vidUp);
      if (imgUp) imgUp.src = it.url;
    }
    return;
  }
  imgUp?.classList?.add('hidden');
  vidUp?.classList?.add('hidden');
  releaseVideoEl(vidUp);
  if (imgUp) { try { imgUp.removeAttribute?.('src'); if ('src' in imgUp) imgUp.src = ''; } catch {} }

  cmpBox.classList.remove('hidden');
  const m = modeOverride || _activeUpscaleCompareMode();
  document.getElementById('upm-side')?.classList?.toggle('active', m === 'side');
  document.getElementById('upm-curt')?.classList?.toggle('active', m === 'curtain');
  document.getElementById('upm-xray')?.classList?.toggle('active', m === 'xray');
  document.getElementById('up-side-box')?.classList?.toggle('hidden', m !== 'side');
  document.getElementById('up-curt-box')?.classList?.toggle('hidden', m !== 'curtain');
  document.getElementById('up-xray-box')?.classList?.toggle('hidden', m !== 'xray');
  document.getElementById('upSyncVidBtns')?.classList?.toggle('hidden', !isVid);

  _UP_ALL_IMGS.forEach(id => document.getElementById(id)?.classList?.toggle('hidden', isVid));
  _UP_ALL_VIDS.forEach(id => document.getElementById(id)?.classList?.toggle('hidden', !isVid));

  const nextIds = _upscalePaneIds(m, isVid);
  _UP_ALL_VIDS.forEach(id => {
    if (!isVid || !nextIds.includes(id)) releaseVideoEl(document.getElementById(id));
  });
  _UP_ALL_IMGS.forEach(id => {
    if (isVid || !nextIds.includes(id)) {
      const el = document.getElementById(id);
      if (el) { try { el.removeAttribute?.('src'); if ('src' in el) el.src = ''; } catch {} }
    }
  });
  const [outId, origId] = nextIds;
  const outEl = document.getElementById(outId);
  const origEl = document.getElementById(origId);
  if (outEl) outEl.src = it.url;
  if (origEl) origEl.src = it.source_url;
  if (isVid) initUpscaleSeekSync();
  if (m === 'xray') updateUpXrayOpacity();
}

export function initUpscaleSeekSync() {
  [['vidUpCurtOrig', 'vidUpCurtOut'], ['vidUpXrayOrig', 'vidUpXrayOut']].forEach(([origId, outId]) => {
    const vOrig = document.getElementById(origId);
    const vOut = document.getElementById(outId);
    if (!vOrig || !vOut || vOut._fullSyncBound || typeof vOut.addEventListener !== 'function') return;
    vOut._fullSyncBound = true;
    const syncTime = () => {
      if (Math.abs((vOrig.currentTime || 0) - (vOut.currentTime || 0)) > 0.04) {
        try { vOrig.currentTime = vOut.currentTime; } catch {}
      }
    };
    vOut.addEventListener('play', () => { syncTime(); vOrig.play?.().catch?.(() => {}); });
    vOut.addEventListener('pause', () => { vOrig.pause?.(); syncTime(); });
    vOut.addEventListener('seeking', syncTime);
    vOut.addEventListener('seeked', syncTime);
    vOut.addEventListener('ratechange', () => { vOrig.playbackRate = vOut.playbackRate; });
  });
}

export function setUpscaleStage(m) {
  const it = activeStageItem && activeStageItem.kind === 'upscale' ? activeStageItem : null;
  const isVid = !!(it && !/\.(png|jpe?g|webp|bmp|gif)$/i.test(it.name || it.url || ''));
  const prevMode = _activeUpscaleCompareMode();
  let curTime = 0, wasPlaying = false;
  if (isVid) {
    for (const id of _upscalePaneIds(prevMode, true)) {
      const v = document.getElementById(id);
      if (v && v.src) {
        if (v.currentTime > 0) curTime = v.currentTime;
        if (!v.paused && !v.ended) wasPlaying = true;
        break;
      }
    }
  }
  pauseAllStageVideos();
  applyUpscaleStageMode(it, m);
  if (it && it.source_url && isVid) {
    _upscalePaneIds(m, true).forEach(id => {
      const v = document.getElementById(id);
      if (!v || !v.src) return;
      const applyPos = () => {
        try { if (Number.isFinite(curTime)) v.currentTime = curTime; } catch {}
        if (wasPlaying) v.play?.().catch?.(() => {});
      };
      if (v.readyState >= 1 || curTime <= 0) applyPos();
      else if (typeof v.addEventListener === 'function') v.addEventListener('loadedmetadata', applyPos, { once: true });
    });
  }
}

export function syncPlayUpscale(play) {
  const m = _activeUpscaleCompareMode();
  const activeIds = _upscalePaneIds(m, true);
  _UP_ALL_VIDS.filter(id => !activeIds.includes(id)).forEach(id => {
    const v = document.getElementById(id);
    if (v) { try { v.pause(); } catch {} }
  });
  activeIds.forEach(id => {
    const v = document.getElementById(id);
    if (v && v.src) { if (play) v.play?.().catch?.(() => {}); else v.pause?.(); }
  });
}

export function syncResetUpscale() {
  _UP_ALL_VIDS.forEach(id => {
    const v = document.getElementById(id);
    if (v) { try { v.pause?.(); v.currentTime = 0; } catch {} }
  });
}

export function dragUpCurt(e) {
  const boxEl = document.getElementById('up-curt-box');
  if (!boxEl || typeof boxEl.getBoundingClientRect !== 'function') return;
  const box = boxEl.getBoundingClientRect();
  if (!box || box.width <= 0) return;
  const isVid = !document.getElementById('vidUpCurtOut')?.classList?.contains('hidden');
  const cy = e.touches ? e.touches[0].clientY : e.clientY;
  if (isVid && Number.isFinite(cy) && (box.bottom - cy) < 54) return;
  const cx = e.touches ? e.touches[0].clientX : e.clientX;
  const p = Math.max(4, Math.min(96, ((cx - box.left) / box.width) * 100));
  const top = document.getElementById('upCurtTop');
  const line = document.getElementById('upCurtLine');
  if (top?.style) top.style.clipPath = `inset(0 0 0 ${p}%)`;
  if (line?.style) line.style.left = p + '%';
}

export function updateUpXrayOpacity(triggerEl) {
  const root = (triggerEl && triggerEl.closest) ? triggerEl.closest('#up-xray-box') : document.getElementById('up-xray-box');
  if (!root) return;
  const origPct = Number(root.querySelector('#upXrayOrigRange')?.value ?? 100);
  const outPct = Number(root.querySelector('#upXrayOutRange')?.value ?? 50);
  ['#imgUpXrayOrig', '#vidUpXrayOrig'].forEach(sel => {
    const el = root.querySelector(sel);
    if (el?.style) el.style.opacity = String(origPct / 100);
  });
  ['#imgUpXrayOut', '#vidUpXrayOut'].forEach(sel => {
    const el = root.querySelector(sel);
    if (el?.style) el.style.opacity = String(outPct / 100);
  });
  ['#upXrayOrigVal', '#upXrayOrigCap'].forEach(sel => { const el = root.querySelector(sel); if (el) el.textContent = origPct + '%'; });
  ['#upXrayOutVal', '#upXrayOutCap'].forEach(sel => { const el = root.querySelector(sel); if (el) el.textContent = outPct + '%'; });
}

export function resetUpXrayOpacity(which, triggerEl) {
  const root = (triggerEl && triggerEl.closest) ? triggerEl.closest('#up-xray-box') : document.getElementById('up-xray-box');
  if (!root) return;
  const target = root.querySelector(which === 'orig' ? '#upXrayOrigRange' : '#upXrayOutRange');
  if (target) target.value = which === 'orig' ? '100' : '50';
  updateUpXrayOpacity(root);
}

export function toggleUpscaleFullscreen() {
  const isXray = !document.getElementById('up-xray-box')?.classList?.contains('hidden');
  const target = isXray
    ? document.querySelector('#up-xray-box .xray-box')
    : document.getElementById('up-curt-box');
  if (!target) return;
  if (document.fullscreenElement) document.exitFullscreen?.().catch?.(() => {});
  else if (target.requestFullscreen) target.requestFullscreen().catch(() => {});
}

export async function openOutputFolder() {
  await callApiJson('/api/open-folder', { method: 'POST' }).catch(() => {});
}

registerActions({
  loadGallery, refreshGallerySafe, syncGalleryForCompletedTask, selectGalleryItem, syncGalleryActiveCard,
  isStagePreviewCollapsed, isGalleryCollapsed, applyStageGalleryCollapseState, toggleStagePreviewCollapse, toggleGalleryCollapse,
  toggleGalleryStarFilter, toggleGalleryStar, toggleStagePromptExpand, copyStagePrompt, renderStageParamsFold, _formatElapsedCompact,
  pauseAllStageVideos, releaseStageVideos, clearActiveStage, renderActiveStage, saveAsMediaItem, saveAsActiveStage, revealActiveStageFile, handoffActiveToUpscale,
  selectGalleryByName, setGalPage, renderGallery, deleteGallery, extractLastFrameToVideo,
  handoffImage, reuseActiveStageMeta, applyMetaParamsToWorkspace, toggleSwapPip,
  toggleSwapFullscreen, initSwapSeekSync, setSwapStage, updateXrayOpacity,
  resetXrayOpacity, dragCurt, syncPlaySwap, syncResetSwap,
  applyUpscaleStageMode, setUpscaleStage, initUpscaleSeekSync, syncPlayUpscale, syncResetUpscale,
  dragUpCurt, updateUpXrayOpacity, resetUpXrayOpacity, toggleUpscaleFullscreen, openOutputFolder,
});
