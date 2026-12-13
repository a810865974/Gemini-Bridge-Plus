[CmdletBinding()]
param(
    [switch]$SkipPull,
    [switch]$NoRestart
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$repoRoot = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $env:LOCALAPPDATA 'GeminiBridgePlusState'
$installDir = if ($env:GEMINI_BRIDGE_INSTALL_DIR) { $env:GEMINI_BRIDGE_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'GeminiBridge\install' }
$venvScripts = Join-Path $installDir 'venv\Scripts'
$pythonExe = Join-Path $venvScripts 'python.exe'
$pythonwExe = Join-Path $venvScripts 'pythonw.exe'
$launcherScript = Join-Path $PSScriptRoot 'launch_plus.pyw'

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "==> $Msg" -ForegroundColor Cyan
}

function Refresh-SessionPath {
    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $parts = [System.Collections.Generic.List[string]]::new()
    foreach ($raw in @($env:Path, $machinePath, $userPath)) {
        if (-not $raw) { continue }
        foreach ($entry in ($raw -split ';')) {
            $trimmed = $entry.Trim().Trim('"')
            if ($trimmed -and $seen.Add($trimmed)) {
                $parts.Add($trimmed)
            }
        }
    }
    $env:Path = ($parts -join ';')
}

function Get-LocalPilotProcesses {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -and (
            $_.CommandLine -match 'launch_plus\.pyw' -or
            $_.CommandLine -match 'gemini_bridge\.cli\s+app'
        )
    }
}

Write-Host "==================================================" -ForegroundColor DarkCyan
Write-Host "   LocalPilot (Gemini-Bridge-Plus) 一键更新程序" -ForegroundColor White
Write-Host "==================================================" -ForegroundColor DarkCyan
Write-Host "仓库目录: $repoRoot"

# 1. 刷新最新系统/用户 PATH（确保新装的 winget CLI 立刻被新进程继承）
Write-Step "1/5 刷新系统与用户 PATH 环境变量"
Refresh-SessionPath
$cliStatus = @()
foreach ($tool in @('rg', 'pwsh', 'fd', 'jq', 'gh')) {
    $found = Get-Command $tool -ErrorAction SilentlyContinue
    if ($found) { $cliStatus += "${tool}:OK" } else { $cliStatus += "${tool}:缺失" }
}
Write-Host ("常用 CLI 检测: " + ($cliStatus -join ' | ')) -ForegroundColor Gray

# 2. 检查并拉取最新代码
Write-Step "2/5 检查并同步 Git 最新代码"
Push-Location $repoRoot
try {
    $branch = (& git rev-parse --abbrev-ref HEAD).Trim()
    $beforeHead = (& git rev-parse --short HEAD).Trim()
    $dirtyLines = @(& git status --porcelain)

    if (-not $SkipPull) {
        & git fetch origin --prune
        if ($LASTEXITCODE -ne 0) {
            throw "git fetch origin 失败（退出码 $LASTEXITCODE）"
        }
        if ($dirtyLines.Count -gt 0) {
            Write-Host "检测到本地有未提交修改（$($dirtyLines.Count) 项），跳过 git pull 以保护本地改动。" -ForegroundColor Yellow
        } else {
            & git pull --ff-only origin $branch
            if ($LASTEXITCODE -ne 0) {
                throw "git pull --ff-only origin $branch 失败（退出码 $LASTEXITCODE）"
            }
        }
    } else {
        Write-Host "已指定 -SkipPull，跳过远端拉取。" -ForegroundColor Yellow
    }

    $afterHead = (& git rev-parse --short HEAD).Trim()
    $afterFull = (& git rev-parse HEAD).Trim()
    $remoteFull = (& git rev-parse "origin/$branch" 2>$null)
    if ($remoteFull) { $remoteFull = $remoteFull.Trim() }
    $commitSubject = (& git log -1 --pretty=%s).Trim()
    $commitDate = (& git log -1 --pretty=%ci).Trim()

    if ($beforeHead -eq $afterHead) {
        Write-Host "代码版本未变化: $afterHead ($commitSubject)" -ForegroundColor Green
    } else {
        Write-Host "代码已更新: $beforeHead -> $afterHead ($commitSubject)" -ForegroundColor Green
    }
} finally {
    Pop-Location
}

