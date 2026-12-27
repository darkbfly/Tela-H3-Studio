---
description: Tela-H3-Studio 本地 fork 开发与完整性签名规范
---

# Tela-H3-Studio Workspace Rules

## 代码修改后重新签名

- 本仓库为本地 fork，修改 `studio/core/integrity_guard.py` 中 `PROTECTED_RELATIVE_PATHS` 覆盖的任何受保护文件（如 `studio/static/index.html`、`studio/static/js/main.js`、`run_tela.py`、`启动Tela创作中台.bat` 等）后，必须使用项目自带的签名工具重新签名：
  ```powershell
  python tools/sign_integrity.py
  ```
- Windows 环境下如存在多个 Python 版本（尤其是 `python3.13t.exe` 等 free-threaded 版本），优先使用标准版 Python（例如 `C:\Python313\python.exe`）。
- 签名完成后，校验本地完整性检查通过：
  ```powershell
  python -c "from studio.core.integrity_guard import verify_studio_integrity; res = verify_studio_integrity(trigger='check'); assert res.get('ok'), res; print('integrity ok')"
  ```
- 保留原作者开源协议与署名声明，不要删除或绕过 `integrity_guard.py` 的校验逻辑。
- 如未修改 `PROTECTED_RELATIVE_PATHS` 内的文件，可按需跳过重签，或由用户确认是否统一重签。
- 注意：执行 `tools/sign_integrity.py` 会更新 `.keys/studio_integrity_private.json`（本地私钥，切勿提交到公开仓库）、`studio/core/integrity_guard.py` 中的 `PUBLIC_MODULUS_N_HEX` 和 `studio/integrity_manifest.json`。

## 修改完成后自动测试、提交并推送

- 每次完成代码修改后，必须先执行实际测试与校验，**全部通过后再自动 `git commit` 并 `git push`**：
  1. **运行测试与校验**：根据改动范围运行对应的单元测试（如 `python3 -m unittest` / `pytest` / `node --test`）与语法检查（如 `python3 -m py_compile`、`node --check`）；若修改了 `PROTECTED_RELATIVE_PATHS` 内的受保护文件，须先完成重新签名与完整性校验。
  2. **失败或未完成测试不得自动推送**：若测试失败，先修复并重跑；若因环境缺少测试依赖等原因无法完成测试，先尝试安装或明确告知用户阻塞原因，未获确认前不要跳过测试直接推送。
  3. **安全检查并提交**：用 `git status -s` 确认待提交文件，确保不含 `.keys/`、本地私钥或临时文件；执行 `git add -A` 并使用简洁的 conventional commit 信息提交（如 `feat: ...` / `fix: ...`）。
  4. **自动推送**：执行 `git push` 将提交推送到当前跟踪的远端分支（若远端未配置或推送失败，保留本地提交并说明原因）。
  5. **汇报结果**：在最终回复中附上测试结果摘要、提交哈希（`commit` ID）、简要变更统计以及推送结果。
- 如用户明确说明暂不提交/暂不推送，或当前只是只读排查/问答而无文件改动，则跳过提交与推送。

## 前端 UI 布局与静态缓存规范

- **静态资源缓存版本号**：修改 `auto-prompt/static/style.css`、`auto-prompt/static/app.js`（或任意带 `?v=` 的静态文件）后，必须同步递增对应 `index.html` 中的 `?v=` 版本号，避免浏览器混用旧 CSS 与新 JS/HTML 导致样式错乱或重叠。
- **定位与防重叠检查**：在卡片、预览框、工具栏等容器内新增 `position: absolute` 元素或遮罩层前，必须先核对同容器内已有绝对定位元素的位置（`top`/`bottom`/`left`/`right`）与 `z-index`，确保互不遮挡、留出明确边距（例如 `auto-prompt` 图片卡片：勾选框固定左下角、状态徽章右上角、隐藏态眼睛按钮居中、显示态隐藏按钮右下角）。
- **视觉验证意识**：涉及按钮位置、遮罩、弹窗布局或样式改动时，提交前仔细检查父容器是否声明 `position: relative`、隐藏/显示切换是否对称，并在回复中提醒用户刷新页面或硬刷新确认；如涉及 `studio/static/index.html` 等受保护文件，记得按规则重签。
