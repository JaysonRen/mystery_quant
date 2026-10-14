param([switch]$Resume)
$ErrorActionPreference = 'Stop'
$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
Set-Location -LiteralPath $repoRoot
$researchId = 'adaptive-short-20261013-v1-r2'
$run = Join-Path $repoRoot ('outputs/adaptive_short_v1/' + $researchId)
$checksPath = Join-Path $repoRoot 'outputs/verification/adaptive-short-v1-20261013/engineering-checks-passed.json'
if (-not (Test-Path -LiteralPath $checksPath -PathType Leaf)) {
    throw 'Complete the four engineering checks first.'
}
$checks = Get-Content -LiteralPath $checksPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $checks.all_passed -or $checks.results.Count -ne 4) { throw 'Engineering acceptance is incomplete.' }
foreach ($file in $checks.source) {
    $path = Join-Path $repoRoot $file.path
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Accepted source identity changed.' }
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $file.sha256) {
        throw 'Accepted source identity changed.'
    }
}
$preflightPath = Join-Path $run 'preflight/decision.json'
if (-not (Test-Path -LiteralPath $preflightPath -PathType Leaf)) {
    throw 'The short real-data preflight must be run and reviewed before this job.'
}
$preflight = Get-Content -LiteralPath $preflightPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $preflight.can_start_probe) {
    Write-Host ('Probe not started; preflight conclusion: ' + $preflight.research_conclusion)
    exit 0
}
$request = Join-Path $run 'handoff/frozen-request.json'
if (-not (Test-Path -LiteralPath $request -PathType Leaf)) { throw 'Frozen handoff request is missing.' }
$attempt = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ')
$arguments = @('run', '--no-sync', 'mystery-quant', 'research', 'adaptive-short', 'probe',
    '--research-id', $researchId, '--log-file', ('outputs/adaptive_short_v1/' + $researchId + '/logs/probe-' + $attempt + '.log'))
if ($Resume) { $arguments += '--resume' }
$watch = [System.Diagnostics.Stopwatch]::StartNew()
$ErrorActionPreference = 'Continue'
& uv @arguments
$exitCode = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
$watch.Stop()
if ($null -eq $exitCode) { $exitCode = 1 }
$result = [ordered]@{ research_id = $researchId; exit_code = $exitCode;
    elapsed_seconds = $watch.Elapsed.TotalSeconds; resumed = $Resume.IsPresent;
    frozen_request_sha256 = (Get-FileHash -LiteralPath $request -Algorithm SHA256).Hash.ToLowerInvariant() }
$utf8 = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $run ('handoff/job-' + $attempt + '.json')),
    ($result | ConvertTo-Json -Depth 8), $utf8)
exit $exitCode
