/* ============================================================================
 * Tela Studio Guided Beginner Wizard & Full-Screen Result Lightbox
 * - Independent always-visible left pipeline rail (#bWizRail)
 * - Bidirectional Prev / Next / Jump-to-any-step navigation (always back to 01)
 * - Spacious step canvas + full-width bottom gallery wall (no empty stage box)
 * - Click any gallery result -> Enlarged Result Lightbox (#bwResultLightbox)
 * ========================================================================== */

import { state, store } from '../core/store-schema.js';
import { esc, toast, registerActions, invokeAction, releaseVideoEl, getVideoSize, getImageSize } from '../core/binding-actions.js';
import { callApiJson } from '../core/api-stream.js';
import { setTask, syncLatentUpscale, syncChainedUpscale } from '../components/shared-panels.js';
import { setImgSubmode, syncImgField, syncUpscaleField } from './image-upscale.js';
import { setSwapEngine, setSwapCharType, setVidSubmode, syncSwapField, syncVidField, onVidDurPreset, resolveSwapExtraRoles, renderVidDrops, applyDualPassReplayParams } from './video-swap.js';
import { captureDraftPrompt } from '../components/media-prompt.js';
import { applyMetaParamsToWorkspace, extractLastFrameToVideo, renderGallery, toggleGalleryStar } from '../components/stage-gallery.js';
import { applySuggestedMediaAspect, _classifyRatioJs } from '../components/media-prompt.js';
import { applyRecipe, schedulePreview } from './preflight-queue.js';
import { getReframeTargetInfo, setReframeAspect, renderReframePanel } from './video-reframe.js';
import {
  pwGetGpuTier,
  pwGetSceneCards,
  pwGetCategoryGroups,
  pwInferCategory,
  pwCheckPresetMissing,
  pwOriginMeta,
  pwCompileSlotsToV2,
  pwHydrateRecipeToWorkshop,
  pwSyncHardwareSettings,
  pwReadAndImportFile,
  pwSetImportTargetTask,
  pwGetDefaultRecipeId,
  pwPluginInfo,
  pwApplyVariantToPreset,
} from './preset-workshop.js';

const _BW_LAST_KEY = 'tela_beginner_last_v1';

const _bwState = {
  step: { video: 'choose', swap: 'choose', image: 'choose' },
  optMediaOpen: { video: false, swap: false, image: false },
  catFilter: { video: 'all', swap: 'all', image: 'all' },
  cutDetecting: '',
  lbItem: null,
  lbSwapCompare: false,
  escBound: false,
};

function _bwLoadLastMap() {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(_BW_LAST_KEY) : '';
    const parsed = raw ? JSON.parse(raw) : {};
    return (parsed && typeof parsed === 'object') ? parsed : {};
  } catch { return {}; }
}

function _bwSaveLast(t) {
  if (!['video', 'swap', 'image'].includes(t)) return;
  const st = state[t];
  const ap = st?.activePreset;
  if (!ap?.id) return;
  const map = _bwLoadLastMap();
  map[t] = {
    presetId: ap.id,
    variantId: ap?.slots?.sampling?.preset || '',
    begPlugins: st.begPlugins ? { latent: !!st.begPlugins.latent, pixel: !!st.begPlugins.pixel } : null,
    aspect: st.aspect || '',
    mp: st.mp || '',
    seconds: t === 'video' ? (Number(st.seconds) || 5) : undefined,
    durMode: t === 'swap' ? (st.durMode || 'preview_5s') : undefined,
  };
  try { if (typeof localStorage !== 'undefined') localStorage.setItem(_BW_LAST_KEY, JSON.stringify(map)); } catch {}
}

function _bwGetRecipes() {
  return store.recipes || globalThis.recipes || [];
}

function _bwGetBeginnerCardsForTask(t) {
  const builtins = pwGetSceneCards(t) || [];
  const customs = _bwGetRecipes().filter(r => !r.builtin && (r.target_task || 'video') === t);
  return { builtins, customs };
}

function _bwActivePlugins(t) {
  const ap = state[t]?.activePreset;
  const base = pwPluginInfo(ap?.slots);
  const bp = state[t]?.begPlugins;
  if (!ap || !bp) return base;
  return {
    ...base,
    latentActive: base.latentMounted ? !!bp.latent : false,
    pixelActive: base.pixelMounted ? !!bp.pixel : false,
  };
}

function _bwRenderPluginToggles(t, compact = false) {
  const pi = _bwActivePlugins(t);
  const items = [];
  if (pi.latentMounted) items.push(['latent', pi.latentActive, `潜空间二采 · ${pi.latentLabel}`, '二采']);
  if (pi.pixelMounted) items.push(['pixel', pi.pixelActive, `像素超分 · ${pi.pixelLabel}`, '超分']);
  if (!items.length) return '';
  if (compact) {
    return `<div class="bw-rail-plugins">${items.map(([k, on, , shortLbl]) => `<button type="button" class="bw-plug-chip ${on ? 'active' : ''}" onclick="bwToggleBegPlugin('${t}','${k}')">${on ? '✓ ' : '+ '}${esc(shortLbl)}</button>`).join('')}</div>`;
  }
  return `<div class="bp-intent-group"><div class="lbl">可选增强插件（挂了也可不用）</div><div class="bw-plugin-strip">${items.map(([k, on, fullLbl]) => `<button type="button" class="bw-plugin-pill ${on ? 'active' : ''}" onclick="bwToggleBegPlugin('${t}','${k}')"><span>${on ? '☑' : '☐'}</span><span>${esc(fullLbl)}</span></button>`).join('')}</div></div>`;
}

function _bwPresetSubmode(preset, t) {
  const s = preset?.slots?.base;
  if (s?.submode) return String(s.submode);
  const p = preset?.params || {};
  if (t === 'swap') return String(p.swap_engine || 'ref2va');
  if (t === 'image') return String(p.image_submode || 'standard');
  return String(p.video_submode || (p.prefer_role === 'ref2va' ? 'multiref' : 'standard'));
}

function _bwPresetNeedsMedia(preset, t) {
  if (t === 'swap') return true;
  if (!preset) return false;
  const sub = _bwPresetSubmode(preset, t);
  if (t === 'image') return sub === 'inpaint';
  return ['fl2va', 'multiref', 'inpaint', 'extend', 'dub'].includes(sub);
}

function _bwPresetPrepTag(preset, t) {
  if (t === 'swap') return '需传照片视频';
  const sub = _bwPresetSubmode(preset, t);
  if (t === 'image') return sub === 'inpaint' ? '需传底图遮罩' : '写词即出';
  if (sub === 'fl2va') return '需传首尾帧';
  if (sub === 'multiref') return '需传角色图';
  if (sub === 'inpaint') {
    const rm = preset?.slots?.base?.reframe_mode || preset?.params?.reframe_mode || '';
    return rm === 'outpaint' ? '需传原视频' : (rm === 'erase' ? '需传视频并涂抹' : '需传视频遮罩');
  }
  if (sub === 'extend') return '需传前续视频';
  return '写词即出';
}

function _bwCleanMissLabel(miss) {
  return String(miss?.label || '').replace(/\s*·\s*(点此)?(去模型管家补齐|去补齐|打开模型管家查看).*$/, '').trim();
}

function _bwHasOptionalMedia(t) {
  if (t === 'video') return !!state.video?.singlePath;
  if (t === 'image') return (state.image?.refs || []).length > 0;
  return false;
}

function _bwDefaultPickForTask(t) {
  const gpu = pwGetGpuTier();
  const { builtins, customs } = _bwGetBeginnerCardsForTask(t);
  if (t === 'video') {
    const prefId = gpu.tier === 'low_8_12g' ? 'scene_lowvram' : 'scene_pika';
    const pref = builtins.find(c => c.id === prefId);
    if (pref) return pref;
  }
  const recBuiltin = builtins.find(c => (c.tiers || []).includes(gpu.tier)) || builtins[0];
  return recBuiltin || customs[0] || null;
}

function _bwTaskLabel(t) {
  if (t === 'swap') return '视频换人';
  if (t === 'image') return '超清生图';
  if (t === 'upscale') return '高清超分';
  return '视频生成';
}

function _bwFullPipeline(t) {
  if (t === 'upscale') {
    return [
      { key: 'upscale_main', num: '01', label: '上传素材与选择放大' },
      { key: 'upscale_gal', num: '02', label: '下方查看超分成片' },
    ];
  }
  const ap = state[t]?.activePreset || null;
  const needMedia = _bwPresetNeedsMedia(ap, t);
  const base = [{ key: 'choose', num: '01', label: '选择配置方案' }];
  if (t === 'swap') {
    return [
      ...base,
      { key: 'media', num: '02', label: '上传素材' },
      { key: 'prompt', num: '03', label: '换人说明与生成' },
    ];
  }
  if (t === 'image') {
    return needMedia
      ? [...base, { key: 'media', num: '02', label: '上传底图遮罩' }, { key: 'prompt', num: '03', label: '描述修改与构图' }]
      : [...base, { key: 'prompt', num: '02', label: '写画面与构图' }];
  }
  return needMedia
    ? [...base, { key: 'media', num: '02', label: '上传素材' }, { key: 'prompt', num: '03', label: '写画面描述' }, { key: 'finish', num: '04', label: '画幅、分辨率与生成' }]
    : [...base, { key: 'prompt', num: '02', label: '写画面描述' }, { key: 'finish', num: '03', label: '画幅、分辨率与生成' }];
}

