const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const read = (rel) => fs.readFileSync(path.join(root, rel), 'utf8');

const stripEsmForVm = (src) => src
  .replace(/^[ \t]*import[ \t]+['"][^'"]+['"][ \t]*;?(?:[ \t]*\/\/[^\n]*)?[ \t]*$/gm, '')
  .replace(/^[ \t]*import[ \t]+(?:[^;'"()=\n]+|,\s*\{[^}]*\}|\{[^}]*\})*?\bfrom[ \t]+['"][^'"]+['"][ \t]*;?(?:[ \t]*\/\/[^\n]*)?[ \t]*$/gm, '')
  .replace(/^[ \t]*export[ \t]+\*[^;\n]*;?(?:[ \t]*\/\/[^\n]*)?[ \t]*$/gm, '')
  .replace(/^[ \t]*export[ \t]*\{[^}]*\}(?:[ \t]*from[ \t]+['"][^'"]+['"])?[ \t]*;?(?:[ \t]*\/\/[^\n]*)?[ \t]*$/gm, '')
  .replace(/^[ \t]*export[ \t]+async[ \t]+function\b/gm, 'async function')
  .replace(/^[ \t]*export[ \t]+function\b/gm, 'function')
  .replace(/^[ \t]*export[ \t]+const\b/gm, 'const')
  .replace(/^[ \t]*export[ \t]+let\b/gm, 'let')
  .replace(/^[ \t]*export[ \t]+var\b/gm, 'var')
  .replace(/^[ \t]*export[ \t]+class\b/gm, 'class')
  .replace(/^[ \t]*export[ \t]+default[ \t]+/gm, '');

function makeMockClassList() {
  const set = new Set();
  return {
    _set: set,
    add: (...cs) => cs.forEach((c) => set.add(c)),
    remove: (...cs) => cs.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      const on = force === undefined ? !set.has(c) : !!force;
      if (on) set.add(c);
      else set.delete(c);
      return on;
    },
  };
}

class AuditMockNode {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this.id = '';
    this.className = '';
    this.classList = makeMockClassList();
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this.children = [];
    this.options = [];
    this.selectedOptions = [];
    this.parentNode = null;
    this.listeners = {};
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.textContent = '';
    this._innerHTML = '';
    this.src = '';
    this.open = false;
  }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(v) { this._innerHTML = String(v ?? ''); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    if (child.tagName === 'OPTION') {
      this.options.push(child);
      if (!this.value) this.value = child.value;
    }
    return child;
  }
  addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
  querySelector(sel) {
    if (sel === 'button' && this.tagName === 'DIV') {
      if (!this._autoBtn) this._autoBtn = new AuditMockNode('button');
      return this._autoBtn;
    }
    return null;
  }
  querySelectorAll() { return []; }
  closest() { return null; }
  insertBefore(n) { this.children.push(n); return n; }
  remove() {}
  focus() {}
}

function createAuditEnv(fetchImpl) {
  const order = JSON.parse(read('studio/static/js/module_order.json'));
  const els = new Map();
  const toasts = [];
  const doc = {
    activeElement: null,
    pictureInPictureElement: null,
    hidden: false,
    readyState: 'complete',
    createElement: (tag) => new AuditMockNode(tag),
    getElementById(id) {
      if (!els.has(id)) {
        const n = new AuditMockNode(id.includes('Lora') || id.includes('Delay') || id.includes('Filter') ? 'select' : 'div');
        n.id = id;
        els.set(id, n);
      }
      return els.get(id);
    },
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener() {},
  };
  const ctx = vm.createContext({
    document: doc,
    addEventListener() {},
    removeEventListener() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    console,
    navigator: { clipboard: { writeText: async () => {} } },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    Event: class Event { constructor(t) { this.type = t; } stopPropagation() {} preventDefault() {} },
    EventSource: class EventSource { constructor(u) { this.url = u; } close() {} },
    FormData: class FormData { append() {} },
    confirm: () => true,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    requestAnimationFrame: (fn) => fn(),
    I18n: { text: (s) => s, sourceText: (el) => el?.textContent || '', taskText: (s) => s, protect: (s) => s, ready: Promise.resolve() },
    fetch: fetchImpl,
    URLSearchParams,
    encodeURIComponent,
    decodeURIComponent,
    Math, Number, String, Array, Object, Set, Map, WeakMap, JSON, Promise, Date, RegExp, Error, TypeError,
  });
  ctx.globalThis = ctx;
  ctx.window = ctx;
  ctx._studioBootStarted = true;
  for (const rel of order) {
    const norm = rel.startsWith('studio/static/') ? rel : `studio/static/${rel.replace(/^\/+/, '')}`;
    vm.runInContext(stripEsmForVm(read(norm)), ctx, { filename: norm });
  }
  ctx.toast = (msg) => toasts.push(String(msg));
  ctx.appStatus = {
    version: '0.5.8',
    config: { models_dir: 'C:/models' },
    env: { gpu_cc: 89, doctor: { gpu_cc: 89, vram_total_gb: 24 } },
    models: { available_dit: [], available_loras: [], available_upscalers: [], available_latent_upscalers: [] },
  };
  ctx.modelReadiness = { ready: true, reasons: [] };
  return { ctx, doc, toasts };
}

