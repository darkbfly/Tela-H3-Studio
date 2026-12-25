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

## 修改完成后自动 Git 提交

- 每次完成代码修改并通过必要的校验（如相关单元测试、JS 语法检查；若修改了受保护文件则先完成重新签名与完整性校验）后，自动执行本地 `git` 提交（仅 `commit`，不自动 `push`）：
  1. 先用 `git status -s` 确认待提交文件，确保不含 `.keys/`、本地私钥或临时文件。
  2. 执行 `git add -A` 并使用简洁的 conventional commit 信息提交（如 `feat: ...` / `fix: ...`）。
  3. 在最终回复中附上提交哈希（`commit` ID）和简要变更统计。
- 如用户明确说明暂不提交，或当前只是只读排查/问答而无文件改动，则跳过提交。