function _bwStepSubtitle(t, key) {
  const ap = state[t]?.activePreset || null;
  const st = state[t] || {};
  if (key === 'upscale_main') return st.inputName ? `已选：${st.inputName.slice(0, 14)}` : '选择本地视频或图片';
  if (key === 'upscale_gal') return '点击下方结果放大对比';
  if (key === 'choose') return ap ? `${ap.icon || '⚡'} ${ap.name || ap.title}` : '点选现成方案或自己搭';
  if (key === 'media') {
    if (t === 'swap') {
      const a = st.rolePath ? '角色照 ✓' : '缺角色照';
      const b = st.vidPath ? '原视频 ✓' : '缺原视频';
      return `${a} · ${b}`;
    }
    if (t === 'image') return st.canvasPath ? '底图已上传 ✓' : '待上传底图/遮罩';
    const sub = _bwPresetSubmode(ap, t);
    if (sub === 'fl2va') return `首帧${st.firstPath ? '✓' : '·'} 尾帧${st.lastPath ? '✓' : '·'}`;
    if (sub === 'multiref') return `已添 ${(st.multiItems || []).length} 项参考`;
    if (sub === 'inpaint') return st.canvasPath ? '底板已上传 ✓' : '待上传原视频底板';
    if (sub === 'extend') return st.extendPath ? '续写片段已上传 ✓' : '待上传前续视频';
    return '可选参考图';
  }
  if (key === 'prompt') {
    if (t === 'swap') {
      const txt = (st.roleDesc || st.customPrompt || '').trim();
      return txt ? txt.slice(0, 14) : '可留空直接换人';
    }
    const raw = String(st.prompt || '').trim();
    if (!raw) return '待填写画面描述';
    return raw.length > 14 ? `${raw.slice(0, 14)}…` : raw;
  }
  if (key === 'finish') {
    if (t === 'image') return `${st.aspect || '9:16'} · ${getImageSize(st.aspect || '9:16', st.mp || '4mp').replace('x', '×')}`;
    if (t === 'swap') return `${st.aspect || 'auto'} · ${st.durMode === 'full' ? '完整原片' : '5秒试片'}`;
    const rf = getReframeTargetInfo();
    if (rf.active) {
      if (rf.mode === 'erase') {
        return `${rf.hasSourceMeta ? `原画幅 · ${rf.sizeText}` : '跟随原视频'} · ${rf.durationText}`;
      }
      return `${rf.aspect} · ${rf.sizeText} · ${rf.durationText}`;
    }
    const szTxt = st.aspect === 'auto' ? `自动画幅 · ${st.mp || '0.98'}MP` : `${st.aspect || '16:9'} · ${getVideoSize(st.aspect || '16:9', st.mp || '0.98').replace('x', '×')}`;
    return `${szTxt} · ${st.seconds || 5}秒`;
  }
  return '';
}

function _bwPromptSummaryText(t) {
  if (t === 'swap') {
    const parts = [];
    if (state.swap?.rolePath) parts.push('角色照 ✓');
    if (state.swap?.vidPath) parts.push('原视频 ✓');
    const txt = (state.swap?.roleDesc || state.swap?.customPrompt || '').trim();
    if (txt) parts.push(txt.slice(0, 26));
    return parts.length ? parts.join(' · ') : '已准备好换人素材';
  }
  const raw = String((t === 'image' ? state.image?.prompt : state.video?.prompt) || '').trim();
  if (!raw) return '暂未填写画面描述（点此返回补充）';
  return raw.length > 42 ? `“${raw.slice(0, 42)}…”` : `“${raw}”`;
}

function _bwRenderPresetCard(t, item, isCustom, gpu) {
  const id = item.id;
  const title = isCustom ? item.name : item.title;
  const icon = isCustom ? '📁' : (item.icon || '⚡');
  const desc = item.desc || (Array.isArray(item.scene_tags) ? item.scene_tags.join(' · ') : '通用配置方案');
  const isRec = !isCustom && (item.tiers || []).includes(gpu.tier);
  const miss = pwCheckPresetMissing(item);
  const prep = _bwPresetPrepTag(item, t);
  const active = state[t]?.activePreset?.id === id;
  const dpOn = !!(item?.slots?.dual_pass?.enabled || item?.params?.dual_pass_enabled);
  return `<button type="button" class="bw-preset-card ${active ? 'active' : ''}" onclick="pwApplyPresetToBeginner('${t}','${esc(id)}')">
    <div class="bw-pcard-top">
      <div class="bw-pcard-ico">${esc(icon)}</div>
      <div class="bw-pcard-badges">
        ${active ? '<span class="bw-pcard-act">✓ 当前已选</span>' : ''}
        ${isRec ? '<span class="pw-gpu-rec-badge">★ 显卡推荐</span>' : ''}
        ${isCustom ? '<span class="bp-source-badge">我的配置</span>' : ''}
        ${dpOn ? '<span class="pw-dp-badge">⚡ 双采</span>' : ''}
        ${miss ? '<span class="bw-row-miss">⚠ 缺模型</span>' : ''}
      </div>
    </div>
    <div class="bw-pcard-title" title="${esc(title)}">${esc(title)}</div>
    <div class="bw-pcard-desc">${esc(desc)}</div>
    <div class="bw-pcard-foot">
      <span class="bw-pcard-prep">${esc(prep)}</span>
      <span class="bw-pcard-go">${active ? '继续此方案 ➔' : '选它开始 ➔'}</span>
    </div>
  </button>`;
}

function _bwRenderRail(t) {
  const rail = document.getElementById('bWizRail');
  if (!rail) return;
  const steps = _bwFullPipeline(t);
  const isWiz = ['video', 'swap', 'image'].includes(t);
  const curKey = isWiz ? (_bwState.step[t] || 'choose') : 'upscale_main';
  const curIdx = Math.max(0, steps.findIndex(x => x.key === curKey));
  const ap = isWiz ? state[t]?.activePreset : null;
  const miss = ap ? pwCheckPresetMissing(ap) : null;
  const om = ap ? pwOriginMeta(ap) : null;

  rail.innerHTML = `<div class="bw-rail-sticky">
    <div class="bw-rail-head">
      <span class="bw-rail-cap">创作管线</span>
      <span class="bw-rail-task">${esc(_bwTaskLabel(t))}</span>
    </div>
    <div class="bw-rail-list">
      ${steps.map((s, idx) => {
        const cls = idx < curIdx ? 'done' : (idx === curIdx ? 'active' : '');
        const sub = _bwStepSubtitle(t, s.key);
        const clickFn = isWiz ? `pwWizGo('${t}','${s.key}')` : (s.key === 'upscale_gal' ? `bwScrollToGallery()` : `window.scrollTo({top:0,behavior:'smooth'})`);
        return `<button type="button" class="bw-rail-step ${cls}" onclick="${clickFn}">
          <span class="bw-rail-dot mono">${idx < curIdx ? '✓' : s.num}</span>
          <span class="bw-rail-meta">
            <span class="bw-rail-title">${esc(s.label)}</span>
            <span class="bw-rail-sub">${esc(sub)}</span>
          </span>
        </button>`;
      }).join('')}
    </div>
    ${ap ? `<div class="bw-rail-preset">
      <div class="bw-rail-preset-hd">
        <span class="bw-rail-preset-name">${esc(ap.icon || '⚡')} ${esc(ap.name || ap.title)}</span>
        <span class="bp-source-badge ${om?.cls || ''}">${esc(om?.label || '已选方案')}</span>
      </div>
      ${miss ? `<button type="button" class="bw-rail-miss" onclick="openModelsHighlight('${esc(miss.pkgId || '')}')">⚠ ${esc(_bwCleanMissLabel(miss))} · 去补齐</button>` : ''}
      ${_bwRenderPluginToggles(t, true)}
      <div class="bw-rail-preset-ops">
        <button type="button" class="pw-icon-btn" onclick="openPresetWorkshop('${t}', 'edit')">微调</button>
        <button type="button" class="pw-icon-btn" onclick="pwWizBackToChoose('${t}')">换方案</button>
      </div>
    </div>` : ''}
    ${isWiz ? `<div class="bw-rail-nav">
      <button type="button" class="btn btn-sm" ${curIdx <= 0 ? 'disabled' : ''} onclick="pwWizPrev('${t}')">← 上一步</button>
      <button type="button" class="btn btn-sm btn-blue" ${curIdx >= steps.length - 1 ? 'disabled' : ''} onclick="pwWizNext('${t}')">下一步 ➔</button>
    </div>` : `<button type="button" class="btn btn-sm" style="width:100%;margin-top:auto;" onclick="bwScrollToGallery()">↓ 查看下方超分结果墙</button>`}
  </div>`;
}

function _bwFormatScaleSize(rawSize, mult) {
  const m = String(rawSize || '').match(/^(\d+)[x×](\d+)$/i);
  if (!m) return '';
  const sc = Number(mult) || 1;
  return `${Math.round((Number(m[1]) * sc) / 16) * 16}×${Math.round((Number(m[2]) * sc) / 16) * 16}`;
}

function _bwRenderSizePreview(t) {
  const st = state[t] || {};
  const ap = st.activePreset;
  const up = ap?.slots?.upscale || {};
  const pi = _bwActivePlugins(t);
  const latSc = Number(up.latent_scale) || 2;
  const pixSc = Number(up.pixel_scale) || (pi.pixelModel === 'relayvsr-x4' ? 4 : 2);
  const rf = t === 'video' ? getReframeTargetInfo() : null;
  if (rf?.active && rf.mode === 'erase' && !rf.hasSourceMeta) {
    const parts = [`<span class="bw-sp-val">跟随原视频比例（${esc(rf.durationText)}）</span>`];
    if (pi.latentActive) parts.push(`<span class="bw-sp-arrow">➔</span><span class="bw-sp-step">二采 ×${latSc}</span>`);
    if (pi.pixelActive) parts.push(`<span class="bw-sp-arrow">➔</span><span class="bw-sp-step">超分 ×${pixSc}</span>`);
    return `<div class="bw-size-preview"><span class="bw-sp-lbl">📐 预计成片分辨率</span>${parts.join('')}</div>`;
  }
  if (t === 'video' && !rf?.active && st.aspect === 'auto') {
    const curMp = String(st.mp || '0.98');
    const parts = [`<span class="bw-sp-val">跟随原视频比例（按 ${esc(curMp)}MP 档位）</span>`];
    if (pi.latentActive) parts.push(`<span class="bw-sp-arrow">➔</span><span class="bw-sp-step">二采 ×${latSc}</span>`);
    if (pi.pixelActive) parts.push(`<span class="bw-sp-arrow">➔</span><span class="bw-sp-step">超分 ×${pixSc}</span>`);
    return `<div class="bw-size-preview"><span class="bw-sp-lbl">📐 预计成片分辨率</span>${parts.join('')}</div>`;
  }
  const aspShow = t === 'image'
    ? (st.aspect || '9:16')
    : (rf?.active ? rf.aspect : (st.aspect === 'auto' ? (st.vidMeta?.suggested_aspect || '9:16') : (st.aspect || '16:9')));
  const curMp = t === 'image' ? String(st.mp || '4mp').toLowerCase() : String(st.mp || (t === 'swap' ? '0.57' : '0.98'));
  const baseRaw = t === 'image'
    ? getImageSize(aspShow, curMp)
    : (rf?.active && rf.rawSize ? rf.rawSize : getVideoSize(aspShow, curMp));
  const baseDisp = baseRaw.replace('x', '×');
  const prefix = (t === 'swap' && st.aspect === 'auto') ? '跟随原视频 · 约 ' : '';
  const parts = [`<span class="bw-sp-val mono">${prefix}${esc(baseDisp)}</span>`];
  let curRaw = baseRaw;
  if (t !== 'image' && pi.latentActive) {
    const latSz = _bwFormatScaleSize(curRaw, latSc);
    if (latSz) { parts.push(`<span class="bw-sp-arrow">➔</span><span class="bw-sp-step mono">二采 ${esc(latSz)}</span>`); curRaw = latSz; }
  }
  if (pi.pixelActive) {
    const pixSz = _bwFormatScaleSize(curRaw, pixSc);
    if (pixSz) parts.push(`<span class="bw-sp-arrow">➔</span><span class="bw-sp-step mono">超分 ${esc(pixSz)}</span>`);
  }
  const lbl = t === 'image' ? '📐 预计出图分辨率' : '📐 预计成片分辨率';
  return `<div class="bw-size-preview"><span class="bw-sp-lbl">${lbl}</span>${parts.join('')}</div>`;
}