test('#04 auto-shutdown cancel failure keeps banner visible, shows retry button, and never toasts success', async () => {
  const { ctx, doc, toasts } = createAuditEnv(async (url) => {
    if (url === '/api/queue/auto-shutdown/cancel') {
      return {
        ok: true,
        json: async () => ({
          ok: false,
          error: 'Access denied',
          auto_shutdown: {
            enabled: false,
            delay_sec: 180,
            countdown_active: true,
            remaining_sec: 90,
            cancel_failed: true,
            command_error: 'Access denied',
          },
        }),
      };
    }
    if (url === '/api/queue/auto-shutdown') {
      return {
        ok: true,
        json: async () => ({
          ok: false,
          error: 'Access denied',
          auto_shutdown: {
            enabled: false,
            delay_sec: 180,
            countdown_active: true,
            remaining_sec: 90,
            cancel_failed: true,
            command_error: 'Access denied',
          },
        }),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  });

  ctx.applyAutoShutdownSnapshot({ enabled: true, delay_sec: 180, countdown_active: true, remaining_sec: 90 });
  await ctx.cancelAutoShutdown();
  assert.equal(doc.getElementById('autoShutdownBanner').classList.contains('hidden'), false);
  assert.ok(doc.getElementById('autoShutdownBannerTxt').textContent.includes('Access denied'));
  assert.equal(doc.getElementById('autoShutdownBanner').querySelector('button').textContent, '重试取消关机');
  assert.equal(doc.getElementById('tdAutoShutdownHint').textContent, '撤销失败 · 待重试');
  assert.ok(!toasts.some((m) => m === '已取消关机'));
  assert.ok(toasts.some((m) => m.includes('取消关机失败')));

  toasts.length = 0;
  await ctx.toggleAutoShutdown(false);
  assert.ok(toasts.some((m) => m.includes('撤销当前系统关机失败')));
  assert.ok(!toasts.some((m) => m === '已关闭完成后自动关机'));
});

test('#06 switching workspace during preflight cancels submission instead of posting new params to old endpoint', async () => {
  const calls = [];
  let resolvePreview;
  const { ctx, toasts } = createAuditEnv(async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url, body });
    if (url === '/api/preview-cmd') {
      return new Promise((res) => {
        resolvePreview = () => res({ ok: true, json: async () => ({ has_errors: false, has_warnings: false, conflicts: [], effective: {}, vram_plan: {} }) });
      });
    }
    return { ok: true, json: async () => ({ ok: true, queued: 1, tasks: [], queue: { total_queued: 1 } }) };
  });

  ctx.setTask('video');
  ctx.modelReadiness = { ready: true, reasons: [] };
  ctx.state.video.prompt = 'Prompt A';
  ctx.state.image.prompt = 'Prompt B';
  ctx.state.image.submode = 'standard';

  const submitPromise = ctx.submitGeneration(false, false);
  await Promise.resolve();
  assert.equal(typeof resolvePreview, 'function', `preview-cmd should be in flight; toasts=${JSON.stringify(toasts)}, calls=${JSON.stringify(calls)}`);
  // Switch workspace while /api/preview-cmd is in flight
  ctx.setTask('image');
  resolvePreview();
  await submitPromise;

  assert.equal(calls.filter((c) => c.url.startsWith('/api/generate/')).length, 0, 'must not submit after workspace switch');
  assert.ok(toasts.some((m) => m.includes('已取消旧的提交预检')));

  // Also test confirmPreflightRun rejects stale token if prompt edited after warning modal opened
  calls.length = 0;
  toasts.length = 0;
  let nextPreviewPayload = { has_errors: false, has_warnings: true, conflicts: [{ severity: 'warn', layer: 'L3', message: 'warn' }], effective: {}, vram_plan: {} };
  ctx.fetch = async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url, body });
    if (url === '/api/preview-cmd') return { ok: true, json: async () => nextPreviewPayload };
    return { ok: true, json: async () => ({ ok: true, queued: 1, tasks: [], queue: { total_queued: 1 } }) };
  };
  // Default preflight_warn_popup=false: WARN does not block or pop up confirmation modal
  ctx.appStatus = ctx.appStatus || {};
  ctx.appStatus.config = { ...(ctx.appStatus.config || {}), preflight_warn_popup: false };
  ctx.setTask('video');
  ctx.modelReadiness = { ready: true, reasons: [] };
  ctx.state.video.prompt = 'Warn prompt default';
  await ctx.submitGeneration(false, false);
  assert.equal(calls.filter((c) => c.url.startsWith('/api/generate/')).length, 1, 'WARN should submit directly when preflight_warn_popup is off');

  // With preflight_warn_popup=true: confirmPreflightRun rejects stale token if prompt edited after warning modal opened
  calls.length = 0;
  toasts.length = 0;
  ctx.appStatus.config.preflight_warn_popup = true;
  ctx.state.video.prompt = 'Warn prompt 1';
  await ctx.submitGeneration(false, false);
  // Edit prompt after modal opened (without even waiting for schedulePreview)
  ctx.state.video.prompt = 'Warn prompt 2';
  nextPreviewPayload = { has_errors: false, has_warnings: true, conflicts: [{ severity: 'warn', layer: 'L3', message: 'warn2' }], effective: {}, vram_plan: {} };
  ctx.confirmPreflightRun();
  await Promise.resolve();
  assert.ok(toasts.some((m) => m.includes('正在重新检查后提交')));
  assert.equal(calls.filter((c) => c.url.startsWith('/api/generate/')).length, 0, 'must not bypass warning check on changed params');
});

