# Tela Studio v0.5.1 全环境自适应启动引导引擎 (UTF-8 with BOM)
$ErrorActionPreference = "Continue"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location -Path $RootDir
# Startup output is bilingual because browser language storage is not available here.
$StudioZh = Get-Content -LiteralPath (Join-Path $PSScriptRoot "static\locales\zh-CN.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$StudioEn = Get-Content -LiteralPath (Join-Path $PSScriptRoot "static\locales\en.json") -Raw -Encoding UTF8 | ConvertFrom-Json
function Get-StudioMessage([string]$Key, [object[]]$Values = @()) {
    return (([string]$StudioZh.$Key -f $Values) + " / " + ([string]$StudioEn.$Key -f $Values))
}

$Host.UI.RawUI.WindowTitle = (Get-StudioMessage "bootstrap.title")

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ("  " + (Get-StudioMessage "bootstrap.title")) -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

function Test-WorkingPython([string]$ExePath) {
    if ([string]::IsNullOrWhiteSpace($ExePath)) { return $false }
    if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) { return $false }
    try {
        $out = & $ExePath -c "import sys; print('PY_OK' if sys.version_info >= (3, 9) else 'OLD')" 2>$null
        return ($LASTEXITCODE -eq 0 -and ($out -join "") -match "PY_OK")
    } catch {
        return $false
    }
}

function Find-SystemPython {
    # 1. 优先检查自带绿色版 python_embeded
    $localEmbed = Join-Path $RootDir "python_embeded\python.exe"
    if (Test-WorkingPython $localEmbed) { return $localEmbed }

    # 2. 检查 Windows 官方 Python 启动器 py.exe (即使安装时未勾选 Add to PATH 也能精准找到!)
    $pyLauncher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $pyResolved = (& $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($pyResolved) {
                $pyResolved = $pyResolved.Trim()
                if ((Split-Path -Leaf $pyResolved) -match '^python\d+(\.\d+)?t\.exe$') {
                    $normalPy = Join-Path (Split-Path -Parent $pyResolved) "python.exe"
                    if (Test-WorkingPython $normalPy) { return $normalPy }
                }
            }
            if (Test-WorkingPython $pyResolved) { return $pyResolved }
        } catch {}
    }

    # 3. 检查当前 PATH 中的 python / python3 (实测运行，兼容微软商店安装的真实 Python，同时自动跳过 0KB 假别名!)
    foreach ($cmdName in @("python.exe", "python3.exe")) {
        $cmds = Get-Command $cmdName -All -ErrorAction SilentlyContinue
        foreach ($c in $cmds) {
            if (Test-WorkingPython $c.Source) { return $c.Source }
        }
    }

    # 4. 扫描 Windows 注册表 PythonCore (覆盖 HKCU 与 HKLM)
    $regRoots = @(
        "HKCU:\Software\Python\PythonCore",
        "HKLM:\Software\Python\PythonCore",
        "HKLM:\Software\WOW6432Node\Python\PythonCore"
    )
    foreach ($rr in $regRoots) {
        if (Test-Path $rr) {
            $vers = Get-ChildItem -Path $rr -ErrorAction SilentlyContinue | Sort-Object Name -Descending
            foreach ($v in $vers) {
                $ip = Join-Path $v.PSPath "InstallPath"
                if (Test-Path $ip) {
                    $prop = Get-ItemProperty -Path $ip -ErrorAction SilentlyContinue
                    if ($prop.ExecutablePath -and (Test-WorkingPython $prop.ExecutablePath)) {
                        return $prop.ExecutablePath
                    }
                    if ($prop.'(default)') {
                        $cand = Join-Path $prop.'(default)' "python.exe"
                        if (Test-WorkingPython $cand) { return $cand }
                    }
                }
            }
        }
    }

    # 5. 扫描 C:\Users\* 所有账户目录 (彻底解决右键“以管理员身份运行”导致环境变量切换到 Administrator 找不到原账户 Python 的问题!)
    $cands = New-Object System.Collections.Generic.List[string]
    if (Test-Path "C:\Users") {
        foreach ($uDir in (Get-ChildItem "C:\Users" -Directory -ErrorAction SilentlyContinue)) {
            $u = $uDir.FullName
            foreach ($p in (Get-ChildItem "$u\AppData\Local\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) {
                $cands.Add($p.FullName)
            }
            $cands.Add("$u\anaconda3\python.exe")
            $cands.Add("$u\miniconda3\python.exe")
            $cands.Add("$u\scoop\apps\python\current\python.exe")
        }
    }

    # 6. 扫描全盘常见安装位置与 ComfyUI 便携包目录
    foreach ($p in (Get-ChildItem "C:\Program Files\Python3*\python.exe", "C:\Python3*\python.exe", "C:\ProgramData\anaconda3\python.exe", "C:\ProgramData\miniconda3\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) {
        $cands.Add($p.FullName)
    }
    $parentDir = Split-Path -Parent $RootDir
    if ($parentDir) {
        $cands.Add((Join-Path $parentDir "ComfyUI_windows_portable\python_embeded\python.exe"))
    }
    foreach ($drv in @("C", "D", "E", "F")) {
        if (Test-Path "${drv}:\AIGC\ComfyUI_windows_portable\python_embeded\python.exe") {
            $cands.Add("${drv}:\AIGC\ComfyUI_windows_portable\python_embeded\python.exe")
        }
    }

    foreach ($cand in $cands) {
        if (Test-WorkingPython $cand) { return $cand }
    }
    return ""
}

function Install-PortablePython {
    Write-Host ""
    Write-Host (Get-StudioMessage "bootstrap.python_missing") -ForegroundColor Yellow
    $PyDir = Join-Path $RootDir "python_embeded"
    New-Item -ItemType Directory -Force -Path $PyDir | Out-Null
    $PyZip = Join-Path $env:TEMP "tela_python312_embed.zip"

    $urls = @(
        "https://mirrors.huaweicloud.com/python/3.12.8/python-3.12.8-embed-amd64.zip",
        "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip"
    )
    $dlOk = $false
    foreach ($u in $urls) {
        try {
            Write-Host (Get-StudioMessage "bootstrap.download_source" @($u))
            Invoke-WebRequest -UseBasicParsing -Uri $u -OutFile $PyZip -TimeoutSec 60
            if ((Test-Path $PyZip) -and ((Get-Item $PyZip).Length -gt 5000000)) {
                $dlOk = $true
                break
            }
        } catch {
            Write-Host (Get-StudioMessage "bootstrap.fallback") -ForegroundColor DarkYellow
        }
    }
    if (-not $dlOk) {
        Write-Host (Get-StudioMessage "bootstrap.python_failed") -ForegroundColor Red
        exit 1
    }

    Expand-Archive -Path $PyZip -DestinationPath $PyDir -Force
    $PthFile = Join-Path $PyDir "python312._pth"
    "python312.zip`r`n.`r`n..`r`nLib\site-packages`r`nimport site`r`n" | Set-Content -Path $PthFile -Encoding ASCII

    $PyExe = Join-Path $PyDir "python.exe"
    $GetPip = Join-Path $env:TEMP "tela_get_pip.py"
    Write-Host (Get-StudioMessage "bootstrap.pip_setup") -ForegroundColor Yellow
    $pipDlOk = $false
    foreach ($gpUrl in @(
        "https://mirrors.aliyun.com/pypi/get-pip.py",
        "https://bootstrap.pypa.io/get-pip.py"
    )) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $gpUrl -OutFile $GetPip -TimeoutSec 60 -ErrorAction Stop
            if (Test-Path -LiteralPath $GetPip -PathType Leaf) {
                $pipDlOk = $true
                break
            }
        } catch {
            Write-Host (Get-StudioMessage "bootstrap.fallback") -ForegroundColor DarkYellow
        }
    }
    if (-not $pipDlOk) {
        Write-Host (Get-StudioMessage "bootstrap.python_failed") -ForegroundColor Red
        exit 1
    }
    & $PyExe $GetPip -i https://pypi.tuna.tsinghua.edu.cn/simple --no-warn-script-location | Out-Host
    if ($LASTEXITCODE -ne 0) {
        & $PyExe $GetPip --no-warn-script-location | Out-Host
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host (Get-StudioMessage "bootstrap.dependencies_failed") -ForegroundColor Red
        exit 1
    }
    return $PyExe
}