function _bwRenderMpGroup(t) {
  const st = state[t] || {};
  if (t === 'image') {
    const cur = String(st.mp || '4mp').toLowerCase();
    const list = [['1mp', '⚡ 1K 快速'], ['2mp', '🛡️ 2K 轻量'], ['4mp', '✨ 2K+ 推荐'], ['8mp', '🎬 4K 超清'], ['12mp', '👑 5K 旗舰']];
    if (!list.some(([v]) => v === cur)) list.push([cur, cur.toUpperCase()]);
    const asp = st.aspect || '9:16';
    return `<div class="bp-intent-group"><div class="lbl">清晰度 / 分辨率</div><div class="bp-intent-row bw-inline-row">${list.map(([v, l]) => `<button type="button" class="bp-pill-btn bw-mp-pill ${cur === v ? 'active' : ''}" onclick="pwBegSetField('image','mp','${v}')"><span>${l}</span><span class="bw-mp-px mono">${esc(getImageSize(asp, v).replace('x', '×'))}</span></button>`).join('')}</div></div>`;
  }
  const isSwap = t === 'swap';
  const cur = String(st.mp || (isSwap ? '0.57' : '0.98'));
  const list = isSwap
    ? [['0.5', '🛡️ 省显存'], ['0.57', '⚡ Viggle 标准'], ['0.7', '⚖️ 均衡'], ['0.98', '✨ 高清']]
    : [['0.4', '⚡ 极速试片'], ['0.5', '🛡️ 省显存'], ['0.7', '⚖️ 均衡'], ['0.98', '✨ 高清（推荐）'], ['1.5', '🎬 超清'], ['2.0', '👑 旗舰']];
  if (!list.some(([v]) => v === cur)) list.push([cur, `${cur}MP`]);
  const rf = !isSwap ? getReframeTargetInfo() : null;
  const isAutoVid = !isSwap && ((rf?.active && rf.mode === 'erase' && !rf.hasSourceMeta) || (!rf?.active && st.aspect === 'auto'));
  const aspShow = isAutoVid ? '16:9' : (rf?.active ? rf.aspect : (st.aspect === 'auto' ? (st.vidMeta?.suggested_aspect || '9:16') : (st.aspect || '16:9')));
  return `<div class="bp-intent-group"><div class="lbl">清晰度 / 分辨率</div><div class="bp-intent-row bw-inline-row">${list.map(([v, l]) => `<button type="button" class="bp-pill-btn bw-mp-pill ${cur === v ? 'active' : ''}" onclick="pwBegSetField('${t}','mp','${v}')"><span>${l}</span><span class="bw-mp-px mono">${esc(isAutoVid ? `${v}MP` : getVideoSize(aspShow, v).replace('x', '×'))}</span></button>`).join('')}</div></div>`;
}

function _bwRenderIntentCard(t, stepNum) {
  const st = state[t] || {};
  const sumBar = `<button type="button" class="bw-summary-bar" onclick="pwWizGo('${t}','prompt')">
    <span class="bw-sum-lbl">${t === 'swap' ? '素材与说明' : '画面描述'}</span>
    <span class="bw-sum-val">${esc(_bwPromptSummaryText(t))}</span>
    <span class="bw-sum-edit">修改</span>
  </button>`;
  if (t === 'video') {
    const sub = _bwPresetSubmode(state.video?.activePreset, 'video');
    const pi = _bwActivePlugins('video');
    const curPresetId = state.video?.activePreset?.slots?.sampling?.preset || '';
    const variantRow = pi.allowVariants.length > 1
      ? `<div class="bp-intent-group"><div class="lbl">生成档位</div><div class="bp-intent-row">${pi.allowVariants.map(v => `<button type="button" class="bp-pill-btn ${curPresetId === v.id ? 'active' : ''}" onclick="bwPickBegVariant('video','${esc(v.id)}')">${esc(v.pill)}</button>`).join('')}</div></div>`
      : '';
    const rf = getReframeTargetInfo();
    const curAsp = rf.active && rf.mode === 'outpaint' ? rf.aspect : st.aspect;
    const aspects = [
      ...(sub === 'extend' ? [['auto', '🔗 跟随原视频（推荐）']] : []),
      ['16:9', '🖥️ 横屏 16:9'], ['9:16', '📱 竖屏 9:16'], ['21:9', '🎬 宽屏 21:9'], ['1:1', '⬜ 方形 1:1'],
      ...(rf.active && rf.mode === 'outpaint' ? [['4:3', '📺 经典 4:3'], ['3:4', '📄 竖版 3:4']] : []),
    ];
    const durs = [[5, '5 秒'], [10, '10 秒'], [15, '15 秒']];
    return `<div class="card stack" style="gap:14px;">
      <div class="step-hd" style="margin-bottom:0;"><div class="step-t"><span class="step-n">${stepNum}</span>画幅、分辨率与时长</div><span class="sub">选好后直接点下方开始生成</span></div>
      ${sumBar}
      ${rf.active && rf.mode === 'erase' ? `<div class="bp-intent-group"><div class="lbl">画面方向</div><div class="sub">救片模式自动跟随原视频画幅（${esc(rf.sizeText)} · ${esc(rf.durationText)}）</div></div>` : `<div class="bp-intent-group"><div class="lbl">画面方向</div><div class="bp-intent-row">${aspects.map(([v, l]) => `<button type="button" class="bp-pill-btn ${curAsp === v ? 'active' : ''}" onclick="pwBegSetField('video','aspect','${v}')">${l}</button>`).join('')}</div></div>`}
      ${_bwRenderMpGroup('video')}
      ${_bwRenderSizePreview('video')}
      ${rf.active ? `<div class="bp-intent-group"><div class="lbl">视频时长</div><div class="sub">自动匹配原视频时长（${esc(rf.durationText)}）</div></div>` : `<div class="bp-intent-group"><div class="lbl">视频时长</div><div class="bp-intent-row">${durs.map(([v, l]) => `<button type="button" class="bp-pill-btn ${Number(st.seconds) === v ? 'active' : ''}" onclick="pwBegSetField('video','seconds',${v})">${l}</button>`).join('')}</div></div>`}
      ${variantRow}
      ${_bwRenderPluginToggles('video', false)}
    </div>`;
  }
  return '';
}

function _bwRenderSimpleUpscaleCards() {
  const host = document.getElementById('bUpscaleSimpleCards');
  if (!host) return;
  const eng = state.upscale?.upscaler || 'relayvsr';
  const sc = Number(state.upscale?.scale) || 2;
  const cur = eng === 'relayvsr-x4' || sc === 4 ? 'fast4' : (eng.startsWith('seedvr2') ? 'quality2' : 'fast2');
  const cards = [
    ['fast2', '⚡', '快速放大 2 倍（推荐）', '几秒完成，日常视频和图片放大首选'],
    ['fast4', '✨', '极速放大 4 倍', '适合低清素材一步拉到 4K 超清'],
    ['quality2', '🎬', '皮肤质感精修 2 倍', '更细腻的人脸皮肤和毛发纹理'],
  ];
  host.innerHTML = `<div class="bw-up-grid">${cards.map(([k, ico, title, desc]) => `<button type="button" class="bw-up-card ${cur === k ? 'active' : ''}" onclick="bwPickUpscalePreset('${k}')"><div class="bw-up-top"><span class="bw-up-ico">${ico}</span>${cur === k ? '<span class="bw-pcard-act">✓ 已选</span>' : ''}</div><div class="bw-up-title">${esc(title)}</div><div class="bw-up-desc">${esc(desc)}</div></button>`).join('')}</div>`;
}