test('#07 storyboard replay restores shotsRefs (with order, audio type, modifiers) and clears stale refs', () => {
  const { ctx } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));

  // Pre-load stale assets in both lists
  ctx.state.video.shotsRefs = [{ path: 'C:/old/old.png', url: '/outputs/uploads/old.png', name: 'old.png', media_type: 'image' }];
  ctx.state.video.multiItems = [{ path: 'C:/old/old2.png', url: '/outputs/uploads/old2.png', name: 'old2.png', media_type: 'image' }];

  const originalRefs = ['C:/outputs/uploads/hero.png:match:prompt', 'C:/outputs/uploads/voice.wav'];
  ctx.applyMetaParamsToWorkspace('video', {
    video_submode: 'shots',
    ref_items: originalRefs,
    shots: [
      { prompt: 'shot 1', seconds: 5, chain: true },
      { prompt: 'shot 2', seconds: 5, chain: true },
    ],
  });

  assert.equal(ctx.state.video.multiItems.length, 0);
  assert.equal(ctx.state.video.shotsRefs.length, 2);
  assert.equal(ctx.state.video.shotsRefs[0].sizeMode, 'match');
  assert.equal(ctx.state.video.shotsRefs[0].promptOnly, true);
  assert.equal(ctx.state.video.shotsRefs[1].media_type, 'audio');
  const payload = ctx.buildVideoPayload(true);
  assert.deepEqual(payload.ref_items, originalRefs);
});

