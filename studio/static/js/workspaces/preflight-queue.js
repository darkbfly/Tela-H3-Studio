/* ============================================================================
 * Tela Studio Status Bootstrap, Recipes/ComfyUI Importer, Task Registry,
 * Payload Builders, Live Preflight & Batch Queue / Persisted History Drawer
 * ========================================================================== */

import {
  state, DEFAULT_STEP, SchemaMigrator, saveWorkspacePrefs,
} from '../core/store-schema.js';
import {
  esc, numOr, toast, registerActions, invokeAction, _parseSizePairJs, getActiveCanvasSize,
} from '../core/binding-actions.js';
import {
  callApiJson, fetchWithAbort, showRunningTask, callStartTaskWatch,
  renderAutoShutdownUi, applyAutoShutdownSnapshot,
} from '../core/api-stream.js';
import {
  openModal, closeModal, renderMcpSettings, syncUpdateMetaFromStatus,
} from '../modals/system-modals.js';
import {
  _refreshRefineStepsHint, _serializeDials, _serializeExtraLoras, clearControlMedia,
  expandStep, inferVideoTargetRoleJs, populateModelSelectors, refreshCompatibilitySelects,
  refreshOom, renderDialList, renderExtraLoras, renderTopHardware, setMode, setTask,
  syncChainedUpscale, syncControlField, syncLatentUpscale, syncSparkReblockReuse,
  updateAutoRecipeLabel, updateImgEngineBadge, updateStepSummaries,
} from '../components/shared-panels.js';
import {
  _formatRefWithModifiers, _normalizeRefmodItems, loadPromptBank,
} from '../components/media-prompt.js';
import {
  syncImgField, syncInpaintField, syncUpscaleField,
} from './image-upscale.js';
import {
  _findSameFamilyLoraForRole, _shotBaseName, aiVideoPrompt, applyFieldHighlights, clearVidDub, clearVidExtend, drawSig,
  enforceManualFoolproofing, onVidDurPreset, resolveSwapExtraRoles, setSwapEngine, setVidSubmode, syncBeginnerRecipeSelect,
  syncExtendField, syncSwapField, syncVidField, toggleExpertOverride, updateBeginnerSyncBanner,
} from './video-swap.js';
import { applyQueueSnapshot } from './task-drawer.js';
import { augmentVideoReframePayload, validateVideoReframe } from './video-reframe.js';

function _pqGetI18n() {
  return typeof I18n !== 'undefined' ? I18n : globalThis.I18n;
}

function _pqSetVal(id, v) {
  const el = document.getElementById(id);
  if (el && v != null) el.value = v;
}

/* ================= BOOT & STATUS SYNC ================= */

export async function loadStatus() {
  try {
    appStatus = await callApiJson('/api/status');
    document.getElementById('verTag').textContent = 'v' + (appStatus.version || '0.5.9');
    const wasBooted = !!window._booted;
    const savedUiMode = appStatus.config?.user_ui_mode;
    if (savedUiMode && !wasBooted) mode = savedUiMode === 'pro' ? 'pro' : 'beginner';
    if (!wasBooted) {
      mgrPrec = appStatus.env?.doctor?.recommended_precision || 'int4';
      window._booted = true;
    }
    renderTopHardware();
    populateModelSelectors();
    setSwapEngine(state.swap.engine || 'ref2va', { preserveMp: true, preserveCkpt: true, silent: true });
    if (!wasBooted) {
      if (appStatus.config?.expert_override_default) toggleExpertOverride(true, { skipSave: true });
      setMode(mode, false);
      setTask(task);
    } else {
      refreshCompatibilitySelects();
      updateStepSummaries();
      refreshOom();
    }
    if (appStatus.queue) {
      applyQueueSnapshot(appStatus.queue);
      if (appStatus.queue.completion_seq != null) lastSeenCompletionSeq = Number(appStatus.queue.completion_seq) || 0;
    }
    if (appStatus.auto_shutdown) {
      applyAutoShutdownSnapshot(appStatus.auto_shutdown);
    } else {
      renderAutoShutdownUi();
    }
    if (appStatus.mcp) {
      mcpStatus = appStatus.mcp;
      if (document.getElementById('settingsModal')?.classList.contains('open')) renderMcpSettings();
    }
    const hasRunningQueue = !!(appStatus.task?.running || appStatus.queue?.active || (!appStatus.queue?.paused && (appStatus.queue?.pending_count || 0) > 0));
    if (hasRunningQueue) {
      showRunningTask(appStatus.task?.running ? appStatus.task : (appStatus.queue?.active || appStatus.task));
      if (!sseSource) callStartTaskWatch(true);
    }
    if (!appStatus.config?.models_dir && !window._askedModels) {
      window._askedModels = true;
      openModal('modelsModal');
    }
    syncUpdateMetaFromStatus();
    globalThis.syncOfficialAndIntegrityUi?.(appStatus);
    schedulePreview(true);
  } catch (e) {
    const dot = document.getElementById('topDot');
    if (dot) dot.className = 'dot err';
    const gpuTxt = document.getElementById('topGpuTxt');
    if (gpuTxt) gpuTxt.textContent = '后端连接异常，请重启中台';
    toast('加载后端状态失败：' + e.message);
  }
}

export async function loadRecipes() {
  try {
    const data = await callApiJson('/api/recipes');
    recipes = data.recipes || [];
    renderRecipePills();
    invokeAction('renderBeginnerPresetDocks');
  } catch {}
}

/* ================= RECIPES & COMFYUI EXTRACTOR ================= */

export function showRecipeHover(id) {
  const tip = document.getElementById('recipeHoverTip');
  if (!tip) return;
  const i18n = _pqGetI18n();
  if (!id) {
    const active = recipes.find(x => x.id === activeRecipeId);
    if (active) {
      tip.innerHTML = `<strong>当前流派 · ${esc(active.builtin ? active.name : i18n.protect(active.name))}：</strong>${esc(active.desc || '')}`;
    } else if (state.video.proCustomized) {
      tip.innerHTML = `<strong>手动调参模式：</strong>当前未使用预设流派，防呆引擎正在实时拦截采样器 / LoRA / CFG / 分窗等参数冲突。`;
    } else {
      tip.innerHTML = `<strong>自动省心模式：</strong>按当前硬件与子模式自动匹配最佳底座与 LoRA；鼠标悬停上方 6 张卡片可查看各流派详情。`;
    }
    return;
  }
  if (id === '__auto__') {
    tip.innerHTML = `<strong>自动 / 重置默认：</strong>清空所有手动残留（Sigmas / Warmup / DWD / Shift），回到省心自动匹配与显存防爆状态。`;
    return;
  }
  const r = recipes.find(x => x.id === id);
  if (r) {
    tip.innerHTML = `<strong>${esc(r.builtin ? r.name : i18n.protect(r.name))}：</strong>${esc(r.desc || '')}`;
  }
}

export function renderRecipePills() {
  const row = document.getElementById('recipePillRow');
  const builtins = recipes.filter(r => r.builtin);
  const customs = recipes.filter(r => !r.builtin && (r.target_task || 'video') === 'video');
  if (row) {
    row.innerHTML = builtins.map(r => {
      const title = r.short_name || r.name;
      const sub = r.short_sub || r.badge || '';
      const isAct = activeRecipeId === r.id;
      return `<button class="rcard ${isAct ? 'active' : ''}" title="${esc((r.name || '') + '：' + (r.desc || ''))}"
        onmouseenter="showRecipeHover('${esc(r.id)}')" onfocus="showRecipeHover('${esc(r.id)}')" onmouseleave="showRecipeHover('')"
        onclick="applyRecipe('${esc(r.id)}', { preserveCanvas: true })">
        <div class="rcard-top"><span class="rcard-t">${esc(title)}</span>${r.badge ? `<span class="rcard-tag">${esc(r.badge)}</span>` : ''}</div>
        <div class="rcard-s">${esc(sub)}</div>
      </button>`;
    }).join('');
  }
  const rstBtn = document.getElementById('btnResetRecipeAuto');
  if (rstBtn) {
    rstBtn.classList.toggle('btn-blue', !activeRecipeId);
    rstBtn.textContent = !activeRecipeId && state.video.proCustomized ? '手动调参 · 重置自动' : '恢复自动默认';
  }
  const custWrap = document.getElementById('customRecipeWrap');
  const custSel = document.getElementById('customRecipeSel');
  if (custWrap && custSel) {
    custWrap.classList.toggle('hidden', customs.length === 0);
    custSel.innerHTML = `<option value="">选择已保存的自定义 / ComfyUI 配方 (${customs.length})...</option>` +
      customs.map(r => `<option value="${esc(r.id)}" data-i18n-skip>${esc(r.name)}</option>`).join('');
    if (customs.some(r => r.id === activeRecipeId)) custSel.value = activeRecipeId;
  }
  showRecipeHover('');
  syncBeginnerRecipeSelect();
  invokeAction('pwSyncProPresetBars');
}

export function deleteSelectedCustomRecipe() {
  const id = document.getElementById('customRecipeSel')?.value;
  if (!id) return toast('请先在下拉菜单选择要删除的自定义配方');
  deleteRecipe(id);
}

function _pqBasename(v) {
  return String(v || '').trim().replace(/\\/g, '/').split('/').pop().toLowerCase();
}

function _pqMatchLoraFile(loras, rawVal) {
  const raw = String(rawVal || '').trim();
  if (!raw || raw === 'none' || raw === 'auto' || raw.startsWith('auto_')) return raw;
  const rawLow = raw.toLowerCase();
  const base = _pqBasename(raw);
  const exact = (loras || []).find(l => String(l?.filename || '').toLowerCase() === rawLow);
  if (exact) return exact.filename;
  const byBase = (loras || []).find(l => _pqBasename(l?.filename) === base);
  return byBase ? byBase.filename : raw;
}

function _pqMatchOptionVal(sel, rawVal, allowDisabled = true) {
  if (!sel || !rawVal) return '';
  const opts = [...(sel.options || [])].filter(o => allowDisabled || !o.disabled);
  const exact = opts.find(o => o.value === rawVal);
  if (exact) return exact.value;
  const base = _pqBasename(rawVal);
  const byBase = opts.find(o => o.value && _pqBasename(o.value) === base);
  return byBase ? byBase.value : '';
}

