$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$env:GEMINI_BRIDGE_STATE_DIR = Join-Path $env:LOCALAPPDATA "GeminiBridgePlusState"
$env:PYTHONPATH = Join-Path $repoRoot "backend"

$installDir = if ($env:GEMINI_BRIDGE_INSTALL_DIR) { $env:GEMINI_BRIDGE_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA "GeminiBridge\install" }
$venvScripts = Join-Path $installDir "venv\Scripts"
$pythonw = Join-Path $venvScripts "pythonw.exe"
$python = Join-Path $venvScripts "python.exe"

if (Test-Path $pythonw) {
    Start-Process -FilePath $pythonw -ArgumentList "-m", "gemini_bridge.cli", "app" -WorkingDirectory $repoRoot
} elseif (Test-Path $python) {
    Start-Process -FilePath $python -ArgumentList "-m", "gemini_bridge.cli", "app" -WorkingDirectory $repoRoot -WindowStyle Hidden
} else {
    throw "未找到 GeminiBridge 的虚拟环境 Python：$venvScripts"
}