test('#08 replay round-trips outpaint, dual-pass, and RelayVSR chunking settings and resets on absence', () => {
  const { ctx } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));

  // 1. Outpaint
  ctx.mode = 'pro';
  ctx.applyMetaParamsToWorkspace('video', {
    video_submode: 'inpaint',
    canvas_path: 'C:/outputs/uploads/src.mp4',
    reframe_mode: 'outpaint',
    reframe_target_aspect: '9:16',
    reframe_anchor_x: 0.9,
    reframe_anchor_y: 0.2,
    reframe_zoom: 1.25,
    reframe_scene_desc: 'studio scene',
    reframe_target_desc: 'extend wall',
    aspect: '9:16',
  });
  let p = ctx.buildVideoPayload(true);
  assert.equal(p.reframe_mode, 'outpaint');
  assert.equal(p.reframe_target_aspect, '9:16');
  assert.equal(p.reframe_anchor_x, 0.9);
  assert.equal(p.reframe_anchor_y, 0.2);
  assert.equal(p.reframe_zoom, 1.25);

  // Classic replay clears outpaint
  ctx.applyMetaParamsToWorkspace('video', { video_submode: 'inpaint', canvas_path: 'C:/outputs/uploads/src.mp4' });
  p = ctx.buildVideoPayload(true);
  assert.equal(p.reframe_mode, '');

  // 2. Dual-pass
  ctx.applyMetaParamsToWorkspace('video', {
    video_submode: 'standard',
    prompt: 'dp',
    dual_pass_enabled: true,
    dual_pass_split_step: 4,
    dual_pass_sampler: 'res_2s',
    dual_pass_spark_mode: 'on',
    dual_pass_lora: 'refine.safetensors',
    dual_pass_lora_strength: 0.7,
    dual_pass_extra_loras: [{ file: 'ex.safetensors', strength: 0.5, mode: 'auto' }],
  });
  p = ctx.buildVideoPayload(true);
  assert.equal(p.dual_pass_enabled, true);
  assert.equal(p.dual_pass_split_step, 4);
  assert.equal(p.dual_pass_sampler, 'res_2s');
  assert.equal(p.dual_pass_lora, 'refine.safetensors');
  assert.equal(p.dual_pass_extra_loras.length, 1);

  ctx.applyMetaParamsToWorkspace('video', { video_submode: 'standard', prompt: 'plain' });
  p = ctx.buildVideoPayload(true);
  assert.equal(p.dual_pass_enabled, false);
  assert.equal(p.dual_pass_split_step, 0);

  // 3. RelayVSR chunking
  ctx.applyMetaParamsToWorkspace('upscale', {
    input_path: 'C:/outputs/videos/a.mp4',
    upscaler: 'relayvsr',
    relayvsr_chunk_mode: 'custom',
    relayvsr_chunk_sec: 60,
    relayvsr_chunk_overlap_frames: 5,
  });
  assert.equal(ctx.state.upscale.relayvsrChunkMode, 'custom');
  assert.equal(ctx.state.upscale.relayvsrChunkSec, 60);
  assert.equal(ctx.state.upscale.relayvsrChunkOverlap, 5);

  ctx.applyMetaParamsToWorkspace('upscale', {
    input_path: 'C:/outputs/videos/b.mp4',
    upscaler: 'relayvsr',
  });
  assert.equal(ctx.state.upscale.relayvsrChunkMode, 'auto');
  assert.equal(ctx.state.upscale.relayvsrChunkSec, 30);
  assert.equal(ctx.state.upscale.relayvsrChunkOverlap, 0);
});

test('#12 image mask editor uses .mask class instead of unstyled .modal-mask', () => {
  const html = read('studio/static/index.html');
  assert.ok(!html.includes('class="modal-mask"'));
  assert.match(html, /class="mask"\s+id="imgMaskEditorModal"/);
});

test('#14 replacing upscale input always resets stale inputThumbUrl', () => {
  const { ctx, doc } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));

  ctx.state.upscale.inputPath = 'C:/outputs/videos/old.mp4';
  ctx.state.upscale.inputUrl = '/outputs/videos/old.mp4';
  ctx.state.upscale.inputThumbUrl = '/api/thumb?src=old.mp4';
  ctx.state.upscale.inputName = 'old.mp4';

  ctx.clearUpscaleInput();
  assert.equal(ctx.state.upscale.inputThumbUrl, '');

  ctx.applyMetaParamsToWorkspace('upscale', { input_path: 'C:/outputs/videos/new.mp4', upscaler: 'relayvsr' });
  assert.ok(!ctx.state.upscale.inputThumbUrl.includes('old.mp4'));
  assert.ok(ctx.state.upscale.inputThumbUrl.includes('new.mp4'));
  assert.ok(!doc.getElementById('pUpDrop').innerHTML.includes('old.mp4'));

  ctx.activeStageItem = { kind: 'video', path: 'C:/outputs/videos/stage_new.mp4', url: '/outputs/videos/stage_new.mp4', thumb_url: '/api/thumb?src=stage_new.mp4', name: 'stage_new.mp4' };
  ctx.handoffActiveToUpscale();
  assert.equal(ctx.state.upscale.inputThumbUrl, '/api/thumb?src=stage_new.mp4');

  ctx.historyItems = [{ id: 'h1', kind: 'video', output_path: 'C:/outputs/videos/hist_new.mp4', result_url: '/outputs/videos/hist_new.mp4', output_name: 'hist_new.mp4' }];
  ctx.handoffHistoryToUpscale('h1');
  assert.ok(!ctx.state.upscale.inputThumbUrl.includes('stage_new.mp4'));
  assert.ok(ctx.state.upscale.inputThumbUrl.includes('hist_new.mp4'));
});