export function applyRecipe(id, opts = {}) {
  const r = recipes.find(x => x.id === id);
  if (!r) return;
  const i18n = _pqGetI18n();
  activeRecipeId = id;
  state.video.proCustomized = false;
  const p = SchemaMigrator.migrateWorkspaceObject(r.params || {}) || {};
  const isCustom = !r.builtin;
  const dits = (appStatus?.models?.available_dit || []).filter(d => d.role !== 'image');
  const loras = appStatus?.models?.available_loras || [];
  const dwds = appStatus?.models?.available_dwd_adapters || [];
  const dp = p.dual_pass_enabled ? {
    enabled: true,
    splitStep: Math.round(Number(p.dual_pass_split_step) || 0),
    sampler: p.dual_pass_sampler || 'euler',
    sparkMode: p.dual_pass_spark_mode || 'off',
    lora: _pqMatchLoraFile(loras, p.dual_pass_lora || 'none'),
    loraStrength: Number(p.dual_pass_lora_strength ?? 1.0),
    extraLoras: Array.isArray(p.dual_pass_extra_loras) ? p.dual_pass_extra_loras.filter(x => x && x.file).map(x => ({ ...x, file: _pqMatchLoraFile(loras, x.file) })) : [],
  } : { enabled: false, splitStep: 0, sampler: 'euler', sparkMode: 'off', lora: 'none', loraStrength: 1.0, extraLoras: [] };
  state.video.dualPass = dp;

  const expOverride = p.expert_override ?? p.expertOverride;
  if (isCustom && typeof expOverride === 'boolean' && expOverride !== expertOverride) {
    toggleExpertOverride(expOverride, { skipSave: true });
  }

  // L1 + L2: Resolve checkpoint cleanly (exact match first for user-saved recipes)
  const ckptSel = document.getElementById('pvCkpt');
  if (isCustom && p.checkpoint && ckptSel && [...ckptSel.options].some(o => o.value === p.checkpoint)) {
    ckptSel.value = p.checkpoint;
  } else {
    let wantRole = p.prefer_role || '';
    if (wantRole === 'auto_submode') {
      wantRole = (state.video.submode === 'multiref' || (state.video.submode === 'standard' && state.video.singlePath)) ? 'ref2va' : 'fl2va';
    }
    if (wantRole) {
      let matchDit = p.prefer_precision ? dits.find(d => d.role === wantRole && d.precision === p.prefer_precision) : null;
      if (!matchDit) matchDit = dits.find(d => d.role === wantRole);
      if (ckptSel) ckptSel.value = matchDit ? matchDit.filename : 'auto';
    } else if (ckptSel) {
      ckptSel.value = 'auto';
    }
  }
  const setAutoOpt = (selId, key) => {
    const el = document.getElementById(selId);
    if (el) el.value = (isCustom && p[key] && [...el.options].some(o => o.value === p[key])) ? p[key] : 'auto';
  };
  setAutoOpt('pvDitQuant', 'dit_quant');
  setAutoOpt('pvAttnQuant', 'attn_quant');
  setAutoOpt('pvLoraMode', 'lora_mode');

  const lora2El = document.getElementById('pvLora2');
  const lora2StrEl = document.getElementById('pvLora2Str');
  const matchedLora2 = (isCustom && p.lora2) ? _pqMatchOptionVal(lora2El, p.lora2) : '';
  if (matchedLora2) {
    lora2El.value = matchedLora2;
    if (lora2StrEl && p.lora2_strength != null) lora2StrEl.value = p.lora2_strength;
  } else {
    if (lora2El) lora2El.value = '';
    if (lora2StrEl) lora2StrEl.value = 0.8;
  }
  state.video.extraLoras = (isCustom && Array.isArray(p.extra_loras)) ? p.extra_loras.map(x => ({ ...x, file: _pqMatchLoraFile(loras, x?.file) })) : [];
  renderExtraLoras('video');

  // DWD adapter (explicitly cleared unless recipe requests one)
  const dwdEl = document.getElementById('pvDwd');
  if (dwdEl) {
    if (p.dwd_adapter === 'auto_pih3') dwdEl.value = dwds[0]?.filename || '';
    else if (p.dwd_adapter && [...dwdEl.options].some(o => o.value === p.dwd_adapter)) dwdEl.value = p.dwd_adapter;
    else dwdEl.value = '';
  }

  refreshCompatibilitySelects();

  // L3: LoRA & Sampling (reset every sampling field so zero stale parameters survive)
  const targetRole = inferVideoTargetRoleJs();
  let chosenLora = 'none';
  if (p.lora === 'none') chosenLora = 'none';
  else if (String(p.lora || '').startsWith('auto_')) {
    const resolved = _pqResolvePresetLora(p.lora, targetRole);
    chosenLora = (resolved && resolved !== 'none' && !resolved.startsWith('auto_')) ? resolved : 'auto';
  } else if (p.lora) {
    const sel = document.getElementById('pvLora');
    const matched = _pqMatchOptionVal(sel, p.lora, expertOverride);
    chosenLora = matched || 'auto';
  }
  syncVidField('lora', chosenLora, { skipAlign: true });
  syncVidField('loraStr', p.lora_strength != null ? p.lora_strength : 1.0);

  _pqSetVal('pvSampler', p.sampler || 'auto');
  _pqSetVal('pvSteps', isCustom ? (p.steps ?? 0) : (p.knots ? 0 : (p.steps ?? 0)));
  _pqSetVal('pvShift', p.shift || '');
  _pqSetVal('pvCfg', p.cfg ?? 1.0);
  document.getElementById('pvNegWrap').classList.toggle('hidden', Number(p.cfg || 1) <= 1);
  _pqSetVal('pvKnots', p.knots || '');
  const schedEl = document.getElementById('pvScheduler');
  if (schedEl) schedEl.value = (isCustom && p.scheduler_preset != null) ? p.scheduler_preset : (p.knots ? 'custom' : '');
  _pqSetVal('pvSpark', p.spark_mode || 'auto');
  syncSparkReblockReuse('video', p.spark_reblock_reuse || 'on');
  _pqSetVal('pvTau', p.spark_tau ?? '');
  _pqSetVal('pvWarm', p.spark_warmup ?? '');
  _pqSetVal('pvMinRows', p.spark_min_rows ?? '');
  _pqSetVal('pvStepCache', p.step_cache || 'off');
  _pqSetVal('pvSpectral', p.spectral || 'off');
  state.video.spectral = p.spectral || 'off';
  const wm = p.window_mode || 'auto';
  _pqSetVal('pvWinMode', wm);
  document.getElementById('pvWinManualRow').classList.toggle('hidden', wm !== 'manual');
  const gNorm = String(p.guidance ?? '').trim();
  _pqSetVal('pvGuidance', (gNorm && !['off', 'none'].includes(gNorm.toLowerCase())) ? gNorm : '');
  const sNorm = String(p.slg ?? '').trim();
  _pqSetVal('pvSlg', (sNorm && !['off', 'none'].includes(sNorm.toLowerCase())) ? sNorm : '');
  if (isCustom || p.refiner_residency != null) _pqSetVal('pvRefinerRes', p.refiner_residency || 'auto');
  if (isCustom || p.metadata_mode != null) _pqSetVal('pvMetaMode', p.metadata_mode || 'embed');

  if (p.text_encoder) {
    const teSel = document.getElementById('pvTextEnc');
    if ([...teSel.options].some(o => o.value === p.text_encoder)) teSel.value = p.text_encoder;
  }
  const preserveCanvas = opts.preserveCanvas !== undefined ? !!opts.preserveCanvas : !!r.builtin;
  if (!preserveCanvas) {
    if (p.video_submode && ['standard', 'multiref', 'fl2va', 'inpaint', 'shots', 'extend', 'dub'].includes(p.video_submode)) {
      setVidSubmode(p.video_submode);
    }
    if (p.extend_frames != null || p.extendFrames != null) syncExtendField('frames', p.extend_frames ?? p.extendFrames);
    if (p.extend_at !== undefined || p.extendAt !== undefined) syncExtendField('at', p.extend_at ?? p.extendAt ?? '');
    if (p.extend_no_audio != null || p.extendNoAudio != null) syncExtendField('noAudio', !!(p.extend_no_audio ?? p.extendNoAudio));
    if (p.extend_soft != null || p.extendSoft != null) syncExtendField('soft', !!(p.extend_soft ?? p.extendSoft));
    if (p.size) {
      const pair = _parseSizePairJs(p.size, 2560);
      if (pair) { state.video.customW = pair[0]; state.video.customH = pair[1]; }
    }
    if (p.aspect) syncVidField('aspect', p.aspect);
    if (p.mp) syncVidField('mp', p.mp);
    if (p.seconds) {
      const durOpts = ['2.5', '3', '5', '10', '15', '20', '30', '45', '60', '90', '120'];
      const sStr = String(p.seconds);
      if (durOpts.includes(sStr)) onVidDurPreset('p', sStr);
      else { onVidDurPreset('p', 'custom'); syncVidField('seconds', p.seconds); }
    }
  }
  renderRecipePills();
  updateBeginnerSyncBanner();
  drawSig();
  invokeAction('renderProDualPassBanner');
  schedulePreview(true);
  toast('已应用流派：' + (r.builtin ? r.name : i18n.protect(r.name)));
}

export async function saveCurrentAsRecipe() {
  const name = prompt(I18n.text('给当前专业采样配方起个名字：'), I18n.text('我的自定义配方') + ' ' + (recipes.filter(x => !x.builtin).length + 1));
  if (!name || !name.trim()) return;
  const params = {
    prefer_role: inferVideoTargetRoleJs(),
    checkpoint: document.getElementById('pvCkpt')?.value || 'auto',
    dit_quant: document.getElementById('pvDitQuant')?.value || 'auto',
    attn_quant: document.getElementById('pvAttnQuant')?.value || 'auto',
    lora: state.video.lora, lora_strength: state.video.loraStr,
    lora_mode: document.getElementById('pvLoraMode')?.value || 'auto',
    lora2: document.getElementById('pvLora2')?.value || '',
    lora2_strength: numOr(document.getElementById('pvLora2Str')?.value, 0.8),
    extra_loras: _serializeExtraLoras('video'),
    dwd_adapter: document.getElementById('pvDwd').value,
    sampler: document.getElementById('pvSampler').value,
    scheduler_preset: document.getElementById('pvScheduler')?.value || '',
    steps: Number(document.getElementById('pvSteps').value) || 0,
    cfg: Number(document.getElementById('pvCfg').value) || 1.0,
    shift: document.getElementById('pvShift').value.trim(),
    knots: document.getElementById('pvKnots').value.trim(),
    spark_mode: document.getElementById('pvSpark').value,
    spark_reblock_reuse: state.video.sparkReblockReuse || 'on',
    spark_tau: document.getElementById('pvTau').value ? Number(document.getElementById('pvTau').value) : null,
    spark_warmup: document.getElementById('pvWarm').value ? Number(document.getElementById('pvWarm').value) : null,
    spark_min_rows: document.getElementById('pvMinRows').value ? Number(document.getElementById('pvMinRows').value) : null,
    step_cache: document.getElementById('pvStepCache').value,
    spectral: document.getElementById('pvSpectral')?.value || state.video.spectral || 'off',
    window_mode: document.getElementById('pvWinMode').value,
    guidance: document.getElementById('pvGuidance')?.value?.trim() || '',
    slg: document.getElementById('pvSlg')?.value?.trim() || '',
    refiner_residency: document.getElementById('pvRefinerRes')?.value || 'auto',
    metadata_mode: document.getElementById('pvMetaMode')?.value || 'embed',
    text_encoder: document.getElementById('pvTextEnc').value,
    expert_override: !!expertOverride,
    aspect: state.video.aspect, mp: state.video.mp, seconds: state.video.seconds,
    size: state.video.aspect === 'custom' ? getActiveCanvasSize('video') : '',
    ...(state.video.dualPass?.enabled ? {
      dual_pass_enabled: true,
      dual_pass_split_step: Math.round(Number(state.video.dualPass.splitStep) || 0),
      dual_pass_sampler: state.video.dualPass.sampler || 'euler',
      dual_pass_spark_mode: state.video.dualPass.sparkMode || 'off',
      dual_pass_lora: state.video.dualPass.lora || 'none',
      dual_pass_lora_strength: Number(state.video.dualPass.loraStrength ?? 1.0),
      dual_pass_extra_loras: (state.video.dualPass.extraLoras || []).filter(x => x && x.file).map(x => ({ ...x })),
    } : {}),
  };
  try {
    const res = await callApiJson('/api/recipes', { method: 'POST', body: JSON.stringify({ name: name.trim(), params }) });
    recipes = res.recipes;
    activeRecipeId = res.recipe.id;
    state.video.proCustomized = false;
    renderRecipePills();
    updateBeginnerSyncBanner();
    toast('已永久保存到 studio_recipes.json：' + _pqGetI18n().protect(res.recipe.name));
  } catch (err) { toast(err.message); }
}

export async function deleteRecipe(id) {
  try {
    const res = await callApiJson('/api/recipes/' + encodeURIComponent(id), { method: 'DELETE' });
    recipes = res.recipes;
    if (activeRecipeId === id) activeRecipeId = '';
    renderRecipePills();
    updateBeginnerSyncBanner();
    toast('已删除自定义配方');
  } catch (err) { toast(err.message); }
}

export function invalidateParsedComfy() {
  parsedComfyCache = null;
  const out = document.getElementById('comfyParseResult');
  if (out) out.innerHTML = '';
  document.getElementById('comfySaveNameWrap')?.classList.add('hidden');
  const btn = document.getElementById('btnSaveComfyRecipe');
  if (btn) btn.disabled = true;
}

export async function parseComfyJson() {
  const raw = document.getElementById('comfyJsonInput').value.trim();
  if (!raw) {
    invalidateParsedComfy();
    return toast('请先粘贴或打开 ComfyUI JSON 文件');
  }
  try {
    const res = await callApiJson('/api/recipes/parse-comfy', { method: 'POST', body: JSON.stringify({ raw_json: raw }) });
    parsedComfyCache = res;
    const out = document.getElementById('comfyParseResult');
    out.innerHTML = `
      <div style="background:var(--green-s);border:1px solid var(--green-l);border-radius:10px;padding:11px 13px;">
        <strong style="color:var(--green);">已提取的高价值画质参数 (${res.highlights.length} 项)</strong>
        <div style="margin-top:6px;display:flex;flex-direction:column;gap:4px;color:var(--ink-2);">
          ${res.highlights.map(h => `<div>• <b>${esc(h.key)}</b>：${esc(h.value)}</div>`).join('')}
        </div>
      </div>
      ${res.mapped.length ? `<div style="background:var(--blue-s);border:1px solid var(--blue-l);border-radius:10px;padding:10px 13px;color:var(--blue);"><strong>自动映射说明</strong>${res.mapped.map(m => `<div style="margin-top:3px;">• ${esc(m)}</div>`).join('')}</div>` : ''}
      ${res.ignored.length ? `<div style="background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:10px 13px;color:var(--ink-3);"><strong>已自动跳过 (无需在 Tela 使用)</strong>${res.ignored.map(m => `<div style="margin-top:3px;">• ${esc(m)}</div>`).join('')}</div>` : ''}
    `;
    document.getElementById('comfyRecipeName').value = res.suggested_name || '导入的 ComfyUI 配方';
    document.getElementById('comfySaveNameWrap').classList.remove('hidden');
    document.getElementById('btnSaveComfyRecipe').disabled = false;
  } catch (err) {
    invalidateParsedComfy();
    toast(err.message);
  }
}

