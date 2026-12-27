/* ============================================================================
 * Tela Studio System Modals: ModalHost, Prompt Expand/Guide, Model Manager,
 * GPU Switcher, Storage Dedup, Settings + LAN MCP, & Self-Updater
 * ========================================================================== */

import {
  store,
  state,
  downloadStateLabels,
  MODEL_DOWNLOAD_SOURCE_NAMES,
} from '../core/store-schema.js';
import {
  esc,
  toast,
  setTxt,
  registerActions,
  syncThemeControls,
} from '../core/binding-actions.js';
import {
  callApiJson,
  scrollTermToBottom,
  renderDownloadSummary,
  callStartTaskWatch,
} from '../core/api-stream.js';

function _getI18n() {
  return typeof I18n !== 'undefined' ? I18n : globalThis.I18n;
}

export function openModal(id) {
  try {
    if (id === 'modelsModal') renderModelManager();
    if (id === 'settingsModal') fillSettingsModal();
    if (id === 'updateModal') {
      renderUpdateModal();
      if (!store.updateInfo?.checked_at && !store.updateChecking) checkStudioUpdate(false, { silent: true });
    }
  } catch (err) {
    console.error('[openModal]', id, err);
  }
  document.getElementById(id)?.classList?.add('open');
}

export function closeModal(id, opts = {}) {
  const modal = document.getElementById(id);
  if (!modal) return;
  if (id === 'integrityAlarmModal' && store._integrityLocked && !opts?.force) {
    return;
  }
  if (id === 'officialNoticeModal') {
    try { globalThis._markOfficialNoticeAcked?.(); } catch {}
  }
  if (id === 'promptExpandModal') {
    store._promptExpandTarget = null;
    store._promptExpandShotIdx = -1;
  }
  if (id === 'settingsModal' && !opts?.discard && !opts?._saved && modal.classList?.contains?.('open')) {
    const snapNow = captureSettingsSnapshot();
    if (store._settingsSnapshot !== null && snapNow !== store._settingsSnapshot && !store._settingsAutoSaving) {
      saveSettings({ fromClose: true }).then(ok => {
        if (ok) modal.classList?.remove?.('open');
      });
      return;
    }
  }
  modal.classList?.remove?.('open');
  if (id === 'modelsModal') {
    const banner = modal.querySelector?.('#taskBanner');
    if (banner) {
      const anchor = document.querySelector('.topbar');
      if (anchor) anchor.after(banner);
      if (store.logAutoScroll) scrollTermToBottom(true);
    }
  }
}

let _modalHostBound = false;
export function initModalHost() {
  if (_modalHostBound || typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
  _modalHostBound = true;
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const pop = document.getElementById('refPop');
    if (pop?.classList?.contains('show')) {
      globalThis.hideRefPop?.();
      return;
    }
    const lb = document.getElementById('imgLightbox');
    if (lb?.classList?.contains('show')) {
      globalThis.closePreview?.();
      return;
    }
    const drawer = document.getElementById('taskDrawerModal');
    if (drawer?.classList?.contains('open')) {
      globalThis.closeTaskDrawer?.();
      return;
    }
    const openMasks = [...(document.querySelectorAll?.('.mask.open') || [])];
    if (openMasks.length) {
      const top = openMasks[openMasks.length - 1];
      if (top?.id === 'integrityAlarmModal' && store._integrityLocked) return;
      if (top?.id) closeModal(top.id);
    }
  });
}

export const ModalHost = {
  openModal,
  closeModal,
  initModalHost,
};

export function _updatePromptExpandStats() {
  const ta = document.getElementById('promptExpandTextarea');
  const st = document.getElementById('promptExpandStats');
  if (!ta || !st) return;
  const val = String(ta.value || '');
  const chars = val.length;
  const beats = val.trim() ? val.split('||').length : 0;
  st.textContent = store._promptExpandNoCut ? `${chars} 字` : `${chars} 字 · ${Math.max(1, beats)} 段 ||`;
}

export function openPromptExpand(targetOrId, title = '放大编写提示词', opts = {}) {
  const el = typeof targetOrId === 'string' ? document.getElementById(targetOrId) : targetOrId;
  if (!el) return;
  store._promptExpandTarget = el;
  store._promptExpandShotIdx = (typeof opts.shotIdx === 'number') ? opts.shotIdx : -1;
  store._promptExpandNoCut = !!opts.noCut || store._promptExpandShotIdx >= 0;
  const titleEl = document.getElementById('promptExpandTitle');
  if (titleEl) titleEl.textContent = title || '放大编写提示词';
  document.getElementById('btnExpandCut')?.classList?.toggle('hidden', store._promptExpandNoCut);
  const ta = document.getElementById('promptExpandTextarea');
  if (ta) {
    ta.value = store._promptExpandShotIdx >= 0
      ? String(state.video.shots?.[store._promptExpandShotIdx]?.prompt || el.value || '')
      : String(el.value || '');
    ta.placeholder = el.placeholder || '在此从容编写精细提示词...';
  }
  _updatePromptExpandStats();
  openModal('promptExpandModal');
  setTimeout(() => { try { ta?.focus(); } catch {} }, 25);
}

export function openShotPromptExpand(idx, btn) {
  const card = btn?.closest?.('.shot-card');
  const ta = card?.querySelector?.('textarea')
    || document.getElementById('bVidShotsList')?.querySelectorAll?.('.shot-card')?.[idx]?.querySelector?.('textarea')
    || document.getElementById('pVidShotsList')?.querySelectorAll?.('.shot-card')?.[idx]?.querySelector?.('textarea');
  if (!ta) return;
  openPromptExpand(ta, `镜头 ${idx + 1} 提示词`, { shotIdx: idx, noCut: true });
}

export function _applyPromptExpandValue(val) {
  if (store._promptExpandShotIdx >= 0) {
    globalThis.syncShotField?.(store._promptExpandShotIdx, 'prompt', val);
  } else if (store._promptExpandTarget) {
    store._promptExpandTarget.value = val;
    const tid = store._promptExpandTarget.id || '';
    if (tid === 'bVidPrompt' || tid === 'pVidPrompt') globalThis.syncVidField?.('prompt', val);
    else if (tid === 'bImgPrompt' || tid === 'pImgPrompt') globalThis.syncImgField?.('prompt', val);
    else if (tid === 'bSwapEditPrompt' || tid === 'pSwapCustomPrompt') globalThis.syncSwapField?.('customPrompt', val);
    else if (tid === 'bSwapSceneNote' || tid === 'pSwapSceneNote') globalThis.syncSwapField?.('sceneNote', val);
    else {
      try {
        if (typeof store._promptExpandTarget.dispatchEvent === 'function' && typeof Event === 'function') {
          store._promptExpandTarget.dispatchEvent(new Event('input', { bubbles: true }));
        }
      } catch {}
      globalThis.updateCli?.();
    }
  }
  _updatePromptExpandStats();
}

export function onPromptExpandInput() {
  const ta = document.getElementById('promptExpandTextarea');
  if (!ta) return;
  _applyPromptExpandValue(ta.value);
}

export const syncPromptExpandBack = onPromptExpandInput;
export function closePromptExpand() { closeModal('promptExpandModal'); }

export function insertCutInExpanded() {
  const ta = document.getElementById('promptExpandTextarea');
  if (!ta) return;
  const s = ta.selectionStart ?? ta.value.length;
  const e = ta.selectionEnd ?? ta.value.length;
  const val = ta.value.slice(0, s) + '\n||\n' + ta.value.slice(e);
  ta.value = val;
  _applyPromptExpandValue(val);
  try { ta.focus(); ta.setSelectionRange(s + 4, s + 4); } catch {}
}

export function clearExpandedPrompt() {
  const ta = document.getElementById('promptExpandTextarea');
  if (!ta) return;
  ta.value = '';
  _applyPromptExpandValue('');
  try { ta.focus(); } catch {}
}

export function openPromptGuideModal(topic) {
  const active = topic || (typeof store.task === 'string' ? store.task : '');
  const folds = [...document.querySelectorAll('#promptGuideBody details.pg-fold')];
  if (folds.length) {
    const readTopic = d => (typeof d.getAttribute === 'function' ? (d.getAttribute('data-pg-topic') || '') : (d.dataset?.pgTopic || ''));
    const hasTopicMeta = folds.some(d => !!readTopic(d));
    if (hasTopicMeta && active) {
      let anyMatched = false;
      folds.forEach(d => {
        const tags = readTopic(d).split(',').map(s => s.trim()).filter(Boolean);
        let shouldOpen = false;
        if (active === 'image') shouldOpen = tags.includes('image');
        else if (active === 'swap') shouldOpen = tags.includes('swap') || tags.includes('core');
        else if (active === 'video') shouldOpen = tags.includes('core') || (tags.includes('video') && tags.includes('swap'));
        if (shouldOpen) anyMatched = true;
        d.open = shouldOpen;
      });
      if (!anyMatched) folds[0].open = true;
    }
  }
  openModal('promptGuideModal');
}

export const openPromptGuide = openPromptGuideModal;
export function closePromptGuide() { closeModal('promptGuideModal'); }
export function switchPromptGuideTopic(topic) { openPromptGuideModal(topic); }

export function toggleAllPromptGuideSections(expand) {
  document.querySelectorAll('#promptGuideBody details.pg-fold').forEach(d => {
    d.open = !!expand;
  });
}

export function renderGpuOptions(selEl, gpus, activeDev) {
  if (!selEl) return;
  const list = Array.isArray(gpus) ? gpus : [];
  if (!list.length) {
    selEl.innerHTML = `<option value="0">自动默认 (GPU #0)</option>`;
    selEl.value = '0';
    return;
  }
  selEl.innerHTML = list.map(g => {
    const ccStr = g.gpu_cc ? `sm_${g.gpu_cc}` : 'CUDA';
    const tag = g.is_blackwell ? ' · Blackwell' : (g.cc_supported === false ? ' · sm<86' : '');
    return `<option value="${g.index}" data-i18n-skip>GPU #${g.index} · ${esc(g.name)} (${g.vram_total_gb} GB · ${ccStr}${tag})</option>`;
  }).join('');
  selEl.value = list.some(g => g.index === activeDev) ? String(activeDev) : String(list[0].index);
}

export async function onSwitchGpuDevice(rawVal, opts = {}) {
  const selEls = [document.getElementById('cfgGpuSel'), document.getElementById('mgrGpuSel')].filter(Boolean);
  const dev = Math.max(0, Number(rawVal) || 0);
  try {
    await callApiJson('/api/settings', { method: 'POST', body: JSON.stringify({ gpu_device: dev }) });
    await globalThis.loadStatus?.();
    store.mgrPrec = store.appStatus?.env?.doctor?.recommended_precision || 'int4';
    if (document.getElementById('modelsModal')?.classList.contains('open')) renderModelManager();
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      if (opts.keepUnsavedSettings) refreshSettingsGpuAndVram({ keepUnsavedSettings: true });
      else fillSettingsModal();
    }
    globalThis.schedulePreview?.(true);
    const gpuName = store.appStatus?.env?.doctor?.gpu_name || `GPU #${dev}`;
    toast(`已切换运行显卡：GPU #${dev} · ${_getI18n().protect(gpuName)}`);
  } catch (err) {
    const activeDev = String(Number(store.appStatus?.env?.active_gpu_device ?? store.appStatus?.env?.doctor?.gpu_device ?? 0) || 0);
    selEls.forEach(el => { el.value = activeDev; });
    toast(err.message);
  }
}

export function onSettingsGpuChange(rawVal) {
  onSwitchGpuDevice(rawVal, { keepUnsavedSettings: true });
}

export function openModelsModal() { openModal('modelsModal'); }
export function openModelsHighlight(pkgId = '') {
  if (pkgId && store.mgrPkgs && typeof store.mgrPkgs.add === 'function') {
    store.mgrPkgs.add(pkgId);
  }
  openModal('modelsModal');
  if (!pkgId) return;
  const flash = () => {
    const card = document.querySelector?.(`#mgrPkgGrid .pkg[data-pkg="${pkgId}"]`);
    if (!card) return;
    try { card.scrollIntoView?.({ behavior: 'smooth', block: 'center' }); } catch {}
    card.classList?.remove?.('pkg-hl');
    try { void card.offsetWidth; } catch {}
    card.classList?.add?.('pkg-hl');
    const t = setTimeout(() => { card.classList?.remove?.('pkg-hl'); }, 2600);
    t?.unref?.();
  };
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => setTimeout(flash, 30));
  else flash();
}
export function closeModelsModal() { closeModal('modelsModal'); }
export function openComfyModal() { openModal('comfyModal'); }

