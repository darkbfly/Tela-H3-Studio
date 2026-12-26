(() => {
  const state = {
    config: null,
    systemPrompts: [],
    optimizerPrompt: "",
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

  // ---------------- Config & Multi System Prompts ----------------

  async function loadConfigAndPrompts() {
    const [cfg, lib] = await Promise.all([
      api("/api/config"),
      api("/api/system-prompts"),
    ]);
    state.config = cfg;
    state.systemPrompts = lib.prompts || [];
    state.optimizerPrompt = lib.optimizer_prompt || "";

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
        const lockBadge = item.locked ? `<span class="status-tag locked">🔒</span>` : "";
        const vCount = (item.variants || []).length;
        const varBadge = vCount > 1 ? `<span class="status-tag variants">×${vCount}</span>` : "";
        const warnList = item.warnings || [];
        const warnBadge = warnList.length
          ? `<span class="status-tag warn" title="${escapeHtml(warnList.join("；"))}">⚠</span>`
          : "";
        const customLine = item.custom_prompt
          ? `<div class="card-custom-tag" title="${escapeHtml(item.custom_prompt)}">✎ ${escapeHtml(item.custom_prompt)}</div>`
          : "";
        const snippet =
          item.status === "error"
            ? `❌ ${item.error || "生成失败"}`
            : item.prompt_zh || item.prompt_en || ((item.optimized_prompts || []).length ? `✨ 已优化 ${item.optimized_prompts.length} 条用户词` : "暂无生成结果");

        return `
          <div class="img-card ${activeCls}" data-file="${escapeHtml(item.filename)}" draggable="true">
            <div class="card-thumb-wrap">
              <input type="checkbox" class="card-check" data-check="${escapeHtml(item.filename)}" ${checked} />
              <div class="card-badges">
                ${lockBadge}
                ${warnBadge}
                ${varBadge}
                <span class="status-tag ${item.status}">${statusLabel(item.status)}</span>
              </div>
              <img src="${thumbUrl}" loading="lazy" alt="${escapeHtml(item.filename)}" draggable="false" />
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

  function clearDetail() {
    state.activeFilename = null;
    state.activeVariantId = null;
    $("detailEmpty").classList.remove("hidden");
    $("detailContent").classList.add("hidden");
  }

  function getActiveVariant(item) {
    const list = item.variants || [];
    if (!list.length) return null;
    const found = list.find((v) => v.variant_id === state.activeVariantId);
    return found || list[0];
  }

  function renderOptimizedPrompts(item, fromPoll, isSame) {
    const block = $("optPromptsBlock");
    const listEl = $("optPromptsList");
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
            <textarea class="opt-prompt-area" data-opt-idx="${idx}" rows="3">${escapeHtml(txt)}</textarea>
          </div>
        `
      )
      .join("");
  }

  function renderDetail(item, fromPoll = false) {
    const isSame = state.activeFilename === item.filename;
    state.activeFilename = item.filename;
    $("detailEmpty").classList.add("hidden");
    $("detailContent").classList.remove("hidden");

    $("detailFilename").textContent = item.filename;
    $("detailFilename").title = item.image_path;
    const metaParts = [formatBytes(item.size_bytes)];
    if (item.elapsed_sec) metaParts.push(`耗时 ${item.elapsed_sec}s`);
    if (item.updated_at) metaParts.push(item.updated_at);
    $("detailMeta").textContent = metaParts.filter(Boolean).join(" · ");

    const lockBtn = $("btnToggleLock");
    if (item.locked) {
      lockBtn.textContent = "🔒 已锁定";
      lockBtn.classList.add("btn-primary-ghost");
    } else {
      lockBtn.textContent = "🔓 未锁定";
      lockBtn.classList.remove("btn-primary-ghost");
    }

    const imgUrl = `/api/image/${encodeURIComponent(item.filename)}`;
    if ($("detailPreviewImg").dataset.file !== item.filename) {
      $("detailPreviewImg").dataset.file = item.filename;
      $("detailPreviewImg").src = imgUrl;
    }

    const errBanner = $("detailErrorBanner");
    if (item.error) {
      errBanner.textContent = `错误：${item.error}`;
      errBanner.classList.remove("hidden");
    } else {
      errBanner.classList.add("hidden");
    }

    if (!fromPoll || !isSame || !state.detailDirty.custom) {
      $("detailCustomPrompt").value = item.custom_prompt || "";
      state.detailDirty.custom = false;
    }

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
            return `<button class="variant-tab ${cls}" data-vid="${escapeHtml(v.variant_id)}">#${idx + 1} ${escapeHtml(v.label || v.variant_id)}</button>`;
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

    if (!fromPoll || !isSame || !state.detailDirty.en) {
      $("detailPromptEn").value = enVal;
      state.detailDirty.en = false;
    }
    if (!fromPoll || !isSame || !state.detailDirty.zh) {
      $("detailPromptZh").value = zhVal;
      state.detailDirty.zh = false;
    }

    const busy = item.status === "running";
    $("btnRegenSingle").disabled = busy;
    $("btnOptimizeOnly").disabled = busy;
    $("btnGenFromOpt").disabled = busy;
    $("btnRefineSingle").disabled = busy || !enVal;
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
      if ("custom_prompt" in fields) state.detailDirty.custom = false;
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

    syncModalPromptSelect((cfg.selected_system_prompts || [])[0] || "");
    $("cfgOptimizerPrompt").value = state.optimizerPrompt || "";
    $("settingsModal").classList.remove("hidden");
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
      if (enabled && state.activeFilename && $("detailCustomPrompt").value.trim()) {
        // If user just turned ON the switch while viewing an image with a custom prompt, trigger optimization right away
        saveDetailFields({ custom_prompt: $("detailCustomPrompt").value }, true).then(() =>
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

    // Grid click & checkbox
    $("imageGrid").addEventListener("click", (e) => {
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
      if (item) {
        state.activeVariantId = null;
        state.detailDirty = { custom: false, opt: false, en: false, zh: false };
        renderDetail(item, false);
        renderGrid();
      }
    });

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
        $("lightbox").classList.add("hidden");
        $("settingsModal").classList.add("hidden");
        return;
      }
      const tag = (document.activeElement && document.activeElement.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (!$("settingsModal").classList.contains("hidden")) return;
      if (!state.items.length) return;

      if (e.key === "ArrowRight" || e.key === "ArrowDown" || e.key === "ArrowLeft" || e.key === "ArrowUp") {
        e.preventDefault();
        const curIdx = state.items.findIndex((i) => i.filename === state.activeFilename);
        const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : -1;
        let nextIdx = curIdx === -1 ? 0 : (curIdx + step + state.items.length) % state.items.length;
        const nextItem = state.items[nextIdx];
        if (nextItem) {
          state.activeVariantId = null;
          state.detailDirty = { custom: false, opt: false, en: false, zh: false };
          renderDetail(nextItem, false);
          renderGrid();
          const cardEl = document.querySelector(`.img-card[data-file="${CSS.escape(nextItem.filename)}"]`);
          if (cardEl) cardEl.scrollIntoView({ block: "nearest" });
        }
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
    $("detailCustomPrompt").addEventListener("input", () => {
      state.detailDirty.custom = true;
    });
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
      const val = $("detailCustomPrompt").value;
      const saved = await saveDetailFields({ custom_prompt: val });
      if (saved && $("chkAutoOptimizeCustom").checked && val.trim()) {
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
        await saveDetailFields({ custom_prompt: $("detailCustomPrompt").value }, true);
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
        await saveDetailFields({ custom_prompt: $("detailCustomPrompt").value }, true);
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
        await saveDetailFields({ custom_prompt: $("detailCustomPrompt").value }, true);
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

    // Lightbox
    $("previewBox").addEventListener("click", () => {
      if (!state.activeFilename) return;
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
  }

  // ---------------- Drag & Drop (Images, Prompts, Reorder, Splitter) ----------------

  function setupDragAndResize() {
    // 1. Split pane resizer
    const resizer = $("paneResizer");
    const detailPane = $("detailPane");
    const savedWidth = Number(localStorage.getItem("autoPrompt.detailPaneWidth") || 0);
    if (savedWidth >= 320 && savedWidth <= 960) {
      detailPane.style.width = `${savedWidth}px`;
      detailPane.style.maxWidth = "72vw";
    }

    let resizing = false;
    resizer.addEventListener("mousedown", (e) => {
      e.preventDefault();
      resizing = true;
      resizer.classList.add("dragging");
      document.body.style.cursor = "col-resize";
    });
    window.addEventListener("mousemove", (e) => {
      if (!resizing) return;
      const newW = Math.max(320, Math.min(window.innerWidth - 260, window.innerWidth - e.clientX));
      detailPane.style.width = `${newW}px`;
      detailPane.style.maxWidth = "72vw";
    });
    window.addEventListener("mouseup", () => {
      if (!resizing) return;
      resizing = false;
      resizer.classList.remove("dragging");
      document.body.style.cursor = "";
      localStorage.setItem("autoPrompt.detailPaneWidth", String(parseInt(detailPane.style.width, 10) || 500));
    });

    // 2. Drag-in external image / .txt files onto gridPane
    const gridPane = $("gridPane");
    const overlay = $("gridDropOverlay");
    let dragDepth = 0;

    function isExternalFileDrag(e) {
      const types = Array.from((e.dataTransfer && e.dataTransfer.types) || []);
      return types.includes("Files");
    }

    gridPane.addEventListener("dragenter", (e) => {
      if (!isExternalFileDrag(e)) return;
      e.preventDefault();
      dragDepth += 1;
      overlay.classList.remove("hidden");
    });
    gridPane.addEventListener("dragover", (e) => {
      if (!isExternalFileDrag(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    });
    gridPane.addEventListener("dragleave", (e) => {
      if (!isExternalFileDrag(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) overlay.classList.add("hidden");
    });
    gridPane.addEventListener("drop", async (e) => {
      if (!isExternalFileDrag(e)) return;
      e.preventDefault();
      dragDepth = 0;
      overlay.classList.add("hidden");

      const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
      if (!files.length) return;
      const form = new FormData();
      files.forEach((f) => form.append("files", f, f.name));
      try {
        const res = await fetch("/api/upload-files", { method: "POST", body: form });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        const imgCount = (data.saved_images || []).length;
        const txtCount = (data.saved_texts || []).length;
        if (!imgCount && !txtCount) {
          toast("未检测到支持的图片或 .txt/.md 文件", "err");
          return;
        }
        await loadConfigAndPrompts();
        await loadProjectFromServer(false);
        if (data.saved_images && data.saved_images.length) {
          const first = state.items.find((i) => i.filename === data.saved_images[0]);
          if (first) {
            state.activeVariantId = null;
            renderDetail(first, false);
            renderGrid();
          }
        }
        toast(`已拖入导入 ${imgCount} 张图片` + (txtCount ? `、${txtCount} 个提示词文件` : ""));
      } catch (err) {
        toast(`拖入导入失败: ${err.message}`, "err");
      }
    });

    // 3. Drag-to-reorder cards inside imageGrid
    const imageGrid = $("imageGrid");
    let draggingCardFile = null;

    imageGrid.addEventListener("dragstart", (e) => {
      const card = e.target.closest(".img-card");
      if (!card) return;
      draggingCardFile = card.dataset.file;
      card.classList.add("dragging");
      e.dataTransfer.effectAllowed = "copyMove";
      e.dataTransfer.setData("application/x-autoprompt-card", draggingCardFile);
      const absUrl = `${window.location.origin}/api/image/${encodeURIComponent(draggingCardFile)}`;
      e.dataTransfer.setData("text/uri-list", absUrl);
      e.dataTransfer.setData("DownloadURL", `application/octet-stream:${draggingCardFile}:${absUrl}`);
    });

    imageGrid.addEventListener("dragend", () => {
      draggingCardFile = null;
      imageGrid.querySelectorAll(".img-card.dragging, .img-card.drag-over").forEach((el) => {
        el.classList.remove("dragging", "drag-over");
      });
    });

    imageGrid.addEventListener("dragover", (e) => {
      if (!draggingCardFile) return;
      const card = e.target.closest(".img-card");
      if (!card || card.dataset.file === draggingCardFile) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      imageGrid.querySelectorAll(".img-card.drag-over").forEach((el) => el.classList.remove("drag-over"));
      card.classList.add("drag-over");
    });

    imageGrid.addEventListener("drop", async (e) => {
      if (!draggingCardFile) return;
      const targetCard = e.target.closest(".img-card");
      if (!targetCard || targetCard.dataset.file === draggingCardFile) return;
      e.preventDefault();
      const targetFile = targetCard.dataset.file;
      const order = state.items.map((i) => i.filename);
      const fromIdx = order.indexOf(draggingCardFile);
      const toIdx = order.indexOf(targetFile);
      if (fromIdx === -1 || toIdx === -1) return;
      order.splice(fromIdx, 1);
      order.splice(toIdx, 0, draggingCardFile);

      try {
        await api("/api/items/reorder", {
          method: "POST",
          body: JSON.stringify({ filenames: order }),
        });
        await loadProjectFromServer(true);
        toast("已更新图片排序");
      } catch (err) {
        toast(`排序保存失败: ${err.message}`, "err");
      }
    });

    // 4. Drag-out full preview image (to Desktop / Tela Studio upload dropzone)
    $("detailPreviewImg").addEventListener("dragstart", (e) => {
      if (!state.activeFilename) return;
      const fname = state.activeFilename;
      const absUrl = `${window.location.origin}/api/image/${encodeURIComponent(fname)}`;
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData("text/uri-list", absUrl);
      e.dataTransfer.setData("text/plain", absUrl);
      e.dataTransfer.setData("DownloadURL", `application/octet-stream:${fname}:${absUrl}`);
    });

    // 5. Drag-out English & Chinese prompt handles (to Tela Studio prompt box / other apps)
    function bindPromptDragOut(handleId, sourceInputId, label) {
      const handle = $(handleId);
      if (!handle) return;
      handle.addEventListener("dragstart", (e) => {
        const text = ($(sourceInputId).value || "").trim();
        if (!text) {
          e.preventDefault();
          toast(`${label}为空，无法拖出`, "err");
          return;
        }
        e.dataTransfer.effectAllowed = "copy";
        e.dataTransfer.setData("text/plain", text);
      });
    }
    bindPromptDragOut("dragPromptEn", "detailPromptEn", "英文 H3 提示词");
    bindPromptDragOut("dragPromptZh", "detailPromptZh", "中文对照翻译");

    // 6. Drag-in .txt / .md files or text onto any prompt input/textarea
    const droppablePromptIds = [
      "globalPromptQuick",
      "detailCustomPrompt",
      "detailPromptEn",
      "detailPromptZh",
      "cfgSystemPrompt",
      "cfgOptimizerPrompt",
    ];
    droppablePromptIds.forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("dragover", (e) => {
        e.preventDefault();
        el.classList.add("prompt-drop-active");
      });
      el.addEventListener("dragleave", () => {
        el.classList.remove("prompt-drop-active");
      });
      el.addEventListener("drop", async (e) => {
        el.classList.remove("prompt-drop-active");
        const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
        const textFile = files.find((f) => /\.(txt|md|json|prompt)$/i.test(f.name) || f.type.startsWith("text/"));
        if (!textFile) return; // Let native text-drop work normally for plain text drags!
        e.preventDefault();
        try {
          const content = await textFile.text();
          el.value = content.trim();
          el.dispatchEvent(new Event("input", { bubbles: true }));
          toast(`已从 ${textFile.name} 填入提示词`);
        } catch (err) {
          toast(`读取文件失败: ${err.message}`, "err");
        }
      });
    });
  }

  async function init() {
    bindEvents();
    setupDragAndResize();
    await loadConfigAndPrompts();
    await loadProjectFromServer(false);
    await refreshStrataStatus();
    await refreshQueueStatus();
    setInterval(refreshQueueStatus, 2000);
    setInterval(refreshStrataStatus, 6000);
  }

  init();
})();