export async function saveParsedComfyRecipe() {
  if (!parsedComfyCache) return;
  const name = document.getElementById('comfyRecipeName').value.trim() || '导入的 ComfyUI 配方';
  try {
    const res = await callApiJson('/api/recipes', {
      method: 'POST',
      body: JSON.stringify({ name, source: 'comfyui', badge: 'ComfyUI导入', desc: '从 ComfyUI JSON 提取保存', params: parsedComfyCache.params })
    });
    recipes = res.recipes;
    if (document.getElementById('comfyImportPrompt').checked) {
      if (parsedComfyCache.extracted_prompt) syncVidField('prompt', parsedComfyCache.extracted_prompt);
      if (parsedComfyCache.params?.seed >= 0) document.getElementById('pvSeed').value = parsedComfyCache.params.seed;
    }
    applyRecipe(res.recipe.id);
    closeModal('comfyModal');
  } catch (err) { toast(err.message); }
}

/* ================= TASK REGISTRY, PAYLOAD BUILDERS & PREFLIGHT ================= */

function _pqSharedUpscaleFields(st) {
  return {
    upscaler: st.upscaler || 'off',
    upscaler_scale: Number(st.upscalerScale) || 2,
    upscaler_quant: st.upscalerQuant || 'int8',
    upscaler_detail: Number.isFinite(Number(st.upscalerDetail)) ? Number(st.upscalerDetail) : 1.0,
    upscaler_interval: Math.round(numOr(st.upscalerInterval, 15)),
    upscaler_color_fix: st.upscalerColorFix || 'lab',
    upscaler_tile: Math.round(numOr(st.upscalerTile, 0)),
  };
}

function _pqSharedLatentUpscaleFields(st) {
  return {
    latent_upscaler: st.latentUpscaler || 'off',
    latent_upscaler_mode: st.latentUpscalerMode || 'split',
    latent_upscaler_s1: st.latentUpscalerS1 > 0 ? Math.round(numOr(st.latentUpscalerS1, 0)) : 0,
    latent_upscaler_s2: st.latentUpscalerS2 > 0 ? Math.round(numOr(st.latentUpscalerS2, 0)) : 0,
    latent_upscaler_split_sigma: st.latentUpscalerSplitSigma !== '' && st.latentUpscalerSplitSigma != null ? Number(st.latentUpscalerSplitSigma) : null,
    latent_upscaler_denoise: numOr(st.latentUpscalerDenoise, 0.45),
    latent_upscaler_scale: Number(st.latentUpscalerScale) || 2,
    latent_upscaler_size: st.latentUpscalerSize || '',
    latent_upscaler_steps: [1, 2].includes(Number(st.latentUpscalerSteps)) ? Number(st.latentUpscalerSteps) : 0,
  };
}

function _pqInferVideoOverlayRole(out) {
  const sub = String(out?.video_submode || 'standard');
  if (sub === 'inpaint' || sub === 'multiref') return 'ref2va';
  if (sub === 'fl2va') return 'fl2va';
  const hasRefmod = Array.isArray(out?.refmods) && out.refmods.length > 0;
  if (sub === 'extend' || sub === 'dub') return hasRefmod ? 'ref2va' : 'fl2va';
  return (String(out?.ref_image || '').trim() || hasRefmod) ? 'ref2va' : 'fl2va';
}

function _pqResolvePresetLora(rawLora, preferRole = '') {
  if (!rawLora || rawLora === 'none' || rawLora === 'auto') return rawLora || 'none';
  const loras = appStatus?.models?.available_loras || [];
  if (!loras.length) return rawLora;
  const fn = l => String(l.filename || '').toLowerCase();
  const roleOk = l => !preferRole || !l.role || l.role === 'any' || l.role === 'general' || l.role === preferRole;
  const pick = pred => (preferRole ? loras.find(l => l.role === preferRole && pred(fn(l))) : null) || loras.find(l => roleOk(l) && pred(fn(l)));
  const fb = () => (preferRole ? loras.find(l => l.role === preferRole && /lightx2v|turbo|pika|anyflow/i.test(fn(l)))?.filename : '') || 'none';
  if (rawLora === 'auto_lightx2v') return (preferRole === 'ref2va' ? pick(f => f.includes('ref2v_turbo_8step')) : null)?.filename || pick(f => f.includes('fl2v_turbo_8step') || (f.includes('turbo_8step') && f.includes('lightx2v')))?.filename || fb();
  if (rawLora === 'auto_lightx2v_4step') return pick(f => f.includes('4step') && (f.includes('lightx2v') || f.includes('turbo')))?.filename || pick(f => f.includes('fl2v_turbo_8step'))?.filename || fb();
  if (rawLora === 'auto_anyflow2') return pick(f => f.includes('anyflow'))?.filename || fb();
  if (rawLora === 'auto_dmad_8step') return pick(f => f.includes('dmad') && f.includes('8step'))?.filename || pick(f => f.includes('dmad'))?.filename || 'none';
  if (rawLora === 'auto_dmad_4step') return pick(f => f.includes('dmad') && f.includes('4step'))?.filename || pick(f => f.includes('dmad'))?.filename || 'none';
  if (rawLora === 'auto_pika_8step') return pick(f => f.includes('pika') && f.includes('8step'))?.filename || pick(f => f.includes('pika'))?.filename || fb();
  if (rawLora === 'auto_pika') return pick(f => f.includes('pika') && !f.includes('8step'))?.filename || pick(f => f.includes('pika'))?.filename || fb();
  if (preferRole) {
    const cur = loras.find(l => l.filename === rawLora);
    const lLow = String(rawLora).toLowerCase();
    const isCross = (cur && cur.role && cur.role !== 'any' && cur.role !== 'general' && cur.role !== preferRole)
      || (!cur && ((preferRole === 'fl2va' && lLow.includes('ref2v')) || (preferRole === 'ref2va' && lLow.includes('fl2v'))));
    if (isCross) {
      const same = _findSameFamilyLoraForRole(rawLora, preferRole);
      return (same && same !== 'auto') ? same : fb();
    }
  }
  return rawLora;
}

function _pqOverlayBeginnerPreset(kind, body) {
  if (mode !== 'beginner') return body;
  const ap = state[kind]?.activePreset;
  const p = ap && typeof ap === 'object' ? ap.params : null;
  if (!p || typeof p !== 'object') return body;
  const out = { ...body };
  const sl = ap?.slots || null;
  const bp = state[kind]?.begPlugins || null;
  if (p.checkpoint && p.checkpoint !== 'auto') out.checkpoint = p.checkpoint;
  if (p.dit_quant) out.dit_quant = p.dit_quant;
  if (p.attn_quant) out.attn_quant = p.attn_quant;
  if (p.vae_dec_quant) out.vae_dec_quant = p.vae_dec_quant;
  if (p.lora_strength != null) out.lora_strength = Number(p.lora_strength);
  if (p.upscaler != null) out.upscaler = p.upscaler;
  if (p.upscaler_scale != null) out.upscaler_scale = Number(p.upscaler_scale);
  if (p.upscaler_detail != null) out.upscaler_detail = Number(p.upscaler_detail);
  if (p.upscaler_color_fix) out.upscaler_color_fix = p.upscaler_color_fix;
  if (p.upscaler_tile != null) out.upscaler_tile = Math.round(Number(p.upscaler_tile) || 0);
  if (p.refiner_residency) out.refiner_residency = p.refiner_residency;
  if (p.metadata_mode) out.metadata_mode = p.metadata_mode;
  if (Array.isArray(p.extra_loras)) out.extra_loras = p.extra_loras.filter(x => x && x.file).map(x => ({ ...x }));
  if (kind === 'video' || kind === 'swap') {
    if (p.lora2 != null) out.lora2 = p.lora2;
    if (p.lora2_strength != null) out.lora2_strength = Number(p.lora2_strength);
    if (p.sampler) out.sampler = p.sampler;
    if (p.steps != null) out.steps = Math.round(Number(p.steps) || 0);
    if (p.cfg != null) out.cfg = Number(p.cfg) || 1.0;
    if (p.shift != null) out.shift = String(p.shift);
    if (p.knots != null) out.knots = String(p.knots);
    if (p.spark_mode) out.spark_mode = p.spark_mode;
    if ('spark_tau' in p) out.spark_tau = p.spark_tau;
    if ('spark_warmup' in p) out.spark_warmup = p.spark_warmup;
    if ('spark_min_rows' in p) out.spark_min_rows = p.spark_min_rows;
    if (p.spark_reblock_reuse) out.spark_reblock_reuse = p.spark_reblock_reuse;
    if (p.ref_cache) out.ref_cache = p.ref_cache;
    if (p.step_cache) out.step_cache = p.step_cache;
    if (p.spectral) out.spectral = p.spectral;
    if (p.window_mode) out.window_mode = p.window_mode;
    if (p.latent_upscaler != null) out.latent_upscaler = p.latent_upscaler;
    if (p.latent_upscaler_mode) out.latent_upscaler_mode = p.latent_upscaler_mode;
    if (p.latent_upscaler_scale != null) out.latent_upscaler_scale = Number(p.latent_upscaler_scale) || 2;
    if (p.latent_upscaler_denoise != null) out.latent_upscaler_denoise = Number(p.latent_upscaler_denoise);
    if (p.mp && !out.mp) out.mp = String(p.mp);
    if (kind === 'video' && p.dwd_adapter != null) out.dwd_adapter = p.dwd_adapter;
    if (kind === 'swap' && p.swap_engine) out.swap_engine = p.swap_engine;
    if (kind === 'swap' && p.pins != null && !state.swap.pins) out.pins = String(p.pins);
    if (kind === 'swap' && p.keyframe_until != null) out.keyframe_until = Number(p.keyframe_until);
  } else if (kind === 'image') {
    if (p.megapixels && !out.megapixels) out.megapixels = String(p.megapixels);
    if (p.steps != null) out.steps = Math.round(Number(p.steps) || 0);
    if (p.cfg != null) out.cfg = Number(p.cfg) || 1.0;
    if (p.sampler) out.sampler = p.sampler;
  }
  const latMounted = kind !== 'image' && sl?.upscale?.latent && sl.upscale.latent !== 'off';
  const pixMounted = !!(sl?.upscale?.pixel && sl.upscale.pixel !== 'off');
  if (bp) {
    if (latMounted) out.latent_upscaler = bp.latent ? sl.upscale.latent : 'off';
    if (pixMounted) out.upscaler = bp.pixel ? sl.upscale.pixel : 'off';
  }
  const wantRole = kind === 'video' ? _pqInferVideoOverlayRole(out) : (p.prefer_role || '');
  if (kind === 'video') {
    const ckLow = String(out.checkpoint || '').toLowerCase();
    if ((wantRole === 'ref2va' && ckLow.includes('fl2va') && !ckLow.includes('ref2va'))
      || (wantRole === 'fl2va' && ckLow.includes('ref2va') && !ckLow.includes('fl2va'))) out.checkpoint = 'auto';
  }
  if (p.lora != null) out.lora = _pqResolvePresetLora(p.lora, wantRole);
  if ((kind === 'video' || kind === 'swap') && out.dual_pass_enabled && out.dual_pass_lora) {
    out.dual_pass_lora = _pqResolvePresetLora(String(out.dual_pass_lora), wantRole);
  }
  return out;
}

function _pqSharedV0521Fields(pfx, isPro) {
  return {
    guidance: isPro ? (document.getElementById(pfx + 'Guidance')?.value?.trim() || '') : '',
    slg: isPro ? (document.getElementById(pfx + 'Slg')?.value?.trim() || '') : '',
    refiner_residency: isPro ? (document.getElementById(pfx + 'RefinerRes')?.value || 'auto') : 'auto',
    metadata_mode: isPro ? (document.getElementById(pfx + 'MetaMode')?.value || 'embed') : 'embed',
  };
}