export function renderModelManager() {
  const doc = store.appStatus?.env?.doctor || {};
  const env = store.appStatus?.env || {};
  const m = store.appStatus?.models || {};
  const cc = doc.gpu_cc || 0;
  const vram = doc.vram_total_gb || 0;
  const ram = env.ram_total_gb || 0;
  const commitTotal = env.commit_total_gb || 0;
  const commitAvail = env.commit_avail_gb || 0;
  const gpus = env.gpus || [];
  const activeDev = Number(env.active_gpu_device ?? doc.gpu_device ?? 0);
  const cudaVis = env.cuda_visible_devices || '';

  const gpuRow = document.getElementById('mgrGpuRow');
  if (gpuRow) {
    const showGpuRow = gpus.length > 1 || !!cudaVis;
    gpuRow.classList.toggle('hidden', !showGpuRow);
    if (showGpuRow) {
      renderGpuOptions(document.getElementById('mgrGpuSel'), gpus, activeDev);
      const visEl = document.getElementById('mgrCudaVisNote');
      if (visEl) {
        visEl.textContent = cudaVis
          ? `检测到环境变量 CUDA_VISIBLE_DEVICES=${cudaVis}，设备编号已按 CUDA 可见顺序对齐`
          : `检测到 ${gpus.length} 张显卡，切换后自动重算推荐精度与显存安全线`;
      }
    }
  }

  const opts = doc.is_blackwell ? ['nvfp4', 'int4', 'int8'] : (doc.cc_supported ? ['int4', 'int8'] : []);
  if (opts.length && !opts.includes(store.mgrPrec)) store.mgrPrec = opts[0];

  const hwBox = document.getElementById('mgrHwBox');
  hwBox.className = 'hw-box' + (!doc.cc_supported ? ' err' : (vram > 0 && vram <= 12 ? ' warn' : ''));
  const tVer = doc.tela_version ? ` · tela ${doc.tela_version}` : '';
  const tkTag = doc.cuda_toolkit ? ` · CUDA ${doc.cuda_toolkit}${doc.l2_hints ? ' (L2)' : ''}` : '';
  const devTag = gpus.length > 1 ? `GPU #${activeDev} · ` : '';
  document.getElementById('mgrHwTitle').textContent = `${devTag}${doc.gpu_name || '未检测到 GPU'} (${vram} GB · sm_${cc || '?'}${tVer}${tkTag} · 物理内存 ${ram}G / 总提交 ${commitTotal}G)`;
  const isTuringCard = doc.cc_supported && cc >= 75 && cc < 86;
  document.getElementById('mgrHwDesc').textContent = !doc.cc_supported
    ? '官方 Tela 预编译包仅支持 RTX 30/40/50 系 (sm_86+)，Turing sm_75 需自编译 tela.exe v0.5.20+。'
    : (isTuringCard
        ? 'Turing 架构 (sm_75)：tela v0.5.20+ 源码已支持编译运行，但 GitHub 官方发布包仅含 sm_86/89/120。'
        : (doc.is_blackwell
            ? 'RTX 50 系 Blackwell 架构：首选原生 NVFP4 (12.8G)，也支持 21G 魔搭直连原版 INT8 全块常驻。'
            : '支持 Tela 50 层按块流式：推荐轻量 INT4 (11.8G)，若需魔搭阿里云直连或原版画质也可自选 21G INT8！'));

  const lbls = { nvfp4: 'NVFP4 (50系首选)', int4: 'INT4 轻量通用', int8: 'INT8 原版(魔搭)' };
  document.getElementById('mgrPrecSeg').innerHTML = opts.map(o =>
    `<button class="seg-item ${store.mgrPrec === o ? 'active' : ''}" onclick="mgrPrec='${o}';renderModelManager()">${lbls[o]}</button>`
  ).join('');

  const note = document.getElementById('mgrOomNote');
  if (!doc.cc_supported) {
    note.className = 'oom-bar err';
    note.innerHTML = '<b>架构不兼容</b>：需 RTX 3060 及以上显卡。';
  } else {
    const needCommit = store.mgrPrec === 'int8' ? 50 : 40;
    const isLowCommit = commitAvail > 0 && commitAvail < needCommit;
    note.className = 'oom-bar' + (isLowCommit ? ' err' : (vram < 20 || store.mgrPrec === 'int8' && vram < 24 ? ' warn' : ''));
    note.innerHTML = `
      <b>本机真实防爆评估（可用提交内存 ${commitAvail} GB / 物理内存 ${ram} GB / 显存 ${vram} GB）</b><br/>
      • <b>50层分块流式</b>：${store.mgrPrec === 'int8' ? '21G INT8 原版在 <24G 显存卡上自动按块流式卸载，不会因权重体积直接 OOM；' : '11.8–12.8G 轻量底座在 16G+ 显存可全块常驻，6–12G 卡自动流式卸载；'}<br/>
      • <b>真正会 OOM 的两处</b>：① 系统总提交内存（物理+虚拟）低于 ~${needCommit} GB（${isLowCommit ? '⚠️ 当前偏低，请设大虚拟内存或在设置开启 text=int4' : '✓ 当前提交内存充裕'}）；② 长视频/高像素单次激活显存（本中台已默认开启自动滑窗保护）。
    `;
  }

  const issues = [];
  if (!env.cublas_ok) issues.push('缺少 CUDA 运行库');
  if (!env.ffmpeg_ok) issues.push('缺少完整 FFmpeg');
  if (env.driver?.driver_ok === false) issues.push(env.driver.driver_warn || 'NVIDIA 驱动过旧');
  const warnBox = document.getElementById('mgrEnvWarn');
  warnBox.classList.toggle('hidden', issues.length === 0);
  if (issues.length) document.getElementById('mgrEnvWarnTxt').textContent = '环境提示：' + issues.join(' · ');

  const ffTxt = document.getElementById('mgrFfmpegTxt');
  if (ffTxt) {
    if (env.ffmpeg_ok && env.ffmpeg_full_build && env.ffmpeg_in_path) {
      ffTxt.innerHTML = `✅ FFmpeg 完整版已就绪并已写入 PATH（<span class="mono" data-i18n-skip>${esc(env.ffmpeg_version || 'GPL')}</span>）`;
    } else if (env.ffmpeg_ok) {
      ffTxt.textContent = env.ffmpeg_full_build
        ? '⚠ FFmpeg 尚未写入用户 PATH，请校准。'
        : '⚠ FFmpeg 配置待补齐，请校准。';
    } else {
      ffTxt.textContent = '❌ 尚未配置可用 FFmpeg（视频处理必需）';
    }
  }

  const telaVerBox = document.getElementById('mgrTelaVerNote');
  const telaVerTxt = document.getElementById('mgrTelaVerTxt');
  const tCaps = doc.tela_caps || {};
  if (telaVerBox && telaVerTxt) {
    const showUpgrade = !!tCaps.needs_upgrade && !!doc.tela_version;
    telaVerBox.classList.toggle('hidden', !showUpgrade);
    if (showUpgrade) {
      telaVerTxt.textContent = `当前本机引擎为 tela ${doc.tela_version}，建议升级 bin/tela.exe 至最佳兼容版 v${tCaps.best_version || tCaps.recommended_version || '0.5.1'} 以解锁 4-bit Qwen3-VL、多视频合拍、局部重绘、RefMod 与故事板。`;
    }
  }

  const dirInp = document.getElementById('mgrDirInput');
  const savedDir = store.appStatus?.config?.models_dir || '';
  if (dirInp && (!dirInp.value || dirInp.dataset.syncedDir === dirInp.value || dirInp.dataset.syncedDir !== savedDir)) {
    dirInp.value = savedDir;
    dirInp.dataset.syncedDir = savedDir;
  }
  document.getElementById('mgrDrivesRow').innerHTML = (env.drives || []).map(d =>
    `<button class="pill" onclick="document.getElementById('mgrDirInput').value='${esc(d.default_dir.replace(/\\/g,'\\\\'))}'">${esc(d.drive)} 剩余 ${d.free_gb}G</button>`
  ).join('');
  renderExtraModelDirs();
  syncModelDownloadSourceSelects(store.appStatus?.config?.model_download_source || 'auto');
  syncModelDownloadProxyInputs(store.appStatus?.config?.model_download_proxy || '');

  const download = store.modelDownloadTask || store.appStatus?.task;
  renderDownloadSummary(download);
  const downloadStates = Object.fromEntries((download?.download_items || [])
    .filter(item => item.models_dir === savedDir)
    .map(item => [item.id, item.state]));
  const catById = Object.fromEntries((m.catalog || []).map(c => [c.id, c]));
  const teNvfp4Ok = doc.is_blackwell || (!!tCaps.text_nvfp4_ampere && (doc.gpu_cc || 0) >= 86);
  const teId = (store.mgrPrec === 'nvfp4' && teNvfp4Ok) ? 'qwen3vl_nvfp4_awq' : (store.mgrPrec === 'int4' ? 'qwen3vl_int4' : 'qwen3vl_int8');
  const coreIds = [teId, 'video_vae_int8', 'audio_vae_fp32', 'image_vae_2d'];
  const pkgDefs = [
    {
      id: 'swap', title: '视频换人 & 多参',
      sub: store.mgrPrec === 'nvfp4' ? 'Ref2VA NVFP4 + Pika 6步' : (store.mgrPrec === 'int8' ? 'Singularity v1.3 INT8 + Pika 6步' : 'Ref2VA INT4 + Pika 6步'),
      ids: [store.mgrPrec === 'nvfp4' ? 'dit_ref2va_nvfp4' : (store.mgrPrec === 'int8' ? 'dit_singularity_int8' : 'dit_ref2va_int4'), 'lora_pika_ref2va_6step']
    },
    {
      id: 'image', title: '16MP 超清生图',
      sub: (store.mgrPrec === 'nvfp4' && doc.is_blackwell) ? '真 H3-Image NVFP4 (6步 PDD)' : '真 H3-Image INT4 (6步 PDD)',
      ids: [(store.mgrPrec === 'nvfp4' && doc.is_blackwell) ? 'dit_image_nvfp4' : 'dit_image_int4']
    },
    {
      id: 'video', title: '文生视频 & 首尾帧',
      sub: (store.mgrPrec === 'nvfp4' ? 'FL2VA NVFP4' : (store.mgrPrec === 'int8' ? 'FL2VA 原版 INT8' : 'FL2VA INT4')) + ' + LightX2V 8步',
      ids: [store.mgrPrec === 'nvfp4' ? 'dit_fl2va_nvfp4' : (store.mgrPrec === 'int8' ? 'dit_fl2va_int8' : 'dit_fl2va_int4'), 'lora_lightx2v_fl2va_8step']
    },
    {
      id: 'remake', title: 'Viggle Remake 换人/编辑',
      sub: store.mgrPrec === 'nvfp4' ? 'Viggle NVFP4 (12.8G · 50系)' : (store.mgrPrec === 'int4' ? 'Viggle INT4 (11.8G · 全通用)' : 'Viggle INT8 (19.5G)'),
      ids: store.mgrPrec === 'nvfp4' ? ['dit_viggle_remake_swap_nvfp4', 'dit_viggle_remake_edit_nvfp4'] : (store.mgrPrec === 'int4' ? ['dit_viggle_remake_swap_int4', 'dit_viggle_remake_edit_int4'] : ['dit_viggle_remake_swap_int8', 'dit_viggle_remake_edit_int8'])
    },
    {
      id: 'upscale_relayvsr', title: 'RelayVSR ×2 极速超分',
      sub: '4.9G · 73帧约3s / 最低3G显存（独立或直出）',
      ids: ['relayvsr_x2_dit', 'relayvsr_x2_vae']
    },
    {
      id: 'upscale_relayvsr_x4', title: 'RelayVSR ×4 极速超分',
      sub: '4.9G · 4× 直出放大（v0.5.20+ · 配专用 Flash VAE）',
      ids: ['relayvsr_x4_dit', 'relayvsr_x4_vae']
    },
    {
      id: 'upscale_seedvr2_3b', title: 'SeedVR2 3B 质感超分',
      sub: '3.7G · 人脸纹理与 3D 时序超分 + EMA VAE',
      ids: ['seedvr2_3b_dit', 'seedvr2_ema_vae']
    },
    {
      id: 'upscale_seedvr2_7b', title: 'SeedVR2 7B Sharp 旗舰超分',
      sub: '15.8G · 自动 ConvRot INT8 / 可选 BF16',
      ids: ['seedvr2_7b_sharp_dit', 'seedvr2_ema_vae']
    },
    { id: 'latent_upscaler', title: 'H3 3D-Conv v1 潜空间二采', sub: '0.6G · 原版 3D-Conv 潜空间二采 · 自然通用 (v0.5.20+)', ids: ['latent_upscaler_3d_conv'] },
    { id: 'latent_upscaler_lms', title: 'H3 LMS v0.1 锐度潜空间二采', sub: '0.6G · 社区 LMS 锐度微调版 · 边缘更清晰 (v0.5.20+)', ids: ['latent_upscaler_lms_v01'] },
    { id: 'controlnet_v2', title: 'Fun ControlNet-Union v2', sub: '4.2G · 骨骼 / 深度 / Canny 结构控制 (INT8 · v0.5.20+)', ids: ['controlnet_union_v2_int8'] },
    { id: 'reframe', title: 'ReFrame 视频扩画幅/救片', sub: '0.56G · 扩画幅(16:9⇄9:16)与涂抹去杂物专用 LoRA（写实稳机位最佳）', ids: ['lora_reframe_h3_v1', 'lora_pika_ref2va_6step'] }
  ];

  document.getElementById('mgrPkgGrid').innerHTML = pkgDefs.map(p => {
    const on = store.mgrPkgs.has(p.id);
    const isAddonPkg = p.id.startsWith('upscale_') || p.id.startsWith('latent_upscaler') || p.id === 'controlnet_v2' || p.id === 'reframe';
    const pkgIds = isAddonPkg ? p.ids : [...coreIds, ...p.ids];
    const allInst = pkgIds.every(id => catById[id]?.installed);
    const missGb = pkgIds.reduce((a, id) => a + (catById[id]?.installed ? 0 : (catById[id]?.size_gb || 0)), 0);
    return `
      <div class="pkg ${on ? 'on' : ''}" data-pkg="${p.id}" onclick="togglePkg('${p.id}')">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <strong style="font-size:13.5px;">${p.title}</strong>
          <span class="badge ${allInst ? 'b-green' : (on ? 'b-blue' : '')}">${allInst ? '文件已齐' : (on ? '已选' : '未选')}</span>
        </div>
        <div class="sub">${p.sub}</div>
        <div class="mono" style="font-size:12px;font-weight:700;margin-top:2px;">${allInst ? '0 GB 待下' : '+' + missGb.toFixed(1) + ' GB'}</div>
      </div>`;
  }).join('');

  const hasBasePkg = ['swap', 'image', 'video', 'remake'].some(id => store.mgrPkgs.has(id));
  const wantIds = new Set(hasBasePkg ? coreIds : []);
  pkgDefs.forEach(p => { if (store.mgrPkgs.has(p.id)) p.ids.forEach(id => wantIds.add(id)); });
  const missingList = [...wantIds].filter(id => catById[id] && !catById[id].installed);
  const totalGb = missingList.reduce((a, id) => a + (catById[id]?.size_gb || 0), 0);
  document.getElementById('mgrDlTotal').textContent = totalGb.toFixed(1) + ' GB';
  document.getElementById('mgrDlCount').textContent = missingList.length ? `共 ${missingList.length} 个未安装文件（支持断点续传与防残缺校验）` : '所选组合已全部就绪！';
  document.getElementById('mgrDlBtn').disabled = !doc.cc_supported || missingList.length === 0;

  const inc = m.incompatible_dit || [];
  const incBox = document.getElementById('mgrIncompatBox');
  incBox.classList.toggle('hidden', inc.length === 0);
  if (inc.length) {
    incBox.innerHTML = `<b>发现 ${inc.length} 个不兼容或残缺文件（已自动隔离，不会导致渲染闪退）：</b>` +
      inc.map(x => `<div style="margin-top:4px;">• <span class="mono" data-i18n-skip>${esc(x.filename)}</span> — ${esc(x.reason)}</div>`).join('');
  }

  const detailsFold = document.getElementById('mgrDetailsFold');
  if (detailsFold && missingList.length > 0) detailsFold.open = true;
  const sortedCat = [...(m.catalog || [])].sort((a, b) => {
    const ar = wantIds.has(a.id) ? 0 : 1;
    const br = wantIds.has(b.id) ? 0 : 1;
    if (ar !== br) return ar - br;
    const am = a.installed ? 1 : 0;
    const bm = b.installed ? 1 : 0;
    return am - bm;
  });
  document.getElementById('mgrCatalogList').innerHTML = sortedCat.map(c => {
    const isReq = wantIds.has(c.id);
    const dlState = downloadStates[c.id];
    const dlActive = ['downloading', 'verifying'].includes(dlState);
    const label = c.installed ? '已入库' : (dlActive || ['failed', 'cancelled'].includes(dlState))
      ? downloadStateLabels[dlState] : (c.has_download_cache ? '缓存待校验' : (dlState ? downloadStateLabels[dlState] : '未安装'));
    return `
    <div class="cat-row${isReq ? ' cat-req' : ''}">
      <div style="min-width:0;flex:1;">
        <div><b>${esc(c.name)}</b> ${isReq ? '<span class="badge b-amber">本组合必需</span> ' : ''}<span class="badge ${c.installed ? 'b-green' : 'b-blue'}">${esc(label)}</span></div>
        <div class="sub mono" style="overflow:hidden;text-overflow:ellipsis;">${esc(c.category)}/${esc(c.filename)} · ${c.size_gb} GB</div>
      </div>
      ${c.installed || dlActive ? '' : `<button class="btn btn-sm" onclick="downloadSingleModel('${esc(c.id)}')">单独下载</button>`}
    </div>`;
  }).join('');

  const int8Dits = (m.available_dit || []).filter(d => !d.from_fallback && (d.precision === 'int8' || d.precision === 'bf16'));
  const int8Tes = (m.available_text_encoders || []).filter(t => !t.from_fallback && t.precision === 'int8');
  const qSel = document.getElementById('quantSrcSel');
  const qOpts = [
    ...int8Dits.map(d => `<option value="${esc(d.filename)}" data-cat="diffusion_models" data-i18n-skip>[DiT] ${esc(d.filename)} (${d.size_gb}G)</option>`),
    ...int8Tes.map(t => `<option value="${esc(t.filename)}" data-cat="text_encoders" data-i18n-skip>[Text] ${esc(t.filename)} (${t.size_gb}G)</option>`),
  ];
  qSel.innerHTML = qOpts.length ? qOpts.join('') : `<option value="">未检测到本地 INT8/BF16 源模型</option>`;
  document.getElementById('quantFmtSel').value = doc.is_blackwell ? 'nvfp4' : 'int4';
}

