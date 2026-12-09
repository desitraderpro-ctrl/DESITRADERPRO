param([string]$Python = "py")
$ErrorActionPreference = "Stop"
$dtpRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $dtpRoot
if ($Python -eq "py") { & py -3.12 -m venv .venv } else { & $Python -m venv .venv }
if ($LASTEXITCODE -ne 0) { throw "Python 3.12 is required. Install it, then rerun this script." }
& "$dtpRoot/.venv/Scripts/python.exe" -m pip install -r "$dtpRoot/requirements-windows.lock"
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
Write-Host "DESITRADERPRO EA installed. Run Start-DESITRADERPRO.cmd in the product folder."