function _pqBuildSwapPayload(forSubmit = false) {
  const isPro = mode === 'pro';
  const clipDur = state.swap.durMode === 'preview_5s' ? 5.0 : (state.swap.vidMeta?.duration || 15.0);
  const isRemake = state.swap.engine === 'viggle_swap' || state.swap.engine === 'viggle_edit';
  const body = {
    swap_engine: state.swap.engine || 'ref2va',
    checkpoint: isPro ? document.getElementById('psCkpt').value : 'auto',
    lora: isRemake ? 'none' : state.swap.lora,
    lora_strength: state.swap.loraStr,
    extra_loras: (isPro && !isRemake) ? _serializeExtraLoras('swap') : [],
    dit_quant: isPro ? (document.getElementById('psDitQuant')?.value || 'auto') : 'auto',
    attn_quant: isPro ? (document.getElementById('psAttnQuant')?.value || 'auto') : 'auto',
    vae_dec_quant: isPro ? (document.getElementById('psVaeDec')?.value || 'int8') : 'int8',
    text_encoder: isPro ? document.getElementById('psTextEnc').value : '',
    ref_tokens: (!isRemake && isPro) ? document.getElementById('psRefTokens').value : 'full',
    use_codecopsd: !isRemake && isPro && document.getElementById('psRefTokens').value === 'codec',
    ref_cache: isPro ? (document.getElementById('psRefCache')?.value || 'off') : 'off',
    spectral: isPro ? (document.getElementById('psSpectral')?.value || state.swap.spectral || 'off') : 'off',
    pins: isRemake ? (state.swap.pins || '') : '',
    keyframe_until: isRemake ? (state.swap.keyframeUntil ?? 0.9) : 0.9,
    ref_mask: isPro ? state.swap.maskPath : '',
    role_image: state.swap.rolePath || (forSubmit ? '' : (state.swap.refmods.length ? '' : '<role_image>')),
    extra_ref_images: state.swap.extraRefs.map(x => isRemake ? x.path : _formatRefWithModifiers(x)),
    extra_ref_roles: resolveSwapExtraRoles(state.swap.extraRefs),
    swap_scene_note: String(state.swap.sceneNote || ''),
    refmods: _normalizeRefmodItems(state.swap.refmods),
    guide_video: state.swap.vidPath || (forSubmit ? '' : '<guide_video>'),
    role_desc: state.swap.roleDesc,
    target_desc: state.swap.target,
    custom_prompt: state.swap.customPrompt || '',
    char_type: state.swap.charType,
    prompt_style: isPro ? document.getElementById('pSwapStyle').value : 'concise',
    is_turnaround: state.swap.isTurnaround,
    keep_bg: isPro ? document.getElementById('psKeepBg').checked : true,
    // viggle_edit uses pins/keyframes rather than blur preprocessing
    blur_mode: state.swap.engine === 'viggle_edit' ? 'none' : (state.swap.blurMode || 'none'),
    guide_mp: isPro ? document.getElementById('psGuideMp').value : 'auto',
    duration_mode: state.swap.durMode,
    start_sec: state.swap.startSec,
    aspect: state.swap.aspect,
    mp: state.swap.mp,
    size: state.swap.aspect === 'custom' ? getActiveCanvasSize('swap') : 'auto',
    steps: isPro ? Math.round(numOr(document.getElementById('psSteps').value, 0)) : 0,
    spark_mode: isPro ? (document.getElementById('psSpark')?.value || 'auto') : 'auto',
    spark_reblock_reuse: isPro ? (state.swap.sparkReblockReuse || document.getElementById('psSparkReblockReuse')?.value || 'on') : 'on',
    window_mode: isPro ? (document.getElementById('psWinMode')?.value || 'auto') : 'auto',
    window_frames: isPro ? Math.round(numOr(document.getElementById('psWinF')?.value, 141)) : 141,
    window_overlap: isPro ? Math.round(numOr(document.getElementById('psWinO')?.value, 39)) : 39,
    window_blend: isPro ? (document.getElementById('psWinBlend')?.value || 'auto') : 'auto',
    audio_mode: isPro ? document.getElementById('psAudio').value : 'auto',
    crf: isPro ? Math.round(numOr(document.getElementById('psCrf').value, 16)) : 16,
    pix_fmt: isPro ? document.getElementById('psPixFmt').value : 'yuv420p',
    cuda_graph: isPro ? document.getElementById('psCudaGraph').value : 'auto',
    seed: isPro ? Math.round(numOr(document.getElementById('psSeed').value, -1)) : -1,
    out_name: state.swap.outName || '',
    batch_count: Number(state.swap.batchCount) || 1,
    batch_seed_mode: state.swap.batchSeedMode || 'random',
    ..._pqSharedUpscaleFields(state.swap),
    ..._pqSharedLatentUpscaleFields(state.swap),
    controlnet: isPro ? (state.swap.controlnet || 'off') : 'off',
    control_media: isPro ? (state.swap.controlMedia || '') : '',
    controlnet_strength: numOr(state.swap.controlStrength, 1.0),
    controlnet_start: numOr(state.swap.controlStart, 0.0),
    controlnet_end: numOr(state.swap.controlEnd, 1.0),
    dials: isPro ? _serializeDials('swap') : [],
    dual_pass_enabled: !isRemake && !!state.swap.dualPass?.enabled,
    dual_pass_split_step: (!isRemake && state.swap.dualPass?.enabled) ? Math.round(Number(state.swap.dualPass.splitStep) || 0) : 0,
    dual_pass_sampler: state.swap.dualPass?.sampler || 'euler',
    dual_pass_spark_mode: state.swap.dualPass?.sparkMode || 'off',
    dual_pass_lora: (!isRemake && state.swap.dualPass?.enabled) ? (state.swap.dualPass.lora || 'none') : 'none',
    dual_pass_lora_strength: Number(state.swap.dualPass?.loraStrength ?? 1.0),
    dual_pass_extra_loras: (!isRemake && state.swap.dualPass?.enabled) ? (state.swap.dualPass.extraLoras || []).filter(x => x && x.file).map(x => ({ ...x })) : [],
    ..._pqSharedV0521Fields('ps', isPro),
    extra_args: isPro ? document.getElementById('psExtra').value : '',
    expert_override: isPro && expertOverride
  };
  if (!forSubmit) body.clip_duration = clipDur;
  return _pqOverlayBeginnerPreset('swap', body);
}

export function buildSwapPayload(forSubmit = false) {
  return _pqBuildSwapPayload(forSubmit);
}

function _pqBuildUpscalePayload() {
  const isPro = mode === 'pro';
  return {
    input_path: state.upscale.inputPath || '',
    upscaler: state.upscale.upscaler || 'relayvsr',
    scale: Number(state.upscale.scale) || 2,
    quant: state.upscale.quant || 'int8',
    detail: Number.isFinite(Number(state.upscale.detail)) ? Number(state.upscale.detail) : 1.0,
    interval: Math.round(numOr(state.upscale.interval, 15)),
    color_fix: state.upscale.colorFix || 'lab',
    batch_size: Math.round(numOr(state.upscale.batchSize, 0)),
    overlap: Math.round(numOr(state.upscale.overlap, 2)),
    tile: Math.round(numOr(state.upscale.tile, 0)),
    tile_overlap: Math.round(numOr(state.upscale.tileOverlap, 64)),
    noise: Math.max(0, Math.min(2, numOr(state.upscale.noise, 1.0))),
    crf: isPro ? Math.round(numOr(document.getElementById('puCrf')?.value, 16)) : 16,
    pix_fmt: isPro ? (document.getElementById('puPixFmt')?.value || 'yuv420p') : 'yuv420p',
    seed: isPro ? Math.round(numOr(document.getElementById('puSeed')?.value, -1)) : -1,
    out_name: state.upscale.outName || '',
    batch_count: Number(state.upscale.batchCount) || 1,
    batch_seed_mode: state.upscale.batchSeedMode || 'random',
    relayvsr_chunk_mode: state.upscale.relayvsrChunkMode || 'auto',
    relayvsr_chunk_sec: Math.max(5, Math.min(300, numOr(state.upscale.relayvsrChunkSec, 30))),
    relayvsr_chunk_overlap_frames: Math.max(0, Math.min(24, Math.round(numOr(state.upscale.relayvsrChunkOverlap, 0)))),
    extra_args: isPro ? (document.getElementById('puExtra')?.value || '') : ''
  };
}