export function renderBeginnerPresetDocks() {
  const gpu = pwGetGpuTier();
  ['video', 'swap', 'image'].forEach(t => {
    const ap = state[t]?.activePreset || null;
    if (!ap) _bwState.step[t] = 'choose';
    const step = _bwState.step[t] || 'choose';
    const steps = _bwFullPipeline(t);
    const needMedia = _bwPresetNeedsMedia(ap, t);
    const dock = document.getElementById('bPresetDock-' + t);

    if (dock) {
      if (step === 'choose' || !ap) {
        const { builtins, customs } = _bwGetBeginnerCardsForTask(t);
        const cf = _bwState.catFilter[t] || 'all';
        const groups = t === 'video' ? (pwGetCategoryGroups('video') || []) : [];
        const matchCat = item => cf === 'all' || t !== 'video' || pwInferCategory(item) === cf;
        const visCustoms = customs.filter(matchCat);
        const visBuiltins = builtins.filter(matchCat);
        dock.innerHTML = `
          <div class="card bw-start-card" ondragover="pwOnBegDockDragOver(event)" ondragleave="pwOnBegDockDragLeave(event)" ondrop="pwOnBegDockDrop(event,'${t}')">
            <div class="bw-start-hd">
              <div>
                <div class="bw-start-title"><span class="step-n" style="margin-right:7px;">01</span>选择配置方案</div>
                <div class="bw-start-sub">选一个现成方案直接开跑，左侧管线会一步步带你完成，结果自动保存在下方作品墙</div>
              </div>
              <span class="bw-gpu-tag">${esc(gpu.badge.split('·')[0].trim())}</span>
            </div>
            ${groups.length ? `<div class="bw-cat-pills"><button type="button" class="pw-subfilter-pill ${cf === 'all' ? 'active' : ''}" onclick="bwSetCatFilter('${t}','all')">全部分类</button>${groups.map(g => `<button type="button" class="pw-subfilter-pill ${cf === g.id ? 'active' : ''}" onclick="bwSetCatFilter('${t}','${esc(g.id)}')">${esc(g.label)}</button>`).join('')}</div>` : ''}
            ${visCustoms.length ? `<div class="bw-zone-box bw-zone-mine"><div class="bw-list-cap is-mine">📁 我的配置 (${visCustoms.length})</div><div class="bw-card-grid">${visCustoms.map(r => _bwRenderPresetCard(t, r, true, gpu)).join('')}</div></div>` : ''}
            <div class="bw-zone-box bw-zone-official"><div class="bw-list-cap is-official">✨ 官方推荐方案 (${visBuiltins.length})</div><div class="bw-card-grid">${visBuiltins.map(c => _bwRenderPresetCard(t, c, false, gpu)).join('')}</div></div>
            <div class="bw-choose-foot">
              <div class="bw-manual-strip">
                <div class="bw-manual-txt">
                  <div class="bw-manual-title">🛠️ 自己手动搭配方案 / 导入他人配置</div>
                  <div class="bw-manual-sub">可去配置中心或专业模式自配，也可直接拖入 <b>.tela-preset.json</b> 或 <b>ComfyUI .json</b></div>
                </div>
                <div class="bw-manual-ops">
                  <button type="button" class="btn btn-sm" onclick="pwOpenUniversalImporter('${t}')">📥 导入配置 / ComfyUI</button>
                  <button type="button" class="btn btn-sm btn-go-workshop" onclick="openPresetWorkshop('${t}', 'new')">⚡ 去配置中心自己搭</button>
                  <button type="button" class="btn btn-sm" onclick="setMode('pro', true)">去专业模式调参</button>
                </div>
              </div>
              ${ap ? `<div class="bw-step-nav" style="margin-top:4px;padding-top:10px;"><span class="sub">当前已选中：<b>${esc(ap.icon || '⚡')} ${esc(ap.name || ap.title)}</b></span><button type="button" class="btn btn-blue bw-next-btn" onclick="pwWizNext('${t}')">下一步：继续「${esc(ap.name || ap.title)}」➔</button></div>` : ''}
            </div>
          </div>`;
      } else {
        const miss = pwCheckPresetMissing(ap);
        dock.innerHTML = miss
          ? `<button type="button" class="bp-miss-bar bw-top-miss" onclick="openModelsHighlight('${esc(miss.pkgId || '')}')"><span>⚠ 当前方案「${esc(ap.name || ap.title)}」还需下载：${esc(_bwCleanMissLabel(miss))}</span><span>去模型管家补齐 ➔</span></button>`
          : '';
      }
    }

    // Keep step badges in sync with left rail
    const setNum = (id, key) => {
      const el = document.getElementById(id);
      const idx = steps.findIndex(x => x.key === key);
      if (el && idx >= 0) el.textContent = steps[idx].num;
    };
    if (t === 'video') { setNum('bVidMediaStepNum', 'media'); setNum('bVidPromptStepNum', 'prompt'); }
    if (t === 'swap') { setNum('bSwapMediaStepNum', 'media'); setNum('bSwapPromptStepNum', 'prompt'); }
    if (t === 'image') { setNum('bImgMediaStepNum', 'media'); setNum('bImgPromptStepNum', 'prompt'); }

    // Media step nav (always supports Back to 01 and Next)
    const mNav = document.getElementById(`bWizNav-${t}-media`);
    if (mNav) {
      mNav.innerHTML = `
        <button type="button" class="btn" onclick="pwWizPrev('${t}')">← 上一步</button>
        <button type="button" class="btn btn-blue bw-next-btn" onclick="pwWizNext('${t}')">${t === 'swap' ? '下一步：填写换人说明 ➔' : '下一步：写画面描述 ➔'}</button>`;
    }

    // Optional ref image toggle on text-first prompt step
    const optSlot = document.getElementById(t === 'video' ? 'bVidOptMediaSlot' : (t === 'image' ? 'bImgOptMediaSlot' : ''));
    if (optSlot) {
      if (!needMedia && step === 'prompt') {
        const opened = !!_bwState.optMediaOpen[t];
        const hasRef = _bwHasOptionalMedia(t);
        optSlot.innerHTML = `<button type="button" class="bw-opt-media-btn ${hasRef ? 'has-ref' : ''}" onclick="pwWizToggleOptMedia('${t}')">
          <span>${hasRef ? '✓ 已配参考图（点此展开或更换）' : (opened ? '▾ 收起可选参考图' : '+ 想顺便配一张参考图？（可选，不传就直接文字生成）')}</span>
        </button>`;
      } else {
        optSlot.innerHTML = '';
      }
    }

    // Inline simple pills for final-step prompt screens (swap duration, image aspect)
    if (t === 'swap') {
      const sd = document.getElementById('bSwapInlineDur');
      if (sd) {
        const durs = [['preview_5s', '⚡ 先试 5 秒（推荐）'], ['full', '🎞️ 完整原视频']];
        sd.innerHTML = `<div class="bp-intent-group"><div class="lbl">换人长度</div><div class="bp-intent-row bw-inline-row">${durs.map(([v, l]) => `<button type="button" class="bp-pill-btn ${(state.swap.durMode || 'preview_5s') === v ? 'active' : ''}" onclick="pwBegSetField('swap','dur','${v}')">${l}</button>`).join('')}</div></div>${_bwRenderMpGroup('swap')}${_bwRenderSizePreview('swap')}${_bwRenderPluginToggles('swap', false)}`;
      }
    }
    if (t === 'image') {
      const ia = document.getElementById('bImgInlineAspect');
      if (ia) {
        const aspects = [['9:16', '📱 竖屏 9:16'], ['3:4', '🖼️ 写真 3:4'], ['16:9', '🖥️ 横屏 16:9'], ['1:1', '⬜ 方形 1:1']];
        ia.innerHTML = `<div class="bp-intent-group"><div class="lbl">画面方向</div><div class="bp-intent-row bw-inline-row">${aspects.map(([v, l]) => `<button type="button" class="bp-pill-btn ${(state.image.aspect || '9:16') === v ? 'active' : ''}" onclick="pwBegSetField('image','aspect','${v}')">${l}</button>`).join('')}</div></div>${_bwRenderMpGroup('image')}${_bwRenderSizePreview('image')}${_bwRenderPluginToggles('image', false)}`;
      }
    }

    // Prompt step nav (swap/image finish right here with #bWizFooter)
    const pNav = document.getElementById(`bWizNav-${t}-prompt`);
    if (pNav) {
      pNav.innerHTML = (t === 'swap' || t === 'image')
        ? ''
        : `<button type="button" class="btn" onclick="pwWizPrev('${t}')">← 上一步</button><button type="button" class="btn btn-blue bw-next-btn" onclick="pwWizNext('${t}')">下一步：选画幅和分辨率 ➔</button>`;
    }

    const finNum = steps.find(x => x.key === 'finish')?.num || '03';
    const intent = document.getElementById('bIntentCard-' + t);
    if (intent) intent.innerHTML = _bwRenderIntentCard(t, finNum);
  });

  _bwRenderSimpleUpscaleCards();
  const vidCard = document.getElementById('bVidMediaCard');
  if (vidCard && typeof document !== 'undefined') {
    let notice = document.getElementById('bVidModeNotice');
    if (!notice) {
      notice = document.createElement('div');
      notice.id = 'bVidModeNotice';
      const hd = vidCard.querySelector?.('.step-hd');
      if (hd?.after) hd.after(notice); else vidCard.prepend?.(notice);
    }
    const vsub = state.video?.submode || 'standard';
    if (vsub === 'multiref') {
      notice.innerHTML = `<div class="bw-swap-tip is-info" style="margin-bottom:10px;"><span>👤 <b>多图参考 / 锁脸模式：</b>必须上传至少 1 张人物参考图（底座已自动锁定为 Ref2VA 模型）。</span></div>`;
    } else if (vsub === 'extend') {
      notice.innerHTML = `<div class="bw-swap-tip is-info" style="margin-bottom:10px;"><span>🎞️ <b>视频无缝续拍：</b>上传上一段 MP4 / MOV 视频，系统会无缝接续原片动作和声音继续往下拍。</span></div>`;
    } else if (vsub === 'inpaint' && (state.video?.reframeMode === 'outpaint' || state.video?.reframeMode === 'erase')) {
      notice.innerHTML = `<div class="bw-swap-tip is-info" style="margin-bottom:10px;"><span>${state.video.reframeMode === 'outpaint' ? '↔️ <b>AI 视频扩画幅：</b>上传原视频后选择目标比例并调整位置，可选预览 H3-Image 首帧补全。' : '🧽 <b>涂抹/框选救片：</b>上传原视频后在首帧框选或涂抹穿帮杂物（自动矩形块化防重画人影）。'}</span></div>`;
    } else { notice.innerHTML = ''; }
  }
  const vidPromptCard = document.getElementById('bVidPromptCard');
  if (vidPromptCard && typeof document !== 'undefined') {
    let ctxBar = document.getElementById('bVidPromptContext');
    if (!ctxBar) {
      ctxBar = document.createElement('div');
      ctxBar.id = 'bVidPromptContext';
      const hd = vidPromptCard.querySelector?.('.step-hd');
      if (hd?.after) hd.after(ctxBar); else vidPromptCard.prepend?.(ctxBar);
    }
    const vsub = state.video?.submode || 'standard';
    const vAp = state.video?.activePreset;
    if (vsub === 'fl2va' && (state.video.firstPath || state.video.lastPath)) {
      const thumb = state.video.firstUrl || state.video.lastUrl || '';
      const srcTag = vAp?._attachedSource === 'last_frame'
        ? '尾帧续拍 · 首帧已锁定（FL2VA 模式）'
        : (vAp?._attachedSource === 'image_handoff' ? '图生视频 · 首帧已锁定（FL2VA 模式）' : '首尾帧锚点已就绪（FL2VA 模式）');
      const nameTxt = [state.video.firstName ? `首帧：${state.video.firstName}` : '', state.video.lastName ? `尾帧：${state.video.lastName}` : ''].filter(Boolean).join(' · ');
      ctxBar.innerHTML = `<div class="bw-ctx-bar">${thumb ? `<img class="bw-ctx-thumb" src="${esc(thumb)}" alt="" />` : ''}<div class="bw-ctx-info"><div class="bw-ctx-title">🖼️ ${esc(srcTag)}</div><div class="bw-ctx-sub">${esc(nameTxt || '下一段视频将从该画面无缝接续，点「AI 帮我写」可自动看图续写')}</div></div><div class="bw-ctx-ops"><button type="button" class="btn btn-sm" onclick="pwWizGo('video','media')">补尾帧 / 更换</button><button type="button" class="btn btn-sm" onclick="bwClearAttachedFrame()">清除首帧</button></div></div>`;
    } else if (vsub === 'extend' && state.video.extendPath) {
      const thumb = state.video.extendThumbUrl || '';
      ctxBar.innerHTML = `<div class="bw-ctx-bar">${thumb ? `<img class="bw-ctx-thumb" src="${esc(thumb)}" alt="" />` : ''}<div class="bw-ctx-info"><div class="bw-ctx-title">🎞️ 视频无缝续拍 · 已载入前续视频</div><div class="bw-ctx-sub">${esc(state.video.extendName || '写下接下来要发生的剧情与声音即可')}</div></div><div class="bw-ctx-ops"><button type="button" class="btn btn-sm" onclick="pwWizGo('video','media')">更换视频</button><button type="button" class="btn btn-sm" onclick="bwClearAttachedFrame()">清除</button></div></div>`;
    } else if (vsub === 'multiref' && (state.video.multiItems || []).length > 0) {
      const mItems = state.video.multiItems || [];
      const imgCnt = mItems.filter(x => {
        const t = String(x?.media_type || '').toLowerCase();
        if (t) return t === 'image';
        const p = String(x?.path || x?.name || '').replace(/:(?:prompt|match|max|\d+(?:\.\d+)?mp|w[\d,-]+)$/i, '');
        return !!p && !/\.(mp4|mov|mkv|webm|avi|m4v|mp3|wav|m4a|flac|ogg|aac)$/i.test(p);
      }).length;
      const picHint = imgCnt > 1 ? `&lt;Picture 1&gt; ~ &lt;Picture ${imgCnt}&gt;` : '&lt;Picture 1&gt;';
      ctxBar.innerHTML = `<div class="bw-ctx-bar"><div class="bw-ctx-info"><div class="bw-ctx-title">👤 多图人物锁脸 · 已挂载 ${mItems.length} 项参考素材（Ref2VA）</div><div class="bw-ctx-sub">可在提示词中用 ${picHint} 指代对应角色图</div></div><div class="bw-ctx-ops"><button type="button" class="btn btn-sm" onclick="pwWizGo('video','media')">增删参考图</button></div></div>`;
    } else if (vsub === 'standard' && state.video.singlePath) {
      const thumb = state.video.singleUrl || '';
      ctxBar.innerHTML = `<div class="bw-ctx-bar">${thumb ? `<img class="bw-ctx-thumb" src="${esc(thumb)}" alt="" />` : ''}<div class="bw-ctx-info"><div class="bw-ctx-title">🖼️ 已附带可选参考图</div><div class="bw-ctx-sub">${esc(state.video.singleName || '将参考此图风格与主体生成视频')}</div></div><div class="bw-ctx-ops"><button type="button" class="btn btn-sm" onclick="pwWizToggleOptMedia('video')">展开更换</button><button type="button" class="btn btn-sm" onclick="bwClearAttachedFrame()">清除</button></div></div>`;
    } else {
      ctxBar.innerHTML = '';
    }
  }
  const bv = document.getElementById('beginnerView');
  const curT = store.task || 'video';
  if (bv && bv.dataset) {
    bv.dataset.bwTask = curT;
    const isWiz = ['video', 'swap', 'image'].includes(curT);
    const curSteps = _bwFullPipeline(curT);
    const curStep = isWiz ? (_bwState.step[curT] || 'choose') : 'upscale';
    bv.dataset.bwStep = curStep;
    bv.dataset.bwFinal = (!isWiz || curStep === curSteps[curSteps.length - 1]?.key) ? '1' : '0';
    bv.dataset.bwOptMedia = isWiz && _bwState.optMediaOpen[curT] ? '1' : '0';
    const curAp = isWiz ? state[curT]?.activePreset : null;
    bv.dataset.bwMissing = (curAp && pwCheckPresetMissing(curAp)) ? '1' : '0';
  }
  document.getElementById('bWizBackFinish')?.classList?.toggle('hidden', !['video', 'swap', 'image'].includes(curT));
  const syncNote = document.getElementById('bProSyncNote');
  if (syncNote && ['video', 'swap', 'image'].includes(curT)) syncNote.classList.add('hidden');
  _bwRenderRail(curT);
}

