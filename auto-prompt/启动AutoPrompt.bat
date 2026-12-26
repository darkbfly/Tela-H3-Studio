@echo off
chcp 65001 >nul
title Auto-Prompt H3 看图写词工作台
cd /d "%~dp0"

set "PY_EXE="

for %%P in (
  "C:\Python313\python.exe"
  "C:\Python312\python.exe"
  "C:\Python311\python.exe"
  "C:\Python310\python.exe"
) do (
  if not defined PY_EXE (
    if exist %%~P (
      %%~P -c "import fastapi, uvicorn, requests, PIL" >nul 2>&1
      if not errorlevel 1 set "PY_EXE=%%~P"
    )
  )
)

if not defined PY_EXE (
  where python >nul 2>&1
  if not errorlevel 1 (
    python -c "import fastapi, uvicorn, requests, PIL" >nul 2>&1
    if not errorlevel 1 set "PY_EXE=python"
  )
)

if not defined PY_EXE (
  echo [错误] 未找到已安装 fastapi / uvicorn / requests / pillow 的标准版 Python 3.10+。
  echo 请确认已安装依赖，例如: C:\Python313\python.exe -m pip install fastapi uvicorn requests pillow
  pause
  exit /b 1
)

echo 使用 Python: %PY_EXE%
"%PY_EXE%" run_web.py %*
if errorlevel 1 (
  echo.
  echo [提示] 程序异常退出，请查看上方日志。
  pause
)