export function setMgrPrec(prec) {
  store.mgrPrec = prec;
  renderModelManager();
}

export function togglePkg(id) {
  if (store.mgrPkgs.has(id)) { if (store.mgrPkgs.size > 1) store.mgrPkgs.delete(id); }
  else store.mgrPkgs.add(id);
  renderModelManager();
}

export const toggleMgrPkg = togglePkg;

export function toggleAllPkgs() {
  store.mgrPkgs = new Set(['swap', 'image', 'video', 'remake', 'upscale_relayvsr', 'upscale_relayvsr_x4', 'upscale_seedvr2_3b', 'upscale_seedvr2_7b', 'latent_upscaler', 'controlnet_v2']);
  renderModelManager();
}

export async function browseFolder(targetInputId) {
  try {
    const res = await callApiJson('/api/pick-folder', { method: 'POST', headers: { 'Accept-Language': _getI18n().language } });
    if (res.path) document.getElementById(targetInputId).value = res.path;
  } catch {}
}

export async function applyComfyDir() {
  const path = document.getElementById('mgrDirInput').value.trim();
  if (!path) return toast('请先输入或选择文件夹路径');
  try {
    let res;
    try {
      res = await callApiJson('/api/setup-comfyui', { method: 'POST', body: JSON.stringify({ path }) });
      toast('已关联模型目录：' + res.models_dir);
    } catch {
      res = await callApiJson('/api/setup-newbie', { method: 'POST', body: JSON.stringify({ path }) });
      toast('已创建并设置模型目录：' + res.models_dir);
    }
    await globalThis.loadStatus?.();
    renderModelManager();
    document.getElementById('mgrDirectoryScanResult').textContent = '当前模型目录：' + res.models_dir;
  } catch (err) { toast(err.message); }
}

export async function scanModelDirectory() {
  const path = document.getElementById('mgrDirInput').value.trim();
  if (!path) return toast('请先输入或选择文件夹路径');
  const result = document.getElementById('mgrDirectoryScanResult');
  result.textContent = '正在扫描目录…';
  try {
    const res = await callApiJson('/api/scan-model-directory', { method: 'POST', body: JSON.stringify({ path }) });
    result.textContent = `${res.models_dir} · 已识别 ${res.installed_count} 项目录模型，${res.checkpoint_count} 个主模型`;
    if (path === store.appStatus?.config?.models_dir) {
      await globalThis.loadStatus?.();
      renderModelManager();
    }
  } catch (err) { result.textContent = '扫描失败：' + err.message; }
}

export function renderExtraModelDirs() {
  const dirs = Array.isArray(store.appStatus?.config?.extra_models_dirs) ? store.appStatus.config.extra_models_dirs : [];
  const summaryMap = new Map((store.appStatus?.models?.extra_roots_summary || []).map(item => [String(item.path || '').toLowerCase(), item]));
  const rowsHtml = dirs.length
    ? dirs.map((dirPath, idx) => {
      const info = summaryMap.get(String(dirPath || '').toLowerCase());
      const badge = info && info.exists === false
        ? `<span class="badge b-red">目录不存在</span>`
        : (info ? `<span class="badge b-green" data-i18n-skip>${info.installed_count ?? 0} 项 / ${info.checkpoint_count ?? 0} 主模型</span>` : '');
      return `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:8px;background:var(--surface);border:1px solid var(--line);">
        <span class="mono sub" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;" data-i18n-skip title="${esc(dirPath)}">${esc(dirPath)}</span>
        <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">${badge}<button type="button" class="btn btn-sm" onclick="removeExtraModelDir(${idx})">移除</button></div>
      </div>`;
    }).join('')
    : `<div class="sub">尚未添加附加模型目录</div>`;
  ['mgrExtraDirsList', 'cfgExtraDirsList'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = rowsHtml;
  });
}

export async function addExtraModelDir(inputId = 'mgrExtraDirInput') {
  const inp = document.getElementById(inputId);
  const raw = String(inp?.value || '').trim();
  if (!raw) return toast('请先输入或选择文件夹路径');
  const cur = Array.isArray(store.appStatus?.config?.extra_models_dirs) ? [...store.appStatus.config.extra_models_dirs] : [];
  try {
    await callApiJson('/api/settings', { method: 'POST', body: JSON.stringify({ extra_models_dirs: [...cur, raw] }) });
    if (inp) inp.value = '';
    await globalThis.loadStatus?.();
    renderModelManager();
    renderExtraModelDirs();
    globalThis.schedulePreview?.(true);
    toast('已添加附加模型目录（只读扫描已生效）');
  } catch (err) { toast(err.message); }
}

export async function removeExtraModelDir(idx) {
  const cur = Array.isArray(store.appStatus?.config?.extra_models_dirs) ? [...store.appStatus.config.extra_models_dirs] : [];
  if (idx < 0 || idx >= cur.length) return;
  cur.splice(idx, 1);
  try {
    await callApiJson('/api/settings', { method: 'POST', body: JSON.stringify({ extra_models_dirs: cur }) });
    await globalThis.loadStatus?.();
    renderModelManager();
    renderExtraModelDirs();
    globalThis.schedulePreview?.(true);
    toast('已移除附加模型目录');
  } catch (err) { toast(err.message); }
}

export function _fmtBytesMb(bytesVal) {
  return `${(Math.max(0, Number(bytesVal) || 0) / (1024 * 1024)).toFixed(2)} MB`;
}

export async function scanStorageDuplicates() {
  const stEl = document.getElementById('cfgDedupStatus');
  if (stEl) stEl.textContent = '正在扫描存储重复文件…';
  try {
    const res = await callApiJson('/api/storage/duplicates?scope=all');
    if (stEl) {
      stEl.textContent = (res.total_duplicates || 0) === 0
        ? '未发现重复文件（当前存储已精简）'
        : `上传素材重复 ${res.uploads_duplicates || 0} 项 (${_fmtBytesMb(res.uploads_reclaim_bytes)}) · 生成结果重复 ${res.outputs_duplicates || 0} 项 (${_fmtBytesMb(res.outputs_reclaim_bytes)}) · 共可释放 ${_fmtBytesMb(res.total_reclaim_bytes)}`;
    }
  } catch (err) {
    if (stEl) stEl.textContent = '扫描失败：' + err.message;
  }
}

