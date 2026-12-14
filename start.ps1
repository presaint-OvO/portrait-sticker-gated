param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$qa = Join-Path (Split-Path $PSScriptRoot -Parent) 'portrait-sticker-qa'
$hostConfig = Get-Content -LiteralPath (Join-Path $qa '.work\host.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$python = Join-Path $hostConfig.runtime '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Missing QA Python runtime' }
$env:PYTHONUTF8 = '1'
if (-not (Get-Command codex.exe -ErrorAction SilentlyContinue)) {
    $pkg = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
    if ($pkg) { $env:Path = (Join-Path $pkg.InstallLocation 'app\resources') + ';' + $env:Path }
}
if (-not (Get-Command codex.exe -ErrorAction SilentlyContinue)) { throw 'Missing Codex CLI' }
$null = New-Item -ItemType Directory -Force -Path '.local'
$base = 'http://127.0.0.1:8791'
function Get-ReviewDeskStatus {
    try { return Invoke-RestMethod "$base/api/summary" -TimeoutSec 3 } catch { return $null }
}
$status = Get-ReviewDeskStatus
if (-not $status) {
    Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -ArgumentList 'desk.py' -WindowStyle Hidden -RedirectStandardError '.local\desk-errors.log'
    for ($attempt=0; $attempt -lt 15; $attempt++) {
        Start-Sleep -Milliseconds 500
        $status = Get-ReviewDeskStatus
        if ($status) { break }
    }
}
if (-not $status.labels.neutral) { throw 'Review desk unavailable. Check port 8791 and .local/desk-errors.log' }
if (-not $status.online) {
    Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -ArgumentList 'worker.py' -WindowStyle Hidden -RedirectStandardError '.local\worker-errors.log'
    for ($attempt=0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Seconds 1
        $status = Get-ReviewDeskStatus
        if ($status.online) { break }
    }
}
if (-not $status.online) { throw 'Worker offline. Check .local/worker-errors.log' }
if (-not $NoBrowser) { Start-Process -FilePath "$base/" -WindowStyle Hidden }
Write-Output "Review desk $base/   Pending $($status.pending.Count)   Paused $($status.paused)"