export function pwToggleBegPicker(t) { pwWizBackToChoose(t || store.task); }

export function pwWizGo(t, stepKey) {
  const tk = t || store.task || 'video';
  if (!['video', 'swap', 'image'].includes(tk)) return;
  const targetStep = ((tk === 'swap' || tk === 'image') && stepKey === 'finish') ? 'prompt' : (stepKey || 'choose');
  if (targetStep !== 'choose' && !state[tk]?.activePreset) {
    const autoPick = _bwDefaultPickForTask(tk);
    if (autoPick) pwApplyPresetToBeginner(tk, autoPick.id, { targetStep });
    return;
  }
  _bwState.step[tk] = targetStep;
  if (targetStep !== 'prompt') _bwState.optMediaOpen[tk] = false;
  renderBeginnerPresetDocks();
  if (targetStep === 'finish' || ((tk === 'swap' || tk === 'image') && targetStep === 'prompt')) schedulePreview(true);
}

export function pwWizNext(t) {
  const tk = t || store.task || 'video';
  if (!state[tk]?.activePreset) {
    const autoPick = _bwDefaultPickForTask(tk);
    if (autoPick) pwApplyPresetToBeginner(tk, autoPick.id);
    return;
  }
  const steps = _bwFullPipeline(tk);
  const idx = steps.findIndex(x => x.key === _bwState.step[tk]);
  if (tk === 'video' && _bwState.step.video === 'media') {
    if (state.video.submode === 'multiref' && !(state.video.multiItems || []).some(x => x.media_type === 'image' || !x.media_type)) {
      return toast('多图参考 / 锁脸模式请先上传至少 1 张人物参考图');
    }
    if (state.video.submode === 'extend' && !state.video.extendPath) {
      return toast('请先上传前续视频片段，再进入下一步');
    }
    if (state.video.submode === 'inpaint' && (state.video.reframeMode === 'outpaint' || state.video.reframeMode === 'erase')) {
      if (!state.video.canvasPath) return toast('请先上传原视频底板，再进入下一步');
      if (state.video.reframeMode === 'erase' && !(state.video.reframeRegions || []).some(r => r.shape !== 'eraser')) return toast('请先在画面上涂抹或框选要消除/替换的区域');
    }
  }
  if (idx >= 0 && idx + 1 < steps.length) pwWizGo(tk, steps[idx + 1].key);
}

export function pwWizPrev(t) {
  const tk = t || store.task || 'video';
  const steps = _bwFullPipeline(tk);
  const idx = steps.findIndex(x => x.key === _bwState.step[tk]);
  if (idx > 0) pwWizGo(tk, steps[idx - 1].key);
}

export function pwWizBackToChoose(t) { pwWizGo(t || store.task, 'choose'); }

export function pwWizToggleOptMedia(t) {
  const tk = t || store.task || 'video';
  _bwState.optMediaOpen[tk] = !_bwState.optMediaOpen[tk];
  renderBeginnerPresetDocks();
  bwRenderSwapGuideBanners();
}

export function pwBegSetField(t, field, val) {
  if (t === 'video') {
    const inReframe = state.video.submode === 'inpaint' && (state.video.reframeMode === 'outpaint' || state.video.reframeMode === 'erase');
    if (field === 'aspect') {
      if (inReframe && state.video.reframeMode === 'outpaint') {
        setReframeAspect(val);
        _bwSaveLast(t);
        return;
      }
      syncVidField('aspect', val);
    } else if (field === 'mp') {
      syncVidField('mp', val);
      if (inReframe) renderReframePanel();
    } else if (field === 'seconds') onVidDurPreset('b', String(val));
    else if (field === 'audio') syncVidField('audio', val);
  } else if (t === 'swap') {
    if (field === 'aspect') syncSwapField('aspect', val);
    else if (field === 'mp') syncSwapField('mp', val);
    else if (field === 'dur') syncSwapField('dur', val);
  } else if (t === 'image') {
    if (field === 'aspect') syncImgField('aspect', val);
    else if (field === 'mp') syncImgField('mp', val);
  }
  _bwSaveLast(t);
  renderBeginnerPresetDocks();
  bwRenderSwapGuideBanners();
  schedulePreview(true);
}

export function pwClearBeginnerPreset(t) {
  if (state[t]) state[t].activePreset = null;
  _bwState.step[t] = 'choose';
  _bwState.optMediaOpen[t] = false;
  renderBeginnerPresetDocks();
  schedulePreview(true);
  toast('已返回配置清单');
}

export function bwToggleBegPlugin(t, pluginKey) {
  const ap = state[t]?.activePreset;
  if (!ap || !state[t]) return;
  const base = pwPluginInfo(ap.slots);
  if (!state[t].begPlugins) state[t].begPlugins = { latent: base.latentActive, pixel: base.pixelActive };
  const bp = state[t].begPlugins;
  const nextOn = !bp[pluginKey];
  if (pluginKey === 'latent' && base.latentMounted) {
    bp.latent = nextOn;
    syncLatentUpscale(t, 'latentUpscaler', nextOn ? base.latentModel : 'off');
    toast(nextOn ? `已开启潜空间二采（${base.latentLabel}）` : '已关闭潜空间二采（挂了也可跳过）');
  } else if (pluginKey === 'pixel' && base.pixelMounted) {
    bp.pixel = nextOn;
    syncChainedUpscale(t, 'upscaler', nextOn ? base.pixelModel : 'off');
    toast(nextOn ? `已开启像素超分（${base.pixelLabel}）` : '已关闭像素超分（挂了也可跳过）');
  }
  _bwSaveLast(t);
  renderBeginnerPresetDocks();
  schedulePreview(true);
}

export function bwPickBegVariant(t, variantId) {
  const ap = state[t]?.activePreset;
  if (!ap || !variantId || !state[t]) return;
  const pi = pwPluginInfo(ap.slots);
  const hit = pi.allowVariants.find(v => v.id === variantId);
  if (!hit) return;
  state[t].activePreset = pwApplyVariantToPreset(ap, variantId);
  if (t === 'video' || t === 'swap') {
    applyDualPassReplayParams(t, state[t].activePreset?.params, state[t].activePreset?.slots);
  }
  _bwSaveLast(t);
  renderBeginnerPresetDocks();
  schedulePreview(true);
  toast(`已切换档位：${hit.pill}`);
}

