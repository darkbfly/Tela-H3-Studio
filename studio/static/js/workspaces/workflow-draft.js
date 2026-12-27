/* ============================================================================
 * Tela Studio Workflow Draft Inbox Consumer (Prefill UI Without Enqueuing)
 * ========================================================================== */

import { state } from '../core/store-schema.js';
import {
  buildThumbUrl,
  invokeAction,
  registerActions,
  toast,
} from '../core/binding-actions.js';
import { callApiJson } from '../core/api-stream.js';
import { setTask } from '../components/shared-panels.js';
import { applySuggestedMediaAspect, captureDraftPrompt } from '../components/media-prompt.js';
import { setImgSubmode, syncImgField } from './image-upscale.js';
import { setVidSubmode, syncVidField } from './video-swap.js';
import { applyRecipe } from './preflight-queue.js';

let _draftPollTimer = null;
let _draftPollBusy = false;
let _lastDraftId = 0;

function _normalizeDraftMedia(media) {
  if (!media || typeof media !== 'object') return null;
  const path = String(media.path || '').trim();
  const url = String(media.url || '').trim();
  if (!path && !url) return null;
  const origName = String(media.orig_name || media.name || '').trim() || (path.split(/[\\/]/).pop() || 'media');
  const thumbUrl = String(media.thumb_url || '').trim() || (url ? buildThumbUrl(url, '', 360) : '');
  const mediaType = String(media.media_type || 'image').trim().toLowerCase() || 'image';
  return {
    path,
    url,
    thumbUrl,
    name: origName,
    media_type: mediaType,
    meta: media.meta && typeof media.meta === 'object' ? media.meta : null,
  };
}

export function applyWorkflowDraft(draft) {
  if (!draft || typeof draft !== 'object') return false;
  const mode = String(draft.mode || 'video_fl2va').trim().toLowerCase();
  const prompt = String(draft.prompt || '').trim();
  const recipeId = String(draft.recipe_id || '').trim();
  const aspect = String(draft.aspect || '').trim();
  const seconds = draft.seconds != null ? Number(draft.seconds) : NaN;
  const media = _normalizeDraftMedia(draft.media);

  if (mode === 'image') {
    setTask('image');
    setImgSubmode('standard');
    if (media) {
      state.image.refs = [{
        path: media.path,
        url: media.url,
        thumbUrl: media.thumbUrl,
        name: media.name,
      }];
      invokeAction('renderImgRefList');
    }
    if (aspect && aspect.toLowerCase() !== 'auto') {
      syncImgField('aspect', aspect);
    } else if (media) {
      applySuggestedMediaAspect('image', media.meta, media.url);
    }
    if (prompt) {
      syncImgField('prompt', prompt);
      captureDraftPrompt('image', prompt);
    }
    invokeAction('schedulePreview', true);
    toast('已填入生图工作流草稿（未执行，请确认后手动生成）');
    return true;
  }

  setTask('video');
  const targetSub = mode === 'video_multiref' ? 'multiref' : 'fl2va';
  setVidSubmode(targetSub);

  if (targetSub === 'multiref') {
    if (media) {
      state.video.multiItems = [{
        path: media.path,
        url: media.url,
        thumbUrl: media.thumbUrl,
        name: media.name,
        media_type: media.media_type,
      }];
      invokeAction('renderVidMultiList');
    }
  } else if (media) {
    state.video.firstPath = media.path;
    state.video.firstUrl = media.url;
    state.video.firstThumbUrl = media.thumbUrl;
    state.video.firstName = media.name;
    state.video.firstMeta = media.meta;
    invokeAction('renderVidDrops');
  }

  // Apply recipe before prompt/aspect/seconds so draft overrides win.
  if (recipeId) {
    applyRecipe(recipeId, { silent: true });
  }
  if (aspect && aspect.toLowerCase() !== 'auto') {
    syncVidField('aspect', aspect);
  } else if (media) {
    applySuggestedMediaAspect('video', media.meta, media.url);
  }
  if (!Number.isNaN(seconds) && seconds > 0) syncVidField('seconds', seconds);
  if (prompt) {
    syncVidField('prompt', prompt);
    captureDraftPrompt('video', prompt);
  }
  invokeAction('schedulePreview', true);

  const label = targetSub === 'multiref' ? '视频多参工作流' : '视频首帧工作流';
  const recipeNote = draft.recipe_name ? ` · ${draft.recipe_name}` : '';
  toast(`已填入${label}草稿${recipeNote}（未执行，请确认后手动生成）`);
  return true;
}

export async function pollWorkflowDrafts() {
  if (_draftPollBusy) return;
  _draftPollBusy = true;
  try {
    const res = await callApiJson(`/api/workflow/drafts?since_id=${encodeURIComponent(String(_lastDraftId))}`);
    const drafts = Array.isArray(res?.drafts) ? res.drafts : [];
    if (drafts.length === 0) return;

    const latestDraft = drafts[drafts.length - 1];
    const maxId = Math.max(...drafts.map(d => Number(d?.id || 0)));
    if (maxId > _lastDraftId) _lastDraftId = maxId;

    applyWorkflowDraft(latestDraft);

    await Promise.allSettled(
      drafts
        .map(d => Number(d?.id || 0))
        .filter(id => id > 0)
        .map(id => callApiJson(`/api/workflow/drafts/${encodeURIComponent(String(id))}/ack`, { method: 'POST' })),
    );
  } catch {
    // Ignore transient polling failures silently.
  } finally {
    _draftPollBusy = false;
  }
}

export function startWorkflowDraftWatch(intervalMs = 2000) {
  if (_draftPollTimer) return;
  pollWorkflowDrafts();
  _draftPollTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    pollWorkflowDrafts();
  }, Math.max(1000, Number(intervalMs) || 2000));
  if (typeof document !== 'undefined') {
    document.addEventListener?.('visibilitychange', () => {
      if (!document.hidden) pollWorkflowDrafts();
    });
  }
}

registerActions({
  applyWorkflowDraft,
  pollWorkflowDrafts,
  startWorkflowDraftWatch,
});