export async function runStorageDedup(scope = 'uploads') {
  if ((scope === 'outputs' || scope === 'all') && typeof confirm === 'function') {
    if (!confirm(_getI18n().text('仅删除内容哈希完全一致的重复副本，并保留首份及队列占用中文件。确定继续？'))) return;
  }
  const stEl = document.getElementById('cfgDedupStatus');
  if (stEl) stEl.textContent = '正在清理重复文件…';
  try {
    const res = await callApiJson('/api/storage/deduplicate', {
      method: 'POST',
      body: JSON.stringify({ scope, dry_run: false })
    });
    const skippedTxt = res.skipped_active ? `（跳过 ${res.skipped_active} 个排队占用文件）` : '';
    const msg = `已清理 ${res.deleted_count || 0} 个重复文件，释放 ${_fmtBytesMb(res.freed_bytes)}${skippedTxt}`;
    if (stEl) stEl.textContent = msg;
    if ((scope === 'outputs' || scope === 'all') && (res.deleted_count || 0) > 0) {
      if (typeof loadGallery === 'function') loadGallery();
      else globalThis.loadGallery?.();
    }
    toast(msg);
  } catch (err) {
    if (stEl) stEl.textContent = '清理失败：' + err.message;
    toast(err.message);
  }
}

export const runStorageDeduplicate = runStorageDedup;

export function normalizeModelDownloadSource(rawVal) {
  const v = String(rawVal || 'auto').trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(MODEL_DOWNLOAD_SOURCE_NAMES, v) ? v : 'auto';
}

export function syncModelDownloadSourceSelects(rawVal) {
  const clean = normalizeModelDownloadSource(rawVal);
  ['mgrDownloadSource', 'cfgDownloadSource'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = clean;
  });
}

export async function onModelDownloadSourceChange(rawVal) {
  const clean = normalizeModelDownloadSource(rawVal);
  const prev = normalizeModelDownloadSource(store.appStatus?.config?.model_download_source || 'auto');
  syncModelDownloadSourceSelects(clean);
  try {
    const res = await callApiJson('/api/settings', {
      method: 'POST',
      body: JSON.stringify({ model_download_source: clean })
    });
    if (store.appStatus?.config) store.appStatus.config.model_download_source = res?.config?.model_download_source || clean;
    toast(`已保存模型下载源路由：${MODEL_DOWNLOAD_SOURCE_NAMES[clean]}`);
  } catch (err) {
    syncModelDownloadSourceSelects(prev);
    toast(err.message);
  }
}

export function syncModelDownloadProxyInputs(rawVal) {
  const clean = String(rawVal || '').trim();
  ['mgrDownloadProxy', 'cfgDownloadProxy'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = clean;
  });
}

export async function onModelDownloadProxyChange(rawVal) {
  const clean = String(rawVal || '').trim();
  const prev = String(store.appStatus?.config?.model_download_proxy || '').trim();
  try {
    const res = await callApiJson('/api/settings', {
      method: 'POST',
      body: JSON.stringify({ model_download_proxy: clean })
    });
    const saved = res?.config?.model_download_proxy ?? clean;
    if (store.appStatus?.config) store.appStatus.config.model_download_proxy = saved;
    syncModelDownloadProxyInputs(saved);
    toast(saved ? `已保存模型下载代理：${saved}` : '已清除模型下载代理（直连/系统代理）');
  } catch (err) {
    syncModelDownloadProxyInputs(prev);
    toast(err.message);
  }
}

export async function downloadSelectedBundle() {
  const path = document.getElementById('mgrDirInput').value.trim() || store.appStatus?.config?.models_dir || '';
  if (!path) return toast('请先填写或选择模型存放目录');
  const dlSource = normalizeModelDownloadSource(
    document.getElementById('mgrDownloadSource')?.value || store.appStatus?.config?.model_download_source || 'auto'
  );
  const dlProxy = String(
    document.getElementById('mgrDownloadProxy')?.value ?? store.appStatus?.config?.model_download_proxy ?? ''
  ).trim();
  try {
    const res = await callApiJson('/api/download-bundle', {
      method: 'POST',
      body: JSON.stringify({ path, precision: store.mgrPrec, playstyles: [...store.mgrPkgs], download_source: dlSource, download_proxy: dlProxy })
    });
    if (store.appStatus?.config) {
      store.appStatus.config.model_download_source = res.download_source || dlSource;
      store.appStatus.config.model_download_proxy = res.download_proxy ?? dlProxy;
    }
    syncModelDownloadSourceSelects(res.download_source || dlSource);
    syncModelDownloadProxyInputs(res.download_proxy ?? dlProxy);
    closeModal('modelsModal');
    callStartTaskWatch();
    toast(`已加入下载队列 (${res.queued_models} 项模型)`);
  } catch (err) { toast(err.message); }
}

export const downloadSelectedBundles = downloadSelectedBundle;

export async function downloadSingleModel(id) {
  const dlSource = normalizeModelDownloadSource(
    document.getElementById('mgrDownloadSource')?.value || store.appStatus?.config?.model_download_source || 'auto'
  );
  const dlProxy = String(
    document.getElementById('mgrDownloadProxy')?.value ?? store.appStatus?.config?.model_download_proxy ?? ''
  ).trim();
  try {
    const res = await callApiJson('/api/download-models', {
      method: 'POST',
      body: JSON.stringify({ model_ids: [id], download_source: dlSource, download_proxy: dlProxy })
    });
    if (store.appStatus?.config) {
      store.appStatus.config.model_download_source = res.download_source || dlSource;
      store.appStatus.config.model_download_proxy = res.download_proxy ?? dlProxy;
    }
    syncModelDownloadSourceSelects(res.download_source || dlSource);
    syncModelDownloadProxyInputs(res.download_proxy ?? dlProxy);
    const modal = document.getElementById('modelsModal');
    if (modal.classList.contains('open')) {
      modal.querySelector('.modal-f').before(document.getElementById('taskBanner'));
      if (store.logAutoScroll) scrollTermToBottom(true);
    }
    callStartTaskWatch();
  } catch (err) { toast(err.message); }
}

export async function fixAllEnv() {
  try {
    await callApiJson('/api/fix-all-env', { method: 'POST' });
    closeModal('modelsModal');
    callStartTaskWatch();
  } catch (err) { toast(err.message); }
}

export async function configureFfmpeg(forceUpdate = false) {
  try {
    await callApiJson(forceUpdate ? '/api/fix-ffmpeg?force=true' : '/api/fix-ffmpeg', { method: 'POST' });
    ['modelsModal', 'settingsModal'].forEach(id => {
      if (document.getElementById(id)?.classList.contains('open')) closeModal(id);
    });
    callStartTaskWatch();
    toast(forceUpdate ? '已启动下载最新完整版 FFmpeg 并写入用户 PATH' : '已开始校准 FFmpeg');
  } catch (err) { toast(err.message); }
}

export async function runLocalQuantize() {
  const qSel = document.getElementById('quantSrcSel');
  const src = qSel.value;
  const cat = qSel.selectedOptions[0]?.dataset?.cat || 'diffusion_models';
  const fmt = document.getElementById('quantFmtSel').value;
  if (!src) return toast('请先下载一个 INT8 原版主模型或文本编码器');
  try {
    const res = await callApiJson('/api/quantize', { method: 'POST', body: JSON.stringify({ src_checkpoint: src, format: fmt, category: cat }) });
    closeModal('modelsModal');
    callStartTaskWatch();
    toast('开始本机压制：' + res.dst_filename);
  } catch (err) { toast(err.message); }
}

export const quantizeLocalModel = runLocalQuantize;

export function selectVramBudgetMode(m) {
  store.cfgVramBudgetMode = ['low', 'recommended', 'high', 'custom', 'unlimited'].includes(m) ? m : 'recommended';
  document.querySelectorAll('#cfgVramTierGrid .vtcard').forEach(b => {
    b.classList.toggle('active', b.dataset.mode === store.cfgVramBudgetMode);
  });
  const row = document.getElementById('cfgVramCustomRow');
  if (row) row.classList.toggle('hidden', store.cfgVramBudgetMode !== 'custom');
  updateCustomVramBadge();
}

export function updateCustomVramBadge() {
  const inp = document.getElementById('cfgVramCustomGb');
  const valEl = document.getElementById('vtCusVal');
  if (!valEl) return;
  const minG = Number(store.appStatus?.env?.vram_presets?.min_custom_gb || 3.0);
  const v = Number(inp?.value || 0);
  valEl.textContent = v >= minG ? `${v} GB` : '自填 GB';
}

export function refreshSettingsGpuAndVram(opts = {}) {
  const c = store.appStatus?.config || {};
  const env = store.appStatus?.env || {};
  const vp = env.vram_presets || {};
  const doc = env.doctor || {};
  const gpus = env.gpus || [];
  const activeDev = Number(env.active_gpu_device ?? doc.gpu_device ?? 0);
  const cudaVis = env.cuda_visible_devices || '';

  renderGpuOptions(document.getElementById('cfgGpuSel'), gpus, activeDev);
  const visEl = document.getElementById('cfgCudaVisNote');
  if (visEl) {
    visEl.textContent = cudaVis
      ? `CUDA_VISIBLE_DEVICES=${cudaVis}`
      : (gpus.length > 1 ? `共检测到 ${gpus.length} 张显卡` : '');
  }

  const totalGb = vp.vram_total_gb || doc.vram_total_gb || 0;
  const freeGb = doc.vram_free_gb || 0;
  const infoEl = document.getElementById('cfgVramCardInfo');
  if (infoEl) {
    const devPrefix = gpus.length > 1 ? `GPU #${activeDev} · ` : '';
    infoEl.textContent = totalGb > 0
      ? `${devPrefix}${doc.gpu_name || 'GPU'} · ${totalGb}G（空闲 ~${freeGb}G）`
      : '未检测到显卡';
  }
  setTxt('vtLowVal', vp.low_gb ? `${vp.low_gb} GB` : '6 GB');
  setTxt('vtRecVal', vp.recommended_gb ? `${vp.recommended_gb} GB` : '12 GB');
  setTxt('vtHighVal', vp.high_gb ? `${vp.high_gb} GB` : '16 GB');
  const minG = vp.min_custom_gb || 3.0;
  const maxG = vp.max_custom_gb || 30.5;
  setTxt('cfgVramCustomRange', `允许范围：${minG} ~ ${maxG} GB`);
  const cusInp = document.getElementById('cfgVramCustomGb');
  if (cusInp) {
    cusInp.min = String(minG);
    cusInp.max = String(maxG);
    if (!opts.keepUnsavedSettings) {
      cusInp.value = Number(c.vram_budget_custom_gb || 0) >= minG ? String(c.vram_budget_custom_gb) : String(vp.recommended_gb || '');
    } else if (store.cfgVramBudgetMode === 'custom') {
      const curNum = Number(cusInp.value);
      if (Number.isFinite(curNum) && curNum > maxG) cusInp.value = String(maxG);
      else if (Number.isFinite(curNum) && curNum > 0 && curNum < minG) cusInp.value = String(minG);
    }
  }
  if (!opts.keepUnsavedSettings) {
    selectVramBudgetMode(c.vram_budget_mode || 'recommended');
  } else {
    updateCustomVramBadge();
  }
  const ramInfoEl = document.getElementById('cfgRamHostInfo');
  if (ramInfoEl) {
    const rTot = env.ram_total_gb || 0;
    const rAv = env.ram_avail_gb || 0;
    ramInfoEl.textContent = rTot > 0 ? `物理内存 ${rTot}G（可用 ${rAv}G）` : '自动检测';
  }
  const ramTot = Number(env.ram_total_gb || 0);
  const maxRam = ramTot > 0 ? Math.max(128, Math.round(ramTot * 2)) : 1024;
  setTxt('cfgRamCustomRange', `4 ~ ${maxRam} GB`);
  const ramInp = document.getElementById('cfgRamCustomGb');
  if (ramInp) ramInp.max = String(maxRam);
  const tqEl = document.getElementById('cfgTextQuant');
  const caps = doc.tela_caps || {};
  const cc = Number(doc.gpu_cc || 0);
  if (tqEl) {
    for (const opt of tqEl.options) {
      if (opt.value === 'nvfp4a8') {
        opt.disabled = cc > 0 && cc < 120;
      } else if (opt.value === 'nvfp4') {
        opt.disabled = (cc > 0 && cc < 86) || (cc > 0 && cc < 120 && !caps.text_nvfp4_ampere);
      } else if (opt.value === 'w4a16') {
        opt.disabled = !!(doc.tela_exists && caps.text_w4a16 === false);
      } else {
        opt.disabled = false;
      }
    }
    if (tqEl.selectedOptions?.[0]?.disabled) tqEl.value = 'auto';
  }
  const pmEl = document.getElementById('cfgPreviewMode');
  if (pmEl && pmEl.options) {
    for (const opt of pmEl.options) {
      if (opt.value === 'taeh3_12' || opt.value === 'taeh3_24') {
        opt.disabled = !!(doc.tela_exists && caps.preview_taeh3 === false);
      } else {
        opt.disabled = false;
      }
    }
    if (pmEl.selectedOptions?.[0]?.disabled) pmEl.value = 'auto';
  }
  const vcEl = document.getElementById('cfgVideoCodec');
  if (vcEl && vcEl.options) {
    for (const opt of vcEl.options) {
      if (opt.value === 'auto' || opt.value === 'h264_nvenc') {
        opt.disabled = !!(doc.tela_exists && caps.video_codec_nvenc === false);
      } else {
        opt.disabled = false;
      }
    }
    const vcSelDisabled = vcEl.selectedOptions?.[0]?.disabled
      || [...(vcEl.options || [])].find(o => o.value === vcEl.value)?.disabled;
    if (vcSelDisabled) vcEl.value = 'libx264';
  }
}