export function pwApplyPresetToBeginner(t, presetId, opts = {}) {
  const { builtins, customs } = _bwGetBeginnerCardsForTask(t);
  let target = customs.find(r => r.id === presetId);
  if (!target) {
    const card = builtins.find(c => c.id === presetId);
    if (card) {
      const compiled = pwCompileSlotsToV2(card.slots);
      target = { id: card.id, name: card.title, icon: card.icon, desc: card.desc, origin: 'builtin', chips: card.chips, ...compiled };
    }
  }
  if (!target) return;
  pwHydrateRecipeToWorkshop(target);
  const compiled = pwCompileSlotsToV2();
  const pi = pwPluginInfo(compiled.slots);
  state[t].activePreset = { ...target, slots: compiled.slots, params: compiled.params, required_models: target.required_models || compiled.required_models };
  state[t].begPlugins = { latent: pi.latentActive, pixel: pi.pixelActive };
  _bwState.optMediaOpen[t] = false;
  const needMedia = _bwPresetNeedsMedia(state[t].activePreset, t);
  const desired = opts.targetStep && ['media', 'prompt', 'finish'].includes(opts.targetStep) ? opts.targetStep : (needMedia ? 'media' : 'prompt');
  _bwState.step[t] = (desired === 'media' && !needMedia) ? 'prompt' : desired;

  if (t === 'video') {
    const sub = compiled.slots.base.submode || 'standard';
    if (['standard', 'fl2va', 'multiref', 'inpaint', 'extend'].includes(sub)) setVidSubmode(sub);
    invokeAction('applyReframePresetParams', compiled.params, compiled.slots);
    applyDualPassReplayParams('video', compiled.params, compiled.slots);
    if (sub === 'extend') syncVidField('aspect', 'auto');
    else if (state.video.aspect === 'auto') syncVidField('aspect', (compiled.slots.base.aspect && compiled.slots.base.aspect !== 'auto') ? compiled.slots.base.aspect : '16:9');
    if (compiled.slots.base.mp) syncVidField('mp', String(compiled.slots.base.mp));
    if (compiled.params.seconds) onVidDurPreset('b', String(compiled.params.seconds));
    syncLatentUpscale('video', 'latentUpscaler', pi.latentActive ? pi.latentModel : 'off');
    syncChainedUpscale('video', 'upscaler', pi.pixelActive ? pi.pixelModel : 'off');
  } else if (t === 'swap' && compiled.params.swap_engine) {
    state.swap.roleInputMode = compiled.slots.base.role_input_mode || 'character';
    setSwapEngine(compiled.params.swap_engine, { preserveCkpt: true, preserveMp: true, silent: true });
    applyDualPassReplayParams('swap', compiled.params, compiled.slots);
    syncSwapField('pins', compiled.slots.base.pins || '');
    if (compiled.slots.base.mp) syncSwapField('mp', String(compiled.slots.base.mp));
    syncSwapField('keyframeUntil', compiled.slots.base.keyframe_until ?? 0.9);
    syncLatentUpscale('swap', 'latentUpscaler', pi.latentActive ? pi.latentModel : 'off');
    syncChainedUpscale('swap', 'upscaler', pi.pixelActive ? pi.pixelModel : 'off');
    invokeAction('renderSwapDrops');
    bwRenderSwapGuideBanners();
  } else if (t === 'image') {
    setImgSubmode(compiled.slots.base.submode === 'inpaint' ? 'inpaint' : 'standard');
    if (compiled.slots.base.mp) syncImgField('mp', String(compiled.slots.base.mp).toLowerCase());
    syncChainedUpscale('image', 'upscaler', pi.pixelActive ? pi.pixelModel : 'off');
  }
  pwSyncHardwareSettings(compiled.slots);
  if (!opts.skipSave) _bwSaveLast(t);
  renderBeginnerPresetDocks();
  if (!opts.silent) schedulePreview(true);
  if (!opts.silent) toast(`已选好方案：${target.name || target.title}`);
}

export function bwOnWorkshopApplied(targetTask) {
  const tk = targetTask || store.task || 'video';
  if (!['video', 'swap', 'image'].includes(tk)) return;
  const ap = state[tk]?.activePreset;
  if (ap) {
    const pi = pwPluginInfo(ap.slots);
    state[tk].begPlugins = { latent: pi.latentActive, pixel: pi.pixelActive };
    const mp = ap?.slots?.base?.mp;
    if (mp) {
      if (tk === 'video') syncVidField('mp', String(mp));
      else if (tk === 'swap') syncSwapField('mp', String(mp));
      else if (tk === 'image') syncImgField('mp', String(mp).toLowerCase());
    }
  }
  _bwState.optMediaOpen[tk] = false;
  _bwState.step[tk] = _bwPresetNeedsMedia(ap, tk) ? 'media' : 'prompt';
  _bwSaveLast(tk);
}

export function bwOnLastFrameMounted(res = {}) {
  const keepAspect = state.video.aspect;
  if (!state.video.activePreset) {
    const lastVid = _bwLoadLastMap().video;
    const pickId = lastVid?.presetId || _bwDefaultPickForTask('video')?.id;
    if (pickId) pwApplyPresetToBeginner('video', pickId, { silent: true, skipSave: true });
    if (keepAspect) syncVidField('aspect', keepAspect);
  }
  const ap = state.video.activePreset;
  if (ap) {
    const origSub = ap._origSubmode || _bwPresetSubmode(ap, 'video');
    state.video.activePreset = {
      ...ap,
      _origSubmode: origSub,
      _attachedSource: res?.source || 'last_frame',
      slots: { ...(ap.slots || {}), base: { ...(ap.slots?.base || {}), submode: 'fl2va', prefer_role: 'fl2va' } },
      params: { ...(ap.params || {}), video_submode: 'fl2va', prefer_role: 'fl2va' },
    };
  }
  setVidSubmode('fl2va');
  _bwState.optMediaOpen.video = false;
  _bwState.step.video = 'prompt';
  renderBeginnerPresetDocks();
}

export function bwOnVideoMediaHandoff(submode = 'standard') {
  const keepAspect = state.video.aspect;
  if (!state.video.activePreset) {
    const lastVid = _bwLoadLastMap().video;
    const pickId = lastVid?.presetId || _bwDefaultPickForTask('video')?.id;
    if (pickId) pwApplyPresetToBeginner('video', pickId, { silent: true, skipSave: true });
    if (keepAspect) syncVidField('aspect', keepAspect);
  }
  _bwState.optMediaOpen.video = submode === 'standard';
  _bwState.step.video = 'prompt';
  renderBeginnerPresetDocks();
}

export function bwOnSwapMediaHandoff() {
  if (!state.swap.activePreset) {
    const lastSwap = _bwLoadLastMap().swap;
    const pickId = lastSwap?.presetId || _bwDefaultPickForTask('swap')?.id;
    if (pickId) pwApplyPresetToBeginner('swap', pickId, { silent: true, skipSave: true });
  }
  _bwState.step.swap = 'media';
  renderBeginnerPresetDocks();
  bwRenderSwapGuideBanners();
}

export function bwClearAttachedFrame() {
  state.video.firstPath = ''; state.video.firstUrl = ''; state.video.firstName = ''; state.video.firstMeta = null;
  state.video.lastPath = ''; state.video.lastUrl = ''; state.video.lastName = ''; state.video.lastMeta = null;
  state.video.singlePath = ''; state.video.singleUrl = ''; state.video.singleName = ''; state.video.singleMeta = null;
  if (state.video.submode === 'extend') {
    state.video.extendPath = ''; state.video.extendUrl = ''; state.video.extendThumbUrl = ''; state.video.extendName = ''; state.video.extendMeta = null;
  }
  const ap = state.video.activePreset;
  if (ap?._origSubmode) {
    const orig = ap._origSubmode;
    const clean = { ...ap };
    delete clean._origSubmode;
    delete clean._attachedSource;
    clean.slots = { ...(ap.slots || {}), base: { ...(ap.slots?.base || {}), submode: orig, prefer_role: orig === 'multiref' ? 'ref2va' : (orig === 'fl2va' ? 'fl2va' : 'auto_submode') } };
    clean.params = { ...(ap.params || {}), video_submode: orig, prefer_role: orig === 'multiref' ? 'ref2va' : (orig === 'fl2va' ? 'fl2va' : 'auto_submode') };
    state.video.activePreset = clean;
    setVidSubmode(orig);
  }
  _bwState.optMediaOpen.video = false;
  renderVidDrops();
  renderBeginnerPresetDocks();
  schedulePreview(true);
  toast('已清除附带素材');
}

export function pwOnBegDockDragOver(ev) { ev.preventDefault(); ev.currentTarget?.classList?.add('is-dragover'); }
export function pwOnBegDockDragLeave(ev) { ev.currentTarget?.classList?.remove('is-dragover'); }
export function pwOnBegDockDrop(ev, t) {
  ev.preventDefault(); ev.currentTarget?.classList?.remove('is-dragover');
  const f = ev.dataTransfer?.files?.[0];
  if (f) { pwSetImportTargetTask(t); pwReadAndImportFile(f, { applyToBeginner: true }); }
}

export function bwScrollToGallery() {
  document.getElementById('begStageHost')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
}

/* ================= ENLARGED RESULT LIGHTBOX FOR BEGINNER GALLERY ================= */

function _bwEnsureLightboxHost() {
  const host = document.getElementById('bwLightboxHost');
  if (!host || host.dataset?.mounted === '1') return host;
  if (host.dataset) host.dataset.mounted = '1';
  host.innerHTML = `<div class="bw-lb-mask hidden" id="bwResultLightbox" role="dialog" aria-modal="true" onclick="bwCloseResultLightbox()">
    <div class="bw-lb-box" onclick="event.stopPropagation()">
      <div class="bw-lb-head">
        <div class="bw-lb-title-col">
          <strong class="bw-lb-title" id="bwLbTitle">成片放大预览</strong>
          <span class="sub mono" id="bwLbMeta"></span>
        </div>
        <div class="bw-lb-head-ops">
          <div class="seg hidden" id="bwLbSwapSeg" style="padding:2px;">
            <button type="button" class="seg-item active" id="bwLbBtnSingle" style="padding:3px 9px;font-size:12px;" onclick="bwToggleLbSwapCompare(false)">单看成片</button>
            <button type="button" class="seg-item" id="bwLbBtnPair" style="padding:3px 9px;font-size:12px;" onclick="bwToggleLbSwapCompare(true)">原片并排对比</button>
          </div>
          <button type="button" class="btn btn-sm" onclick="bwCloseResultLightbox()">关闭</button>
        </div>
      </div>
      <div class="bw-lb-media" id="bwLbMedia"></div>
      <div class="bw-lb-actions" id="bwLbActions"></div>
      <details class="bw-lb-prompt hidden" id="bwLbPromptFold">
        <summary><span>查看提示词与生成参数</span><button type="button" class="btn btn-sm" onclick="event.preventDefault();event.stopPropagation();bwCopyLbPrompt()">复制</button></summary>
        <pre class="bw-lb-prompt-txt mono" id="bwLbPromptTxt" data-i18n-skip></pre>
      </details>
    </div>
  </div>`;
  return host;
}

