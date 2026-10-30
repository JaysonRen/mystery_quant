param(
    [Parameter(Mandatory = $true)][string]$ResearchId,
    [ValidateSet('compare', 'evaluate')][string]$Stage = 'compare',
    [switch]$Review,
    [switch]$Resume
)
$ErrorActionPreference = 'Stop'
if ($ResearchId -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$') { throw 'Invalid research id.' }
if ($Review -and $Resume) { throw 'Review uses a fresh review id and does not support resume.' }
$project = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $project
try {
    $operation = $(if ($Review) { 'review' } else { 'study' })
    $arguments = @('run', '--no-sync', 'mystery-quant', 'research', 'capital-growth', $operation,
        '--research-id', $ResearchId, '--stage', $Stage)
    if ($Resume) { $arguments += '--resume' }
    & uv @arguments
    $resultCode = $LASTEXITCODE
    if ($resultCode -eq 75) { Write-Host 'Paused. Resolve pressure, then resume this study.' }
    if ($resultCode -eq 130) { Write-Host 'Interrupted. Completed day/month boundaries are preserved.' }
} finally { Pop-Location }
exit $resultCode