const _laState = { provider: 'api', agent: 'auto', list: [], recommended: '', scanned: false, scanning: false };

function _syncLocalAgentDatalist() {
  const dl = document.getElementById('localAgentModelsDatalist');
  if (!dl) return;
  const pickId = _laState.agent === 'auto' ? _laState.recommended : _laState.agent;
  const found = _laState.list.find(a => a.id === pickId);
  dl.innerHTML = (found?.models || []).map(m => `<option value="${esc(m)}"></option>`).join('');
}

const _LLM_API_PRESETS = {
  doubao: ['https://ark.cn-beijing.volces.com/api/v3', 'ep-请替换为接入点ID', '已填入豆包 / 火山方舟：请将模型名替换为控制台推理接入点 ID（ep-...）。'],
  deepseek: ['https://api.deepseek.com/v1', 'deepseek-chat', '已填入 DeepSeek：适合 AI 写词与扩写（不支持看图识别）。'],
  zhipu: ['https://open.bigmodel.cn/api/paas/v4', 'glm-4.5v', '已填入智谱 GLM：支持看图识别与换人看片写词。'],
  qwen: ['https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen-vl-max', '已填入通义千问：支持看图识别，纯写词可改填 qwen-plus。'],
  kimi: ['https://api.moonshot.cn/v1', 'moonshot-v1-8k-vision-preview', '已填入 Kimi 月之暗面：当前模型支持看图识别。'],
  siliconflow: ['https://api.siliconflow.cn/v1', 'Qwen/Qwen2.5-VL-72B-Instruct', '已填入硅基流动：支持看图识别，可点拉取切换模型。'],
  openrouter: ['https://openrouter.ai/api/v1', 'google/gemini-2.5-flash', '已填入 OpenRouter：支持多种看图与写词模型。'],
  ollama: ['http://127.0.0.1:11434/v1', '', '已填入本地 Ollama（API Key 可留空，请点拉取选模型）。'],
};
export async function refreshTelaServeStatus() {
  const el = document.getElementById('cfgTelaServeStatus');
  if (!el) return null;
  try {
    const st = await callApiJson('/api/tela-serve/status');
    if (st?.running) {
      const mem = st.vram_loaded ? '已常驻' : '待机未加载';
      const free = st.vram_free_mb != null ? ` · 剩余显存 ${st.vram_free_mb} MB` : '';
      el.textContent = `状态：运行中 (PID ${st.pid}, ${st.url}) · 模型：${mem}${free} · 空闲卸载 ${st.idle_unload_seconds}s`;
    } else if (st?.starting) {
      el.textContent = `状态：启动中 (PID ${st.pid})…`;
    } else {
      el.textContent = `状态：未启动${st?.last_error ? `（${st.last_error}）` : ''}`;
    }
    return st;
  } catch (err) {
    el.textContent = `状态：检测失败（${err.message}）`;
    return null;
  }
}