# 3. 停止正在运行的 LocalPilot 桌面进程（避免文件占用与旧 PATH 残留）
Write-Step "3/5 停止正在运行的 LocalPilot 进程"
$runningProcs = @(Get-LocalPilotProcesses)
if ($runningProcs.Count -gt 0) {
    foreach ($p in $runningProcs) {
        Write-Host "正在停止进程 PID=$($p.ProcessId) ($($p.Name))..." -ForegroundColor Yellow
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    $deadline = (Get-Date).AddSeconds(6)
    while ((Get-Date) -lt $deadline) {
        if (@(Get-LocalPilotProcesses).Count -eq 0) { break }
        Start-Sleep -Milliseconds 300
    }
    Write-Host "旧进程已清理完成。" -ForegroundColor Green
} else {
    Write-Host "未检测到运行中的 LocalPilot 进程。" -ForegroundColor Gray
}

# 4. 自动安装/同步依赖与桌面前端资源
Write-Step "4/5 安装并同步依赖与桌面资源"
$installScript = Join-Path $PSScriptRoot 'install.ps1'
if (-not (Test-Path $installScript)) {
    throw "未找到安装脚本: $installScript"
}
& $installScript -Desktop
if ($LASTEXITCODE -ne 0) {
    throw "install.ps1 -Desktop 执行失败（退出码 $LASTEXITCODE）"
}

if (-not (Test-Path $pythonExe)) {
    throw "安装完成后仍未找到虚拟环境 Python: $pythonExe"
}

$env:PYTHONPATH = Join-Path $repoRoot 'backend'
$pkgCheck = & $pythonExe -c "import importlib.metadata, gemini_bridge, pathlib; from gemini_bridge.gembridge_ext import config, hub_diagnostics; ver=importlib.metadata.version('gemini-bridge'); has_flash='flashLogDistill' in config.DEFAULT_TOKEN_POLICY; has_refresh=hasattr(hub_diagnostics, 'refresh_process_path'); print(f'{ver}|{pathlib.Path(gemini_bridge.__file__).parent}|{has_flash}|{has_refresh}')"
if ($LASTEXITCODE -ne 0) {
    throw "安装后模块自检失败"
}
$partsCheck = $pkgCheck.Trim() -split '\|'
$pkgVersion = $partsCheck[0]
$pkgPath = $partsCheck[1]
$hasFlashFlag = $partsCheck[2]
$hasRefreshFlag = $partsCheck[3]
Write-Host "包版本: gemini-bridge $pkgVersion | 模块路径: $pkgPath" -ForegroundColor Green

# 5. 重启并验证服务在线与最新版确认
Write-Step "5/5 重启 LocalPilot 并确认运行状态"
$newPid = $null
$runtimeOrigin = ""
$runtimeReady = $false

if (-not $NoRestart) {
    $runtimeFile = Join-Path $stateDir 'runtime.json'
    $launchStart = Get-Date
    $env:GEMINI_BRIDGE_STATE_DIR = $stateDir
    $env:PYTHONPATH = Join-Path $repoRoot 'backend'

    if ((Test-Path $pythonwExe) -and (Test-Path $launcherScript)) {
        $proc = Start-Process -FilePath $pythonwExe -ArgumentList "`"$launcherScript`"" -WorkingDirectory $repoRoot -PassThru
    } else {
        $proc = Start-Process -FilePath $pythonExe -ArgumentList '-m', 'gemini_bridge.cli', 'app' -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru
    }
    $newPid = $proc.Id
    Write-Host "已拉起新进程 PID=$newPid，正在等待服务就绪..." -ForegroundColor Gray

    $waitDeadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $waitDeadline) {
        Start-Sleep -Milliseconds 500
        $alive = Get-Process -Id $newPid -ErrorAction SilentlyContinue
        if (-not $alive) {
            break
        }
        if (Test-Path $runtimeFile) {
            $fi = Get-Item $runtimeFile -ErrorAction SilentlyContinue
            if ($fi -and $fi.LastWriteTime -ge $launchStart.AddSeconds(-1)) {
                try {
                    $rt = Get-Content $runtimeFile -Raw -Encoding UTF8 | ConvertFrom-Json
                    if ($rt.origin) {
                        $runtimeOrigin = [string]$rt.origin
                        $runtimeReady = $true
                        break
                    }
                } catch {}
            }
        }
    }
}

$isUpToDate = ($remoteFull -and ($afterFull -eq $remoteFull))
Write-Host ""
Write-Host "==================================================" -ForegroundColor DarkGreen
if ($isUpToDate -and $dirtyLines.Count -eq 0) {
    Write-Host "  [确认] 当前已是最新版 (与 origin/$branch 完全一致)" -ForegroundColor Green
} elseif ($dirtyLines.Count -gt 0) {
    Write-Host "  [提示] 已按当前本地代码完成安装与重启（含本地未提交改动）" -ForegroundColor Yellow
} else {
    Write-Host "  [提示] 本地版本 $afterHead（与 origin/$branch 存在差异，请检查 Git 分支状态）" -ForegroundColor Yellow
}
Write-Host "--------------------------------------------------" -ForegroundColor DarkGreen
Write-Host "  Git 版本  : $afterHead ($branch) · $commitDate"
Write-Host "  最新提交  : $commitSubject"
Write-Host "  安装状态  : gemini-bridge $pkgVersion (flashLogDistill=$hasFlashFlag, pathRefresh=$hasRefreshFlag)"
if (-not $NoRestart) {
    $aliveNow = Get-Process -Id $newPid -ErrorAction SilentlyContinue
    if ($aliveNow -and $runtimeReady) {
        Write-Host "  运行状态  : 已重启并在线 (PID=$newPid · $runtimeOrigin)" -ForegroundColor Green
    } elseif ($aliveNow) {
        Write-Host "  运行状态  : 进程已启动 (PID=$newPid)，服务/隧道正在初始化中" -ForegroundColor Yellow
    } else {
        Write-Host "  运行状态  : 启动异常，进程已退出，请查看 $stateDir\desktop.log" -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "  运行状态  : 已跳过重启 (-NoRestart)" -ForegroundColor Yellow
}
Write-Host "==================================================" -ForegroundColor DarkGreen
exit 0
