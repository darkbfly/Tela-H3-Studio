(() => {
  const state = {
    config: null,
    systemPrompts: [],
    optimizerPrompt: "",
    actionSuggesterPrompt: "",
    dialogueSuggesterPrompt: "",
    items: [],
    counts: { total: 0, pending: 0, running: 0, done: 0, warning: 0, error: 0, locked: 0 },
    inputDir: "",
    outputDir: "",
    filterStatus: "all",
    searchQuery: "",
    selectedSet: new Set(),
    activeFilename: null,
    activeVariantId: null,
    queueStatus: null,
    detailDirty: { custom: false, opt: false, en: false, zh: false },
    modalTab: "sys",
  };

  const $ = (id) => document.getElementById(id);

  function toast(msg, type = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text };
    }
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    if (!bytes) return "";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function guessImageMime(filename) {
    const lower = String(filename || "").toLowerCase();
    if (lower.endsWith(".png")) return "image/png";
    if (lower.endsWith(".webp")) return "image/webp";
    if (lower.endsWith(".bmp")) return "image/bmp";
    return "image/jpeg";
  }

  function attachOriginalImageDrag(e, filename) {
    if (!filename || !e.dataTransfer) return;
    const fullUrl = new URL(`/api/image/${encodeURIComponent(filename)}`, window.location.origin).href;
    const mime = guessImageMime(filename);
    e.dataTransfer.effectAllowed = "copy";
    // Chromium/Edge native file drag payload (drags full-resolution original file to Desktop/Explorer/Apps)
    e.dataTransfer.setData("DownloadURL", `${mime}:${filename}:${fullUrl}`);
    // Standard cross-window/cross-tab web drag payloads pointing to full original image
    e.dataTransfer.setData("text/uri-list", fullUrl);
    e.dataTransfer.setData("text/html", `<img src="${fullUrl}" alt="${escapeHtml(filename)}" />`);
    e.dataTransfer.setData("text/plain", fullUrl);
  }

  function attachPromptTextDrag(e, { text, filename, variantId = "", lang = "en" }) {
    const clean = String(text || "").trim();
    if (!clean || !e.dataTransfer) {
      e.preventDefault();
      toast("当前没有可拖拽的提示词内容", "err");
      return;
    }
    e.dataTransfer.effectAllowed = "copy";
    // Custom MIME recognized by Tela Studio for full prompt replace (even when dropped anywhere on page)
    e.dataTransfer.setData("application/x-tela-prompt", clean);
    // Standard fallback for any other textarea/editor
    e.dataTransfer.setData("text/plain", clean);
    // Dropping onto Windows Desktop / Explorer downloads it as a .txt file
    if (filename) {
      const stem = filename.replace(/\.[^.]+$/, "");
      const dlName = lang === "zh" ? `${stem}.zh.txt` : `${stem}.txt`;
      const params = new URLSearchParams({ lang });
      if (variantId) params.set("variant_id", variantId);
      const dlUrl = new URL(
        `/api/prompt-file/${encodeURIComponent(filename)}?${params.toString()}`,
        window.location.origin
      ).href;
      e.dataTransfer.setData("DownloadURL", `text/plain:${dlName}:${dlUrl}`);
    }
  }

  // ---------------- Config & Multi System Prompts ----------------

  async function loadConfigAndPrompts() {
    const [cfg, lib] = await Promise.all([
      api("/api/config"),
      api("/api/system-prompts"),
    ]);
    state.config = cfg;
    state.systemPrompts = lib.prompts || [];
    state.optimizerPrompt = lib.optimizer_prompt || "";
    state.actionSuggesterPrompt = lib.action_suggester_prompt || "";
    state.dialogueSuggesterPrompt = lib.dialogue_suggester_prompt || "";

    $("globalPromptQuick").value = cfg.global_user_prompt || "";
    $("customPromptMode").value = cfg.custom_prompt_mode || "append";
    $("chkOptimizeUserPrompt").checked = Boolean(cfg.optimize_user_prompt);
    $("chkAutoOptimizeCustom").checked = Boolean(cfg.auto_optimize_custom_prompt);
    $("selVariantsCount").value = String(cfg.variants_per_prompt || 1);
    $("chkAutoStopStrata").checked = Boolean(cfg.auto_stop_strata_after_batch);
    $("detailModeBadge").textContent =
      cfg.custom_prompt_mode === "override" ? "覆盖全局词" : "追加到全局词";

    const listEl = $("recentDirsList");
    listEl.innerHTML = (cfg.recent_dirs || [])
      .map((d) => `<option value="${escapeHtml(d)}"></option>`)
      .join("");
    if (!state.inputDir && cfg.last_input_dir) {
      $("inputDir").value = cfg.last_input_dir;
    }

    renderPresetChips();
  }

  function renderPresetChips() {
    const container = $("presetChips");
    const selected = new Set((state.config && state.config.selected_system_prompts) || []);
    container.innerHTML = state.systemPrompts
      .map((p) => {
        const active = selected.has(p.name) ? "active" : "";
        const mark = selected.has(p.name) ? "✓" : "+";
        return `<button class="preset-chip ${active}" data-preset="${escapeHtml(p.name)}" title="${escapeHtml(p.name)}">${mark} ${escapeHtml(p.label)}</button>`;
      })
      .join("");

    const selCount = Math.max(1, selected.size);
    const varCount = Number($("selVariantsCount").value) || 1;
    const total = selCount * varCount;
    const optTag =
      $("chkOptimizeUserPrompt").checked || $("chkAutoOptimizeCustom").checked
        ? "（含 AI 优化用户词）"
        : "";
    $("presetSummary").textContent = `每图生成 ${total} 条${optTag}`;
  }

  let quickCfgTimer = null;
  function scheduleQuickConfigSave(extraPatch = {}) {
    clearTimeout(quickCfgTimer);
    quickCfgTimer = setTimeout(async () => {
      try {
        const patch = {
          global_user_prompt: $("globalPromptQuick").value,
          custom_prompt_mode: $("customPromptMode").value,
          optimize_user_prompt: $("chkOptimizeUserPrompt").checked,
          auto_optimize_custom_prompt: $("chkAutoOptimizeCustom").checked,
          variants_per_prompt: Number($("selVariantsCount").value) || 1,
          auto_stop_strata_after_batch: $("chkAutoStopStrata").checked,
          ...extraPatch,
        };
        state.config = await api("/api/config", {
          method: "PUT",
          body: JSON.stringify(patch),
        });
        $("detailModeBadge").textContent =
          state.config.custom_prompt_mode === "override" ? "覆盖全局词" : "追加到全局词";
        renderPresetChips();
      } catch (err) {
        toast(`保存全局设置失败: ${err.message}`, "err");
      }
    }, 220);
  }

  async function refreshStrataStatus() {
    try {
      const st = await api("/api/strata/status");
      const dot = $("strataDot");
      const txt = $("strataStatusText");
      if (st.online) {
        dot.className = "dot online";
        txt.textContent = `Strata 在线 · ${st.active_model || "就绪"}`;
      } else if (state.queueStatus && state.queueStatus.starting_strata) {
        dot.className = "dot starting";
        txt.textContent = "Strata 启动加载中...";
      } else {
        dot.className = "dot offline";
        txt.textContent = `Strata 未启动 (${st.base_url})`;
      }
    } catch {
      $("strataDot").className = "dot offline";
      $("strataStatusText").textContent = "Strata 状态未知";
    }
  }

  // ---------------- Project & Items ----------------

  async function loadProjectFromServer(preserveActive = true) {
    const params = new URLSearchParams({
      status: state.filterStatus,
      q: state.searchQuery,
    });
    const data = await api(`/api/items?${params.toString()}`);
    state.inputDir = data.input_dir || "";
    state.outputDir = data.output_dir || "";
    state.counts = data.counts || state.counts;
    state.items = data.items || [];

    if (state.inputDir && !$("inputDir").value) {
      $("inputDir").value = state.inputDir;
    }
    $("outputDirHint").textContent = state.outputDir ? `输出: ${state.outputDir}` : "";
    $("outputDirHint").title = state.outputDir || "";

    renderCounts();
    renderGrid();

    if (preserveActive && state.activeFilename) {
      const found = state.items.find((i) => i.filename === state.activeFilename);
      if (found) {
        renderDetail(found, true);
      } else {
        try {
          const item = await api(`/api/items/${encodeURIComponent(state.activeFilename)}`);
          renderDetail(item, true);
        } catch {
          clearDetail();
        }
      }
    }
  }

  async function openFolder(dirPath) {
    const clean = (dirPath || "").trim();
    if (!clean) {
      toast("请先输入或选择图片文件夹路径", "err");
      return;
    }
    try {
      const summary = await api("/api/project/load", {
        method: "POST",
        body: JSON.stringify({ input_dir: clean }),
      });
      state.selectedSet.clear();
      state.activeFilename = null;
      state.activeVariantId = null;
      state.detailDirty = { custom: false, opt: false, en: false, zh: false };
      $("inputDir").value = summary.input_dir;
      clearDetail();
      await loadConfigAndPrompts();
      await loadProjectFromServer(false);
      toast(`已加载 ${summary.counts.total} 张图片`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderCounts() {
    $("cntAll").textContent = state.counts.total || 0;
    $("cntPending").textContent = state.counts.pending || 0;
    $("cntDone").textContent = state.counts.done || 0;
    $("cntWarning").textContent = state.counts.warning || 0;
    $("cntLocked").textContent = state.counts.locked || 0;
    $("cntError").textContent = state.counts.error || 0;
    $("selectedCount").textContent = state.selectedSet.size;
  }

  function statusLabel(st) {
    if (st === "running") return "生成中";
    if (st === "done") return "已完成";
    if (st === "error") return "失败";
    return "未生成";
  }

  function svgIcon(name, cls = "") {
    const c = cls ? `ico ${cls}` : "ico";
    return `<svg class="${c}"><use href="#${name}"/></svg>`;
  }

  function isImageRevealed(filename) {
    return Boolean(state.showAllImages || (state.revealedFiles && state.revealedFiles.has(filename)));
  }

  function syncToggleAllImagesButton() {
    const btn = $("btnToggleAllImages");
    if (!btn) return;
    btn.innerHTML = state.showAllImages
      ? `${svgIcon("i-eye-off")}隐藏图片`
      : `${svgIcon("i-eye")}显示图片`;
    btn.classList.toggle("btn-primary-ghost", Boolean(state.showAllImages));
  }

  function renderDetailImageVisibility(filename) {
    const img = $("detailPreviewImg");
    const mask = $("previewHiddenMask");
    const hideBtn = $("btnDetailHideEye");
    if (!img || !mask) return;
    const revealed = isImageRevealed(filename);
    if (revealed) {
      const imgUrl = `/api/image/${encodeURIComponent(filename)}`;
      if (img.dataset.file !== filename || !img.getAttribute("src")) {
        img.dataset.file = filename;
        img.src = imgUrl;
      }
      img.classList.remove("hidden");
      mask.classList.add("hidden");
      if (hideBtn) hideBtn.classList.remove("hidden");
    } else {
      img.classList.add("hidden");
      img.removeAttribute("src");
      img.dataset.file = "";
      mask.classList.remove("hidden");
      if (hideBtn) hideBtn.classList.add("hidden");
    }
  }

  function renderGrid() {
    const grid = $("imageGrid");
    const empty = $("emptyState");
    if (!state.inputDir) {
      empty.classList.remove("hidden");
      grid.innerHTML = "";
      return;
    }
    empty.classList.add("hidden");
    if (state.items.length === 0) {
      grid.innerHTML = `<div class="empty-state" style="grid-column: 1 / -1;"><p>当前筛选条件下没有图片。</p></div>`;
      return;
    }

    const html = state.items
      .map((item) => {
        const checked = state.selectedSet.has(item.filename) ? "checked" : "";
        const activeCls = state.activeFilename === item.filename ? "active" : "";
        const thumbUrl = `/api/thumb/${encodeURIComponent(item.filename)}`;
        const lockBadge = item.locked ? `<span class="status-tag locked">${svgIcon("i-lock", "ico-sm")}</span>` : "";
        const vCount = (item.variants || []).length;
        const varBadge = vCount > 1 ? `<span class="status-tag variants">×${vCount}</span>` : "";
        const warnList = item.warnings || [];
        const warnBadge = warnList.length
          ? `<span class="status-tag warn" title="${escapeHtml(warnList.join("；"))}">${svgIcon("i-alert", "ico-sm")}</span>`
          : "";
        const constraintPreview = item.action_prompt || item.dialogue_prompt || item.custom_prompt || "";
        const customLine = constraintPreview
          ? `<div class="card-custom-tag" title="${escapeHtml(constraintPreview)}">${escapeHtml(constraintPreview)}</div>`
          : "";
        const snippet =
          item.status === "error"
            ? `失败：${item.error || "生成失败"}`
            : item.prompt_zh || item.prompt_en || ((item.optimized_prompts || []).length ? `已优化 ${item.optimized_prompts.length} 条用户词` : "暂无生成结果");

        const revealed = isImageRevealed(item.filename);
        const mediaHtml = revealed
          ? `<img src="${thumbUrl}" loading="lazy" draggable="true" data-drag-file="${escapeHtml(item.filename)}" title="点击查看；可直接拖拽原图到其他窗口/应用" alt="${escapeHtml(item.filename)}" />
             <button type="button" class="card-eye-btn" data-eye="${escapeHtml(item.filename)}" title="隐藏图片">${svgIcon("i-eye-off")}</button>`
          : `<div class="img-hidden-mask">
               <button type="button" class="eye-toggle-btn" data-eye="${escapeHtml(item.filename)}" title="点击显示图片">${svgIcon("i-eye")}</button>
             </div>`;

        return `
          <div class="img-card ${activeCls}" data-file="${escapeHtml(item.filename)}">
            <div class="card-thumb-wrap">
              <input type="checkbox" class="card-check" data-check="${escapeHtml(item.filename)}" ${checked} />
              <div class="card-badges">
                ${lockBadge}
                ${warnBadge}
                ${varBadge}
                <span class="status-tag ${item.status}">${statusLabel(item.status)}</span>
              </div>
              ${mediaHtml}
            </div>
            <div class="card-body">
              <div class="card-name" title="${escapeHtml(item.filename)}">${escapeHtml(item.filename)}</div>
              ${customLine}
              <div class="card-snippet">${escapeHtml(snippet)}</div>
            </div>
          </div>
        `;
      })
      .join("");
    grid.innerHTML = html;
  }

  // ---------------- Detail Panel & Multi-Variant Tabs ----------------

  function openDetailModal(item) {
    if (!item) return;
    state.activeVariantId = null;
    state.detailDirty = { custom: false, opt: false, en: false, zh: false };
    renderDetail(item, false);
    const modal = $("detailModal");
    if (modal) modal.classList.remove("hidden");
    renderGrid();
  }

  function closeDetailModal() {
    const modal = $("detailModal");
    if (modal) modal.classList.add("hidden");
  }

  function clearDetail() {
    state.activeFilename = null;
    state.activeVariantId = null;
    closeDetailModal();
  }

  function getActiveVariant(item) {
    const list = item.variants || [];
    if (!list.length) return null;
    const found = list.find((v) => v.variant_id === state.activeVariantId);
    return found || list[0];
  }

  function isStreamingOptFor(filename) {
    const s = state.streaming;
    return Boolean(
      s &&
        s.active &&
        s.stage === "optimize_user_prompt" &&
        filename &&
        s.filename === filename
    );
  }

  function isStreamingSuggestFor(filename, kind) {
    const s = state.streaming;
    if (!s || !s.active || s.stage !== "suggest_constraints" || !filename || s.filename !== filename) {
      return false;
    }
    const tgt = String(s.suggest_target || "both").toLowerCase();
    return tgt === "both" || tgt === kind;
  }

  function isStreamingH3For(filename) {
    const s = state.streaming;
    return Boolean(
      s &&
        s.active &&
        (s.stage === "generate_h3" || s.stage === "refine_h3") &&
        filename &&
        s.filename === filename
    );
  }

  function renderH3StreamingState(filename) {
    const enEl = $("detailPromptEn");
    const zhEl = $("detailPromptZh");
    const enBadge = $("enStreamBadge");
    const zhBadge = $("zhStreamBadge");
    const btnSaveEn = $("btnSaveEn");
    const btnSaveZh = $("btnSaveZh");
    const btnSend = $("btnSendToTela");
    const btnCopy = $("btnCopyEn");

    if (isStreamingH3For(filename)) {
      const s = state.streaming;
      const enText = String(s.prompt_en || "");
      const zhText = String(s.prompt_zh || "");
      const stageTag = s.stage === "refine_h3" ? "微调" : (s.variant_label || "生成");

      if (enBadge) {
        enBadge.textContent = enText ? `${stageTag} · 流式输出中...` : `${stageTag} · 思考中...`;
        enBadge.classList.remove("hidden");
      }
      if (zhBadge) {
        zhBadge.textContent = zhText ? "流式输出中..." : "等待中文段...";
        zhBadge.classList.remove("hidden");
      }
      if (enEl) {
        enEl.readOnly = true;
        enEl.classList.add("streaming");
        if (enText && enEl.value !== enText) {
          enEl.value = enText;
          enEl.scrollTop = enEl.scrollHeight;
        } else if (!enText && !enEl.value) {
          enEl.placeholder = "AI 正在思考并流式生成中文 H3 提示词...";
        }
      }
      const zhBlock = $("detailPromptZhBlock");
      if (zhBlock) zhBlock.classList.toggle("hidden", !zhText);
      if (zhEl) {
        zhEl.readOnly = true;
        zhEl.classList.add("streaming");
        if (zhText && zhEl.value !== zhText) {
          zhEl.value = zhText;
          zhEl.scrollTop = zhEl.scrollHeight;
        }
      }
      if (btnSaveEn) btnSaveEn.disabled = true;
      if (btnSaveZh) btnSaveZh.disabled = true;
      if (btnSend) btnSend.disabled = true;
      if (btnCopy) btnCopy.disabled = true;
      return true;
    }

    if (enBadge) enBadge.classList.add("hidden");
    if (zhBadge) zhBadge.classList.add("hidden");
    if (enEl) {
      enEl.readOnly = false;
      enEl.classList.remove("streaming");
    }
    if (zhEl) {
      zhEl.readOnly = false;
      zhEl.classList.remove("streaming");
    }
    if (btnSaveEn) btnSaveEn.disabled = false;
    if (btnSaveZh) btnSaveZh.disabled = false;
    if (btnSend) btnSend.disabled = false;
    if (btnCopy) btnCopy.disabled = false;
    return false;
  }

  function renderOptimizedPrompts(item, fromPoll, isSame) {
    const block = $("optPromptsBlock");
    const listEl = $("optPromptsList");
    const badge = $("optStreamBadge");
    const btnSave = $("btnSaveOptPrompts");
    const btnGen = $("btnGenFromOpt");

    if (isStreamingOptFor(item.filename)) {
      const ideas = Array.isArray(state.streaming.ideas) ? state.streaming.ideas : [];
      block.classList.remove("hidden");
      if (badge) badge.classList.remove("hidden");
      if (btnSave) btnSave.disabled = true;
      if (btnGen) btnGen.disabled = true;
      state.detailDirty.opt = false;

      if (!ideas.length) {
        if (!listEl.querySelector(".opt-stream-wait")) {
          listEl.innerHTML = `<div class="opt-stream-wait">⏳ AI 正在观察画面并流式生成优化用户词...</div>`;
        }
        return;
      }

      const existing = listEl.querySelectorAll("textarea.opt-prompt-area");
      if (existing.length === ideas.length && listEl.dataset.streaming === "1") {
        ideas.forEach((txt, idx) => {
          const ta = existing[idx];
          if (ta && ta.value !== txt) {
            ta.value = txt;
            ta.scrollTop = ta.scrollHeight;
          }
        });
      } else {
        listEl.dataset.streaming = "1";
        listEl.innerHTML = ideas
          .map(
            (txt, idx) => `
              <div class="opt-item">
                <span class="opt-item-label">优化方向 #${idx + 1} · 生成中</span>
                <textarea class="opt-prompt-area streaming" data-opt-idx="${idx}" rows="7" readonly>${escapeHtml(txt)}</textarea>
              </div>
            `
          )
          .join("");
        listEl.querySelectorAll("textarea.opt-prompt-area").forEach((ta) => {
          ta.scrollTop = ta.scrollHeight;
        });
      }
      return;
    }

    if (badge) badge.classList.add("hidden");
    if (btnSave) btnSave.disabled = false;
    if (btnGen) btnGen.disabled = false;
    listEl.dataset.streaming = "0";

    const opts = item.optimized_prompts || [];

    if (!opts.length) {
      block.classList.add("hidden");
      listEl.innerHTML = "";
      return;
    }
    block.classList.remove("hidden");

    if (fromPoll && isSame && state.detailDirty.opt) {
      return;
    }
    state.detailDirty.opt = false;
    listEl.innerHTML = opts
      .map(
        (txt, idx) => `
          <div class="opt-item">
            <span class="opt-item-label">优化方向 #${idx + 1}</span>
            <textarea class="opt-prompt-area" data-opt-idx="${idx}" rows="7">${escapeHtml(txt)}</textarea>
          </div>
        `
      )
      .join("");
  }

  function renderDetail(item, fromPoll = false) {
    const isSame = state.activeFilename === item.filename;
    state.activeFilename = item.filename;
    const content = $("detailContent");
    if (content) content.classList.remove("hidden");

    $("detailFilename").textContent = item.filename;
    $("detailFilename").title = item.image_path;
    const metaParts = [formatBytes(item.size_bytes)];
    if (item.elapsed_sec) metaParts.push(`耗时 ${item.elapsed_sec}s`);
    if (item.updated_at) metaParts.push(item.updated_at);
    $("detailMeta").textContent = metaParts.filter(Boolean).join(" · ");

    const lockBtn = $("btnToggleLock");
    if (item.locked) {
      lockBtn.innerHTML = `${svgIcon("i-lock")}已锁定`;
      lockBtn.classList.add("btn-primary-ghost");
    } else {
      lockBtn.innerHTML = `${svgIcon("i-unlock")}未锁定`;
      lockBtn.classList.remove("btn-primary-ghost");
    }

    renderDetailImageVisibility(item.filename);

    const errBanner = $("detailErrorBanner");
    if (item.error) {
      errBanner.textContent = `错误：${item.error}`;
      errBanner.classList.remove("hidden");
    } else {
      errBanner.classList.add("hidden");
    }

    if (!fromPoll || !isSame || !state.detailDirty.custom) {
      $("detailActionPrompt").value = item.action_prompt || "";
      $("detailDialoguePrompt").value = item.dialogue_prompt || "";
      $("detailCustomPrompt").value = item.custom_prompt || "";
      state.detailDirty.custom = false;
    }

    renderConstraintCandidates("action", item.action_candidates || [], $("detailActionPrompt").value, item.filename);
    renderConstraintCandidates("dialogue", item.dialogue_candidates || [], $("detailDialoguePrompt").value, item.filename);

    renderOptimizedPrompts(item, fromPoll, isSame);

    // Render variant tabs
    const variants = item.variants || [];
    $("variantCountHint").textContent = `${variants.length} 条`;
    const activeV = getActiveVariant(item);
    state.activeVariantId = activeV ? activeV.variant_id : null;

    $("variantTabs").innerHTML = variants.length
      ? variants
          .map((v, idx) => {
            const cls = v.variant_id === state.activeVariantId ? "active" : "";
            return `<button class="variant-tab ${cls}" draggable="true" data-vid="${escapeHtml(v.variant_id)}" title="点击切换；可直接拖拽该条英文 H3 提示词">#${idx + 1} ${escapeHtml(v.label || v.variant_id)}</button>`;
          })
          .join("")
      : `<span class="hint-text">尚未生成 H3 提示词</span>`;

    // Show variant's H3 format check warnings if any
    const warnBanner = $("detailWarningBanner");
    const vWarns = activeV ? activeV.warnings || [] : item.warnings || [];
    if (vWarns.length) {
      warnBanner.textContent = `⚠ H3 格式体检告警：${vWarns.join("；")}`;
      warnBanner.classList.remove("hidden");
    } else {
      warnBanner.classList.add("hidden");
    }

    // Show variant's used optimized user prompt if present
    const usedOpt = activeV && activeV.optimized_user_prompt ? activeV.optimized_user_prompt : "";
    if (usedOpt) {
      $("variantUsedOptBlock").classList.remove("hidden");
      $("variantUsedOptText").textContent = usedOpt;
    } else {
      $("variantUsedOptBlock").classList.add("hidden");
    }

    const enVal = activeV ? activeV.prompt_en || "" : item.prompt_en || "";
    const zhVal = activeV ? activeV.prompt_zh || "" : item.prompt_zh || "";
    const zhBlock = $("detailPromptZhBlock");
    if (zhBlock && !isStreamingH3For(item.filename)) {
      zhBlock.classList.toggle("hidden", !zhVal);
    }

    if (!renderH3StreamingState(item.filename)) {
      if (!fromPoll || !isSame || !state.detailDirty.en) {
        $("detailPromptEn").value = enVal;
        state.detailDirty.en = false;
      }
      if (!fromPoll || !isSame || !state.detailDirty.zh) {
        $("detailPromptZh").value = zhVal;
        state.detailDirty.zh = false;
      }
    }

    const busy = item.status === "running";
    $("btnRegenSingle").disabled = busy;
    $("btnOptimizeOnly").disabled = busy;
    $("btnGenFromOpt").disabled = busy;
    if ($("btnSuggestBoth")) $("btnSuggestBoth").disabled = busy;
    if ($("btnSuggestActions")) $("btnSuggestActions").disabled = busy;
    if ($("btnSuggestDialogues")) $("btnSuggestDialogues").disabled = busy;
    $("btnRefineSingle").disabled = busy || !enVal;
  }

  function renderConstraintCandidates(kind, candidates, currentValue, filename = state.activeFilename) {
    const listEl = $(kind === "action" ? "actionCandidatesList" : "dialogueCandidatesList");
    const badgeEl = $(kind === "action" ? "actionStreamBadge" : "dialogueStreamBadge");
    if (!listEl) return;

    const streamingNow = isStreamingSuggestFor(filename, kind);
    if (streamingNow) {
      const s = state.streaming || {};
      const liveItems = kind === "action" ? s.actions || [] : s.dialogues || [];
      const kindLabel = kind === "action" ? "动作" : "台词";
      listEl.classList.remove("hidden");
      if (badgeEl) {
        badgeEl.textContent = liveItems.length ? `流式输出中 (${liveItems.length})...` : "思考生成中...";
        badgeEl.classList.remove("hidden");
      }
      if (!liveItems.length) {
        listEl.innerHTML = `<div class="opt-stream-wait">⏳ AI 正在观察画面并流式生成 3-5 个${kindLabel}候选...</div>`;
        return;
      }
      listEl.innerHTML = liveItems
        .map(
          (txt, idx) => `
            <div class="cand-card streaming">
              <div class="cand-text"><span class="cand-idx">#${idx + 1} · 生成中</span>${escapeHtml(txt)}</div>
            </div>
          `
        )
        .join("");
      return;
    }

    if (badgeEl) badgeEl.classList.add("hidden");

    if (!candidates || !candidates.length) {
      listEl.classList.add("hidden");
      listEl.innerHTML = "";
      return;
    }
    const curNorm = String(currentValue || "").trim();
    listEl.classList.remove("hidden");
    listEl.innerHTML = candidates
      .map((txt, idx) => {
        const active = curNorm && (curNorm === txt.trim() || curNorm.includes(txt.trim())) ? "selected" : "";
        return `
          <div class="cand-card ${active}" data-cand-kind="${kind}" data-cand-idx="${idx}" title="点击直接填入；点右侧「+追加」可组合多条">
            <div class="cand-text"><span class="cand-idx">#${idx + 1}</span>${escapeHtml(txt)}</div>
            <button type="button" class="cand-append-btn" data-cand-append="1" data-cand-kind="${kind}" data-cand-idx="${idx}" title="追加到输入框末尾">+追加</button>
          </div>
        `;
      })
      .join("");
  }

  function collectConstraintFieldsFromUI() {
    return {
      action_prompt: $("detailActionPrompt") ? $("detailActionPrompt").value : "",
      dialogue_prompt: $("detailDialoguePrompt") ? $("detailDialoguePrompt").value : "",
      custom_prompt: $("detailCustomPrompt") ? $("detailCustomPrompt").value : "",
    };
  }

  function hasAnyConstraintText(fields) {
    return Boolean(
      (fields.action_prompt || "").trim() ||
        (fields.dialogue_prompt || "").trim() ||
        (fields.custom_prompt || "").trim()
    );
  }

  function collectOptimizedPromptsFromUI() {
    const areas = Array.from(document.querySelectorAll(".opt-prompt-area"));
    return areas.map((el) => el.value.trim()).filter(Boolean);
  }

  async function saveDetailFields(fields, silent = false) {
    if (!state.activeFilename) return null;
    try {
      const updated = await api(`/api/items/${encodeURIComponent(state.activeFilename)}`, {
        method: "PATCH",
        body: JSON.stringify(fields),
      });
      if (
        "custom_prompt" in fields ||
        "action_prompt" in fields ||
        "dialogue_prompt" in fields
      ) {
        state.detailDirty.custom = false;
      }
      if ("optimized_prompts" in fields) state.detailDirty.opt = false;
      if ("prompt_en" in fields) state.detailDirty.en = false;
      if ("prompt_zh" in fields) state.detailDirty.zh = false;
      renderDetail(updated, false);
      await loadProjectFromServer(true);
      if (!silent) toast("已保存");
      return updated;
    } catch (err) {
      toast(`保存失败: ${err.message}`, "err");
      return null;
    }
  }

  async function saveActiveVariantFields(fields, silent = false) {
    if (!state.activeFilename) return null;
    if (!state.activeVariantId) {
      return saveDetailFields(fields, silent);
    }
    try {
      const updated = await api(
        `/api/items/${encodeURIComponent(state.activeFilename)}/variants/${encodeURIComponent(state.activeVariantId)}`,
        {
          method: "PATCH",
          body: JSON.stringify(fields),
        }
      );
      if ("prompt_en" in fields) state.detailDirty.en = false;
      if ("prompt_zh" in fields) state.detailDirty.zh = false;
      renderDetail(updated, false);
      await loadProjectFromServer(true);
      if (!silent) toast("已保存当前版本修改");
      return updated;
    } catch (err) {
      toast(`保存失败: ${err.message}`, "err");
      return null;
    }
  }

  // ---------------- Queue Polling ----------------

  let wasRunning = false;
  async function refreshQueueStatus() {
    try {
      const q = await api("/api/queue/status");
      state.queueStatus = q;
      if (q.streaming) {
        applyStreamingUpdate(q.streaming, false);
      }
      const strip = $("queueStrip");
      const hasActivity = q.running || q.logs.length > 0;
      strip.classList.toggle("hidden", !hasActivity);

      $("btnQueuePause").classList.toggle("hidden", !q.running || q.paused);
      $("btnQueueResume").classList.toggle("hidden", !q.running || !q.paused);
      $("btnQueueStop").classList.toggle("hidden", !q.running);
      $("queueSpinner").classList.toggle("hidden", !q.running || q.paused);

      const doneTotal = (q.completed_in_run || 0) + (q.failed_in_run || 0) + (q.skipped_in_run || 0);
      const total = q.total_in_run || 0;
      const pct = total > 0 ? Math.min(100, Math.round((doneTotal / total) * 100)) : 0;
      $("queueProgressBar").style.width = `${pct}%`;
      $("queueProgressText").textContent = `${doneTotal} / ${total}（成功 ${q.completed_in_run}，失败 ${q.failed_in_run}）`;

      if (q.starting_strata) {
        $("queueSummaryText").textContent = "正在启动 Strata 本机 AI 并等待模型加载...";
      } else if (q.running && q.paused) {
        $("queueSummaryText").textContent = `队列已暂停（剩余 ${q.pending_count} 张）`;
      } else if (q.running) {
        const stageText = q.current_stage ? ` · ${q.current_stage}` : "";
        $("queueSummaryText").textContent = `处理中: ${q.current_file || "准备中..."}${stageText}（待处理 ${q.pending_count} 张）`;
      } else if (total > 0) {
        $("queueSummaryText").textContent = `批次完成：成功 ${q.completed_in_run} 张，失败 ${q.failed_in_run} 张`;
      } else {
        $("queueSummaryText").textContent = "队列空闲";
      }

      $("queueLogs").textContent = (q.logs || []).join("\n");

      if (q.running || wasRunning) {
        await loadProjectFromServer(true);
      }
      wasRunning = q.running;
    } catch {
      // ignore transient network errors
    }
  }

  // ---------------- Settings & Prompt Library Modal ----------------

  function syncModalPromptSelect(preferredName = "") {
    const sel = $("selEditSysPrompt");
    sel.innerHTML = state.systemPrompts
      .map((p) => `<option value="${escapeHtml(p.name)}">${escapeHtml(p.label)} (${escapeHtml(p.name)})</option>`)
      .join("");
    const target =
      state.systemPrompts.find((p) => p.name === preferredName) ||
      state.systemPrompts[0];
    if (target) {
      sel.value = target.name;
      $("cfgSystemPrompt").value = target.content || "";
    }
  }

  function renderTelaRecipeOptions(recipes, selectedId = "") {
    const sel = $("cfgTelaRecipe");
    if (!sel) return;
    const list = Array.isArray(recipes) ? recipes : [];
    const opts = ['<option value="">默认（不套用配方）</option>'];
    const found = new Set([""]);
    for (const r of list) {
      const id = String(r.id || "").trim();
      if (!id || found.has(id)) continue;
      found.add(id);
      const badge = r.badge ? ` [${r.badge}]` : "";
      opts.push(`<option value="${escapeHtml(id)}">${escapeHtml(r.name || id)}${escapeHtml(badge)}</option>`);
    }
    if (selectedId && !found.has(selectedId)) {
      opts.push(`<option value="${escapeHtml(selectedId)}">${escapeHtml(selectedId)} (已保存ID)</option>`);
    }
    sel.innerHTML = opts.join("");
    sel.value = selectedId || "";
  }

  async function refreshTelaRecipes(baseUrlOverride = "", silent = false) {
    const hint = $("cfgTelaStatusHint");
    const targetUrl = (baseUrlOverride || $("cfgTelaUrl")?.value || state.config?.tela_base_url || "").trim();
    const selectedId = $("cfgTelaRecipe")?.value ?? state.config?.tela_recipe_id ?? "";
    if (hint) hint.textContent = "检测中...";
    try {
      const q = targetUrl ? `?base_url=${encodeURIComponent(targetUrl)}` : "";
      const res = await api(`/api/tela/status${q}`);
      if (res.online) {
        state.telaRecipes = res.recipes || [];
        renderTelaRecipeOptions(state.telaRecipes, selectedId);
        if (hint) hint.textContent = `已连接 (${state.telaRecipes.length} 个配方)`;
        if (!silent) toast(`已连接 Tela Studio，读取到 ${state.telaRecipes.length} 个配方`);
      } else {
        renderTelaRecipeOptions(state.telaRecipes || [], selectedId);
        if (hint) hint.textContent = "未连接";
        if (!silent) toast(res.error || "未能连接到 Tela Studio", "err");
      }
    } catch (err) {
      renderTelaRecipeOptions(state.telaRecipes || [], selectedId);
      if (hint) hint.textContent = "检测失败";
      if (!silent) toast(`检测 Tela 失败: ${err.message}`, "err");
    }
  }

  async function openSettingsModal() {
    await loadConfigAndPrompts();
    const cfg = state.config;
    $("cfgStrataUrl").value = cfg.strata_base_url || "";
    $("cfgStrataBat").value = cfg.strata_bat_path || "";
    $("cfgStrataModel").value = cfg.strata_model || "";
    $("cfgOutputSubdir").value = cfg.output_subdir_name || "_h3_prompts";
    $("cfgMaxSide").value = cfg.max_image_side || 1280;
    $("cfgTemp").value = cfg.temperature ?? 0.25;
    $("cfgMaxTokens").value = cfg.max_tokens || 8192;
    $("cfgAutoStart").checked = Boolean(cfg.auto_start_strata);
    $("cfgAutoStop").checked = Boolean(cfg.auto_stop_strata_after_batch);
    $("cfgAutoRetry").checked = cfg.auto_retry_on_format_warning !== false;
    $("cfgAutoOptimizeCustom").checked = Boolean(cfg.auto_optimize_custom_prompt);

    $("cfgTelaUrl").value = cfg.tela_base_url || "http://127.0.0.1:17860";
    $("cfgTelaMode").value = cfg.tela_target_mode || "video_fl2va";
    $("cfgTelaAspect").value = cfg.tela_aspect || "auto";
    $("cfgTelaSeconds").value = cfg.tela_seconds ?? 5;
    renderTelaRecipeOptions(state.telaRecipes || [], cfg.tela_recipe_id || "");

    syncModalPromptSelect((cfg.selected_system_prompts || [])[0] || "");
    $("cfgOptimizerPrompt").value = state.optimizerPrompt || "";
    $("cfgActionSuggesterPrompt").value = state.actionSuggesterPrompt || "";
    $("cfgDialogueSuggesterPrompt").value = state.dialogueSuggesterPrompt || "";
    $("settingsModal").classList.remove("hidden");
    refreshTelaRecipes(cfg.tela_base_url || "", true);
  }

  async function saveSettingsModal() {
    try {
      const patch = {
        strata_base_url: $("cfgStrataUrl").value.trim(),
        strata_bat_path: $("cfgStrataBat").value.trim(),
        strata_model: $("cfgStrataModel").value.trim(),
        output_subdir_name: $("cfgOutputSubdir").value.trim() || "_h3_prompts",
        max_image_side: Number($("cfgMaxSide").value) || 1280,
        temperature: Number($("cfgTemp").value),
        max_tokens: Number($("cfgMaxTokens").value) || 8192,
        auto_start_strata: $("cfgAutoStart").checked,
        auto_stop_strata_after_batch: $("cfgAutoStop").checked,
        auto_retry_on_format_warning: $("cfgAutoRetry").checked,
        auto_optimize_custom_prompt: $("cfgAutoOptimizeCustom").checked,
        tela_base_url: $("cfgTelaUrl").value.trim() || "http://127.0.0.1:17860",
        tela_target_mode: $("cfgTelaMode").value || "video_fl2va",
        tela_recipe_id: $("cfgTelaRecipe").value || "",
        tela_aspect: $("cfgTelaAspect").value || "auto",
        tela_seconds: Number($("cfgTelaSeconds").value) || 5,
      };
      await api("/api/config", { method: "PUT", body: JSON.stringify(patch) });

      const curSysName = $("selEditSysPrompt").value;
      if (curSysName) {
        await api("/api/system-prompts", {
          method: "POST",
          body: JSON.stringify({ name: curSysName, content: $("cfgSystemPrompt").value }),
        });
      }
      await api("/api/optimizer-prompt", {
        method: "PUT",
        body: JSON.stringify({ content: $("cfgOptimizerPrompt").value }),
      });
      await api("/api/action-suggester-prompt", {
        method: "PUT",
        body: JSON.stringify({ content: $("cfgActionSuggesterPrompt").value }),
      });
      await api("/api/dialogue-suggester-prompt", {
        method: "PUT",
        body: JSON.stringify({ content: $("cfgDialogueSuggesterPrompt").value }),
      });

      await loadConfigAndPrompts();
      await refreshStrataStatus();
      $("settingsModal").classList.add("hidden");
      toast("模板与设置已保存");
    } catch (err) {
      toast(`保存失败: ${err.message}`, "err");
    }
  }

  // ---------------- Event Bindings ----------------

  function bindEvents() {
    $("btnPickFolder").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", {
          method: "POST",
          body: JSON.stringify({ initial_dir: $("inputDir").value.trim() }),
        });
        if (res.path) {
          $("inputDir").value = res.path;
          await openFolder(res.path);
        }
      } catch (err) {
        toast(`选择文件夹失败: ${err.message}`, "err");
      }
    });

    $("btnLoadFolder").addEventListener("click", () => openFolder($("inputDir").value));
    $("inputDir").addEventListener("keydown", (e) => {
      if (e.key === "Enter") openFolder($("inputDir").value);
    });

    $("globalPromptQuick").addEventListener("input", () => scheduleQuickConfigSave());
    $("customPromptMode").addEventListener("change", () => scheduleQuickConfigSave());
    $("chkOptimizeUserPrompt").addEventListener("change", () => scheduleQuickConfigSave());
    $("chkAutoOptimizeCustom").addEventListener("change", () => {
      scheduleQuickConfigSave();
      const enabled = $("chkAutoOptimizeCustom").checked;
      toast(enabled ? "已开启：保存限定词或生成时自动 AI 优化" : "已关闭：限定词自动 AI 优化");
      const fields = collectConstraintFieldsFromUI();
      if (enabled && state.activeFilename && hasAnyConstraintText(fields)) {
        // If user just turned ON the switch while viewing an image with constraints, trigger optimization right away
        saveDetailFields(fields, true).then(() =>
          api("/api/queue/single", {
            method: "POST",
            body: JSON.stringify({ filename: state.activeFilename, action: "optimize_only" }),
          })
            .then(() => refreshQueueStatus())
            .catch(() => {})
        );
      }
    });
    $("selVariantsCount").addEventListener("change", () => scheduleQuickConfigSave());
    $("chkAutoStopStrata").addEventListener("change", () => scheduleQuickConfigSave());

    // Toggle system prompt preset chips
    $("presetChips").addEventListener("click", (e) => {
      const chip = e.target.closest(".preset-chip");
      if (!chip) return;
      const name = chip.dataset.preset;
      const cur = new Set((state.config && state.config.selected_system_prompts) || []);
      if (cur.has(name)) {
        if (cur.size <= 1) {
          toast("至少保留勾选 1 套系统提示词", "err");
          return;
        }
        cur.delete(name);
      } else {
        cur.add(name);
      }
      const next = Array.from(cur);
      state.config.selected_system_prompts = next;
      renderPresetChips();
      scheduleQuickConfigSave({ selected_system_prompts: next });
    });

    // Filter pills
    $("filterPills").addEventListener("click", async (e) => {
      const btn = e.target.closest(".pill");
      if (!btn) return;
      document.querySelectorAll(".pill").forEach((el) => el.classList.remove("active"));
      btn.classList.add("active");
      state.filterStatus = btn.dataset.status || "all";
      await loadProjectFromServer(true);
    });

    let searchTimer = null;
    $("searchInput").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.searchQuery = $("searchInput").value.trim();
        loadProjectFromServer(true);
      }, 200);
    });

    // Drag original full-resolution image from grid thumbnail, detail preview, or lightbox
    $("imageGrid").addEventListener("dragstart", (e) => {
      const img = e.target.closest("img[data-drag-file]");
      if (!img) return;
      attachOriginalImageDrag(e, img.dataset.dragFile);
    });
    $("detailPreviewImg").addEventListener("dragstart", (e) => {
      if (state.activeFilename) attachOriginalImageDrag(e, state.activeFilename);
    });
    $("lightboxImg").addEventListener("dragstart", (e) => {
      if (state.activeFilename) attachOriginalImageDrag(e, state.activeFilename);
    });

    // Drag English/Chinese prompt text directly into Tela Studio or as .txt file to Explorer
    $("dragPromptEn").addEventListener("dragstart", (e) => {
      attachPromptTextDrag(e, {
        text: $("detailPromptEn").value,
        filename: state.activeFilename || "",
        variantId: state.activeVariantId || "",
        lang: "en",
      });
    });
    $("dragPromptZh").addEventListener("dragstart", (e) => {
      attachPromptTextDrag(e, {
        text: $("detailPromptZh").value,
        filename: state.activeFilename || "",
        variantId: state.activeVariantId || "",
        lang: "zh",
      });
    });
    $("variantTabs").addEventListener("dragstart", (e) => {
      const tab = e.target.closest(".variant-tab");
      if (!tab || !state.activeFilename) return;
      const item = state.items.find((i) => i.filename === state.activeFilename);
      const v = item && (item.variants || []).find((x) => x.variant_id === tab.dataset.vid);
      if (v) {
        attachPromptTextDrag(e, {
          text: v.prompt_en || "",
          filename: state.activeFilename,
          variantId: v.variant_id,
          lang: "en",
        });
      }
    });

    // Grid click & checkbox
    $("imageGrid").addEventListener("click", (e) => {
      const eyeBtn = e.target.closest("[data-eye]");
      if (eyeBtn) {
        e.stopPropagation();
        const fname = eyeBtn.dataset.eye;
        if (!state.revealedFiles) state.revealedFiles = new Set();
        if (state.showAllImages) {
          state.showAllImages = false;
          state.items.forEach((it) => {
            if (it.filename !== fname) state.revealedFiles.add(it.filename);
          });
          syncToggleAllImagesButton();
        } else if (state.revealedFiles.has(fname)) {
          state.revealedFiles.delete(fname);
        } else {
          state.revealedFiles.add(fname);
        }
        renderGrid();
        if (state.activeFilename === fname) renderDetailImageVisibility(fname);
        return;
      }
      const chk = e.target.closest(".card-check");
      if (chk) {
        e.stopPropagation();
        const fname = chk.dataset.check;
        if (chk.checked) state.selectedSet.add(fname);
        else state.selectedSet.delete(fname);
        renderCounts();
        return;
      }
      const card = e.target.closest(".img-card");
      if (!card) return;
      const fname = card.dataset.file;
      const item = state.items.find((i) => i.filename === fname);
      if (item) openDetailModal(item);
    });

    const closeBtn = $("btnCloseDetail");
    if (closeBtn) closeBtn.addEventListener("click", closeDetailModal);
    const detailModalEl = $("detailModal");
    if (detailModalEl) {
      detailModalEl.addEventListener("click", (e) => {
        if (e.target === detailModalEl) closeDetailModal();
      });
    }
    const switchAdjacentItem = (step) => {
      if (!state.items.length) return;
      const curIdx = state.items.findIndex((i) => i.filename === state.activeFilename);
      const nextIdx = curIdx === -1 ? 0 : (curIdx + step + state.items.length) % state.items.length;
      const nextItem = state.items[nextIdx];
      if (!nextItem) return;
      openDetailModal(nextItem);
      const cardEl = document.querySelector(`.img-card[data-file="${CSS.escape(nextItem.filename)}"]`);
      if (cardEl) cardEl.scrollIntoView({ block: "nearest" });
    };
    const prevBtn = $("btnPrevImg");
    if (prevBtn) prevBtn.addEventListener("click", () => switchAdjacentItem(-1));
    const nextBtn = $("btnNextImg");
    if (nextBtn) nextBtn.addEventListener("click", () => switchAdjacentItem(1));

    $("btnSelectVisible").addEventListener("click", () => {
      state.items.forEach((i) => state.selectedSet.add(i.filename));
      renderCounts();
      renderGrid();
    });

    $("btnClearSelect").addEventListener("click", () => {
      state.selectedSet.clear();
      renderCounts();
      renderGrid();
    });

    // Batch actions
    $("btnRunPending").addEventListener("click", async () => {
      try {
        const res = await api("/api/queue/start-batch", {
          method: "POST",
          body: JSON.stringify({ mode: "pending", skip_locked: true }),
        });
        toast(`已加入批量队列 ${res.added.length} 张`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnRunSelected").addEventListener("click", async () => {
      const files = Array.from(state.selectedSet);
      if (!files.length) {
        toast("请先勾选要重跑的图片", "err");
        return;
      }
      try {
        const res = await api("/api/queue/start-batch", {
          method: "POST",
          body: JSON.stringify({ mode: "selected", filenames: files, skip_locked: true }),
        });
        toast(`已加入重跑队列 ${res.added.length} 张（跳过已锁定 ${res.skipped.length} 张）`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    const btnResetSelected = $("btnResetSelected");
    if (btnResetSelected) {
      btnResetSelected.addEventListener("click", async () => {
        const files = Array.from(state.selectedSet);
        if (!files.length) {
          toast("请先勾选要重置的图片", "err");
          return;
        }
        if (!confirm(`确定要将选中的 ${files.length} 张图片移回外层文件夹并清空已生成的提示词吗？`)) return;
        try {
          const res = await api("/api/items/reset-batch", {
            method: "POST",
            body: JSON.stringify({ filenames: files }),
          });
          const okCount = (res.reset || []).length;
          const failCount = (res.failed || []).length;
          toast(
            failCount
              ? `已重置 ${okCount} 张，失败 ${failCount} 张`
              : `已将 ${okCount} 张图片移回外层文件夹并重置为未生成`,
            failCount ? "err" : "ok"
          );
          await loadProjectFromServer(true);
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }

    const btnResetImage = $("btnResetImage");
    if (btnResetImage) {
      btnResetImage.addEventListener("click", async () => {
        const fname = state.activeFilename;
        if (!fname) return;
        if (!confirm(`确定要将「${fname}」移回外层文件夹并清空已生成的提示词吗？`)) return;
        try {
          await api(`/api/items/${encodeURIComponent(fname)}/reset`, { method: "POST" });
          toast(`已将「${fname}」移回外层文件夹并重置为未生成`);
          state.detailDirty = { custom: false, opt: false, en: false, zh: false };
          await loadProjectFromServer(true);
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }

    $("btnRunIssues").addEventListener("click", async () => {
      try {
        const res = await api("/api/queue/start-batch", {
          method: "POST",
          body: JSON.stringify({ mode: "failed_or_warning", skip_locked: true }),
        });
        toast(`已加入重跑失败/告警队列 ${res.added.length} 张`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnOpenItemFolder").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      try {
        await api(`/api/items/${encodeURIComponent(state.activeFilename)}/open-folder`, {
          method: "POST",
        });
      } catch (err) {
        toast(err.message, "err");
      }
    });

    // Keyboard shortcuts for fast review: Left/Right switch image, L toggle lock, Esc close modals
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!$("lightbox").classList.contains("hidden")) {
          $("lightbox").classList.add("hidden");
        } else if ($("detailModal") && !$("detailModal").classList.contains("hidden")) {
          closeDetailModal();
        } else {
          $("settingsModal").classList.add("hidden");
        }
        return;
      }
      const tag = (document.activeElement && document.activeElement.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (!$("settingsModal").classList.contains("hidden")) return;
      if (!state.items.length) return;

      if (e.key === "ArrowRight" || e.key === "ArrowDown" || e.key === "ArrowLeft" || e.key === "ArrowUp") {
        const detailOpen = $("detailModal") && !$("detailModal").classList.contains("hidden");
        if (!detailOpen) return;
        e.preventDefault();
        const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : -1;
        switchAdjacentItem(step);
      } else if ((e.key === "l" || e.key === "L") && state.activeFilename) {
        e.preventDefault();
        $("btnToggleLock").click();
      }
    });

    $("btnQueuePause").addEventListener("click", async () => {
      await api("/api/queue/pause", { method: "POST" });
      await refreshQueueStatus();
    });
    $("btnQueueResume").addEventListener("click", async () => {
      await api("/api/queue/resume", { method: "POST" });
      await refreshQueueStatus();
    });
    $("btnQueueStop").addEventListener("click", async () => {
      await api("/api/queue/stop", { method: "POST" });
      await refreshQueueStatus();
    });

    $("btnToggleLogs").addEventListener("click", () => {
      $("queueLogs").classList.toggle("hidden");
    });

    // Detail dirty flags
    $("detailActionPrompt").addEventListener("input", () => {
      state.detailDirty.custom = true;
    });
    $("detailDialoguePrompt").addEventListener("input", () => {
      state.detailDirty.custom = true;
    });
    $("detailCustomPrompt").addEventListener("input", () => {
      state.detailDirty.custom = true;
    });

    // Click AI-generated action / dialogue candidate cards to apply or append
    ["actionCandidatesList", "dialogueCandidatesList"].forEach((listId) => {
      const el = $(listId);
      if (!el) return;
      el.addEventListener("click", async (e) => {
        const card = e.target.closest(".cand-card");
        if (!card || !state.activeFilename) return;
        const kind = card.dataset.candKind;
        const idx = Number(card.dataset.candIdx);
        const item = state.items.find((i) => i.filename === state.activeFilename);
        if (!item) return;
        const pool = kind === "action" ? item.action_candidates || [] : item.dialogue_candidates || [];
        const picked = pool[idx];
        if (!picked) return;

        const targetInput = $(kind === "action" ? "detailActionPrompt" : "detailDialoguePrompt");
        const isAppend = Boolean(e.target.closest("[data-cand-append]"));
        if (isAppend && targetInput.value.trim()) {
          targetInput.value = `${targetInput.value.trim()}\n${picked}`;
        } else {
          targetInput.value = picked;
        }
        const fieldKey = kind === "action" ? "action_prompt" : "dialogue_prompt";
        await saveDetailFields({ [fieldKey]: targetInput.value }, true);
        toast(isAppend ? `已追加到${kind === "action" ? "动作" : "台词"}限定` : `已选用第 ${idx + 1} 条${kind === "action" ? "动作" : "台词"}限定`);
      });
    });

    async function triggerSuggestConstraints(actionName, labelText) {
      if (!state.activeFilename) return;
      if (state.detailDirty.custom) {
        await saveDetailFields(collectConstraintFieldsFromUI(), true);
      }
      try {
        await api("/api/queue/single", {
          method: "POST",
          body: JSON.stringify({ filename: state.activeFilename, action: actionName }),
        });
        toast(`已加入 ${labelText}: ${state.activeFilename}`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    }

    $("btnSuggestBoth").addEventListener("click", () =>
      triggerSuggestConstraints("suggest_constraints", "AI 生成动作+台词候选")
    );
    $("btnSuggestActions").addEventListener("click", () =>
      triggerSuggestConstraints("suggest_actions", "AI 生成 3-5 个动作候选")
    );
    $("btnSuggestDialogues").addEventListener("click", () =>
      triggerSuggestConstraints("suggest_dialogues", "AI 生成 3-5 个台词候选")
    );
    $("optPromptsList").addEventListener("input", () => {
      state.detailDirty.opt = true;
    });
    $("detailPromptEn").addEventListener("input", () => {
      state.detailDirty.en = true;
    });
    $("detailPromptZh").addEventListener("input", () => {
      state.detailDirty.zh = true;
    });

    // Variant tab switch
    $("variantTabs").addEventListener("click", (e) => {
      const tab = e.target.closest(".variant-tab");
      if (!tab || !state.activeFilename) return;
      state.activeVariantId = tab.dataset.vid;
      state.detailDirty.en = false;
      state.detailDirty.zh = false;
      const item = state.items.find((i) => i.filename === state.activeFilename);
      if (item) renderDetail(item, false);
    });

    $("btnSaveCustom").addEventListener("click", async () => {
      const fields = collectConstraintFieldsFromUI();
      const saved = await saveDetailFields(fields);
      if (saved && $("chkAutoOptimizeCustom").checked && hasAnyConstraintText(fields)) {
        try {
          await api("/api/queue/single", {
            method: "POST",
            body: JSON.stringify({ filename: state.activeFilename, action: "optimize_only" }),
          });
          toast(`已自动加入 AI 优化用户词: ${state.activeFilename}`);
          await refreshQueueStatus();
        } catch (err) {
          toast(`自动优化失败: ${err.message}`, "err");
        }
      }
    });
    $("btnSaveOptPrompts").addEventListener("click", () =>
      saveDetailFields({ optimized_prompts: collectOptimizedPromptsFromUI() })
    );
    $("btnSaveEn").addEventListener("click", () =>
      saveActiveVariantFields({ prompt_en: $("detailPromptEn").value })
    );
    $("btnSaveZh").addEventListener("click", () =>
      saveActiveVariantFields({ prompt_zh: $("detailPromptZh").value })
    );

    $("btnToggleLock").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      const cur = state.items.find((i) => i.filename === state.activeFilename);
      const nextLocked = !(cur && cur.locked);
      await saveDetailFields({ locked: nextLocked }, true);
      toast(nextLocked ? "已锁定该图" : "已取消锁定");
    });

    // Stage 1 only: Optimize user prompt
    $("btnOptimizeOnly").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      if (state.detailDirty.custom) {
        await saveDetailFields(collectConstraintFieldsFromUI(), true);
      }
      try {
        await api("/api/queue/single", {
          method: "POST",
          body: JSON.stringify({ filename: state.activeFilename, action: "optimize_only" }),
        });
        toast(`已加入 AI 优化用户词: ${state.activeFilename}`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    // Generate H3 directly from edited optimized prompts
    $("btnGenFromOpt").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      if (state.detailDirty.opt) {
        await saveDetailFields({ optimized_prompts: collectOptimizedPromptsFromUI() }, true);
      }
      try {
        await api("/api/queue/single", {
          method: "POST",
          body: JSON.stringify({
            filename: state.activeFilename,
            action: "generate",
            use_existing_optimized: true,
          }),
        });
        toast(`已使用优化后用户词生成 H3: ${state.activeFilename}`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnRegenSingle").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      if (state.detailDirty.custom) {
        await saveDetailFields(collectConstraintFieldsFromUI(), true);
      }
      try {
        await api("/api/queue/single", {
          method: "POST",
          body: JSON.stringify({ filename: state.activeFilename, action: "generate" }),
        });
        toast(`已加入单张生成: ${state.activeFilename}`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnRefineSingle").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      const instruction = $("detailRefineInput").value.trim();
      if (!instruction) {
        toast("请先输入二次微调修改意见", "err");
        return;
      }
      if (state.detailDirty.en) {
        await saveActiveVariantFields({ prompt_en: $("detailPromptEn").value }, true);
      }
      if (state.detailDirty.custom) {
        await saveDetailFields(collectConstraintFieldsFromUI(), true);
      }
      try {
        await api("/api/queue/single", {
          method: "POST",
          body: JSON.stringify({
            filename: state.activeFilename,
            action: "refine",
            instruction,
            variant_id: state.activeVariantId || "",
          }),
        });
        $("detailRefineInput").value = "";
        toast(`已加入二次微调: ${state.activeFilename}`);
        await refreshQueueStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnTelaRefreshRecipes")?.addEventListener("click", () => {
      refreshTelaRecipes($("cfgTelaUrl").value.trim(), false);
    });

    $("btnSendToTela").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      const promptText = $("detailPromptEn").value.trim();
      if (!promptText) {
        toast("当前没有可发送的英文 H3 提示词", "err");
        return;
      }
      const btn = $("btnSendToTela");
      const origHtml = btn.innerHTML;
      btn.disabled = true;
      btn.textContent = "发送中...";
      try {
        const res = await api("/api/tela/send", {
          method: "POST",
          body: JSON.stringify({
            filename: state.activeFilename,
            variant_id: state.activeVariantId || "",
            prompt_en: promptText,
          }),
        });
        const targetDesc = res.recipe_name
          ? `配方「${res.recipe_name}」`
          : res.mode === "image"
            ? "H3-Image 生图"
            : res.mode === "video_multiref"
              ? "视频多参参考"
              : "视频首帧 (fl2va)";
        const draftNote = res.draft_id != null ? ` · 草稿 #${res.draft_id}` : "";
        toast(`已填入 Tela H3 工作流（${targetDesc}${draftNote}，未自动执行）`);
      } catch (err) {
        toast(`发送失败: ${err.message}`, "err");
      } finally {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
    });

    $("btnCopyEn").addEventListener("click", async () => {
      const text = $("detailPromptEn").value.trim();
      if (!text) {
        toast("当前没有可复制的英文提示词", "err");
        return;
      }
      try {
        await navigator.clipboard.writeText(text);
        toast("已复制当前英文 H3 提示词");
      } catch {
        $("detailPromptEn").select();
        document.execCommand("copy");
        toast("已复制当前英文 H3 提示词");
      }
    });

    const toggleAllBtn = $("btnToggleAllImages");
    if (toggleAllBtn) {
      toggleAllBtn.addEventListener("click", () => {
        state.showAllImages = !state.showAllImages;
        if (!state.revealedFiles) state.revealedFiles = new Set();
        state.revealedFiles.clear();
        syncToggleAllImagesButton();
        renderGrid();
        if (state.activeFilename) renderDetailImageVisibility(state.activeFilename);
      });
    }

    const detailToggleEye = $("btnDetailToggleEye");
    if (detailToggleEye) {
      detailToggleEye.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!state.activeFilename) return;
        if (!state.revealedFiles) state.revealedFiles = new Set();
        state.revealedFiles.add(state.activeFilename);
        renderDetailImageVisibility(state.activeFilename);
        renderGrid();
      });
    }

    const detailHideEye = $("btnDetailHideEye");
    if (detailHideEye) {
      detailHideEye.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!state.activeFilename) return;
        if (!state.revealedFiles) state.revealedFiles = new Set();
        if (state.showAllImages) {
          state.showAllImages = false;
          state.items.forEach((it) => {
            if (it.filename !== state.activeFilename) state.revealedFiles.add(it.filename);
          });
          syncToggleAllImagesButton();
        } else {
          state.revealedFiles.delete(state.activeFilename);
        }
        renderDetailImageVisibility(state.activeFilename);
        renderGrid();
      });
    }

    // Lightbox
    $("previewBox").addEventListener("click", () => {
      if (!state.activeFilename || !isImageRevealed(state.activeFilename)) return;
      $("lightboxImg").src = `/api/image/${encodeURIComponent(state.activeFilename)}`;
      $("lightbox").classList.remove("hidden");
    });
    $("lightbox").addEventListener("click", () => {
      $("lightbox").classList.add("hidden");
    });

    // Strata & output folder buttons
    $("btnStrataStart").addEventListener("click", async () => {
      try {
        const res = await api("/api/strata/start", { method: "POST" });
        toast(res.already_online ? "Strata 已经在线" : "已启动 Strata，正在加载模型...");
        await refreshStrataStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnStrataStop").addEventListener("click", async () => {
      try {
        await api("/api/strata/stop", { method: "POST" });
        toast("已发送 Strata 关闭指令");
        setTimeout(refreshStrataStatus, 1200);
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnOpenOutput").addEventListener("click", async () => {
      try {
        await api("/api/open-output-dir", { method: "POST" });
      } catch (err) {
        toast(err.message, "err");
      }
    });

    // Settings modal & Prompt Library
    $("btnOpenSettings").addEventListener("click", openSettingsModal);
    $("btnCloseSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
    $("btnCancelSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
    $("btnSaveSettings").addEventListener("click", saveSettingsModal);

    document.querySelectorAll(".modal-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".modal-tab").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const tab = btn.dataset.tab;
        $("tabSysPrompts").classList.toggle("hidden", tab !== "sys");
        $("tabOptPrompt").classList.toggle("hidden", tab !== "opt");
        $("tabActionPrompt").classList.toggle("hidden", tab !== "act");
        $("tabDialoguePrompt").classList.toggle("hidden", tab !== "dlg");
      });
    });

    $("selEditSysPrompt").addEventListener("change", () => {
      const name = $("selEditSysPrompt").value;
      const found = state.systemPrompts.find((p) => p.name === name);
      if (found) $("cfgSystemPrompt").value = found.content || "";
    });

    $("btnNewSysPrompt").addEventListener("click", async () => {
      const rawName = window.prompt("请输入新系统提示词模板名称（如 04_H3动漫风格_I2VA）：");
      if (!rawName || !rawName.trim()) return;
      const baseContent = $("cfgSystemPrompt").value || "";
      try {
        const res = await api("/api/system-prompts", {
          method: "POST",
          body: JSON.stringify({ name: rawName.trim(), content: baseContent }),
        });
        state.systemPrompts = res.prompts || [];
        syncModalPromptSelect(res.prompt.name);
        renderPresetChips();
        toast(`已新建模板: ${res.prompt.name}`);
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnDelSysPrompt").addEventListener("click", async () => {
      const name = $("selEditSysPrompt").value;
      if (!name) return;
      if (!window.confirm(`确定删除系统提示词模板「${name}」吗？`)) return;
      try {
        const res = await api(`/api/system-prompts/${encodeURIComponent(name)}`, {
          method: "DELETE",
        });
        state.systemPrompts = res.prompts || [];
        state.config.selected_system_prompts = res.selected || state.config.selected_system_prompts;
        syncModalPromptSelect("");
        renderPresetChips();
        toast(`已删除模板: ${name}`);
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnResetAllPrompts").addEventListener("click", async () => {
      try {
        const res = await api("/api/system-prompts/reset", { method: "POST" });
        state.systemPrompts = res.prompts || [];
        syncModalPromptSelect($("selEditSysPrompt").value);
        renderPresetChips();
        toast("已恢复默认 3 套 H3 系统提示词模板");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnResetOptPrompt").addEventListener("click", async () => {
      try {
        const res = await api("/api/optimizer-prompt/reset", { method: "POST" });
        state.optimizerPrompt = res.content || "";
        $("cfgOptimizerPrompt").value = state.optimizerPrompt;
        toast("已恢复默认 AI 优化用户词指令");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnResetActionPrompt").addEventListener("click", async () => {
      try {
        const res = await api("/api/action-suggester-prompt/reset", { method: "POST" });
        state.actionSuggesterPrompt = res.content || "";
        $("cfgActionSuggesterPrompt").value = state.actionSuggesterPrompt;
        toast("已恢复默认动作候选指令");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnResetDialoguePrompt").addEventListener("click", async () => {
      try {
        const res = await api("/api/dialogue-suggester-prompt/reset", { method: "POST" });
        state.dialogueSuggesterPrompt = res.content || "";
        $("cfgDialogueSuggesterPrompt").value = state.dialogueSuggesterPrompt;
        toast("已恢复默认台词候选指令");
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  function applyStreamingUpdate(streaming, fromSse = true) {
    const prev = state.streaming;
    const prevStage = prev ? prev.stage : "";
    const prevActive = Boolean(
      prev &&
        prev.active &&
        (prevStage === "optimize_user_prompt" ||
          prevStage === "suggest_constraints" ||
          prevStage === "generate_h3" ||
          prevStage === "refine_h3")
    );
    const prevFile = prev ? prev.filename : "";
    const nextStage = streaming ? streaming.stage : "";
    const nextActive = Boolean(
      streaming &&
        streaming.active &&
        (nextStage === "optimize_user_prompt" ||
          nextStage === "suggest_constraints" ||
          nextStage === "generate_h3" ||
          nextStage === "refine_h3")
    );
    state.streaming = streaming || null;

    if (nextActive && state.activeFilename === streaming.filename) {
      const item = state.items.find((i) => i.filename === state.activeFilename);
      if (nextStage === "optimize_user_prompt" && item) {
        renderOptimizedPrompts(item, true, true);
      } else if (nextStage === "suggest_constraints" && item) {
        renderConstraintCandidates("action", item.action_candidates || [], $("detailActionPrompt").value, item.filename);
        renderConstraintCandidates("dialogue", item.dialogue_candidates || [], $("detailDialoguePrompt").value, item.filename);
      } else {
        renderH3StreamingState(state.activeFilename);
      }
    } else if (prevActive && !nextActive && fromSse) {
      // Streaming just ended: restore editable state and reload saved results immediately
      if (state.activeFilename) renderH3StreamingState(state.activeFilename);
      loadProjectFromServer(true);
      if (prevFile && state.activeFilename === prevFile) {
        refreshQueueStatus();
      }
    }
  }

  function connectQueueStream() {
    if (typeof EventSource === "undefined") return;
    try {
      const es = new EventSource("/api/queue/stream");
      es.addEventListener("streaming", (ev) => {
        try {
          const data = JSON.parse(ev.data || "{}");
          applyStreamingUpdate(data, true);
        } catch {
          // ignore malformed event
        }
      });
    } catch {
      // fall back to 2s polling silently
    }
  }

  async function init() {
    bindEvents();
    await loadConfigAndPrompts();
    await loadProjectFromServer(false);
    await refreshStrataStatus();
    await refreshQueueStatus();
    connectQueueStream();
    setInterval(refreshQueueStatus, 2000);
    setInterval(refreshStrataStatus, 6000);
  }

  init();
})();