function _pqBuildVideoPayload(forSubmit = false) {
  const isPro = mode === 'pro';
  const vsub = state.video.submode || 'standard';
  const isShotsRefmod = vsub === 'shots' && state.video.shotsMode === 'refmod';
  const isShotsFrames = vsub === 'shots' && !isShotsRefmod;
  const carrySampling = isPro || !!activeRecipeId || state.video.proCustomized;
  const dwdVal = carrySampling ? (document.getElementById('pvDwd')?.value || '') : '';
  const ckptVal = isPro ? (document.getElementById('pvCkpt')?.value || 'auto') : (dwdVal ? (document.getElementById('pvCkpt')?.value || 'auto') : 'auto');
  const rawExtAt = isPro ? String(state.video.extendAt ?? '').trim() : '';
  const parsedExtAt = rawExtAt !== '' ? Number(rawExtAt) : NaN;
  const cleanShots = vsub === 'shots'
    ? (state.video.shots || []).map(sh => {
        const copy = { prompt: String(sh.prompt || ''), seconds: Number(sh.seconds) || 5, chain: sh.chain !== false };
        if (sh.frames != null && String(sh.frames).trim() !== '') copy.frames = Math.round(Number(sh.frames));
        if (sh.seed != null && String(sh.seed).trim() !== '') copy.seed = Math.round(Number(sh.seed));
        if (sh.cfg != null && String(sh.cfg).trim() !== '') copy.cfg = Number(sh.cfg);
        if (String(sh.prompt_neg || '').trim()) copy.prompt_neg = String(sh.prompt_neg);
        if (sh.lora) copy.lora = String(sh.lora);
        if (sh.sampler) copy.sampler = String(sh.sampler);
        if (sh.steps != null && String(sh.steps).trim() !== '') copy.steps = Math.round(Number(sh.steps));
        if (sh.knots) copy.knots = String(sh.knots);
        if (sh.shift) copy.shift = String(sh.shift);
        if (Array.isArray(sh.ref) && sh.ref.length) copy.ref = [...sh.ref];
        else if (typeof sh.ref === 'string' && sh.ref.trim()) copy.ref = sh.ref.trim();
        if (isShotsRefmod) {
          if (Array.isArray(sh.refmod) && sh.refmod.length) copy.refmod = [...sh.refmod];
          else if (typeof sh.refmod === 'string' && sh.refmod.trim()) copy.refmod = sh.refmod.trim();
        } else {
          if (sh.first_frame) copy.first_frame = sh.first_frame;
          if (sh.last_frame) copy.last_frame = sh.last_frame;
        }
        return copy;
      })
    : [];
  return _pqOverlayBeginnerPreset('video', augmentVideoReframePayload({
    checkpoint: ckptVal,
    lora: state.video.lora, lora_strength: state.video.loraStr,
    lora_mode: isPro ? document.getElementById('pvLoraMode').value : 'auto',
    lora2: isPro ? document.getElementById('pvLora2').value : '',
    lora2_strength: isPro ? Math.max(0, Math.min(2, numOr(document.getElementById('pvLora2Str').value, 0.8))) : 0.8,
    extra_loras: isPro ? _serializeExtraLoras('video') : [],
    dwd_adapter: dwdVal,
    text_encoder: isPro ? document.getElementById('pvTextEnc').value : '',
    dit_quant: isPro ? document.getElementById('pvDitQuant').value : 'auto',
    attn_quant: isPro ? document.getElementById('pvAttnQuant').value : 'auto',
    vae_enc_quant: isPro ? document.getElementById('pvVaeEnc').value : 'auto',
    vae_dec_quant: isPro ? document.getElementById('pvVaeDec').value : 'auto',
    cuda_graph: isPro ? document.getElementById('pvCudaGraph').value : 'auto',
    ref_vlm_drop: isPro ? document.getElementById('pvRefVlmDrop').value : 'auto',
    ref_cache: isPro ? (document.getElementById('pvRefCache')?.value || 'off') : 'off',
    crf: isPro ? Math.round(numOr(document.getElementById('pvCrf').value, 16)) : 16,
    pix_fmt: isPro ? document.getElementById('pvPixFmt').value : 'yuv420p',
    prompt: vsub === 'shots' ? '' : state.video.prompt,
    prompt_neg: carrySampling ? (document.getElementById('pvNeg')?.value || '') : '',
    keep_raw_prompt: isPro ? document.getElementById('pvKeepRaw').checked : false,
    video_submode: vsub,
    ref_image: vsub === 'standard' ? state.video.singlePath : '',
    ref_items: vsub === 'multiref'
      ? state.video.multiItems.map(x => _formatRefWithModifiers(x))
      : (vsub === 'shots' ? (state.video.shotsRefs || []).map(x => _formatRefWithModifiers(x)) : []),
    first_frame: (vsub === 'fl2va' || vsub === 'multiref' || isShotsFrames) ? (state.video.firstPath || '') : '',
    last_frame: (vsub === 'fl2va' || vsub === 'multiref' || isShotsFrames) ? (state.video.lastPath || '') : '',
    audio_file: state.video.audioMode === 'custom_file' ? state.video.audioPath : '',
    canvas_path: vsub === 'inpaint' ? state.video.canvasPath : '',
    mask_path: vsub === 'inpaint' ? state.video.maskPath : '',
    dub_video: vsub === 'dub' ? (state.video.dubPath || (forSubmit ? '' : '<dub_video>')) : '',
    extend_clip: vsub === 'extend' ? (state.video.extendPath || (forSubmit ? '' : '<extend_clip>')) : '',
    extend_frames: vsub === 'extend' ? Math.max(0, Math.round(numOr(state.video.extendFrames, 0))) : 0,
    extend_at: (vsub === 'extend' && Number.isFinite(parsedExtAt)) ? Math.round(parsedExtAt) : null,
    extend_no_audio: vsub === 'extend' ? !!state.video.extendNoAudio : false,
    extend_soft: vsub === 'extend' ? !!state.video.extendSoft : false,
    mask_invert: vsub === 'inpaint' ? !!state.video.maskInvert : false,
    mask_grow: vsub === 'inpaint' ? Math.round(numOr(state.video.maskGrow, 0)) : 0,
    mask_feather: vsub === 'inpaint' ? Math.round(numOr(state.video.maskFeather, 0)) : 0,
    denoise: vsub === 'inpaint' ? (Number(state.video.denoise) || 0.85) : 0.85,
    diff_diffusion: vsub === 'inpaint' ? (state.video.diffDiffusion || 'auto') : 'auto',
    facefix: vsub === 'inpaint' ? !!state.video.facefix : false,
    refmods: (vsub !== 'dub' && (vsub !== 'shots' || isShotsRefmod)) ? _normalizeRefmodItems(state.video.refmods) : [],
    shots: cleanShots,
    shots_follow_first: state.video.shotsFollowFirst !== false,
    shots_split_export: !!state.video.shotsSplitExport,
    aspect: state.video.aspect,
    mp: state.video.mp,
    size: state.video.aspect === 'custom' ? getActiveCanvasSize('video') : '',
    seconds: state.video.seconds,
    sampler: carrySampling ? document.getElementById('pvSampler').value : 'auto',
    steps: carrySampling ? Math.round(numOr(document.getElementById('pvSteps').value, 0)) : 0,
    cfg: carrySampling ? (Number(document.getElementById('pvCfg').value) || 1.0) : 1.0,
    shift: carrySampling ? document.getElementById('pvShift').value.trim() : '',
    knots: carrySampling ? document.getElementById('pvKnots').value.trim() : '',
    spark_mode: carrySampling ? document.getElementById('pvSpark').value : 'auto',
    spark_reblock_reuse: isPro ? (state.video.sparkReblockReuse || document.getElementById('pvSparkReblockReuse')?.value || 'on') : 'on',
    spark_tau: carrySampling && document.getElementById('pvTau').value ? Number(document.getElementById('pvTau').value) : null,
    spark_warmup: carrySampling && document.getElementById('pvWarm').value ? Number(document.getElementById('pvWarm').value) : null,
    spark_min_rows: carrySampling && document.getElementById('pvMinRows').value ? Number(document.getElementById('pvMinRows').value) : null,
    step_cache: carrySampling ? document.getElementById('pvStepCache').value : 'off',
    spectral: carrySampling ? (document.getElementById('pvSpectral')?.value || state.video.spectral || 'off') : 'off',
    window_mode: isPro ? document.getElementById('pvWinMode').value : (dwdVal ? 'off' : 'auto'),
    window_frames: isPro ? Math.round(numOr(document.getElementById('pvWinF').value, 141)) : 141,
    window_overlap: isPro ? Math.round(numOr(document.getElementById('pvWinO').value, 39)) : 39,
    window_blend: isPro ? document.getElementById('pvWinBlend').value : 'auto',
    window_rope: isPro ? document.getElementById('pvWinRope').value : 'local',
    audio_mode: state.video.audioMode,
    seed: isPro ? Math.round(numOr(document.getElementById('pvSeed').value, -1)) : -1,
    out_name: state.video.outName || '',
    batch_count: Number(state.video.batchCount) || 1,
    batch_seed_mode: state.video.batchSeedMode || 'random',
    ..._pqSharedUpscaleFields(state.video),
    ..._pqSharedLatentUpscaleFields(state.video),
    controlnet: isPro ? (state.video.controlnet || 'off') : 'off',
    control_media: isPro ? (state.video.controlMedia || '') : '',
    controlnet_strength: numOr(state.video.controlStrength, 1.0),
    controlnet_start: numOr(state.video.controlStart, 0.0),
    controlnet_end: numOr(state.video.controlEnd, 1.0),
    dials: isPro ? _serializeDials('video') : [],
    dual_pass_enabled: !!state.video.dualPass?.enabled,
    dual_pass_split_step: state.video.dualPass?.enabled ? Math.round(Number(state.video.dualPass.splitStep) || 0) : 0,
    dual_pass_sampler: state.video.dualPass?.sampler || 'euler',
    dual_pass_spark_mode: state.video.dualPass?.sparkMode || 'off',
    dual_pass_lora: state.video.dualPass?.enabled ? (state.video.dualPass.lora || 'none') : 'none',
    dual_pass_lora_strength: Number(state.video.dualPass?.loraStrength ?? 1.0),
    dual_pass_extra_loras: state.video.dualPass?.enabled ? (state.video.dualPass.extraLoras || []).filter(x => x && x.file).map(x => ({ ...x })) : [],
    ..._pqSharedV0521Fields('pv', isPro),
    extra_args: isPro ? document.getElementById('pvExtra').value : '',
    expert_override: isPro && expertOverride
  }));
}

export function buildVideoPayload(forSubmit = false) {
  return _pqBuildVideoPayload(forSubmit);
}

function _pqBuildImagePayload() {
  const isPro = mode === 'pro';
  const imgSub = state.image.submode || 'standard';
  const isImgInpaint = imgSub === 'inpaint';
  return _pqOverlayBeginnerPreset('image', {
    image_submode: imgSub,
    checkpoint: isPro ? document.getElementById('piCkpt').value : 'auto',
    lora: state.image.lora, lora_strength: state.image.loraStr,
    extra_loras: isPro ? _serializeExtraLoras('image') : [],
    image_vae: isPro ? document.getElementById('piImgVae').value : 'auto',
    text_encoder: isPro ? document.getElementById('piTextEnc').value : '',
    prompt: state.image.prompt,
    keep_raw_prompt: isPro ? document.getElementById('piKeepRaw').checked : false,
    aspect: state.image.aspect,
    megapixels: state.image.mp,
    size: state.image.aspect === 'custom' ? getActiveCanvasSize('image') : '',
    ref_images: state.image.refs.map(x => _formatRefWithModifiers(x)),
    canvas_path: isImgInpaint ? state.image.canvasPath : '',
    mask_path: isImgInpaint ? state.image.maskPath : '',
    mask_invert: isImgInpaint ? !!state.image.maskInvert : false,
    mask_grow: isImgInpaint ? (Number(state.image.maskGrow) || 0) : 0,
    mask_feather: isImgInpaint ? (Number(state.image.maskFeather) || 0) : 0,
    denoise: isImgInpaint ? (Number(state.image.denoise) || 0.75) : 0.75,
    diff_diffusion: isImgInpaint ? (state.image.diffDiffusion || 'auto') : 'auto',
    facefix: isImgInpaint ? !!state.image.facefix : false,
    refmods: _normalizeRefmodItems(state.image.refmods),
    steps: isPro ? Math.round(numOr(document.getElementById('piSteps').value, 0)) : 0,
    cfg: isPro ? (Number(document.getElementById('piCfg').value) || 1.0) : 1.0,
    seed: isPro ? Math.round(numOr(document.getElementById('piSeed').value, -1)) : -1,
    out_name: state.image.outName || '',
    batch_count: Number(state.image.batchCount) || 1,
    batch_seed_mode: state.image.batchSeedMode || 'random',
    ..._pqSharedUpscaleFields(state.image),
    color_match: state.image.colorMatch || 'off',
    dials: isPro ? _serializeDials('image') : [],
    ..._pqSharedV0521Fields('pi', isPro),
    extra_args: isPro ? document.getElementById('piExtra').value : '',
    expert_override: isPro && expertOverride
  });
}

function _pqValidateSwap() {
  if ((!state.swap.rolePath && !(state.swap.refmods || []).length) || !state.swap.vidPath) {
    return state.swap.engine === 'viggle_edit' ? '请先上传编辑参考图和待编辑原视频' : '请先上传角色参考图和原动作视频';
  }
  if (state.swap.engine === 'viggle_edit' && !state.swap.customPrompt.trim()) return '请输入视频编辑指令';
  return '';
}

function _pqValidateUpscale() {
  return !state.upscale.inputPath ? '请先选择或拖入要超分的视频或图片文件' : '';
}

function _pqValidateVideo() {
  const vsub = state.video.submode || 'standard';
  if (vsub === 'fl2va' && !state.video.firstPath && !state.video.lastPath) return '首尾帧模式请至少上传起始首帧或结束尾帧图';
  if (vsub === 'multiref') {
    if (mode === 'beginner' && !(state.video.multiItems || []).some(x => x.media_type === 'image' || !x.media_type)) return '已开启多图锁脸插件，请先上传至少 1 张人物参考图';
    if (!(state.video.multiItems || []).length && !(state.video.refmods || []).length && !state.video.firstPath && !state.video.lastPath) return '多参合拍模式请先添加至少 1 个参考素材、RefMod 或首尾帧';
  }
  if (vsub === 'inpaint') {
    const rfErr = validateVideoReframe(); if (rfErr) return rfErr;
    if (!state.video.canvasPath) return '局部重绘模式请先上传原视频底板 (--canvas)';
    if (state.video.facefix && !state.video.maskPath) return '开启局部精修 (--facefix) 请同时上传黑白遮罩 (--mask)';
  }
  if (vsub === 'extend' && !state.video.extendPath) return '视频续写模式请先上传前续视频片段 (--extend)';
  if (vsub === 'dub' && !state.video.dubPath) return '无损配音模式请先上传待配音原视频 (--dub)';
  if (vsub === 'shots') {
    if (!(state.video.shots || []).some(s => (s.prompt || '').trim())) return '请至少填写第 1 镜的分镜提示词';
  } else if (!(vsub === 'inpaint' && state.video.reframeMode !== 'classic') && !state.video.prompt.trim()) {
    return '请先输入画面与声音描述';
  }
  return '';
}

function _pqValidateImage() {
  if (state.image.submode === 'inpaint') {
    if (!state.image.canvasPath) return '局部重绘模式请先上传待修改底图 (--canvas)';
    if (state.image.facefix && !state.image.maskPath) return '开启 --facefix 局部精修请先上传黑白遮罩 (--mask)';
  }
  if (!(state.image.submode === 'inpaint' && state.image.facefix) && !state.image.prompt.trim()) return '请先输入生图提示词';
  return '';
}

export const FRONTEND_TASK_REGISTRY = Object.freeze({
  swap: {
    kind: 'swap',
    mediaKind: 'video',
    endpoint: '/api/generate/swap',
    defaultStep: DEFAULT_STEP.swap || 'ps-2',
    buildPayload: _pqBuildSwapPayload,
    validateSubmit: _pqValidateSwap,
  },
  video: {
    kind: 'video',
    mediaKind: 'video',
    endpoint: '/api/generate/video',
    defaultStep: DEFAULT_STEP.video || 'pv-2',
    buildPayload: _pqBuildVideoPayload,
    validateSubmit: _pqValidateVideo,
  },
  image: {
    kind: 'image',
    mediaKind: 'image',
    endpoint: '/api/generate/image',
    defaultStep: DEFAULT_STEP.image || 'pi-2',
    buildPayload: _pqBuildImagePayload,
    validateSubmit: _pqValidateImage,
  },
  upscale: {
    kind: 'upscale',
    mediaKind: 'media',
    endpoint: '/api/generate/upscale',
    defaultStep: DEFAULT_STEP.upscale || 'pu-1',
    buildPayload: _pqBuildUpscalePayload,
    validateSubmit: _pqValidateUpscale,
  },
});

