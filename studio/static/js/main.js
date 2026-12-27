/* ============================================================================
 * Tela Studio Frontend ESM Entrypoint & Deterministic Boot Sequence
 * ========================================================================== */

import {
  store,
  state,
  captureWorkspacePrefs,
  saveWorkspacePrefs,
  restoreWorkspacePrefs,
  resetWorkspacePrefs,
} from './core/store-schema.js';
import {
  registerActions,
  initActionDelegation,
  initHwDock,
  initLayoutStickyObserver,
  syncLayoutStickyOffsets,
  startHwWatch,
  getThemePref,
  syncThemeControls,
  refreshResolutionLabels,
} from './core/binding-actions.js';
import { bindTermScrollListener } from './core/api-stream.js';
import { initModalHost, checkStudioUpdate } from './modals/system-modals.js';
import { syncOfficialAndIntegrityUi } from './modals/anti-resale.js';
import {
  mountStage,
  setMode,
  setTask,
  renderProRail,
  initSearchableLoraSelects,
  syncAllSearchSelects,
} from './components/shared-panels.js';
import {
  loadPromptBank,
  bindRefAutocomplete,
  bindDropZones,
  initDialogueHighlight,
  initLightboxControls,
} from './components/media-prompt.js';
import {
  syncImgField,
  syncUpscaleField,
} from './workspaces/image-upscale.js';
import {
  syncVidField,
  syncSwapField,
  setShotsMode,
} from './workspaces/video-swap.js';
import { initVideoReframe } from './workspaces/video-reframe.js';
import { loadGallery, pauseAllStageVideos, releaseStageVideos } from './components/stage-gallery.js';
import {
  loadStatus,
  loadRecipes,
  schedulePreview,
} from './workspaces/preflight-queue.js';
import { startWorkflowDraftWatch } from './workspaces/workflow-draft.js';
import { initPresetWorkshop } from './workspaces/preset-workshop.js';
import './workspaces/preset-workshop-io.js';
import { initBeginnerWizard } from './workspaces/beginner-wizard.js';

globalThis.__telaState = state;

export async function bootStudioApp() {
  if (globalThis._studioBootStarted) return;
  globalThis._studioBootStarted = true;
  if (globalThis._studioBootWatchdog) {
    clearTimeout(globalThis._studioBootWatchdog);
    globalThis._studioBootWatchdog = null;
  }
  syncThemeControls();
  try {
    window.matchMedia?.('(prefers-color-scheme: dark)').addEventListener('change', () => {
      if (getThemePref() === 'auto') syncThemeControls('auto');
    });
  } catch {}
  initActionDelegation();
  initModalHost();
  const i18nReady = (typeof window !== 'undefined' && window.I18n)
    ? window.I18n.ready
    : (typeof I18n !== 'undefined' ? I18n.ready : null);
  if (i18nReady) {
    try { await Promise.race([i18nReady, new Promise(r => setTimeout(r, 2500))]); } catch {}
  }
  initHwDock();
  initLayoutStickyObserver();
  bindTermScrollListener();
  syncVidField('aspect', '16:9');
  syncImgField('aspect', '9:16');
  syncSwapField('aspect', 'auto');
  syncUpscaleField('upscaler', state.upscale.upscaler);
  ['bVidPrompt', 'pVidPrompt', 'bSwapEditPrompt', 'pSwapCustomPrompt', 'bSwapSceneNote', 'pSwapSceneNote', 'bImgPrompt', 'pImgPrompt', 'promptExpandTextarea'].forEach(id => {
    bindRefAutocomplete(document.getElementById(id));
  });
  refreshResolutionLabels();
  initDialogueHighlight();
  initLightboxControls();
  bindDropZones();
  setShotsMode('frames', { silent: true });
  mountStage();
  initSearchableLoraSelects();
  setMode(store.mode, false);
  setTask(store.task);
  if (store.mode === 'pro') renderProRail();
  await Promise.all([loadStatus(), loadRecipes(), loadPromptBank(), loadGallery()]);
  syncOfficialAndIntegrityUi(store.appStatus);
  restoreWorkspacePrefs();
  initPresetWorkshop();
  initBeginnerWizard();
  initVideoReframe();
  syncAllSearchSelects();
  store._workspacePrefsReady = true;
  schedulePreview(true);
  syncLayoutStickyOffsets();
  startHwWatch();
  startWorkflowDraftWatch();
  if (store.appStatus?.config?.auto_check_update !== false) {
    checkStudioUpdate(false, { silent: true });
  }
}

registerActions({
  bootStudioApp,
  captureWorkspacePrefs,
  saveWorkspacePrefs,
  restoreWorkspacePrefs,
  resetWorkspacePrefs,
});

if (typeof window !== 'undefined') {
  window.addEventListener?.('beforeunload', () => { saveWorkspacePrefs(true); });
  window.addEventListener?.('pagehide', () => { releaseStageVideos(''); });
}
if (typeof document !== 'undefined') {
  document.addEventListener?.('visibilitychange', () => {
    if (document.hidden) {
      pauseAllStageVideos();
      releaseStageVideos(store.task);
    }
  });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootStudioApp);
  } else if (document.readyState === 'interactive' || document.readyState === 'complete') {
    bootStudioApp();
  }
}
