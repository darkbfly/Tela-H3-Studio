@echo off
chcp 65001 >nul
setlocal
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
title Auto-Prompt H3 Workbench
cd /d "%~dp0"

set "PY_EXE="

call :try_py "C:\Python313\python.exe"
if not defined PY_EXE call :try_py "C:\Python312\python.exe"
if not defined PY_EXE call :try_py "C:\Python311\python.exe"
if not defined PY_EXE call :try_py "C:\Python310\python.exe"
if not defined PY_EXE call :try_py_cmd python

if not defined PY_EXE (
    echo [错误] 未找到已安装 fastapi / uvicorn / requests / pillow 的标准版 Python 3.10+。
    echo 请确认已安装依赖，例如: C:\Python313\python.exe -m pip install fastapi uvicorn requests pillow
    pause
    exit /b 1
)

echo [Auto-Prompt] 使用 Python: %PY_EXE%
"%PY_EXE%" "%~dp0run_web.py" %*
if errorlevel 1 (
    echo.
    echo [提示] 程序异常退出，请查看上方日志。
    pause
    exit /b 1
)
exit /b 0

:try_py
if not exist "%~1" exit /b 0
"%~1" -c "import fastapi, uvicorn, requests, PIL" >nul 2>&1
if not errorlevel 1 set "PY_EXE=%~1"
exit /b 0

:try_py_cmd
where %~1 >nul 2>&1
if errorlevel 1 exit /b 0
%~1 -c "import fastapi, uvicorn, requests, PIL" >nul 2>&1
if not errorlevel 1 set "PY_EXE=%~1"
exit /b 0