export function buildTaskPayload(forSubmit = false) {
  const entry = FRONTEND_TASK_REGISTRY[task] || FRONTEND_TASK_REGISTRY.image;
  return entry.buildPayload(forSubmit);
}

export function renderModelReadiness(result) {
  modelReadiness = result;
  const ready = Boolean(result?.ready);
  const reasons = result?.reasons || [];
  for (const prefix of ['b', 'p']) {
    const panel = document.getElementById(prefix + 'ModelReadiness');
    if (!panel) continue;
    panel.classList.toggle('is-blocked', reasons.length > 0);
    const message = panel.querySelector('span');
    if (message) message.textContent = ready ? '当前模式模型已就绪' : (reasons.join('；') || '正在检查当前模式的模型…');
    panel.querySelector('button')?.classList.toggle('hidden', ready || !reasons.length);
    for (const id of [prefix + 'Cta', prefix + 'QueueAdd']) {
      const button = document.getElementById(id);
      if (button) button.disabled = !ready;
    }
  }
}

export function openModelReadinessDetails() {
  openModal('modelsModal');
  const fold = document.getElementById('mgrDetailsFold');
  if (fold) fold.open = true;
}

let _pqWorkspaceEpoch = 0;
let _pqPendingConfirm = null;

export function invalidatePendingPreflight() {
  _pqWorkspaceEpoch += 1;
  _pqPendingConfirm = null;
}

function _pqFreezeSubmission(queueMode = false) {
  const frozenTask = task;
  const frozenMode = mode;
  const frozenEntry = FRONTEND_TASK_REGISTRY[frozenTask] || FRONTEND_TASK_REGISTRY.image;
  const validationErr = frozenEntry.validateSubmit ? frozenEntry.validateSubmit() : '';
  const previewParams = frozenEntry.buildPayload(false);
  const submitParams = frozenEntry.buildPayload(true);
  return {
    task: frozenTask,
    mode: frozenMode,
    entry: frozenEntry,
    validationErr,
    previewParams,
    submitParams,
    submitBodyStr: JSON.stringify(submitParams),
    queueMode: !!queueMode,
    epoch: _pqWorkspaceEpoch,
  };
}

export function schedulePreview(immediate = false) {
  invalidatePendingPreflight();
  updateStepSummaries();
  if (_workspacePrefsReady) saveWorkspacePrefs();
  if (appStatus) {
    const p = buildTaskPayload(false);
    const key = JSON.stringify([task, appStatus.config?.models_dir, p.swap_engine, p.video_submode, p.reframe_mode,
      p.image_submode, p.checkpoint, p.lora, p.lora2, p.extra_loras, p.text_encoder, p.image_vae, p.upscaler]);
    if (key !== readinessKey) {
      readinessKey = key;
      renderModelReadiness(null);
    }
  }
  ++previewSeq;
  clearTimeout(previewTimer);
  previewTimer = setTimeout(runLivePreview, immediate ? 15 : 130);
}

export function updateCli() {
  schedulePreview();
}

function _pqPatchExtraLoras(kind, patch) {
  if (Array.isArray(patch.extra_loras)) {
    state[kind].extraLoras = patch.extra_loras.map(x => ({ ...x }));
    renderExtraLoras(kind);
  }
  if (patch.extra_lora_mode != null && Array.isArray(state[kind].extraLoras)) {
    state[kind].extraLoras.forEach(x => { if (x.mode === 'fold' || x.mode === 'auto') x.mode = patch.extra_lora_mode; });
    renderExtraLoras(kind);
  }
}

function _pqPatchChainedUpscaler(kind, patch, withInterval = true) {
  if (patch.upscaler != null) syncChainedUpscale(kind, 'upscaler', patch.upscaler);
  if (patch.upscaler_scale != null) syncChainedUpscale(kind, 'scale', patch.upscaler_scale);
  if (patch.upscaler_quant != null) syncChainedUpscale(kind, 'quant', patch.upscaler_quant);
  if (patch.upscaler_detail != null) syncChainedUpscale(kind, 'detail', patch.upscaler_detail);
  if (withInterval && patch.upscaler_interval != null) syncChainedUpscale(kind, 'interval', patch.upscaler_interval);
  if (patch.upscaler_color_fix != null) syncChainedUpscale(kind, 'colorFix', patch.upscaler_color_fix);
  if (patch.upscaler_tile != null) syncChainedUpscale(kind, 'tile', patch.upscaler_tile);
}

function _pqPatchLatentUpscaler(kind, px, patch) {
  if (patch.latent_upscaler != null) syncLatentUpscale(kind, 'latentUpscaler', patch.latent_upscaler);
  if (patch.latent_upscaler_mode != null) { _pqSetVal(px + 'LuMode', patch.latent_upscaler_mode); syncLatentUpscale(kind, 'mode', patch.latent_upscaler_mode); }
  if (patch.latent_upscaler_s1 != null) { _pqSetVal(px + 'LuS1', patch.latent_upscaler_s1 || ''); syncLatentUpscale(kind, 's1', patch.latent_upscaler_s1); }
  if (patch.latent_upscaler_s2 != null) { _pqSetVal(px + 'LuS2', patch.latent_upscaler_s2 || ''); syncLatentUpscale(kind, 's2', patch.latent_upscaler_s2); }
  if ('latent_upscaler_split_sigma' in patch) { _pqSetVal(px + 'LuSplitSigma', patch.latent_upscaler_split_sigma ?? ''); syncLatentUpscale(kind, 'splitSigma', patch.latent_upscaler_split_sigma ?? ''); }
  if (patch.latent_upscaler_denoise != null) { _pqSetVal(px + 'LuDenoise', patch.latent_upscaler_denoise); syncLatentUpscale(kind, 'denoise', patch.latent_upscaler_denoise); }
  if (patch.latent_upscaler_size != null) { _pqSetVal(px + 'LuSize', patch.latent_upscaler_size); syncLatentUpscale(kind, 'size', patch.latent_upscaler_size); }
  if (patch.latent_upscaler_scale != null) { _pqSetVal(px + 'LuScaleSel', String(patch.latent_upscaler_scale)); syncLatentUpscale(kind, 'scaleSel', patch.latent_upscaler_scale); }
  if (patch.latent_upscaler_steps != null) { _pqSetVal(px + 'LuSteps', String(patch.latent_upscaler_steps)); syncLatentUpscale(kind, 'steps', patch.latent_upscaler_steps); }
}

function _pqPatchV0521Fields(px, patch) {
  if (patch.guidance != null) {
    const g = String(patch.guidance).trim();
    _pqSetVal(px + 'Guidance', (g.toLowerCase() === 'off' || g.toLowerCase() === 'none') ? '' : g);
    if (px === 'pv') state.video.proCustomized = true;
  }
  if (patch.slg != null) {
    const s = String(patch.slg).trim();
    _pqSetVal(px + 'Slg', (s.toLowerCase() === 'off' || s.toLowerCase() === 'none') ? '' : s);
    if (px === 'pv') state.video.proCustomized = true;
  }
  if (patch.refiner_residency != null) _pqSetVal(px + 'RefinerRes', String(patch.refiner_residency || 'auto'));
  if (patch.metadata_mode != null) _pqSetVal(px + 'MetaMode', String(patch.metadata_mode || 'embed'));
}