function _bwRenderLightboxBody() {
  const it = _bwState.lbItem;
  if (!it) return;
  const mediaEl = document.getElementById('bwLbMedia');
  const actEl = document.getElementById('bwLbActions');
  const titleEl = document.getElementById('bwLbTitle');
  const metaEl = document.getElementById('bwLbMeta');
  const swapSeg = document.getElementById('bwLbSwapSeg');
  const pFold = document.getElementById('bwLbPromptFold');
  const pTxt = document.getElementById('bwLbPromptTxt');
  if (!mediaEl || !actEl) return;

  const isImg = /\.(png|jpe?g|webp)$/i.test(it.name || it.url || '') || it.kind === 'image';
  const canSwapCmp = it.kind === 'swap' && !!it.orig_url && !isImg;
  const showCmp = canSwapCmp && _bwState.lbSwapCompare;

  if (titleEl) titleEl.textContent = it.rel || it.name || '成片放大预览';
  const seedTag = (it.meta?.seed != null && Number(it.meta.seed) >= 0) ? `seed=${it.meta.seed}` : '';
  const durTag = it.meta?.seconds ? `${it.meta.seconds}s` : (it.meta?.duration ? `${it.meta.duration}s` : '');
  if (metaEl) metaEl.textContent = [it.meta?.size || '', durTag, seedTag, it.elapsed_text || '', it.size_mb ? `${it.size_mb}MB` : ''].filter(Boolean).join(' · ');

  swapSeg?.classList?.toggle('hidden', !canSwapCmp);
  document.getElementById('bwLbBtnSingle')?.classList?.toggle('active', !showCmp);
  document.getElementById('bwLbBtnPair')?.classList?.toggle('active', showCmp);

  if (showCmp) {
    mediaEl.innerHTML = `<div class="bw-lb-compare">
      <div class="compare-pane"><span class="cap-pill">原动作片段</span><video id="bwLbOrigVideo" src="${esc(it.orig_url)}" controls loop playsinline></video></div>
      <div class="compare-pane"><span class="cap-pill" style="background:rgba(37,99,235,0.85);">替换成片</span><video id="bwLbVideo" src="${esc(it.url)}" controls loop playsinline></video></div>
    </div>`;
  } else if (isImg) {
    mediaEl.innerHTML = `<img id="bwLbImg" src="${esc(it.url)}" alt="${esc(it.name || '')}" />`;
  } else {
    mediaEl.innerHTML = `<video id="bwLbVideo" src="${esc(it.url)}" controls playsinline></video>`;
  }

  actEl.innerHTML = `
    <div style="display:flex;gap:7px;flex-wrap:wrap;align-items:center;">
      ${showCmp ? `<button type="button" class="btn btn-sm" onclick="bwSyncLbSwapPlay(true)">同步播放</button><button type="button" class="btn btn-sm" onclick="bwSyncLbSwapPlay(false)">同步暂停</button>` : ''}
      <button type="button" class="btn btn-sm" onclick="bwToggleLbStar()">${it.starred ? '★ 已收藏' : '☆ 收藏'}</button>
      ${it.meta?.params ? `<button type="button" class="btn btn-sm" onclick="bwReuseLbMeta()">复用参数</button>` : ''}
      ${(it.kind === 'video' || it.kind === 'swap') ? `<button type="button" class="btn btn-sm" onclick="bwExtractLbLastFrame()">尾帧 → 续拍</button>` : ''}
      ${(it.kind === 'video' || it.kind === 'swap') && it.path ? `<button type="button" class="btn btn-sm" onclick="bwExtendLbVideo()">整段 → 无缝续拍</button>` : ''}
      ${it.kind === 'image' && it.path ? `<button type="button" class="btn btn-sm" onclick="bwHandoffLbImage('video')">以此图生视频</button><button type="button" class="btn btn-sm" onclick="bwHandoffLbImage('swap')">去视频换人</button>` : ''}
      <button type="button" class="btn btn-sm" onclick="bwHandoffLbUpscale()">2× 超分</button>
    </div>
    <button type="button" class="btn btn-sm btn-blue" data-kind="${esc(it.kind || '')}" data-rel="${esc(it.rel || '')}" data-url="${esc(it.url || '')}" data-name="${esc(it.name || '')}" onclick="saveAsMediaItem({kind:this.dataset.kind,rel:this.dataset.rel,url:this.dataset.url,name:this.dataset.name})">另存为</button>`;

  const promptStr = String(it.meta?.prompt || it.meta?.params?.prompt || '').trim();
  if (pFold && pTxt) {
    pFold.classList?.toggle('hidden', !promptStr);
    pTxt.textContent = promptStr;
  }
}

export function bwOpenResultLightbox(item) {
  if (!item || !item.url) return;
  _bwEnsureLightboxHost();
  _bwState.lbItem = item;
  _bwState.lbSwapCompare = false;
  _bwRenderLightboxBody();
  document.getElementById('bwResultLightbox')?.classList?.remove('hidden');
}

export function bwCloseResultLightbox() {
  const mask = document.getElementById('bwResultLightbox');
  if (mask) {
    ['bwLbVideo', 'bwLbOrigVideo'].forEach(id => releaseVideoEl(document.getElementById(id)));
    mask.classList?.add('hidden');
  }
  _bwState.lbItem = null;
}

export function bwToggleLbSwapCompare(showPair) {
  ['bwLbVideo', 'bwLbOrigVideo'].forEach(id => releaseVideoEl(document.getElementById(id)));
  _bwState.lbSwapCompare = !!showPair;
  _bwRenderLightboxBody();
}

export function bwSyncLbSwapPlay(play) {
  const a = document.getElementById('bwLbOrigVideo');
  const b = document.getElementById('bwLbVideo');
  if (!a || !b) return;
  try { b.currentTime = a.currentTime; } catch {}
  if (play) { a.play?.().catch?.(() => {}); b.play?.().catch?.(() => {}); }
  else { a.pause?.(); b.pause?.(); }
}

export function bwCopyLbPrompt() {
  const txt = document.getElementById('bwLbPromptTxt')?.textContent || '';
  if (!txt) return;
  try { globalThis.navigator?.clipboard?.writeText?.(txt); toast('已复制提示词'); } catch { toast('请手动选中复制'); }
}

export async function bwToggleLbStar() {
  const it = _bwState.lbItem;
  if (!it) return;
  await toggleGalleryStar(it.kind, it.rel || it.name, it.name);
  it.starred = !it.starred;
  _bwRenderLightboxBody();
}

export function bwReuseLbMeta() {
  const it = _bwState.lbItem;
  if (!it?.meta?.params) return;
  const kind = it.kind;
  const rawParams = it.meta.params;
  bwCloseResultLightbox();
  if (['video', 'swap', 'image'].includes(kind)) {
    setTask(kind);
    if (!state[kind]?.activePreset) {
      const pick = _bwDefaultPickForTask(kind);
      if (pick) pwApplyPresetToBeginner(kind, pick.id, { silent: true, skipSave: true });
    }
  }
  applyMetaParamsToWorkspace(kind, rawParams);
  if (['video', 'swap', 'image'].includes(kind)) {
    _bwState.step[kind] = 'prompt';
    renderBeginnerPresetDocks();
    bwRenderSwapGuideBanners();
  }
  schedulePreview(true);
  toast('已复用该作品的提示词与生成参数');
}

export function bwHandoffLbImage(dest) {
  const it = _bwState.lbItem;
  if (!it || it.kind !== 'image' || !it.path) return;
  bwCloseResultLightbox();
  if (dest === 'swap') {
    state.swap.rolePath = it.path;
    state.swap.roleUrl = it.url || '';
    state.swap.roleName = it.name || it.rel || '';
    invokeAction('renderSwapDrops');
    setTask('swap');
    bwOnSwapMediaHandoff();
    schedulePreview(true);
    toast('已设为换人角色照，请上传原动作视频');
    return;
  }
  const frameMeta = (it.width && it.height)
    ? { probed: true, width: it.width, height: it.height, suggested_aspect: it.aspect || _classifyRatioJs(it.width, it.height) }
    : null;
  state.video.firstPath = it.path;
  state.video.firstUrl = it.url || '';
  state.video.firstName = it.name || it.rel || '';
  state.video.firstMeta = frameMeta;
  state.video.lastPath = ''; state.video.lastUrl = ''; state.video.lastName = ''; state.video.lastMeta = null;
  state.video.singlePath = ''; state.video.singleUrl = ''; state.video.singleName = ''; state.video.singleMeta = null;
  setVidSubmode('fl2va');
  setTask('video');
  renderVidDrops();
  applySuggestedMediaAspect('video', frameMeta, it.url);
  bwOnLastFrameMounted({ path: it.path, url: it.url, name: it.name, width: it.width, height: it.height, source: 'image_handoff' });
  schedulePreview(true);
  toast('已将此图锁定为视频首帧（FL2VA 模式）');
}

export async function bwExtractLbLastFrame() {
  const it = _bwState.lbItem;
  if (!it) return;
  bwCloseResultLightbox();
  await extractLastFrameToVideo(it.kind, it.rel || it.name);
}

export function bwExtendLbVideo() {
  const it = _bwState.lbItem;
  if (!it?.path) return toast('未找到该视频文件路径');
  bwCloseResultLightbox();
  setTask('video');
  pwApplyPresetToBeginner('video', 'scene_extend', { targetStep: 'prompt', skipSave: true });
  state.video.extendPath = it.path;
  state.video.extendUrl = it.url || '';
  state.video.extendThumbUrl = it.thumb_url || '';
  state.video.extendName = it.name || it.rel || '';
  state.video.extendMeta = it.meta ? { width: it.width || 0, height: it.height || 0, duration: it.meta.seconds || it.meta.duration || 0 } : null;
  renderVidDrops();
  renderBeginnerPresetDocks();
  schedulePreview(true);
  toast('已载入整段视频到续拍，直接写下一段剧情即可');
}

export function bwHandoffLbUpscale() {
  const it = _bwState.lbItem;
  if (!it) return;
  bwCloseResultLightbox();
  globalThis.activeStageItem = it;
  invokeAction('handoffActiveToUpscale');
}

export function bwSetCatFilter(t, catId) {
  if (!_bwState.catFilter) return;
  _bwState.catFilter[t] = catId || 'all';
  renderBeginnerPresetDocks();
  bwRenderSwapGuideBanners();
}

export function bwOnPresetDeleted(t) {
  if (t && ['video', 'swap', 'image'].includes(t) && !state[t]?.activePreset) {
    _bwState.step[t] = 'choose';
    _bwState.optMediaOpen[t] = false;
  }
}

export function bwEnableViggleBlendMode() {
  state.swap.roleInputMode = 'blended_frame';
  setSwapEngine('viggle_swap', { preserveCkpt: true, preserveMp: true, silent: true });
  syncSwapField('pins', '0');
  syncSwapField('keyframeUntil', 0.9);
  invokeAction('renderSwapDrops');
  bwRenderSwapGuideBanners();
  schedulePreview(true);
  toast('已切换为 Viggle 首帧融图模式，并自动锁定第 0 帧');
}

