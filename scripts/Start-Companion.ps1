$ErrorActionPreference = "Stop"
$dtpRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $dtpRoot
if (-not $env:DTP_REMOTE_ORIGIN -or -not $env:DTP_REMOTE_ORIGIN.StartsWith("https://")) {
    throw "Set DTP_REMOTE_ORIGIN to your private HTTPS hostname first. See docs/DEPLOYMENT.md."
}
& "$dtpRoot/.venv/Scripts/python.exe" -m desitraderpro --companion --port 8766

