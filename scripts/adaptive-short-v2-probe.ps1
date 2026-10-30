param(
    [string]$ResearchId = 'adaptive-short-v2-dynamic-20261022',
    [switch]$PreflightOnly,
    [switch]$Resume
)
$ErrorActionPreference = 'Stop'
if ($ResearchId -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$') { throw 'Invalid research id.' }
$project = Split-Path -Parent $PSScriptRoot
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
Push-Location $project
try {
    $arguments = @('run','--no-sync','mystery-quant','research','adaptive-short','probe','--research-id',$ResearchId)
    if ($PreflightOnly) { $arguments += '--preflight-only' }
    if ($Resume) { $arguments += '--resume' }
    Write-Host ('Output: outputs/adaptive_short_v2/' + $ResearchId)
    & uv @arguments
    $code = $LASTEXITCODE
    if ($code -eq 75) { Write-Host 'Paused. Resolve current resource pressure, then run with -Resume.' }
    if ($code -eq 130) { Write-Host 'Interrupted. Run with -Resume to continue completed month blocks.' }
} finally { Pop-Location }
exit $code