export async function applyFixPatch(patch) {
  if (!patch || typeof patch !== 'object') return;
  if (patch.recipe_id) {
    applyRecipe(patch.recipe_id, { preserveCanvas: true });
    return;
  }
  if (task === 'upscale') {
    if (patch.upscaler != null) syncUpscaleField('upscaler', patch.upscaler);
    if (patch.scale != null || patch.upscaler_scale != null) syncUpscaleField('scale', patch.scale ?? patch.upscaler_scale);
    if (patch.quant != null || patch.upscaler_quant != null) syncUpscaleField('quant', patch.quant ?? patch.upscaler_quant);
    if (patch.tile != null || patch.upscaler_tile != null) syncUpscaleField('tile', patch.tile ?? patch.upscaler_tile);
    if (patch.tile_overlap != null) syncUpscaleField('tileOverlap', patch.tile_overlap);
    if (patch.overlap != null) syncUpscaleField('overlap', patch.overlap);
    if (patch.batch_size != null) syncUpscaleField('batchSize', patch.batch_size);
    if (patch.noise != null) syncUpscaleField('noise', patch.noise);
    if (patch.detail != null) syncUpscaleField('detail', patch.detail);
    if (patch.interval != null) syncUpscaleField('interval', patch.interval);
    if (patch.color_fix != null) syncUpscaleField('colorFix', patch.color_fix);
    if (patch.extra_args != null) _pqSetVal('puExtra', patch.extra_args);
  } else if (task === 'video') {
    [
      ['checkpoint', 'pvCkpt'], ['dit_quant', 'pvDitQuant'], ['attn_quant', 'pvAttnQuant'],
      ['vae_enc_quant', 'pvVaeEnc'], ['vae_dec_quant', 'pvVaeDec'], ['ref_cache', 'pvRefCache'],
      ['lora_mode', 'pvLoraMode'], ['lora2', 'pvLora2'], ['dwd_adapter', 'pvDwd'],
    ].forEach(([k, id]) => { if (patch[k] != null) _pqSetVal(id, patch[k]); });
    _pqPatchExtraLoras('video', patch);
    refreshCompatibilitySelects();
    if (patch.lora != null) syncVidField('lora', patch.lora, { skipAlign: true });
    [
      ['sampler', 'pvSampler'], ['steps', 'pvSteps'], ['knots', 'pvKnots'],
      ['shift', 'pvShift'], ['step_cache', 'pvStepCache'], ['spectral', 'pvSpectral'], ['spark_mode', 'pvSpark'],
    ].forEach(([k, id]) => { if (patch[k] != null) { _pqSetVal(id, patch[k]); state.video.proCustomized = true; } });
    if (patch.spectral != null) state.video.spectral = String(patch.spectral);
    if (patch.cfg != null) {
      _pqSetVal('pvCfg', patch.cfg);
      document.getElementById('pvNegWrap').classList.toggle('hidden', Number(patch.cfg) <= 1);
      state.video.proCustomized = true;
    }
    if ('spark_tau' in patch) _pqSetVal('pvTau', patch.spark_tau ?? '');
    if ('spark_warmup' in patch) _pqSetVal('pvWarm', patch.spark_warmup ?? '');
    if ('spark_min_rows' in patch) _pqSetVal('pvMinRows', patch.spark_min_rows ?? '');
    if (patch.window_mode != null) {
      _pqSetVal('pvWinMode', patch.window_mode);
      document.getElementById('pvWinManualRow').classList.toggle('hidden', patch.window_mode !== 'manual');
    }
    if (patch.window_frames != null) _pqSetVal('pvWinF', patch.window_frames);
    if (patch.window_overlap != null) _pqSetVal('pvWinO', patch.window_overlap);
    if (patch.window_blend != null) _pqSetVal('pvWinBlend', patch.window_blend);
    if (patch.denoise != null) syncInpaintField('video', 'denoise', patch.denoise);
    if (patch.aspect != null) syncVidField('aspect', patch.aspect);
    if (patch.size != null) {
      const pair = _parseSizePairJs(patch.size, 2560);
      if (pair) { state.video.customW = pair[0]; state.video.customH = pair[1]; syncVidField('aspect', 'custom'); }
    }
    if (patch.mp != null) syncVidField('mp', patch.mp);
    if (patch.seconds != null) {
      const s = String(patch.seconds);
      if (['2.5', '3', '5', '10', '15', '20', '30', '45', '60', '90', '120'].includes(s)) onVidDurPreset('p', s);
      else { onVidDurPreset('p', 'custom'); syncVidField('seconds', patch.seconds, { keepCustom: true }); }
    }
    if (patch.audio_mode != null) syncVidField('audio', patch.audio_mode);
    if (patch.video_submode != null) setVidSubmode(patch.video_submode);
    if (patch.extend_soft != null) syncExtendField('soft', !!patch.extend_soft);
    if (patch.extend_frames != null) syncExtendField('frames', patch.extend_frames);
    if ('extend_at' in patch) syncExtendField('at', patch.extend_at ?? '');
    if (patch.extend_no_audio != null) syncExtendField('noAudio', !!patch.extend_no_audio);
    if (patch.dub_video === '') clearVidDub();
    if (patch.extend_clip === '') clearVidExtend();
    _pqPatchV0521Fields('pv', patch);
    _pqPatchChainedUpscaler('video', patch, true);
    _pqPatchLatentUpscaler('video', 'pv', patch);
    if (patch.controlnet != null) syncControlField('video', 'controlnet', patch.controlnet);
    if (patch.control_media != null && !patch.control_media) clearControlMedia('video');
    if (patch.controlnet_strength != null) { _pqSetVal('pvCnStr', patch.controlnet_strength); syncControlField('video', 'strength', patch.controlnet_strength); }
    if (patch.controlnet_start != null) { _pqSetVal('pvCnStart', patch.controlnet_start); syncControlField('video', 'start', patch.controlnet_start); }
    if (patch.controlnet_end != null) { _pqSetVal('pvCnEnd', patch.controlnet_end); syncControlField('video', 'end', patch.controlnet_end); }
    if (Array.isArray(patch.dials)) { state.video.dials = []; renderDialList('video'); }
    if (patch.spark_reblock_reuse != null) syncSparkReblockReuse('video', patch.spark_reblock_reuse);
    if (patch.ai_split_beats != null) await aiVideoPrompt(null, { forceBeats: Number(patch.ai_split_beats) });
    if (patch.extra_args != null) _pqSetVal('pvExtra', patch.extra_args);
    if (state.video.proCustomized && activeRecipeId) {
      activeRecipeId = '';
      renderRecipePills();
      syncBeginnerRecipeSelect();
      updateBeginnerSyncBanner();
    }
    drawSig();
  } else if (task === 'swap') {
    if (patch.swap_engine != null) setSwapEngine(patch.swap_engine, { preserveCkpt: patch.checkpoint == null, preserveMp: true, silent: true });
    [
      ['checkpoint', 'psCkpt'], ['dit_quant', 'psDitQuant'], ['attn_quant', 'psAttnQuant'],
      ['vae_dec_quant', 'psVaeDec'], ['ref_cache', 'psRefCache'],
    ].forEach(([k, id]) => { if (patch[k] != null) _pqSetVal(id, patch[k]); });
    if (patch.pins != null) syncSwapField('pins', patch.pins);
    if (patch.duration_mode != null) syncSwapField('dur', patch.duration_mode);
    if (patch.keyframe_until != null) syncSwapField('keyframeUntil', patch.keyframe_until);
    if (patch.ref_mask != null) {
      state.swap.maskPath = String(patch.ref_mask || '');
      document.getElementById('psMaskClr')?.classList.toggle('hidden', !state.swap.maskPath);
      const mBtn = document.getElementById('psMaskBtn');
      if (mBtn) mBtn.textContent = _shotBaseName(state.swap.maskPath) || '上传黑白遮罩 (可选)';
    }
    refreshCompatibilitySelects();
    if (patch.lora != null) syncSwapField('lora', patch.lora);
    _pqPatchExtraLoras('swap', patch);
    [
      ['lora_mode', 'psLoraMode'], ['lora2', 'psLora2'], ['ref_tokens', 'psRefTokens'],
      ['steps', 'psSteps'], ['cfg', 'psCfg'], ['sampler', 'psSampler'], ['knots', 'psKnots'],
      ['shift', 'psShift'], ['step_cache', 'psStepCache'], ['spectral', 'psSpectral'], ['spark_mode', 'psSpark'],
    ].forEach(([k, id]) => { if (patch[k] != null) _pqSetVal(id, patch[k]); });
    if (patch.spectral != null) state.swap.spectral = String(patch.spectral);
    if ('spark_tau' in patch) _pqSetVal('psTau', patch.spark_tau ?? '');
    if ('spark_warmup' in patch) _pqSetVal('psWarm', patch.spark_warmup ?? '');
    if ('spark_min_rows' in patch) _pqSetVal('psMinRows', patch.spark_min_rows ?? '');
    if (patch.window_mode != null) {
      _pqSetVal('psWinMode', patch.window_mode);
      document.getElementById('psWinManualRow').classList.toggle('hidden', patch.window_mode !== 'manual');
    }
    if (patch.window_frames != null) _pqSetVal('psWinF', patch.window_frames);
    if (patch.window_overlap != null) _pqSetVal('psWinO', patch.window_overlap);
    if (patch.window_blend != null) _pqSetVal('psWinBlend', patch.window_blend);
    if (patch.aspect != null) syncSwapField('aspect', patch.aspect);
    if (patch.size != null) {
      const pair = _parseSizePairJs(patch.size, 2560);
      if (pair) { state.swap.customW = pair[0]; state.swap.customH = pair[1]; syncSwapField('aspect', 'custom'); }
    }
    if (patch.mp != null) syncSwapField('mp', patch.mp);
    _pqPatchChainedUpscaler('swap', patch, true);
    _pqPatchLatentUpscaler('swap', 'ps', patch);
    if (patch.controlnet != null) syncControlField('swap', 'controlnet', patch.controlnet);
    if (patch.control_media != null && !patch.control_media) clearControlMedia('swap');
    if (Array.isArray(patch.dials)) { state.swap.dials = []; renderDialList('swap'); }
    if (patch.spark_reblock_reuse != null) syncSparkReblockReuse('swap', patch.spark_reblock_reuse);
    _pqPatchV0521Fields('ps', patch);
    if (patch.extra_args != null) _pqSetVal('psExtra', patch.extra_args);
  } else {
    if (patch.aspect != null) syncImgField('aspect', patch.aspect);
    if (patch.megapixels != null) syncImgField('mp', patch.megapixels);
    if (patch.size != null) {
      const pair = _parseSizePairJs(patch.size, 6144);
      if (pair) { state.image.customW = pair[0]; state.image.customH = pair[1]; syncImgField('aspect', 'custom'); }
    }
    if (patch.checkpoint != null) _pqSetVal('piCkpt', patch.checkpoint);
    if (patch.denoise != null) syncInpaintField('image', 'denoise', patch.denoise);
    if (patch.facefix != null) syncInpaintField('image', 'facefix', !!patch.facefix);
    if (patch.diff_diffusion != null) syncInpaintField('image', 'diffDiffusion', patch.diff_diffusion);
    refreshCompatibilitySelects();
    if (patch.lora != null) syncImgField('lora', patch.lora);
    _pqPatchExtraLoras('image', patch);
    [
      ['steps', 'piSteps'], ['cfg', 'piCfg'], ['sampler', 'piSampler'], ['knots', 'piKnots'],
      ['dit_quant', 'piDitQuant'], ['attn_quant', 'piAttnQuant'], ['vae_dec_quant', 'piVaeDec'],
    ].forEach(([k, id]) => { if (patch[k] != null) _pqSetVal(id, patch[k]); });
    updateImgEngineBadge();
    _pqPatchChainedUpscaler('image', patch, true);
    _pqPatchV0521Fields('pi', patch);
    if (patch.extra_args != null) _pqSetVal('piExtra', patch.extra_args);
  }
  if (mode === 'beginner' && state[task]?.activePreset?.params) {
    const ap = state[task].activePreset;
    const nextParams = { ...ap.params };
    [
      'checkpoint', 'dit_quant', 'attn_quant', 'vae_dec_quant',
      'lora', 'lora_strength', 'lora2', 'lora2_strength', 'lora_mode', 'dwd_adapter',
      'mp', 'megapixels',
      'latent_upscaler', 'latent_upscaler_mode', 'latent_upscaler_scale', 'latent_upscaler_denoise',
      'upscaler', 'upscaler_scale', 'upscaler_detail', 'upscaler_color_fix', 'upscaler_tile',
      'refiner_residency', 'metadata_mode',
      'steps', 'sampler', 'knots', 'shift', 'cfg',
      'spark_mode', 'spark_reblock_reuse', 'ref_cache', 'step_cache',
      'spectral', 'window_mode', 'denoise', 'audio_mode',
      'swap_engine', 'video_submode', 'pins', 'keyframe_until',
    ].forEach(k => {
      if (patch[k] !== undefined) nextParams[k] = patch[k];
    });
    ['spark_tau', 'spark_warmup', 'spark_min_rows'].forEach(k => {
      if (k in patch) nextParams[k] = patch[k];
    });
    if (Array.isArray(patch.extra_loras)) nextParams.extra_loras = patch.extra_loras.map(x => ({ ...x }));
    ap.params = nextParams;
    if (state[task].begPlugins) {
      if (patch.latent_upscaler != null) state[task].begPlugins.latent = patch.latent_upscaler !== 'off';
      if (patch.upscaler != null) state[task].begPlugins.pixel = patch.upscaler !== 'off';
    }
    invokeAction('renderBeginnerPresetDocks');
  }
  if (!(task === 'video' && aiVidPromptFailed)) toast('已一键修复参数冲突');
  aiVidPromptFailed = false;
  schedulePreview(true);
}

export function renderConflictsAndVram(plan) {
  lastPreviewPlan = plan;
  updateAutoRecipeLabel();
  updateStepSummaries();
  const out = document.getElementById('pCliOut');
  if (out && plan.cmd_display) out.textContent = plan.cmd_display;

  // Render VRAM bar identically in Beginner & Pro
  const vp = plan.vram_plan || {};
  const bar = document.getElementById(mode === 'beginner' ? 'bOomBar' : 'pOomBar');
  const txt = document.getElementById(mode === 'beginner' ? 'bOomTxt' : 'pOomTxt');
  const pol = document.getElementById(mode === 'beginner' ? 'bOomPolicy' : 'pOomPolicy');
  const fix = document.getElementById(mode === 'beginner' ? 'bOomFix' : 'pOomFix');
  if (bar && txt) {
    bar.className = 'oom-bar' + (vp.level === 'err' ? ' err' : (vp.level === 'warn' ? ' warn' : ''));
    txt.textContent = vp.summary || '硬件就绪';
    if (pol) {
      const polText = String(vp.active_policy_summary || '').trim();
      pol.textContent = polText;
      pol.classList?.toggle('hidden', !polText);
    }
    if (fix) fix.classList.toggle('hidden', !(vp.commit_tight || vp.stream_floor_tight || (vp.level === 'warn' && vp.anti_wddm_triggered && task !== 'image')));
  }
  if (task === 'video' || task === 'swap') {
    _refreshRefineStepsHint(task, plan.latent_upscaler_meta || null);
  }

  // Render L0-L6 conflicts in BOTH Beginner & Pro boxes
  const conflicts = plan.conflicts || [];
  applyFieldHighlights(conflicts);
  enforceManualFoolproofing();
  const box = document.getElementById(mode === 'beginner' ? 'bConflictBox' : 'pConflictBox');
  const otherBox = document.getElementById(mode === 'beginner' ? 'pConflictBox' : 'bConflictBox');
  if (otherBox) otherBox.classList.add('hidden');
  if (box) {
    if (!conflicts.length) {
      box.classList.add('hidden');
      box.innerHTML = '';
    } else {
      box.classList.remove('hidden');
      box.innerHTML = conflicts.map((c, idx) => {
        const cls = c.severity === 'error' ? 'err' : (c.severity === 'warn' ? 'warn' : 'info');
        const icon = c.severity === 'error' ? '⛔' : (c.severity === 'warn' ? '⚠' : 'ℹ');
        const hasFix = c.fix_label && c.fix_patch && Object.keys(c.fix_patch).length > 0;
        return `<div class="conflict-item ${cls}">
          <div class="conflict-msg"><span class="layer-tag mono">${esc(c.layer || 'L3')}</span><span>${icon} ${esc(c.message)}</span></div>
          ${hasFix ? `<button class="btn btn-sm" onclick="applyFixPatch(lastPreviewPlan.conflicts[${idx}].fix_patch)">${esc(c.fix_label)}</button>` : ''}
        </div>`;
      }).join('');
    }
  }
}

export async function runLivePreview() {
  if (!appStatus) return;
  clearTimeout(previewTimer);
  const seq = ++previewSeq;
  try {
    const plan = await fetchWithAbort('preview-cmd', '/api/preview-cmd', {
      method: 'POST',
      body: JSON.stringify({ task, mode, params: buildTaskPayload(false) })
    });
    if (seq !== previewSeq) return;
    renderConflictsAndVram(plan);
    renderModelReadiness(plan.readiness);
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    if (seq === previewSeq) renderModelReadiness({ ready: false, reasons: ['模型检查暂不可用，请刷新后重试'] });
  }
}