export async function startTelaServe(btn) {
  if (btn) btn.disabled = true;
  try {
    await callApiJson('/api/tela-serve/start', { method: 'POST' });
    toast('常驻引擎服务已启动（--start-free，首次请求后驻留显存）');
    await refreshTelaServeStatus();
  } catch (err) {
    toast(err.message);
    await refreshTelaServeStatus();
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function requestStudioExit() {
  const ok = window.confirm('是否退出 Tela Studio？\n\n点击“确定”将先清理 tela 进程并释放显存，再退出服务。');
  if (!ok) return;
  window._allowStudioExit = true;
  const btn = document.getElementById('btnStudioExit');
  if (btn) { btn.disabled = true; btn.textContent = '清理中...'; }
  try {
    await callApiJson('/api/system/exit', { method: 'POST' });
    toast('已清理 tela 进程并安全退出');
    setTimeout(() => {
      try { window.close(); } catch {}
    }, 350);
  } catch (err) {
    window._allowStudioExit = false;
    if (btn) { btn.disabled = false; btn.textContent = '退出'; }
    toast(`退出失败：${err?.message || err}`);
  }
}

if (typeof window !== 'undefined' && !window._studioExitPromptBound) {
  window._studioExitPromptBound = true;
  window.addEventListener('beforeunload', (e) => {
    if (window._allowStudioExit) return;
    e.preventDefault();
    e.returnValue = '';
  });
}

export async function stopTelaServe(btn) {
  if (btn) btn.disabled = true;
  try {
    await callApiJson('/api/tela-serve/stop', { method: 'POST' });
    toast('已停止常驻引擎服务并释放显存');
    await refreshTelaServeStatus();
  } catch (err) {
    toast(err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

export function applyLlmSysPromptPreset(targetId, text) {
  const el = document.getElementById(targetId);
  if (!el) return;
  el.value = String(text || '');
  toast(text ? '已填入系统提示词模板，点击保存后生效' : '已清空自定义系统提示词（将使用内置默认）');
}

export function applyLlmApiPreset(id) {
  const p = _LLM_API_PRESETS[id];
  if (!p) return;
  document.getElementById('cfgLlmBase').value = p[0];
  document.getElementById('cfgLlmModel').value = p[1];
  const st = document.getElementById('cfgLlmStatus');
  if (st) st.textContent = p[2];
  if (id !== 'ollama') document.getElementById('cfgLlmKey')?.focus?.();
}
function _renderLocalAiAgents() {
  const host = document.getElementById('cfgLocalAgentList');
  if (!host) return;
  if (_laState.scanning) { host.innerHTML = `<div class="la-empty">正在扫描本机 AI Agent...</div>`; return; }
  const ready = _laState.list.filter(a => a.available);
  const unauth = _laState.list.filter(a => a.status === 'unauthenticated');
  const broken = _laState.list.filter(a => a.status === 'broken');
  const noCli = _laState.list.filter(a => a.status === 'needs_cli');
  const rec = ready.find(a => a.id === _laState.recommended) || ready[0] || null;
  const cards = [
    `<button type="button" class="la-card ${_laState.agent === 'auto' ? 'active' : ''}" onclick="selectLocalAiAgent('auto')"><div class="la-head"><span class="la-name">自动优选</span><span class="la-badge ${rec ? 'ready' : ''}">${rec ? '推荐' : '未就绪'}</span></div><div class="la-meta" title="${esc(rec ? rec.name : '')}">${esc(rec ? rec.name : '未检测到可用 Agent')}</div></button>`,
    ...ready.map(a => `<button type="button" class="la-card ${_laState.agent === a.id ? 'active' : ''}" onclick="selectLocalAiAgent('${esc(a.id)}')" title="${esc(a.path || a.base_url || a.name)}"><div class="la-head"><span class="la-name" data-i18n-skip>${esc(a.name)}</span><span class="la-badge ready">已就绪</span></div><div class="la-meta">${esc(a.version || (a.kind === 'http' ? '本地服务' : 'CLI'))} · ${a.supports_vision ? '支持看图' : '纯文本'}</div></button>`),
  ];
  const notes = [
    unauth.length ? `未登录账号：${unauth.map(x => x.name).join('、')}` : '',
    broken.length ? `异常已跳过：${broken.map(b => b.name).join('、')}` : '',
    noCli.length ? `未装命令行：${noCli.map(x => x.install_hint ? `${x.name} (${x.install_hint})` : x.name).join('、')}` : '',
  ].filter(Boolean);
  const foot = `<div class="la-foot">支持自动识别：Antigravity / ZCode / WorkBuddy / 豆包 / DeepSeek Harness / Gemini / Qwen / Ollama / LM Studio / Claude / Codex${notes.length ? ' · ' + esc(notes.join(' · ')) : ''}</div>`;
  host.innerHTML = ready.length ? (cards.join('') + foot) : (cards[0] + `<div class="la-empty">暂未检测到可用本地 Agent，可点击“扫描本机 Agent”或切回手动 API 接口。</div>` + foot);
}

export function setLlmProviderMode(mode, opts = {}) {
  const next = mode === 'local_agent' ? 'local_agent' : 'api';
  _laState.provider = next;
  document.querySelectorAll('#cfgLlmProviderSeg .seg-item').forEach(b => b.classList.toggle('active', b.dataset.val === next));
  document.getElementById('cfgLlmLocalBox')?.classList.toggle('hidden', next !== 'local_agent');
  document.getElementById('cfgLlmApiBox')?.classList.toggle('hidden', next === 'local_agent'); if (!opts?.silent) setTxt('cfgLlmStatus', '');
  if (next === 'local_agent' && !_laState.scanned && !opts?.silent) scanLocalAiAgents(null, false).catch(() => {});
}

export function selectLocalAiAgent(id) {
  _laState.agent = String(id || 'auto').trim().toLowerCase() || 'auto';
  _syncLocalAgentDatalist();
  _renderLocalAiAgents();
}

export async function scanLocalAiAgents(btn = null, force = false) {
  const orig = btn ? _getI18n().sourceText(btn) : '';
  if (btn) { btn.disabled = true; btn.textContent = '扫描中...'; }
  _laState.scanning = true;
  _renderLocalAiAgents();
  try {
    const res = await callApiJson(`/api/llm/local-agents?force=${force ? 'true' : 'false'}`);
    _laState.list = res.agents || [];
    _laState.recommended = res.recommended_id || '';
    _laState.scanned = true;
    if (btn) toast(res.ready_count ? `已识别 ${res.ready_count} 个可用本地 Agent` : '未检测到可用本地 AI Agent');
  } catch (err) {
    if (btn) toast(err.message);
  } finally {
    _laState.scanning = false;
    _syncLocalAgentDatalist();
    _renderLocalAiAgents();
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

export function switchSettingsTab(tab) {
  const valid = ['models', 'ai', 'mcp', 'update', 'about'].includes(tab) ? tab : 'models';
  store.activeSettingsTab = valid;
  document.querySelectorAll('#cfgTabs .cfg-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === valid));
  ['models', 'ai', 'mcp', 'update', 'about'].forEach(t => {
    document.getElementById('cfgPane-' + t)?.classList.toggle('hidden', t !== valid);
  });
  if (valid === 'ai' && !_laState.scanned) scanLocalAiAgents(null, false).catch(() => {});
}

export function captureSettingsSnapshot() {
  const g = id => document.getElementById(id);
  return JSON.stringify({
    models_dir: String(g('cfgModelsDir')?.value || '').trim(),
    tela_bin_dir: String(g('cfgTelaBinDir')?.value || '').trim(),
    tela_serve_enabled: !!g('cfgTelaServeEnabled')?.checked,
    tela_serve_port: String(g('cfgTelaServePort')?.value || '8765').trim(),
    tela_serve_idle_unload: String(g('cfgTelaServeIdleUnload')?.value || '300').trim(),
    comfyui_fallback: g('cfgComfyFallback')?.checked !== false,
    download_source: normalizeModelDownloadSource(g('cfgDownloadSource')?.value || 'auto'),
    download_proxy: String(g('cfgDownloadProxy')?.value || '').trim(),
    gpu_device: String(g('cfgGpuSel')?.value || '0'),
    vram_policy: String(g('cfgVramPolicy')?.value || 'auto'),
    vram_budget_mode: String(typeof store.cfgVramBudgetMode !== 'undefined' ? store.cfgVramBudgetMode : 'recommended'),
    vram_custom_gb: String(g('cfgVramCustomGb')?.value || '').trim(),
    ram_budget_mode: String(g('cfgRamBudgetMode')?.value || 'auto'),
    ram_custom_gb: String(g('cfgRamCustomGb')?.value || '').trim(),
    spill_dir: String(g('cfgSpillDir')?.value || '').trim(),
    text_quant: String(g('cfgTextQuant')?.value || 'auto'),
    preview_mode: String(g('cfgPreviewMode')?.value || 'auto'),
    gpu_limit: String(g('cfgGpuLimit')?.value || '0'),
    video_codec: String(g('cfgVideoCodec')?.value || 'libx264'),
    video_preset: String(g('cfgVideoPreset')?.value || ''),
    llm_provider: _laState.provider,
    llm_local_agent: _laState.agent,
    llm_local_agent_model: String(g('cfgLocalAgentModel')?.value || '').trim(),
    llm_base: String(g('cfgLlmBase')?.value || '').trim(),
    llm_key: String(g('cfgLlmKey')?.value || '').trim(),
    llm_model: String(g('cfgLlmModel')?.value || '').trim(),
    llm_auto: g('cfgLlmAuto')?.checked !== false, llm_auto_unload: !!g('cfgLlmAutoUnload')?.checked,
    llm_system_prompt_video: String(g('cfgLlmSysPromptVideo')?.value || '').trim(),
    llm_system_prompt_image: String(g('cfgLlmSysPromptImage')?.value || '').trim(),
    mcp_port: String(g('cfgMcpPort')?.value || ''),
    auto_check_update: g('cfgAutoCheckUpdate')?.checked !== false,
    preflight_warn_popup: !!g('cfgPreflightWarnPopup')?.checked,
    update_mirror: String(g('cfgUpdateMirror')?.value || '').trim()
  });
}

export function fillSettingsModal() {
  switchSettingsTab(store.activeSettingsTab || 'models');
  syncThemeControls();
  const c = store.appStatus?.config || {};
  const env = store.appStatus?.env || {};
  document.getElementById('cfgModelsDir').value = c.models_dir || '';
  const tbEl = document.getElementById('cfgTelaBinDir'); if (tbEl) tbEl.value = c.tela_bin_dir || '';
  const tsEn = document.getElementById('cfgTelaServeEnabled'); if (tsEn) tsEn.checked = !!c.tela_serve_enabled;
  const tsPort = document.getElementById('cfgTelaServePort'); if (tsPort) tsPort.value = String(c.tela_serve_port || 8765);
  const tsIdle = document.getElementById('cfgTelaServeIdleUnload'); if (tsIdle) tsIdle.value = String(c.tela_serve_idle_unload ?? 300);
  refreshTelaServeStatus().catch(() => {});
  const tbSt = document.getElementById('cfgTelaBinStatus'); if (tbSt) tbSt.textContent = env.effective_tela_exe ? `当前：${env.effective_tela_exe}${env.doctor?.tela_version ? ` (v${env.doctor.tela_version})` : ''}` : '';
  document.getElementById('cfgVramPolicy').value = c.vram_policy || 'auto';
  const tqEl = document.getElementById('cfgTextQuant');
  if (tqEl) tqEl.value = c.text_quant || (c.text_int4 ? 'int4' : 'auto');
  const pmEl = document.getElementById('cfgPreviewMode');
  if (pmEl) pmEl.value = c.preview_mode || 'auto';
  const glEl = document.getElementById('cfgGpuLimit');
  if (glEl) glEl.value = String(c.gpu_limit || 0);
  const vcEl = document.getElementById('cfgVideoCodec');
  if (vcEl) vcEl.value = c.video_codec || 'libx264';
  const vpEl = document.getElementById('cfgVideoPreset');
  if (vpEl) vpEl.value = c.video_preset || '';
  const cfEl = document.getElementById('cfgComfyFallback');
  if (cfEl) cfEl.checked = c.comfyui_fallback !== false;
  syncModelDownloadSourceSelects(c.model_download_source || 'auto');
  syncModelDownloadProxyInputs(c.model_download_proxy || '');
  renderExtraModelDirs();
  const ffSt = document.getElementById('cfgFfmpegStatus');
  if (ffSt) {
    ffSt.textContent = env.ffmpeg_ok
      ? `FFmpeg 已就绪${env.ffmpeg_in_path ? ' (已加入 PATH)' : ' (未写入 PATH)'}`
      : '尚未配置完整版 FFmpeg';
  }
  refreshSettingsGpuAndVram();
  const rMode = c.ram_budget_mode === 'custom' ? 'custom' : 'auto';
  const rModeEl = document.getElementById('cfgRamBudgetMode');
  if (rModeEl) rModeEl.value = rMode;
  const rCusEl = document.getElementById('cfgRamCustomGb');
  if (rCusEl) rCusEl.value = Number(c.ram_budget_custom_gb || 0) >= 4.0 ? String(c.ram_budget_custom_gb) : '';
  onRamBudgetModeChange(rMode);
  const spEl = document.getElementById('cfgSpillDir');
  if (spEl) spEl.value = c.spill_dir || '';

  _laState.provider = c.llm_provider === 'local_agent' ? 'local_agent' : 'api';
  _laState.agent = c.llm_local_agent || 'auto';
  const laModelEl = document.getElementById('cfgLocalAgentModel');
  if (laModelEl) laModelEl.value = c.llm_local_agent_model || '';
  setLlmProviderMode(_laState.provider, { silent: true });
  _renderLocalAiAgents();
  if (store.activeSettingsTab === 'ai') scanLocalAiAgents(null, false).catch(() => {});
  document.getElementById('cfgLlmBase').value = c.llm_api_base || '';
  document.getElementById('cfgLlmKey').value = '';
  document.getElementById('cfgLlmKey').placeholder = c.has_llm_key ? '已保存 API Key（留空保持不变）' : '填写 API Key（本地 Ollama 可留空）';
  document.getElementById('cfgLlmModel').value = c.llm_model || '';
  document.getElementById('cfgLlmAuto').checked = c.llm_auto_analyze !== false; const auEl = document.getElementById('cfgLlmAutoUnload'); if (auEl) auEl.checked = !!c.llm_auto_unload;
  const spvEl = document.getElementById('cfgLlmSysPromptVideo'); if (spvEl) spvEl.value = c.llm_system_prompt_video || '';
  const spiEl = document.getElementById('cfgLlmSysPromptImage'); if (spiEl) spiEl.value = c.llm_system_prompt_image || '';
  document.getElementById('cfgLlmStatus').textContent = '';
  const autoUpdEl = document.getElementById('cfgAutoCheckUpdate');
  if (autoUpdEl) autoUpdEl.checked = c.auto_check_update !== false;
  const pfWarnEl = document.getElementById('cfgPreflightWarnPopup');
  if (pfWarnEl) pfWarnEl.checked = !!c.preflight_warn_popup;
  const mirrorEl = document.getElementById('cfgUpdateMirror');
  if (mirrorEl) mirrorEl.value = c.update_mirror || '';
  const aboutVerEl = document.getElementById('aboutVerLine');
  if (aboutVerEl) {
    const stVer = store.appStatus?.version || '0.5.5';
    const bestTela = store.appStatus?.update?.tela_compat?.best_version || store.updateInfo?.tela_compat?.best_version || '0.5.26';
    aboutVerEl.textContent = `Tela Studio v${stVer} · Best Engine: tela v${bestTela}`;
  }
  globalThis.syncOfficialAndIntegrityUi?.(store.appStatus);
  loadMcpStatus();
  store._settingsSnapshot = captureSettingsSnapshot();
}

export async function loadMcpStatus() {
  try {
    store.mcpStatus = await callApiJson('/api/mcp/status');
    renderMcpSettings();
  } catch {}
}

export function renderMcpSettings() {
  const st = store.mcpStatus || store.appStatus?.mcp || {};
  const badge = document.getElementById('cfgMcpBadge');
  const enEl = document.getElementById('cfgMcpEnabled');
  const portEl = document.getElementById('cfgMcpPort');
  const urlsEl = document.getElementById('cfgMcpUrls');
  const tokEl = document.getElementById('cfgMcpToken');
  const jsonEl = document.getElementById('cfgMcpJson');
  if (badge) {
    badge.className = 'td-pill ' + (st.running ? 'done' : 'canceled');
    badge.textContent = st.running ? '运行中' : '已停止';
  }
  if (enEl) enEl.checked = !!st.enabled;
  if (portEl && st.port) portEl.value = String(st.port);
  if (urlsEl) {
    const urls = (st.lan_urls && st.lan_urls.length) ? st.lan_urls : (st.local_url ? [st.local_url] : []);
    urlsEl.textContent = st.last_error
      ? ('Error: ' + st.last_error)
      : (urls.length ? ('MCP Endpoint: ' + urls.join('  |  ')) : '');
  }
  if (tokEl) tokEl.value = st.token || '';
  if (jsonEl) jsonEl.textContent = st.client_config_json || '';
}

export async function applyMcpLanConfig() {
  const enabled = !!document.getElementById('cfgMcpEnabled')?.checked;
  const port = Number(document.getElementById('cfgMcpPort')?.value || 17890);
  try {
    const res = await callApiJson('/api/mcp/config', {
      method: 'POST',
      body: JSON.stringify({ enabled, port })
    });
    store.mcpStatus = res.mcp;
    renderMcpSettings();
    toast(enabled ? '局域网 MCP 算力服务已启动' : '局域网 MCP 算力服务已停止');
  } catch (err) {
    await loadMcpStatus();
    toast(err.message);
  }
}

export function toggleMcpTokenVisibility() {
  const el = document.getElementById('cfgMcpToken');
  const btn = document.getElementById('btnMcpToggleTok');
  if (!el) return;
  const showing = el.type === 'text';
  el.type = showing ? 'password' : 'text';
  if (btn) btn.textContent = showing ? '显示' : '隐藏';
}

export async function copyMcpToken() {
  const tok = document.getElementById('cfgMcpToken')?.value || '';
  if (!tok) return toast('请先开启服务生成随机密钥');
  try {
    await navigator.clipboard.writeText(tok);
    toast('已复制 MCP 密钥');
  } catch { toast('复制失败，请手动复制'); }
}

export async function copyMcpClientJson() {
  const txt = document.getElementById('cfgMcpJson')?.textContent || '';
  if (!txt) return toast('暂无配置内容');
  try {
    await navigator.clipboard.writeText(txt);
    toast('已复制 MCP 客户端配置 JSON');
  } catch { toast('复制失败，请手动复制'); }
}

export async function rotateMcpToken() {
  if (!confirm(_getI18n().text('确定重置 MCP 密钥？旧密钥会立即失效，已连接客户端需更新密钥。'))) return;
  try {
    const res = await callApiJson('/api/mcp/rotate-token', { method: 'POST' });
    store.mcpStatus = res.mcp;
    renderMcpSettings();
    toast('已重置 MCP 密钥并实时生效');
  } catch (err) { toast(err.message); }
}

export async function configureMcpFirewall(enable) {
  const port = Number(document.getElementById('cfgMcpPort')?.value || 17890);
  try {
    const res = await callApiJson('/api/mcp/firewall', {
      method: 'POST',
      body: JSON.stringify({ enable: !!enable, port })
    });
    toast(res.message || (enable ? '已放行防火墙规则' : '已移除防火墙规则'));
  } catch (err) { toast(err.message); }
}

export async function fetchLlmModels(btn) {
  const orig = _getI18n().sourceText(btn);
  btn.disabled = true; btn.textContent = '...';
  try {
    const res = await callApiJson('/api/llm/models', {
      method: 'POST',
      body: JSON.stringify({ llm_api_base: document.getElementById('cfgLlmBase').value, llm_api_key: document.getElementById('cfgLlmKey').value })
    });
    document.getElementById('llmModelsDatalist').innerHTML = (res.models || []).map(m => `<option value="${esc(m)}"></option>`).join('');
    document.getElementById('cfgLlmStatus').textContent = `已拉取 ${res.models.length} 个可用模型，请在左侧输入框选择。`;
  } catch (err) { document.getElementById('cfgLlmStatus').textContent = err.message; }
  finally { btn.disabled = false; btn.textContent = orig; }
}

export async function testLlmConn(btn) {
  const orig = _getI18n().sourceText(btn);
  btn.disabled = true; btn.textContent = '测试中...';
  try {
    const res = await callApiJson('/api/llm/test', {
      method: 'POST',
      body: JSON.stringify({
        llm_provider: _laState.provider,
        llm_local_agent: _laState.agent,
        llm_local_agent_model: document.getElementById('cfgLocalAgentModel')?.value || '',
        llm_api_base: document.getElementById('cfgLlmBase').value,
        llm_api_key: document.getElementById('cfgLlmKey').value,
        llm_model: document.getElementById('cfgLlmModel').value
      })
    });
    document.getElementById('cfgLlmStatus').textContent = `✅ 连接成功：${res.model} (${res.latency_ms}ms)`;
  } catch (err) { document.getElementById('cfgLlmStatus').textContent = '❌ ' + err.message; }
  finally { btn.disabled = false; btn.textContent = orig; }
}

export function onRamBudgetModeChange(modeVal) {
  const row = document.getElementById('cfgRamCustomRow');
  if (row) row.classList.toggle('hidden', modeVal !== 'custom');
}

export function discardSettingsChanges() {
  closeModal('settingsModal', { discard: true });
}

export async function saveSettings(opts = {}) {
  if (store._settingsAutoSaving) return false;
  store._settingsAutoSaving = true;
  try {
    const keyVal = document.getElementById('cfgLlmKey').value.trim();
    const minG = Number(store.appStatus?.env?.vram_presets?.min_custom_gb || 3.0);
    const maxG = Number(store.appStatus?.env?.vram_presets?.max_custom_gb || 96.0);
    const rawCustomV = String(document.getElementById('cfgVramCustomGb')?.value || '').trim();
    const customGbVal = Number(rawCustomV);
    if (store.cfgVramBudgetMode === 'custom') {
      if (!rawCustomV || !Number.isFinite(customGbVal)) {
        switchSettingsTab('models');
        toast('请输入有效的自定义显存数值 (GB)');
        return false;
      }
      if (customGbVal < minG || customGbVal > maxG) {
        switchSettingsTab('models');
        toast(`手动显存安全线允许范围为 ${minG} ~ ${maxG} GB`);
        return false;
      }
    }
    const ramMode = document.getElementById('cfgRamBudgetMode')?.value || 'auto';
    const rawRam = String(document.getElementById('cfgRamCustomGb')?.value || '').trim();
    const ramGbVal = Number(rawRam);
    const ramTot = Number(store.appStatus?.env?.ram_total_gb || 0);
    const maxRam = ramTot > 0 ? Math.max(128, Math.round(ramTot * 2)) : 1024;
    if (ramMode === 'custom') {
      if (!rawRam || !Number.isFinite(ramGbVal) || ramGbVal < 4 || ramGbVal > maxRam) {
        switchSettingsTab('models');
        toast(`手动系统内存上限允许范围为 4 ~ ${maxRam} GB`);
        return false;
      }
    }
    const mcpPortRaw = Number(document.getElementById('cfgMcpPort')?.value || 0);
    const payload = {
      models_dir: document.getElementById('cfgModelsDir').value.trim(),
      tela_bin_dir: (document.getElementById('cfgTelaBinDir')?.value || '').trim(),
      tela_serve_enabled: !!document.getElementById('cfgTelaServeEnabled')?.checked,
      tela_serve_port: Math.max(1024, Math.min(65535, Number(document.getElementById('cfgTelaServePort')?.value || 8765))),
      tela_serve_idle_unload: Math.max(0, Math.min(86400, Number(document.getElementById('cfgTelaServeIdleUnload')?.value ?? 300))),
      gpu_device: Math.max(0, Number(document.getElementById('cfgGpuSel')?.value || 0)),
      vram_policy: document.getElementById('cfgVramPolicy').value,
      vram_budget_mode: store.cfgVramBudgetMode,
      vram_budget_custom_gb: store.cfgVramBudgetMode === 'custom'
        ? customGbVal
        : (Number.isFinite(customGbVal) && customGbVal >= minG && customGbVal <= maxG ? customGbVal : 0),
      ram_budget_mode: ramMode,
      ram_budget_custom_gb: ramMode === 'custom' ? ramGbVal : (Number.isFinite(ramGbVal) && ramGbVal >= 4 && ramGbVal <= maxRam ? ramGbVal : 0),
      spill_dir: (document.getElementById('cfgSpillDir')?.value || '').trim(),
      text_quant: document.getElementById('cfgTextQuant')?.value || 'auto',
      preview_mode: document.getElementById('cfgPreviewMode')?.value || 'auto',
      gpu_limit: Number(document.getElementById('cfgGpuLimit')?.value || 0),
      video_codec: document.getElementById('cfgVideoCodec')?.value || 'libx264',
      video_preset: document.getElementById('cfgVideoPreset')?.value ?? '',
      comfyui_fallback: document.getElementById('cfgComfyFallback')?.checked !== false,
      llm_provider: _laState.provider,
      llm_local_agent: _laState.agent,
      llm_local_agent_model: String(document.getElementById('cfgLocalAgentModel')?.value || '').trim(),
      llm_api_base: document.getElementById('cfgLlmBase').value.trim(),
      llm_api_key: keyVal || null,
      llm_model: document.getElementById('cfgLlmModel').value.trim(),
      llm_auto_analyze: document.getElementById('cfgLlmAuto').checked, llm_auto_unload: !!document.getElementById('cfgLlmAutoUnload')?.checked,
      llm_system_prompt_video: String(document.getElementById('cfgLlmSysPromptVideo')?.value || '').trim(),
      llm_system_prompt_image: String(document.getElementById('cfgLlmSysPromptImage')?.value || '').trim(),
      auto_check_update: document.getElementById('cfgAutoCheckUpdate')?.checked !== false,
      preflight_warn_popup: !!document.getElementById('cfgPreflightWarnPopup')?.checked,
      update_mirror: (document.getElementById('cfgUpdateMirror')?.value || '').trim(),
      model_download_source: normalizeModelDownloadSource(document.getElementById('cfgDownloadSource')?.value || 'auto'),
      model_download_proxy: String(document.getElementById('cfgDownloadProxy')?.value || '').trim()
    };
    if (Number.isInteger(mcpPortRaw) && mcpPortRaw >= 1024 && mcpPortRaw <= 65535) {
      payload.mcp_lan_port = mcpPortRaw;
    }
    await callApiJson('/api/settings', { method: 'POST', body: JSON.stringify(payload) });
    store._settingsSnapshot = captureSettingsSnapshot();
    if (!opts?.fromClose) closeModal('settingsModal', { _saved: true });
    await globalThis.loadStatus?.();
    globalThis.schedulePreview?.(true);
    toast(opts?.fromClose ? '设置已自动保存并生效' : '设置已保存，显存安全线与内存限制已实时生效');
    return true;
  } catch (err) {
    toast(err.message);
    return false;
  } finally {
    store._settingsAutoSaving = false;
  }
}

export function syncUpdateMetaFromStatus() {
  const u = store.appStatus?.update;
  if (!u) return;
  if (!store.updateInfo) {
    store.updateInfo = {
      ok: null,
      status: 'idle',
      current_version: u.current_version || store.appStatus.version || '0.5.5',
      latest_version: '',
      update_available: false,
      git_managed: !!u.git_managed,
      supervised: !!u.supervised,
      pending_apply: !!u.pending_apply,
      backups: u.backups || [],
      tela_compat: u.tela_compat || null,
      release_url: u.releases_url || 'https://github.com/panxxpan/Tela-H3-Studio/releases',
    };
  } else {
    store.updateInfo.current_version = u.current_version || store.updateInfo.current_version;
    store.updateInfo.git_managed = !!u.git_managed;
    store.updateInfo.supervised = !!u.supervised;
    store.updateInfo.pending_apply = !!u.pending_apply;
    store.updateInfo.backups = u.backups || store.updateInfo.backups || [];
    if (!store.updateInfo.update_available && u.tela_compat) {
      store.updateInfo.tela_compat = u.tela_compat;
    }
  }
  renderTopUpdatePill();
  if (document.getElementById('updateModal')?.classList.contains('open')) renderUpdateModal();

  if (u.unseen_result && !window._updateResultNotified) {
    window._updateResultNotified = true;
    const r = u.unseen_result;
    if (r.ok) {
      toast(r.action === 'rollback'
        ? `已成功回滚至 Tela Studio v${r.to_version}`
        : `已成功更新至 Tela Studio v${r.to_version}`);
    } else if (r.error) {
      toast(r.error);
    }
    callApiJson('/api/update/ack-result', { method: 'POST' }).catch(() => {});
  }
}

export function renderTopUpdatePill() {
  const pill = document.getElementById('topUpdPill');
  if (!pill) return;
  const avail = !!(store.updateInfo?.update_available && store.updateInfo?.latest_version && !store.updateInfo?.skipped);
  pill.classList.toggle('hidden', !avail);
  if (avail) {
    pill.textContent = `↑ 新版本 v${store.updateInfo.latest_version}`;
  }
}

export function openUpdateModal() { openModal('updateModal'); }

export function renderUpdateModal() {
  const info = store.updateInfo || {};
  const localMeta = store.appStatus?.update || {};
  const curVer = info.current_version || localMeta.current_version || store.appStatus?.version || '0.5.5';
  const latVer = info.latest_version || '';
  const avail = !!info.update_available;
  const skipped = !!info.skipped;
  const gitManaged = !!(info.git_managed ?? localMeta.git_managed);
  const supervised = !!(info.supervised ?? localMeta.supervised);
  const pendingApply = !!(info.pending_apply ?? localMeta.pending_apply);

  document.getElementById('updCurVer').textContent = 'v' + curVer;
  document.getElementById('updLatVer').textContent = latVer ? ('v' + latVer) : (store.updateChecking ? '...' : '--');
  document.getElementById('updCheckTime').textContent = info.checked_at ? `上次检查 ${info.checked_at}` : '';

  const studioCard = document.getElementById('updStudioCard');
  const badge = document.getElementById('updStatusBadge');
  const summary = document.getElementById('updSummaryTxt');

  studioCard.className = 'upd-card';
  if (store.updateChecking) {
    badge.className = 'badge b-blue';
    badge.textContent = '检查中';
    summary.textContent = '正在向 GitHub 查询最新正式版与官方 SHA-256 校验值...';
  } else if (info.ok === false) {
    studioCard.classList.add('warn');
    badge.className = 'badge b-amber';
    badge.textContent = '网络暂不可达';
    summary.textContent = info.error || '暂时无法连接 GitHub，请检查代理或在设置中填写 GitHub 加速前缀。';
  } else if (avail) {
    studioCard.classList.add(gitManaged ? 'warn' : 'info');
    badge.className = 'badge ' + (gitManaged ? 'b-amber' : 'b-blue');
    badge.textContent = gitManaged ? 'Git 仓库模式' : (skipped ? '已跳过提醒' : '发现新版本');
    if (info.block_reason) {
      summary.textContent = info.block_reason;
    } else {
      const sz = info.asset_size ? `（约 ${(info.asset_size / 1024).toFixed(0)} KB` : '（';
      const shaHint = info.expected_sha256 ? ` · SHA-256 ${info.expected_sha256.slice(0, 10)}…）` : '）';
      summary.textContent = `检测到新版本 Tela Studio v${latVer} ${sz}${shaHint}，可一键校验下载并自动重启生效。`;
    }
  } else if (info.ok === true) {
    studioCard.classList.add('ok');
    badge.className = 'badge b-green';
    badge.textContent = '已是最新版本';
    summary.textContent = `当前 Tela Studio v${curVer} 已是最新正式版本。`;
  } else {
    badge.className = 'badge';
    badge.textContent = '尚未检查';
    summary.textContent = '点击「立即检查」可向 GitHub 获取最新正式版与校验信息。';
  }

  const notesWrap = document.getElementById('updNotesWrap');
  const notesBox = document.getElementById('updNotesBox');
  const hasNotes = !!(info.release_notes && info.release_notes.trim());
  notesWrap.classList.toggle('hidden', !hasNotes);
  if (hasNotes) notesBox.textContent = info.release_notes;

  document.getElementById('btnApplyUpdate').classList.toggle('hidden', !info.can_self_update || pendingApply);
  document.getElementById('btnApplyPending').classList.toggle('hidden', !pendingApply || gitManaged);
  document.getElementById('btnSkipUpdate').classList.toggle('hidden', !(avail && !skipped));
  document.getElementById('btnUnskipUpdate').classList.toggle('hidden', !(avail && skipped));
  const relLink = document.getElementById('updReleaseLink');
  if (relLink) relLink.href = info.release_url || localMeta.releases_url || 'https://github.com/panxxpan/Tela-H3-Studio/releases';

  const tc = info.tela_compat || localMeta.tela_compat || {};
  const telaCard = document.getElementById('updTelaCard');
  const telaBadge = document.getElementById('updTelaBadge');
  telaCard.className = 'upd-card';
  const stMap = {
    optimal: { cls: 'ok', bcls: 'b-green', lbl: '最佳兼容' },
    compatible_upgradable: { cls: 'info', bcls: 'b-blue', lbl: '已兼容 · 可选升级' },
    upgrade_required: { cls: 'warn', bcls: 'b-amber', lbl: '建议升级引擎' },
    missing: { cls: 'err', bcls: 'b-red', lbl: '未检测到引擎' },
    unknown: { cls: 'warn', bcls: 'b-amber', lbl: '版本未知' },
  };
  const m = stMap[tc.status] || { cls: '', bcls: '', lbl: '状态未知' };
  if (m.cls) telaCard.classList.add(m.cls);
  telaBadge.className = 'badge ' + m.bcls;
  telaBadge.textContent = m.lbl;
  document.getElementById('updTelaLocal').textContent = tc.tela_exists ? (tc.local_version ? 'v' + tc.local_version : '未知') : '未安装';
  document.getElementById('updTelaBest').textContent = 'v' + (tc.best_version || '0.5.24');
  document.getElementById('updTelaMin').textContent = 'v' + (tc.min_version || '0.5.1');
  document.getElementById('updTelaSummary').textContent = tc.summary || '正在核对本机 Tela 引擎版本...';
  const tLink = document.getElementById('updTelaLink');
  if (tLink && tc.releases_url) tLink.href = tc.releases_url;

  const backups = info.backups || localMeta.backups || [];
  const bakWrap = document.getElementById('updBackupsWrap');
  const bakList = document.getElementById('updBackupsList');
  bakWrap.classList.toggle('hidden', backups.length === 0 || gitManaged);
  if (backups.length && !gitManaged) {
    bakList.innerHTML = backups.map(b => `
      <div class="upd-bak-row">
        <div style="min-width:0;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="badge b-blue mono" data-i18n-skip>v${esc(b.version || '?')}</span>
          <span class="sub mono" data-i18n-skip>${esc(b.created_at || b.name)} · ${b.size_kb} KB</span>
        </div>
        <button type="button" class="btn btn-sm" data-backup="${esc(b.name)}" onclick="rollbackStudioUpdate(this.dataset.backup)">回滚并重启</button>
      </div>`).join('');
  }

  const modeNote = document.getElementById('updModeNote');
  if (modeNote) {
    modeNote.textContent = gitManaged
      ? 'Git 仓库保护模式：已禁用自动覆盖'
      : (supervised ? '托管重启模式：更新后自动重启并刷新页面' : '独立进程模式：更新写入后请手动重启服务');
  }
}

export async function checkStudioUpdate(force = false, opts = {}) {
  if (store.updateChecking) return;
  store.updateChecking = true;
  const btn = document.getElementById('btnCheckUpdate');
  if (btn) btn.disabled = true;
  if (document.getElementById('updateModal')?.classList.contains('open')) renderUpdateModal();
  try {
    const res = await callApiJson(`/api/update/check?force=${force ? '1' : '0'}`);
    store.updateInfo = res;
    renderTopUpdatePill();
    if (document.getElementById('updateModal')?.classList.contains('open')) renderUpdateModal();
    if (!opts.silent) {
      if (res.ok === false) toast(res.error || '暂时无法连接 GitHub');
      else if (res.update_available) toast(`发现新版本 Tela Studio v${res.latest_version}`);
      else toast(`当前已是最新版本 v${res.current_version}`);
    }
  } catch (err) {
    if (!opts.silent) toast('检查更新失败：' + err.message);
  } finally {
    store.updateChecking = false;
    if (btn) btn.disabled = false;
    if (document.getElementById('updateModal')?.classList.contains('open')) renderUpdateModal();
  }
}

export async function startStudioUpdate() {
  try {
    await callApiJson('/api/update/prepare', { method: 'POST', body: JSON.stringify({}) });
    closeModal('updateModal');
    callStartTaskWatch();
    toast('开始下载并校验新版本，请勿关闭窗口...');
  } catch (err) {
    toast(err.message);
  }
}

export const prepareStudioUpdate = startStudioUpdate;

export async function rollbackStudioUpdate(backupName) {
  if (!backupName) return;
  try {
    const res = await callApiJson('/api/update/rollback', {
      method: 'POST',
      body: JSON.stringify({ backup_name: backupName })
    });
    if (res.ready_to_restart) {
      closeModal('updateModal');
      await triggerUpdateRestart(res);
    }
  } catch (err) {
    toast(err.message);
  }
}

export async function skipStudioUpdate() {
  if (!store.updateInfo?.latest_version) return;
  try {
    await callApiJson('/api/update/skip', {
      method: 'POST',
      body: JSON.stringify({ version: store.updateInfo.latest_version })
    });
    store.updateInfo.skipped = true;
    renderTopUpdatePill();
    renderUpdateModal();
    toast(`已跳过 v${store.updateInfo.latest_version} 的顶栏提醒`);
  } catch (err) { toast(err.message); }
}

export const skipStudioUpdateVersion = skipStudioUpdate;

export async function unskipStudioUpdate() {
  try {
    await callApiJson('/api/update/skip', { method: 'POST', body: JSON.stringify({ version: '' }) });
    if (store.updateInfo) store.updateInfo.skipped = false;
    renderTopUpdatePill();
    renderUpdateModal();
    toast('已恢复新版本提醒');
  } catch (err) { toast(err.message); }
}

export async function triggerUpdateRestart(prepResult = null) {
  const overlay = document.getElementById('restartOverlay');
  const titleEl = document.getElementById('restartTitle');
  const descEl = document.getElementById('restartDesc');
  const spinEl = document.getElementById('restartSpin');
  const reloadBtn = document.getElementById('btnManualReload');
  const targetVer = prepResult?.to_version ? ` v${prepResult.to_version}` : '';
  if (overlay) overlay.classList.remove('hidden');
  if (spinEl) spinEl.classList.remove('hidden');
  if (reloadBtn) reloadBtn.classList.add('hidden');
  if (titleEl) titleEl.textContent = `正在应用更新${targetVer}并重启 Tela Studio...`;
  if (descEl) descEl.textContent = '请勿关闭黑色终端窗口，新版本就绪后页面将自动刷新。';

  try {
    const res = await callApiJson('/api/update/restart', { method: 'POST' });
    if (!res.supervised) {
      if (spinEl) spinEl.classList.add('hidden');
      if (titleEl) titleEl.textContent = '更新文件已安装完成';
      if (descEl) descEl.textContent = res.message || '请在终端重新启动 Tela Studio 后点击下方刷新页面。';
      if (reloadBtn) reloadBtn.classList.remove('hidden');
      return;
    }
  } catch (err) {
    if (overlay) overlay.classList.add('hidden');
    toast('触发重启失败：' + err.message);
    return;
  }

  const deadline = Date.now() + 50000;
  let sawDown = false;
  await new Promise(r => setTimeout(r, 1200));
  while (Date.now() < deadline) {
    try {
      const resp = await fetch('/api/status', { cache: 'no-store' });
      if (resp.ok) {
        const data = await resp.json().catch(() => null);
        if (sawDown || (prepResult?.to_version && data?.version === prepResult.to_version)) {
          window.location.reload();
          return;
        }
      } else {
        sawDown = true;
      }
    } catch {
      sawDown = true;
    }
    await new Promise(r => setTimeout(r, 1000));
  }
  if (spinEl) spinEl.classList.add('hidden');
  if (titleEl) titleEl.textContent = '等待服务重启超时';
  if (descEl) descEl.textContent = '请检查终端窗口状态；若服务已启动，请点击下方按钮手动刷新。';
  if (reloadBtn) reloadBtn.classList.remove('hidden');
}

export const restartForStudioUpdate = triggerUpdateRestart;

let _expCanvasLoadPromise = null;

export async function openExperimentalCanvas() {
  try {
    let patchStamp = '';
    if (!document.getElementById('telaCanvasCss') || typeof globalThis.openTelaCanvas !== 'function') {
      try {
        const st = await callApiJson('/canvas/patch/status');
        if (st?.asset_stamp) patchStamp = '&p=' + encodeURIComponent(String(st.asset_stamp));
      } catch {}
    }
    if (!document.getElementById('telaCanvasCss')) {
      const link = document.createElement('link');
      link.id = 'telaCanvasCss';
      link.rel = 'stylesheet';
      link.href = '/static/canvas/tela-canvas.css?v=0.5.5' + patchStamp;
      (document.head || document.documentElement || document.body)?.appendChild?.(link);
    }
    if (typeof globalThis.openTelaCanvas !== 'function') {
      if (!_expCanvasLoadPromise) {
        _expCanvasLoadPromise = new Promise((resolve, reject) => {
          let script = document.getElementById('telaCanvasJs');
          const isNew = !script;
          if (!script) {
            script = document.createElement('script');
            script.id = 'telaCanvasJs';
            script.src = '/static/canvas/tela-canvas.js?v=0.5.5' + patchStamp;
            script.async = true;
          }
          const cleanup = () => {
            script.removeEventListener?.('load', onLoad);
            script.removeEventListener?.('error', onErr);
            if (script.onload === onLoad) script.onload = null;
            if (script.onerror === onErr) script.onerror = null;
          };
          const onLoad = () => { cleanup(); resolve(); };
          const onErr = () => { cleanup(); reject(new Error('无法加载无限画布实验模块')); };
          if (typeof script.addEventListener === 'function') {
            script.addEventListener('load', onLoad);
            script.addEventListener('error', onErr);
          } else {
            script.onload = onLoad;
            script.onerror = onErr;
          }
          if (isNew) {
            (document.body || document.head || document.documentElement)?.appendChild?.(script);
          }
          if (typeof globalThis.openTelaCanvas === 'function') {
            cleanup();
            resolve();
          }
        });
      }
      await _expCanvasLoadPromise;
    }
    if (typeof globalThis.openTelaCanvas !== 'function') {
      throw new Error('无限画布入口未就绪');
    }
    globalThis.openTelaCanvas();
  } catch (err) {
    _expCanvasLoadPromise = null;
    document.getElementById('telaCanvasJs')?.remove?.();
    toast(err?.message || '打开无限画布失败');
  }
}

registerActions({
  ModalHost,
  openModal,
  closeModal,
  initModalHost,
  _updatePromptExpandStats,
  openPromptExpand,
  openShotPromptExpand,
  _applyPromptExpandValue,
  onPromptExpandInput,
  syncPromptExpandBack,
  closePromptExpand,
  insertCutInExpanded,
  clearExpandedPrompt,
  openPromptGuideModal,
  openPromptGuide,
  closePromptGuide,
  switchPromptGuideTopic,
  toggleAllPromptGuideSections,
  renderGpuOptions,
  onSwitchGpuDevice,
  onSettingsGpuChange,
  openModelsModal,
  openModelsHighlight,
  closeModelsModal,
  openComfyModal,
  renderModelManager,
  setMgrPrec,
  togglePkg,
  toggleMgrPkg,
  toggleAllPkgs,
  browseFolder,
  applyComfyDir,
  scanModelDirectory,
  renderExtraModelDirs,
  addExtraModelDir,
  removeExtraModelDir,
  _fmtBytesMb,
  scanStorageDuplicates,
  runStorageDedup,
  runStorageDeduplicate,
  normalizeModelDownloadSource,
  syncModelDownloadSourceSelects,
  onModelDownloadSourceChange,
  syncModelDownloadProxyInputs,
  onModelDownloadProxyChange,
  downloadSelectedBundle,
  downloadSelectedBundles,
  downloadSingleModel,
  fixAllEnv,
  configureFfmpeg,
  runLocalQuantize,
  quantizeLocalModel,
  selectVramBudgetMode,
  updateCustomVramBadge,
  refreshSettingsGpuAndVram,
  switchSettingsTab,
  captureSettingsSnapshot,
  fillSettingsModal,
  loadMcpStatus,
  renderMcpSettings,
  applyMcpLanConfig,
  toggleMcpTokenVisibility,
  copyMcpToken,
  copyMcpClientJson,
  rotateMcpToken,
  configureMcpFirewall,
  setLlmProviderMode,
  scanLocalAiAgents,
  selectLocalAiAgent,
  applyLlmApiPreset,
  applyLlmSysPromptPreset,
  refreshTelaServeStatus,
  startTelaServe,
  stopTelaServe,
  requestStudioExit,
  fetchLlmModels,
  testLlmConn,
  onRamBudgetModeChange,
  discardSettingsChanges,
  saveSettings,
  syncUpdateMetaFromStatus,
  renderTopUpdatePill,
  openUpdateModal,
  renderUpdateModal,
  checkStudioUpdate,
  startStudioUpdate,
  prepareStudioUpdate,
  rollbackStudioUpdate,
  skipStudioUpdate,
  skipStudioUpdateVersion,
  unskipStudioUpdate,
  triggerUpdateRestart,
  restartForStudioUpdate,
  openExperimentalCanvas,
});