test('#15 history list ignores stale out-of-order response and surfaces error state', async () => {
  const pending = [];
  const { ctx, doc } = createAuditEnv(async (url) => {
    if (url.startsWith('/api/history?')) {
      return new Promise((resolve, reject) => pending.push({ url, resolve, reject }));
    }
    return { ok: true, json: async () => ({ ok: true }) };
  });

  doc.getElementById('thKindFilter').value = 'video';
  const pSlow = ctx.loadHistoryList();
  doc.getElementById('thKindFilter').value = 'image';
  const pFast = ctx.loadHistoryList();

  // Fast image response resolves first
  pending[1].resolve({ ok: true, json: async () => ({ items: [{ id: 'img1', kind: 'image', status: 'done', title: 'img' }], total: 1 }) });
  await pFast;
  // Slow video response resolves later -> must be ignored
  pending[0].resolve({ ok: true, json: async () => ({ items: [{ id: 'vid1', kind: 'video', status: 'done', title: 'vid' }], total: 1 }) });
  await pSlow;
  assert.deepEqual(ctx.historyItems.map((x) => x.id), ['img1']);

  // Network failure clears items, disables batch delete, renders retry button
  const pErr = ctx.loadHistoryList();
  pending[2].reject(new Error('network boom'));
  await pErr;
  assert.equal(ctx.historyItems.length, 0);
  assert.equal(doc.getElementById('btnHistDelSel').disabled, true);
  assert.ok(doc.getElementById('tdHistoryList').innerHTML.includes('历史记录加载失败'));
});

test('#16 beginner outpaint keeps left-rail summary and panel dimensions synchronized', () => {
  const { ctx, doc } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
  ctx.mode = 'beginner';
  ctx.task = 'video';
  ctx.state.video.submode = 'inpaint';
  ctx.state.video.reframeMode = 'outpaint';
  ctx.state.video.reframeFrame0Meta = null;
  ctx.state.video.activePreset = { id: 'scene_reframe_outpaint', title: 'AI 扩画幅', icon: '↔️', slots: { base: { submode: 'inpaint', reframe_mode: 'outpaint' } } };

  ctx.setReframeAspect('9:16');
  assert.ok(doc.getElementById('bWizRail').innerHTML.includes('9:16'));
  assert.ok(doc.getElementById('bWizRail').innerHTML.includes('736×1312'));
  assert.ok(doc.getElementById('bWizRail').innerHTML.includes('时长待确认'));
  assert.ok(doc.getElementById('bvReframeRoot').innerHTML.includes('736×1312'));

  ctx.setReframeAspect('1:1');
  assert.ok(doc.getElementById('bWizRail').innerHTML.includes('1:1'));
  assert.ok(doc.getElementById('bWizRail').innerHTML.includes('992×992'));
  assert.ok(doc.getElementById('bvReframeRoot').innerHTML.includes('992×992'));
});

test('Review R2: beginner stale activePreset does not override erase switch or replayed dual-pass settings', () => {
  const { ctx } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
  ctx.mode = 'beginner';
  ctx.setTask('video');
  ctx.pwApplyPresetToBeginner('video', 'scene_reframe_outpaint', { silent: true, skipSave: true });
  assert.equal(ctx.state.video.activePreset?.id, 'scene_reframe_outpaint');
  assert.equal(ctx.buildVideoPayload(true).reframe_mode, 'outpaint');

  // Switch to erase manually
  ctx.setVideoReframeMode('erase');
  assert.equal(ctx.state.video.reframeMode, 'erase');
  assert.equal(ctx.buildVideoPayload(true).reframe_mode, 'erase');

  // Replay erase with rect region
  ctx.pwApplyPresetToBeginner('video', 'scene_reframe_outpaint', { silent: true, skipSave: true });
  ctx.applyMetaParamsToWorkspace('video', {
    video_submode: 'inpaint',
    canvas_path: 'D:/outputs/uploads/c.mp4',
    reframe_mode: 'erase',
    reframe_regions: [{ shape: 'rect', x0: 0, x1: 80, y0: 0, y1: 80 }],
  });
  assert.equal(ctx.state.video.reframeMode, 'erase');
  assert.equal(ctx.buildVideoPayload(true).reframe_mode, 'erase');

  // Replay dual-pass=true on top of non-dual-pass preset
  ctx.applyMetaParamsToWorkspace('video', {
    video_submode: 'standard',
    dual_pass_enabled: true,
    dual_pass_split_step: 4,
    dual_pass_sampler: 'lcm',
    prompt: 'new dp',
  });
  let payload = ctx.buildVideoPayload(true);
  assert.equal(payload.dual_pass_enabled, true);
  assert.equal(payload.dual_pass_split_step, 4);
  assert.equal(payload.dual_pass_sampler, 'lcm');
  assert.equal(payload.reframe_mode, undefined);

  // Reverse direction: start from dual-pass preset and replay dual_pass_enabled=false
  ctx.state.video.activePreset = {
    id: 'custom_dp_preset',
    slots: { base: { submode: 'standard' }, dual_pass: { enabled: true, split_step: 6, pass2_sampler: 'euler' } },
    params: { video_submode: 'standard', dual_pass_enabled: true, dual_pass_split_step: 6, dual_pass_sampler: 'euler' },
  };
  ctx.applyMetaParamsToWorkspace('video', {
    video_submode: 'standard',
    dual_pass_enabled: false,
    prompt: 'plain',
  });
  payload = ctx.buildVideoPayload(true);
  assert.equal(payload.dual_pass_enabled, false);
  assert.equal(payload.dual_pass_split_step, 0);
});

