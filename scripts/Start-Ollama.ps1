param([string]$OllamaDirectory = 'D:\Codex\runtimes\ollama\v0.40.16-cpu',
      [string]$ModelDirectory = 'D:\Codex\runtimes\ollama\models')
$ErrorActionPreference = 'Stop'
try {
    Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/version' -TimeoutSec 2 | Out-Null
    Write-Host 'Ollama is already available on the configured local address.'
    exit 0
} catch { }
$executable = Join-Path $OllamaDirectory 'ollama.exe'
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw 'Configured Ollama runtime is unavailable. Set -OllamaDirectory to the installed folder.'
}
$env:OLLAMA_MODELS = $ModelDirectory
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
$env:OLLAMA_CONTEXT_LENGTH = '8192'
$env:OLLAMA_NO_CLOUD = 'true'
Start-Process -FilePath $executable -ArgumentList 'serve' -WindowStyle Hidden
Write-Host 'Started the local Ollama server. Models remain in the configured D: directory.'
