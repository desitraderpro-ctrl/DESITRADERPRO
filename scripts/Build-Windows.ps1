$ErrorActionPreference = "Stop"
$dtpRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $dtpRoot
& "$dtpRoot/.venv/Scripts/python.exe" -m PyInstaller --noconfirm --distpath portable --workpath build DESITRADERPRO-EA.spec
if ($LASTEXITCODE -ne 0) { throw "Build failed." }
Write-Host "Portable Windows build created. Sign it and validate on a clean Windows host before release."

