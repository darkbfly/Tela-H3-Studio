(() => {
  const state = {
    config: null,
    items: [],
    counts: { total: 0, pending: 0, running: 0, done: 0, error: 0, locked: 0 },
    inputDir: "",
    outputDir: "",
    filterStatus: "all",
    searchQuery: "",
    selectedSet: new Set(),
    activeFilename: null,
    queueStatus: null,
    detailDirty: { custom: false, en: false, zh: false },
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

  // ---------------- Config & Strata ----------------

  async function loadConfig() {
    const cfg = await api("/api/config");
    state.config = cfg;
    $("globalPromptQuick").value = cfg.global_user_prompt || "";
    $("customPromptMode").value = cfg.custom_prompt_mode || "append";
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
  }

  let quickCfgTimer = null;
  function scheduleQuickConfigSave() {
    clearTimeout(quickCfgTimer);
    quickCfgTimer = setTimeout(async () => {
      try {
        const patch = {
          global_user_prompt: $("globalPromptQuick").value,
          custom_prompt_mode: $("customPromptMode").value,
          auto_stop_strata_after_batch: $("chkAutoStopStrata").checked,
        };
        state.config = await api("/api/config", {
          method: "PUT",
          body: JSON.stringify(patch),
        });
        $("detailModeBadge").textContent =
          state.config.custom_prompt_mode === "override" ? "覆盖全局词" : "追加到全局词";
      } catch (err) {
        toast(`保存全局设置失败: ${err.message}`, "err");
      }
    }, 350);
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
      state.detailDirty = { custom: false, en: false, zh: false };
      $("inputDir").value = summary.input_dir;
      clearDetail();
      await loadConfig();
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
        const customLine = item.custom_prompt
          ? `<div class="card-custom-tag" title="${escapeHtml(item.custom_prompt)}">✎ ${escapeHtml(item.custom_prompt)}</div>`
          : "";
        const snippet =
          item.status === "error"
            ? `❌ ${item.error || "生成失败"}`
            : item.prompt_zh || item.prompt_en || "暂无生成结果";

        return `
          <div class="img-card ${activeCls}" data-file="${escapeHtml(item.filename)}">
            <div class="card-thumb-wrap">
              <input type="checkbox" class="card-check" data-check="${escapeHtml(item.filename)}" ${checked} />
              <div class="card-badges">
                ${lockBadge}
                <span class="status-tag ${item.status}">${statusLabel(item.status)}</span>
              </div>
              <img src="${thumbUrl}" loading="lazy" alt="${escapeHtml(item.filename)}" />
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

  // ---------------- Detail Panel ----------------

  function clearDetail() {
    state.activeFilename = null;
    $("detailEmpty").classList.remove("hidden");
    $("detailContent").classList.add("hidden");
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
    if (!fromPoll || !isSame || !state.detailDirty.en) {
      $("detailPromptEn").value = item.prompt_en || "";
      state.detailDirty.en = false;
    }
    if (!fromPoll || !isSame || !state.detailDirty.zh) {
      $("detailPromptZh").value = item.prompt_zh || "";
      state.detailDirty.zh = false;
    }

    const busy = item.status === "running";
    $("btnRegenSingle").disabled = busy;
    $("btnRefineSingle").disabled = busy || !item.prompt_en;
  }

  async function saveDetailFields(fields, silent = false) {
    if (!state.activeFilename) return null;
    try {
      const updated = await api(`/api/items/${encodeURIComponent(state.activeFilename)}`, {
        method: "PATCH",
        body: JSON.stringify(fields),
      });
      if ("custom_prompt" in fields) state.detailDirty.custom = false;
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
        const actLabel = q.current_action === "refine" ? "微调中" : "生成中";
        $("queueSummaryText").textContent = `${actLabel}: ${q.current_file || "准备中..."}（待处理 ${q.pending_count} 张）`;
      } else if (total > 0) {
        $("queueSummaryText").textContent = `批次完成：成功 ${q.completed_in_run} 张，失败 ${q.failed_in_run} 张`;
      } else {
        $("queueSummaryText").textContent = "队列空闲";
      }

      $("queueLogs").textContent = (q.logs || []).join("\n");

      // Refresh items while running or right when finishing
      if (q.running || wasRunning) {
        await loadProjectFromServer(true);
      }
      wasRunning = q.running;
    } catch {
      // ignore transient network errors
    }
  }

  // ---------------- Settings Modal ----------------

  async function openSettingsModal() {
    await loadConfig();
    const sys = await api("/api/system-prompt");
    const cfg = state.config;
    $("cfgStrataUrl").value = cfg.strata_base_url || "";
    $("cfgStrataBat").value = cfg.strata_bat_path || "";
    $("cfgStrataModel").value = cfg.strata_model || "";
    $("cfgOutputSubdir").value = cfg.output_subdir_name || "_h3_prompts";
    $("cfgMaxSide").value = cfg.max_image_side || 1280;
    $("cfgTemp").value = cfg.temperature ?? 0.25;
    $("cfgMaxTokens").value = cfg.max_tokens || 3500;
    $("cfgAutoStart").checked = Boolean(cfg.auto_start_strata);
    $("cfgAutoStop").checked = Boolean(cfg.auto_stop_strata_after_batch);
    $("sysPromptPathLabel").textContent = sys.path || "prompts/system_prompt.md";
    $("cfgSystemPrompt").value = sys.content || "";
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
        max_tokens: Number($("cfgMaxTokens").value) || 3500,
        auto_start_strata: $("cfgAutoStart").checked,
        auto_stop_strata_after_batch: $("cfgAutoStop").checked,
      };
      await api("/api/config", { method: "PUT", body: JSON.stringify(patch) });
      await api("/api/system-prompt", {
        method: "PUT",
        body: JSON.stringify({ content: $("cfgSystemPrompt").value }),
      });
      await loadConfig();
      await refreshStrataStatus();
      $("settingsModal").classList.add("hidden");
      toast("系统提示词与设置已保存");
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

    $("globalPromptQuick").addEventListener("input", scheduleQuickConfigSave);
    $("customPromptMode").addEventListener("change", scheduleQuickConfigSave);
    $("chkAutoStopStrata").addEventListener("change", scheduleQuickConfigSave);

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
        state.detailDirty = { custom: false, en: false, zh: false };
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

    // Detail actions
    $("detailCustomPrompt").addEventListener("input", () => {
      state.detailDirty.custom = true;
    });
    $("detailPromptEn").addEventListener("input", () => {
      state.detailDirty.en = true;
    });
    $("detailPromptZh").addEventListener("input", () => {
      state.detailDirty.zh = true;
    });

    $("btnSaveCustom").addEventListener("click", () =>
      saveDetailFields({ custom_prompt: $("detailCustomPrompt").value })
    );
    $("btnSaveEn").addEventListener("click", () =>
      saveDetailFields({ prompt_en: $("detailPromptEn").value })
    );
    $("btnSaveZh").addEventListener("click", () =>
      saveDetailFields({ prompt_zh: $("detailPromptZh").value })
    );

    $("btnToggleLock").addEventListener("click", async () => {
      if (!state.activeFilename) return;
      const cur = state.items.find((i) => i.filename === state.activeFilename);
      const nextLocked = !(cur && cur.locked);
      await saveDetailFields({ locked: nextLocked }, true);
      toast(nextLocked ? "已锁定该图" : "已取消锁定");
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
        await saveDetailFields({ prompt_en: $("detailPromptEn").value }, true);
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
        toast("已复制英文 H3 提示词");
      } catch {
        $("detailPromptEn").select();
        document.execCommand("copy");
        toast("已复制英文 H3 提示词");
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

    // Settings modal
    $("btnOpenSettings").addEventListener("click", openSettingsModal);
    $("btnCloseSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
    $("btnCancelSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
    $("btnSaveSettings").addEventListener("click", saveSettingsModal);
    $("btnResetSysPrompt").addEventListener("click", async () => {
      try {
        const res = await api("/api/system-prompt/reset", { method: "POST" });
        $("cfgSystemPrompt").value = res.content || "";
        toast("已恢复默认官方 H3 系统提示词模板");
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  async function init() {
    bindEvents();
    await loadConfig();
    await loadProjectFromServer(false);
    await refreshStrataStatus();
    await refreshQueueStatus();
    setInterval(refreshQueueStatus, 2000);
    setInterval(refreshStrataStatus, 6000);
  }

  init();
})();