export function bwRenderSwapGuideBanners() {
  const hosts = ['bSwapGuideBanner', 'pSwapGuideBanner'].map(id => document.getElementById(id)).filter(Boolean);
  if (!hosts.length) return;
  const eng = state.swap.engine || 'ref2va';
  if (eng === 'viggle_edit') {
    hosts.forEach(h => { h.innerHTML = ''; });
    return;
  }
  const isBlend = eng === 'viggle_swap' && state.swap.roleInputMode === 'blended_frame';
  const rows = [];
  if (isBlend) {
    rows.push(`<div class="bw-swap-tip is-info"><span>💡 <b>首帧融图模式已开启：</b>请先做一张把新角色融进原视频第一帧的融图再上传，系统已自动锁定第 0 帧，换脸和光影最稳。</span></div>`);
  } else if (eng === 'viggle_swap') {
    rows.push(`<div class="bw-swap-tip is-info"><span>💡 <b>Viggle 使用建议：</b>最好先准备一张把新角色融进原视频首帧的「首帧融图」再上传，换脸与光影衔接会明显更稳。</span><button type="button" class="btn btn-sm btn-blue" onclick="bwEnableViggleBlendMode()">切换为融图模式</button></div>`);
  }
  const vp = state.swap.vidPath || '';
  const ci = state.swap.lastCutInfo;
  if (!vp) {
    rows.push(`<div class="bw-swap-tip is-info"><span>✂️ <b>镜头提醒：</b>如果原视频有明显切镜或转场，建议先按切点分割成单镜头再分别换人，避免串脸闪烁。</span></div>`);
  } else if (_bwState.cutDetecting === vp) {
    rows.push(`<div class="bw-swap-tip is-info"><span>正在自动检测原视频有没有明显切镜...</span></div>`);
  } else if (ci && ci.path === vp) {
    const cuts = Array.isArray(ci.cuts) ? ci.cuts : [];
    const segs = Array.isArray(ci.segments) ? ci.segments : [];
    if (cuts.length) {
      const segTxt = segs.slice(0, 6).map((sg, i) => `<span class="bw-cut-chip mono">第 ${i + 1} 段 ${Number(sg.start ?? sg[0] ?? 0).toFixed(1)}–${Number(sg.end ?? sg[1] ?? 0).toFixed(1)}s</span>`).join('');
      rows.push(`<div class="bw-swap-tip is-warn"><div class="bw-swap-tip-col"><span>✂️ <b>检测到 ${cuts.length} 处明显切镜</b>（${esc(cuts.map(c => c + 's').join('、'))}），建议先按这些时间点分割成单段再分别换人，防止切镜后串脸或闪烁。</span>${segTxt ? `<div class="bw-cut-segs">${segTxt}</div>` : ''}</div><button type="button" class="btn btn-sm" onclick="detectSwapGuideCuts()">重新检测</button></div>`);
    } else {
      rows.push(`<div class="bw-swap-tip is-ok"><span>✓ 未检测到明显切镜，单镜头连续视频可直接整段换人。</span><button type="button" class="btn btn-sm" onclick="detectSwapGuideCuts()">重新检测</button></div>`);
    }
  } else {
    rows.push(`<div class="bw-swap-tip is-info"><span>✂️ 如果原视频有明显切镜，建议先分割成单段再换人。</span><button type="button" class="btn btn-sm" onclick="detectSwapGuideCuts()">检测切镜</button></div>`);
  }
  const html = `<div class="bw-swap-banners">${rows.join('')}</div>`;
  hosts.forEach(h => { h.innerHTML = html; });
}

export async function bwOnSwapVideoUploaded() {
  const vp = state.swap.vidPath || '';
  if (!vp || (state.swap.engine || 'ref2va') === 'viggle_edit') { bwRenderSwapGuideBanners(); return; }
  _bwState.cutDetecting = vp;
  bwRenderSwapGuideBanners();
  try {
    const res = await callApiJson('/api/video/detect-cuts', { method: 'POST', body: JSON.stringify({ video_path: vp }) });
    if (state.swap.vidPath !== vp) return;
    state.swap.lastCutInfo = { path: vp, cuts: Array.isArray(res.cuts) ? res.cuts : [], segments: Array.isArray(res.segments) ? res.segments : [], duration: res.duration || 0 };
  } catch {
    if (state.swap.vidPath !== vp) return;
  } finally {
    if (_bwState.cutDetecting === vp) _bwState.cutDetecting = '';
    bwRenderSwapGuideBanners();
  }
}

export async function bwWatchSwapPrompt(btn) {
  if ((state.swap.engine || 'ref2va') === 'viggle_edit') return toast('请直接输入要修改的内容');
  if (!state.swap.rolePath) return toast('请先上传角色照片或首帧融图');
  if (!state.swap.vidPath) return toast('请先上传原动作视频');
  const orig = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '写词中...'; }
  try {
    const res = await callApiJson('/api/swap/watch-prompt', {
      method: 'POST',
      body: JSON.stringify({
        role_image: state.swap.rolePath, guide_video: state.swap.vidPath,
        extra_images: (state.swap.extraRefs || []).map(x => x.path),
        extra_ref_roles: resolveSwapExtraRoles(), swap_scene_note: String(state.swap.sceneNote || ''),
        prompt_style: 'h3_6section', swap_engine: state.swap.engine || 'ref2va',
        keep_bg: true, keep_audio: true, blur_mode: state.swap.blurMode || 'none',
        seconds: state.swap.durMode === 'preview_5s' ? 5.0 : Number(state.swap.vidMeta?.duration || 0),
        notes: state.swap.target || '',
      }),
    });
    const meta = res.meta || {};
    if (meta.char_type) setSwapCharType(meta.char_type);
    if (typeof meta.is_turnaround === 'boolean') syncSwapField('turn', meta.is_turnaround);
    if (meta.target_desc) syncSwapField('target', meta.target_desc);
    syncSwapField('customPrompt', res.prompt || '');
    captureDraftPrompt('swap', res.prompt || '');
    toast('AI 已填好换人提示词，可直接微调或开始换人');
  } catch (err) { toast(err?.message || '写词失败'); }
  finally { if (btn) { btn.disabled = false; btn.textContent = orig; } }
}

export function bwPickUpscalePreset(key) {
  if (key === 'fast4') { syncUpscaleField('upscaler', 'relayvsr-x4'); syncUpscaleField('scale', 4); }
  else if (key === 'quality2') { syncUpscaleField('upscaler', 'seedvr2-3b'); syncUpscaleField('scale', 2); }
  else { syncUpscaleField('upscaler', 'relayvsr'); syncUpscaleField('scale', 2); }
  syncUpscaleField('quant', 'int8');
  _bwRenderSimpleUpscaleCards();
}

function _bwRestoreSavedTask(t, saved) {
  if (!saved?.presetId || !['video', 'swap', 'image'].includes(t)) return false;
  const { builtins, customs } = _bwGetBeginnerCardsForTask(t);
  if (!customs.some(r => r.id === saved.presetId) && !builtins.some(c => c.id === saved.presetId)) return false;
  pwApplyPresetToBeginner(t, saved.presetId, { silent: true, skipSave: true });
  const ap = state[t]?.activePreset;
  if (!ap) return false;
  const pi = pwPluginInfo(ap.slots);
  if (saved.variantId && saved.variantId !== ap.slots?.sampling?.preset && pi.allowVariants.some(v => v.id === saved.variantId)) {
    state[t].activePreset = pwApplyVariantToPreset(ap, saved.variantId);
    if (t === 'video' || t === 'swap') {
      applyDualPassReplayParams(t, state[t].activePreset?.params, state[t].activePreset?.slots);
    }
  }
  const curPi = pwPluginInfo(state[t].activePreset?.slots);
  if (saved.begPlugins && state[t].begPlugins) {
    if (curPi.latentMounted && typeof saved.begPlugins.latent === 'boolean') {
      state[t].begPlugins.latent = saved.begPlugins.latent;
      syncLatentUpscale(t, 'latentUpscaler', saved.begPlugins.latent ? curPi.latentModel : 'off');
    }
    if (curPi.pixelMounted && typeof saved.begPlugins.pixel === 'boolean') {
      state[t].begPlugins.pixel = saved.begPlugins.pixel;
      syncChainedUpscale(t, 'upscaler', saved.begPlugins.pixel ? curPi.pixelModel : 'off');
    }
  }
  if (t === 'video') {
    if (saved.aspect) syncVidField('aspect', saved.aspect);
    if (saved.mp) syncVidField('mp', String(saved.mp));
    if (saved.seconds) onVidDurPreset('b', String(saved.seconds));
  } else if (t === 'swap') {
    if (saved.aspect) syncSwapField('aspect', saved.aspect);
    if (saved.mp) syncSwapField('mp', String(saved.mp));
    if (saved.durMode) syncSwapField('dur', saved.durMode);
  } else if (t === 'image') {
    if (saved.aspect) syncImgField('aspect', saved.aspect);
    if (saved.mp) syncImgField('mp', String(saved.mp).toLowerCase());
  }
  _bwState.step[t] = _bwPresetNeedsMedia(state[t].activePreset, t) ? 'media' : 'prompt';
  return true;
}

export function initBeginnerWizard() {
  _bwEnsureLightboxHost();
  if (!_bwState.escBound && typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    _bwState.escBound = true;
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && _bwState.lbItem) bwCloseResultLightbox();
    });
  }
  const lastMap = _bwLoadLastMap();
  const defId = pwGetDefaultRecipeId();
  const defRec = defId ? _bwGetRecipes().find(r => r.id === defId) : null;
  const curT = ['video', 'swap', 'image'].includes(store.task) ? store.task : 'video';
  const order = [...['video', 'swap', 'image'].filter(x => x !== curT), curT];
  order.forEach(t => {
    if (_bwRestoreSavedTask(t, lastMap[t])) return;
    if (defRec && (defRec.target_task || 'video') === t) {
      pwApplyPresetToBeginner(t, defRec.id, { silent: true, skipSave: true });
      applyRecipe(defRec.id, { preserveCanvas: true });
    }
  });
  renderBeginnerPresetDocks();
  bwRenderSwapGuideBanners();
}

registerActions({
  initBeginnerWizard,
  renderBeginnerPresetDocks,
  pwToggleBegPicker,
  pwWizGo,
  pwWizNext,
  pwWizPrev,
  pwWizBackToChoose,
  pwWizToggleOptMedia,
  pwBegSetField,
  pwClearBeginnerPreset,
  pwApplyPresetToBeginner,
  bwToggleBegPlugin,
  bwPickBegVariant,
  bwOnWorkshopApplied,
  bwOnLastFrameMounted,
  bwOnVideoMediaHandoff,
  bwOnSwapMediaHandoff,
  bwClearAttachedFrame,
  bwSetCatFilter,
  bwOnPresetDeleted,
  bwEnableViggleBlendMode,
  bwRenderSwapGuideBanners,
  bwOnSwapVideoUploaded,
  bwWatchSwapPrompt,
  bwPickUpscalePreset,
  pwOnBegDockDragOver,
  pwOnBegDockDragLeave,
  pwOnBegDockDrop,
  bwScrollToGallery,
  bwOpenResultLightbox,
  bwCloseResultLightbox,
  bwToggleLbSwapCompare,
  bwSyncLbSwapPlay,
  bwCopyLbPrompt,
  bwToggleLbStar,
  bwReuseLbMeta,
  bwHandoffLbImage,
  bwExtractLbLastFrame,
  bwExtendLbVideo,
  bwHandoffLbUpscale,
});