test('Review R4: toggleAutoShutdown ignores stale schedule_error and only warns cancel failure when cancel_failed', async () => {
  let toggleVal = false;
  const { ctx, toasts } = createAuditEnv(async (url, opts = {}) => {
    if (url === '/api/queue/auto-shutdown') {
      const body = JSON.parse(opts.body);
      toggleVal = !!body.enabled;
      return {
        ok: true,
        json: async () => ({
          ok: true,
          error: '',
          auto_shutdown: {
            enabled: toggleVal,
            delay_sec: 180,
            countdown_active: false,
            remaining_sec: 0,
            cancel_failed: false,
            command_error: '',
            schedule_error: 'Access denied',
          },
        }),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  });

  ctx.applyAutoShutdownSnapshot({ enabled: true, delay_sec: 180, countdown_active: false, cancel_failed: false, schedule_error: 'Access denied', command_error: 'Access denied' });
  await ctx.toggleAutoShutdown(false);
  assert.ok(toasts.includes('已关闭完成后自动关机'));
  assert.ok(!toasts.some((m) => m.includes('撤销当前系统关机失败')));

  toasts.length = 0;
  await ctx.toggleAutoShutdown(true);
  assert.ok(toasts.includes('已开启完成后自动关机'));
  assert.ok(!toasts.some((m) => m.includes('撤销当前系统关机失败')));
});

test('Review R7: initHwDock auto-collapses at 1280px, expands when right gutter >= 264, and respects stored preference', () => {
  const { ctx, doc } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
  let savedPref = null;
  ctx.localStorage = { getItem: () => savedPref, setItem: (_k, v) => { savedPref = String(v); }, removeItem: () => { savedPref = null; } };
  let activeRight = 1260;
  doc.querySelector = (sel) => sel.includes('#beginnerView') ? { getBoundingClientRect: () => ({ width: activeRight - 20, right: activeRight }) } : null;

  ctx.innerWidth = 1280;
  ctx.initHwDock();
  assert.equal(doc.getElementById('hwDock').classList.contains('collapsed'), true);

  // Explicit user preference overrides auto-collapse
  savedPref = '0';
  ctx.initHwDock();
  assert.equal(doc.getElementById('hwDock').classList.contains('collapsed'), false);

  // Wide screen with sufficient right gutter (>= 264) expands when unset
  savedPref = null;
  ctx.innerWidth = 1920;
  activeRight = 1620; // right gutter = 300 >= 264
  ctx.initHwDock();
  assert.equal(doc.getElementById('hwDock').classList.contains('collapsed'), false);
});

test('Round-3 R2: bwReuseLbMeta restores 12-step dual-pass plan cleanly from scene_pika and scene_reframe_outpaint', () => {
  for (const presetId of ['scene_pika', 'scene_reframe_outpaint']) {
    const { ctx } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
    ctx.mode = 'beginner';
    ctx.setTask('video');
    ctx.pwApplyPresetToBeginner('video', presetId, { silent: true, skipSave: true });
    assert.equal(ctx.state.video.activePreset?.id, presetId);

    for (const splitStep of [4, 8]) {
      ctx.__lbSeed = {
        kind: 'video',
        name: `dp_${splitStep}.mp4`,
        meta: {
          params: {
            video_submode: 'standard',
            prompt: `dual pass ${splitStep}`,
            steps: 12,
            knots: '',
            sampler: 'euler',
            dual_pass_enabled: true,
            dual_pass_split_step: splitStep,
            dual_pass_sampler: 'euler',
          },
        },
      };
      vm.runInContext('_bwState.lbItem = __lbSeed;', ctx);
      ctx.bwReuseLbMeta();
      const payload = ctx.buildVideoPayload(true);
      assert.equal(payload.video_submode, 'standard', `${presetId} split=${splitStep}`);
      assert.equal(payload.steps, 12, `${presetId} split=${splitStep} steps`);
      assert.equal(payload.knots, '', `${presetId} split=${splitStep} knots must be cleared`);
      assert.equal(payload.dual_pass_enabled, true, `${presetId} split=${splitStep} dp enabled`);
      assert.equal(payload.dual_pass_split_step, splitStep, `${presetId} split=${splitStep}`);
      assert.equal(payload.reframe_mode, undefined, `${presetId} split=${splitStep} no stale reframe_mode`);
      assert.ok(!String(payload.lora || '').toLowerCase().includes('reframe'), `${presetId} no stale reframe lora`);
    }

    // Reverse: reuse non-dual-pass 8-step work clears dualPass and stale knots
    ctx.__lbSeed = {
      kind: 'video',
      name: 'plain_8.mp4',
      meta: {
        params: {
          video_submode: 'standard',
          prompt: 'plain 8',
          steps: 8,
          knots: '',
          dual_pass_enabled: false,
        },
      },
    };
    vm.runInContext('_bwState.lbItem = __lbSeed;', ctx);
    ctx.bwReuseLbMeta();
    const plain = ctx.buildVideoPayload(true);
    assert.equal(plain.dual_pass_enabled, false, `${presetId} plain dp off`);
    assert.equal(plain.dual_pass_split_step, 0, `${presetId} plain split 0`);
    assert.equal(plain.steps, 8, `${presetId} plain steps`);
    assert.equal(plain.knots, '', `${presetId} plain knots empty`);
  }
});

test('Round-4 P2: beginner lightbox reuse preserves seedvr2-3b across video/image/swap presets and toggle cycles', () => {
  const cases = [
    { kind: 'video', presetId: 'scene_pika', params: { video_submode: 'standard', prompt: 'vid svr2', upscaler: 'seedvr2-3b', upscaler_scale: 2, upscaler_detail: 0.7 } },
    { kind: 'image', presetId: 'scene_img_4k', params: { image_submode: 'standard', prompt: 'img svr2', upscaler: 'seedvr2-3b', upscaler_scale: 2, upscaler_detail: 0.7 } },
    { kind: 'swap', presetId: 'scene_swap_ref2va', params: { swap_engine: 'ref2va', prompt: 'swap svr2', upscaler: 'seedvr2-3b', upscaler_scale: 2, upscaler_detail: 0.7 } },
  ];

  for (const tc of cases) {
    const { ctx } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
    ctx.mode = 'beginner';
    ctx.setTask(tc.kind);
    ctx.pwApplyPresetToBeginner(tc.kind, tc.presetId, { silent: true, skipSave: true });
    assert.equal(ctx.state[tc.kind].activePreset?.id, tc.presetId);

    ctx.__lbSeed = { kind: tc.kind, name: `${tc.kind}_svr2`, meta: { params: tc.params } };
    vm.runInContext('_bwState.lbItem = __lbSeed;', ctx);
    ctx.bwReuseLbMeta();

    const p1 = ctx.buildTaskPayload(true);
    assert.equal(p1.upscaler, 'seedvr2-3b', `${tc.kind}/${tc.presetId} initial reuse must keep seedvr2-3b`);

    // Close pixel upscale plugin -> sends 'off'
    ctx.bwToggleBegPlugin(tc.kind, 'pixel');
    const pOff = ctx.buildTaskPayload(true);
    assert.equal(pOff.upscaler, 'off', `${tc.kind}/${tc.presetId} toggled off must send off`);

    // Re-open pixel upscale plugin -> restores 'seedvr2-3b' (never stale relayvsr)
    ctx.bwToggleBegPlugin(tc.kind, 'pixel');
    const pOn = ctx.buildTaskPayload(true);
    assert.equal(pOn.upscaler, 'seedvr2-3b', `${tc.kind}/${tc.presetId} toggled back on must restore seedvr2-3b`);
  }
});

test('Round-4 P3: history pane distinguishes unverified, verified, and failed preserved Stage-1 items', () => {
  const { ctx, doc } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
  ctx.historyItems = [
    {
      id: 'h_unv',
      kind: 'video',
      status: 'done',
      title: 'unverified clip',
      output_rel: 'out.mp4',
      result_url: '/outputs/videos/out.mp4',
      stage2_verify_status: 'unverified',
      stage2_verify_warning: '未找到 ffprobe，无法校验视频流完整性',
      preserved_stage1_path: 'C:/outputs/videos/out_stage1.mp4',
      preserved_stage1_url: '/outputs/videos/out_stage1.mp4',
      preserved_stage1_name: 'out_stage1.mp4',
    },
    {
      id: 'h_ok',
      kind: 'video',
      status: 'done',
      title: 'verified clip',
      output_rel: 'ok.mp4',
      result_url: '/outputs/videos/ok.mp4',
    },
    {
      id: 'h_fail',
      kind: 'video',
      status: 'failed',
      title: 'failed clip',
      error: 'stage2 failed',
      preserved_stage1_path: 'C:/outputs/videos/fail_stage1.mp4',
      preserved_stage1_url: '/outputs/videos/fail_stage1.mp4',
      preserved_stage1_name: 'fail_stage1.mp4',
    },
  ];
  ctx.renderHistoryPane();
  const html = doc.getElementById('tdHistoryList').innerHTML;
  const parts = html.split('<div class="td-card">').slice(1);
  assert.equal(parts.length, 3);

  // Unverified card
  assert.ok(parts[0].includes('td-pill warn'), 'unverified card should have warn pill');
  assert.ok(parts[0].includes('已完成（未校验）'));
  assert.ok(!parts[0].includes('<span class="td-pill done">成功</span>'));
  assert.ok(parts[0].includes('未找到 ffprobe，无法校验视频流完整性'));
  assert.ok(parts[0].includes('/outputs/videos/out_stage1.mp4'));
  assert.ok(parts[0].includes('查看阶段 1 原片'));
  assert.ok(parts[0].includes('阶段 1 原片送超分'));

  // Verified card
  assert.ok(parts[1].includes('<span class="td-pill done">成功</span>'));
  assert.ok(!parts[1].includes('td-warn'));

  // Failed card with preserved Stage-1
  assert.ok(parts[2].includes('<span class="td-pill failed">失败</span>'));
  assert.ok(parts[2].includes('td-err'));
  assert.ok(parts[2].includes('fail_stage1.mp4'));
  assert.ok(parts[2].includes('查看阶段 1 原片'));
  assert.ok(parts[2].includes('阶段 1 原片送超分'));

  // Clicking handoff loads preserved Stage-1 into upscale workspace
  ctx.handoffPreservedStage1ToUpscale('h_unv');
  assert.equal(ctx.state.upscale.inputPath, 'C:/outputs/videos/out_stage1.mp4');
  assert.equal(ctx.state.upscale.inputName, 'out_stage1.mp4');
  assert.equal(ctx.state.upscale.inputUrl, '/outputs/videos/out_stage1.mp4');
});

test('Round-5 P3: history pane exposes preserved Stage-1 entry for canceled Stage-2 tasks only when present', () => {
  const { ctx, doc } = createAuditEnv(async () => ({ ok: true, json: async () => ({ ok: true }) }));
  ctx.historyItems = [
    {
      id: 'h_cancel_s1',
      kind: 'video',
      status: 'canceled',
      title: 'canceled stage2 clip',
      error: '任务已手动取消',
      preserved_stage1_path: 'C:/outputs/videos/cancel_stage1.mp4',
      preserved_stage1_url: '/outputs/videos/cancel_stage1.mp4',
      preserved_stage1_name: 'cancel_stage1.mp4',
    },
    {
      id: 'h_cancel_empty',
      kind: 'video',
      status: 'canceled',
      title: 'canceled before stage1',
      error: '任务已手动取消',
    },
  ];
  ctx.renderHistoryPane();
  const html = doc.getElementById('tdHistoryList').innerHTML;
  const parts = html.split('<div class="td-card">').slice(1);
  assert.equal(parts.length, 2);

  // Canceled after Stage-1 completed keeps canceled badge + shows Stage-1 actions
  assert.ok(parts[0].includes('<span class="td-pill canceled">已取消</span>'));
  assert.ok(parts[0].includes('td-warn'));
  assert.ok(parts[0].includes('任务已取消，已保留阶段 1 原片'));
  assert.ok(parts[0].includes('/outputs/videos/cancel_stage1.mp4'));
  assert.ok(parts[0].includes('查看阶段 1 原片'));
  assert.ok(parts[0].includes('阶段 1 原片送超分'));

  // Canceled before Stage-1 completed shows NO warning/Stage-1 entry
  assert.ok(parts[1].includes('<span class="td-pill canceled">已取消</span>'));
  assert.ok(!parts[1].includes('td-warn'));
  assert.ok(!parts[1].includes('查看阶段 1 原片'));
  assert.ok(!parts[1].includes('阶段 1 原片送超分'));

  // Clicking handoff routes preserved Stage-1 path into upscale task payload
  ctx.handoffPreservedStage1ToUpscale('h_cancel_s1');
  assert.equal(ctx.state.upscale.inputPath, 'C:/outputs/videos/cancel_stage1.mp4');
  assert.equal(ctx.buildTaskPayload(true).input_path, 'C:/outputs/videos/cancel_stage1.mp4');
});