export function openPreflightModal(plan, targetTask = task) {
  preflightPlan = plan;
  const eff = plan.effective || {};
  const vp = plan.vram_plan || {};
  const conflicts = plan.conflicts || [];
  const hasErr = !!plan.has_errors;
  const hasFixable = conflicts.some(c => c.fix_patch && Object.keys(c.fix_patch).length > 0);

  document.getElementById('pfTitle').textContent = hasErr
    ? '⛔ 运行前最终参数检查：发现阻断冲突'
    : (plan.has_warnings ? '⚠ 运行前最终参数检查：发现风险 / 自动保护提醒' : '✅ 参数体检通过，可立即运行');
  document.getElementById('pfSub').textContent = hasErr
    ? '以下参数冲突会导致引擎报错、画质崩坏或严重降速，请先一键修复后再启动。'
    : (plan.has_warnings ? '未发现阻断性错误，但检测到性能/显存风险提示，建议一键优化或确认后继续。' : '所有 L0–L6 优先级规则与显存安全线已全部通过！');

  // Standalone upscale renders only clean upscaler chips
  const chips = targetTask === 'upscale'
    ? [
        ...(eff.gpu_count > 1 || eff.gpu_device > 0 ? [`GPU #${eff.gpu_device}`] : []),
        `独立超分: ${eff.upscaler || 'relayvsr'}`,
        ...(eff.scale ? [`${Number(eff.scale)}×`] : []),
        ...(eff.gpu_limit > 0 ? [`GPU上限: ${eff.gpu_limit}%`] : []),
        eff.vram_budget ? `按块流式: ${eff.vram_budget}` : '全块常驻',
      ]
    : [
        ...(eff.gpu_count > 1 || eff.gpu_device > 0 ? [`GPU #${eff.gpu_device}`] : []),
        ...(eff.swap_engine === 'viggle_swap' ? ['Viggle Remake 换人 (6步)'] : (eff.swap_engine === 'viggle_edit' ? ['Viggle Remake 编辑 (6步)'] : [])),
        ...(eff.pins ? [`Pins: ${eff.pins}`] : []),
        ...(eff.attn_quant === 'fp4' ? ['Attn: FP4 (50系)'] : []),
        ...(eff.ref_cache && eff.ref_cache !== 'off' ? [`RefCache: ${eff.ref_cache}`] : []),
        `底座: ${eff.checkpoint || 'auto'}`,
        `LoRA: ${eff.lora || 'none'}`,
        ...(eff.step_desc ? [`步数: ${eff.step_desc}`] : []),
        `画布: ${eff.size || '-'} · ${eff.frames || 1}f`,
        ...(eff.video_submode === 'shots' && eff.shots_count ? [`故事板连拍: ${eff.shots_count} 镜`] : []),
        ...((eff.refmods || []).length ? [`RefMod: ${eff.refmods.length}`] : []),
        ...(eff.gpu_limit > 0 ? [`GPU上限: ${eff.gpu_limit}%`] : []),
        eff.use_window ? `分窗: ${eff.actual_windows || 2}窗 (${eff.window_frames}/${eff.window_overlap}f)` : '单次整段直出',
        eff.vram_budget ? `按块流式: ${eff.vram_budget}` : '全块常驻',
        ...(eff.upscaler && eff.upscaler !== 'off' ? [`超分: ${eff.upscaler_family === 'relayvsr' ? 'RelayVSR' : 'SeedVR2'} (串联)`] : []),
      ];
  document.getElementById('pfSnap').innerHTML = chips.map(t => `<span class="pf-chip">${esc(t)}</span>`).join('');

  const listEl = document.getElementById('pfList');
  if (!conflicts.length) {
    listEl.innerHTML = `<div class="conflict-item info"><div class="conflict-msg"><span class="layer-tag mono">OK</span><span>✅ 全部参数无冲突，已通过实时显存体检。</span></div></div>`;
  } else {
    listEl.innerHTML = conflicts.map((c, idx) => {
      const cls = c.severity === 'error' ? 'err' : (c.severity === 'warn' ? 'warn' : 'info');
      const icon = c.severity === 'error' ? '⛔' : (c.severity === 'warn' ? '⚠' : 'ℹ');
      const hasFix = c.fix_label && c.fix_patch && Object.keys(c.fix_patch).length > 0;
      return `<div class="conflict-item ${cls}">
        <div class="conflict-msg"><span class="layer-tag mono">${esc(c.layer || 'L3')}</span><span>${icon} ${esc(c.message)}</span></div>
        ${hasFix ? `<button class="btn btn-sm" onclick="preflightFixOne(${idx})">${esc(c.fix_label)}</button>` : ''}
      </div>`;
    }).join('');
  }

  const pfBar = document.getElementById('pfVramBar');
  pfBar.className = 'oom-bar' + (vp.level === 'err' ? ' err' : (vp.level === 'warn' ? ' warn' : ''));
  document.getElementById('pfVramTxt').textContent = vp.summary || '硬件就绪';
  document.getElementById('pfBtnFixAll').classList.toggle('hidden', !hasFixable);
  const btnProceed = document.getElementById('pfBtnProceed');
  btnProceed.classList.toggle('hidden', hasErr);
  btnProceed.textContent = plan.has_warnings ? '知晓风险，继续运行' : '立即开始运行';

  openModal('preflightModal');
}

export async function preflightRecheck() {
  const frozen = _pqFreezeSubmission(pendingQueueMode);
  const pre = await callApiJson('/api/preview-cmd', {
    method: 'POST',
    body: JSON.stringify({ task: frozen.task, mode: frozen.mode, fresh: true, params: frozen.previewParams })
  });
  if (task !== frozen.task || mode !== frozen.mode || _pqWorkspaceEpoch !== frozen.epoch) {
    toast('工作区或参数已变更，已取消旧的预检结果');
    return;
  }
  renderConflictsAndVram(pre);
  _pqPendingConfirm = { ...frozen, plan: pre };
  openPreflightModal(pre, frozen.task);
}

export async function preflightFixOne(idx) {
  const patch = preflightPlan?.conflicts?.[idx]?.fix_patch;
  if (!patch) return;
  await applyFixPatch(patch);
  await preflightRecheck();
}

export async function preflightFixAll() {
  const conflicts = preflightPlan?.conflicts || [];
  let applied = 0;
  for (const c of conflicts) {
    if (c.fix_patch && Object.keys(c.fix_patch).length > 0) {
      await applyFixPatch(c.fix_patch);
      applied++;
    }
  }
  if (applied) await preflightRecheck();
}

export function confirmPreflightRun() {
  closeModal('preflightModal');
  const token = _pqPendingConfirm;
  _pqPendingConfirm = null;
  if (!token) {
    submitGeneration(false, pendingQueueMode);
    return;
  }
  const curBodyStr = JSON.stringify(token.entry.buildPayload(true));
  if (
    task !== token.task
    || mode !== token.mode
    || _pqWorkspaceEpoch !== token.epoch
    || curBodyStr !== token.submitBodyStr
  ) {
    toast('工作区或参数已变更，正在重新检查后提交');
    submitGeneration(false, pendingQueueMode);
    return;
  }
  submitGeneration(true, token.queueMode, token);
}

const _GEN_BTN_IDS = ['bCta', 'pCta', 'bQueueAdd', 'pQueueAdd'];
let _genBtnSnapshot = null;

function _setGenerateButtonsBusy(busy, queueMode = false, label = '') {
  if (busy) {
    if (!_genBtnSnapshot) {
      _genBtnSnapshot = {};
      _GEN_BTN_IDS.forEach(id => {
        const el = document.getElementById(id);
        if (el) _genBtnSnapshot[id] = { text: el.textContent, disabled: el.disabled };
      });
    }
    const targetIds = queueMode ? ['bQueueAdd', 'pQueueAdd'] : ['bCta', 'pCta'];
    _GEN_BTN_IDS.forEach(id => {
      const el = document.getElementById(id);
      if (!el) return;
      el.disabled = true;
      el.setAttribute('aria-busy', 'true');
      const isTarget = targetIds.includes(id);
      el.classList.toggle('is-submitting', isTarget);
      if (isTarget && label) el.textContent = label;
    });
    return;
  }
  const snap = _genBtnSnapshot;
  _genBtnSnapshot = null;
  _GEN_BTN_IDS.forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.remove('is-submitting');
    el.removeAttribute('aria-busy');
    if (snap && snap[id]) {
      el.textContent = snap[id].text;
      el.disabled = snap[id].disabled;
    }
  });
  if (modelReadiness && typeof renderModelReadiness === 'function') renderModelReadiness(modelReadiness);
}

export async function submitGeneration(skipWarningConfirm = false, queueMode = false, confirmedToken = null) {
  if (_submittingGen) {
    toast('正在提交任务，请稍候…');
    return;
  }
  if (!modelReadiness?.ready) return toast(modelReadiness?.reasons?.[0] || '正在检查当前模式的模型');
  const effQueueMode = !!(confirmedToken ? confirmedToken.queueMode : queueMode);
  _submittingGen = true;
  pendingQueueMode = effQueueMode;
  try {
    const frozen = confirmedToken || _pqFreezeSubmission(queueMode);
    if (frozen.validationErr) {
      if (frozen.mode === 'pro') expandStep(frozen.entry.defaultStep);
      return toast(frozen.validationErr);
    }
    if (task !== frozen.task || mode !== frozen.mode || _pqWorkspaceEpoch !== frozen.epoch) {
      return toast('工作区或参数已变更，已取消旧的提交');
    }

    _setGenerateButtonsBusy(true, effQueueMode, '正在预检参数…');

    // Mandatory fresh pre-flight parameter & real-time VRAM check before every launch
    const pre = await callApiJson('/api/preview-cmd', {
      method: 'POST',
      body: JSON.stringify({ task: frozen.task, mode: frozen.mode, fresh: true, params: frozen.previewParams })
    });
    if (task !== frozen.task || mode !== frozen.mode || _pqWorkspaceEpoch !== frozen.epoch) {
      toast('工作区或参数已变更，已取消旧的提交预检');
      return;
    }
    renderConflictsAndVram(pre);
    const popupOnWarn = !!appStatus?.config?.preflight_warn_popup;
    if (pre.has_errors || (pre.has_warnings && popupOnWarn && !skipWarningConfirm)) {
      _pqPendingConfirm = { ...frozen, plan: pre };
      openPreflightModal(pre, frozen.task);
      return;
    }

    _setGenerateButtonsBusy(true, effQueueMode, effQueueMode ? '正在加入队列…' : '正在提交生成…');

    const wasBusy = !!(queueSnap?.active || appStatus?.task?.running || (!queueSnap?.paused && (queueSnap?.pending_count || 0) > 0));
    const res = await callApiJson(frozen.entry.endpoint, { method: 'POST', body: frozen.submitBodyStr });
    if (res?.queue) applyQueueSnapshot(res.queue);
    if (res?.auto_shutdown) applyAutoShutdownSnapshot(res.auto_shutdown);
    if (res?.auto_shutdown?.cancel_failed || res?.auto_shutdown_warning) {
      toast(`⚠️ ${res.auto_shutdown_warning || `新任务已入队，但撤销系统定时关机失败：${res.auto_shutdown?.command_error || '请立即重试取消'}`}`);
    }
    loadPromptBank();
    if (!sseSource) callStartTaskWatch(wasBusy);
    const added = Number(res?.queued || 1);
    if (added > 1 || frozen.queueMode || wasBusy) {
      toast(`已加入批量队列（新增 ${added} 项，队列共 ${res?.queue?.total_queued || added} 项）`);
    } else {
      toast('已开始生成，任务已进入执行中');
    }
  } catch (err) {
    toast(err.message);
  } finally {
    _submittingGen = false;
    _setGenerateButtonsBusy(false);
  }
}

registerActions({
  FRONTEND_TASK_REGISTRY,
  loadStatus, loadRecipes, showRecipeHover, renderRecipePills, deleteSelectedCustomRecipe,
  applyRecipe, saveCurrentAsRecipe, deleteRecipe, invalidateParsedComfy, parseComfyJson,
  saveParsedComfyRecipe, buildTaskPayload, renderModelReadiness, openModelReadinessDetails,
  schedulePreview, updateCli, applyFixPatch, renderConflictsAndVram, runLivePreview,
  openPreflightModal, preflightRecheck, preflightFixOne, preflightFixAll, confirmPreflightRun,
  invalidatePendingPreflight,
  submitGeneration,
  buildSwapPayload, buildVideoPayload,
});
Object.assign(globalThis, { FRONTEND_TASK_REGISTRY });