$PyExe = Find-SystemPython
if ([string]::IsNullOrWhiteSpace($PyExe)) {
    $PyExe = Install-PortablePython
}

Write-Host (Get-StudioMessage "bootstrap.python_ready" @($PyExe)) -ForegroundColor Green

# 检查 pip 是否存在（兼容极少数未装 pip 的精简 Python）
& $PyExe -c "import fastapi, uvicorn, multipart, requests, PIL" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $PyExe -m pip --version >$null 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host (Get-StudioMessage "bootstrap.pip_missing") -ForegroundColor Yellow
        & $PyExe -m ensurepip --upgrade 2>$null
        if ($LASTEXITCODE -ne 0) {
            $GetPip = Join-Path $env:TEMP "tela_get_pip.py"
            try {
                Invoke-WebRequest -UseBasicParsing -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $GetPip -TimeoutSec 60 -ErrorAction Stop
                & $PyExe $GetPip -i https://pypi.tuna.tsinghua.edu.cn/simple | Out-Host
                if ($LASTEXITCODE -ne 0) {
                    & $PyExe $GetPip | Out-Host
                }
            } catch {}
        }
    }

    Write-Host (Get-StudioMessage "bootstrap.dependencies") -ForegroundColor Cyan
    & $PyExe -m pip install -U fastapi uvicorn python-multipart requests "pillow>=10.0.0" -i https://pypi.tuna.tsinghua.edu.cn/simple --no-warn-script-location
    if ($LASTEXITCODE -ne 0) {
        Write-Host (Get-StudioMessage "bootstrap.pypi") -ForegroundColor Yellow
        & $PyExe -m pip install -U fastapi uvicorn python-multipart requests "pillow>=10.0.0" --no-warn-script-location
        if ($LASTEXITCODE -ne 0) {
            Write-Host (Get-StudioMessage "bootstrap.dependencies_failed") -ForegroundColor Red
            exit 1
        }
    }
}

Write-Host (Get-StudioMessage "bootstrap.opening") -ForegroundColor Green
$env:PYTHONPATH = $RootDir
$env:TELA_ROOT_DIR = $RootDir
$Launcher = Join-Path $RootDir "run_tela.py"
if (Test-Path -LiteralPath $Launcher -PathType Leaf) {
    & $PyExe $Launcher
} else {
    & $PyExe -c "import os, runpy, sys; r = os.environ['TELA_ROOT_DIR']; sys.path.insert(0, r); os.chdir(r); runpy.run_module('studio.app', run_name='__main__', alter_sys=True)"
}
if ($LASTEXITCODE -ne 0) {
    Write-Host (Get-StudioMessage "bootstrap.failed") -ForegroundColor Red
    exit 1
}
