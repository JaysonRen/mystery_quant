param()
$ErrorActionPreference = 'Stop'
$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
Set-Location -LiteralPath $repoRoot
$attempt = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ')
$base = Join-Path $repoRoot 'outputs/verification/adaptive-short-equity-20261014'
$reportDir = Join-Path $base $attempt
New-Item -ItemType Directory -Path $reportDir | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
function Save-Json($Path, $Value) {
    [System.IO.File]::WriteAllText($Path, ($Value | ConvertTo-Json -Depth 20), $utf8)
}
function Source-Snapshot {
    $files = @()
    foreach ($folder in @('src', 'tests', 'scripts')) {
        $files += Get-ChildItem -LiteralPath (Join-Path $repoRoot $folder) -Recurse -File |
            Where-Object { $_.Extension -in @('.py', '.ps1') }
    }
    foreach ($name in @('pyproject.toml', 'uv.lock', 'config/settings.yaml',
        'docs/research/adaptive-short/v1/adaptive-short-v1-development.md',
        'docs/research/adaptive-short/v1/adaptive-short-v1-audit.md',
        'docs/research/adaptive-short/v1/equity-input-development-20261014.md',
        'docs/research/adaptive-short/v1/equity-input-audit-20261014.md')) {
        $files += Get-Item -LiteralPath (Join-Path $repoRoot $name)
    }
    return @($files | Sort-Object FullName | ForEach-Object {
        [ordered]@{ path = $_.FullName.Substring($repoRoot.Length + 1).Replace('\', '/');
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant();
            bytes = $_.Length }
    })
}
$before = Source-Snapshot
Save-Json (Join-Path $reportDir 'source-before.json') $before
$results = @()
$commands = @(
    @{ name = 'ruff-check'; args = @('run', '--no-sync', 'ruff', 'check', '.') },
    @{ name = 'ruff-format'; args = @('run', '--no-sync', 'ruff', 'format', '--check', '.') },
    @{ name = 'mypy'; args = @('run', '--no-sync', 'mypy', 'src') },
    @{ name = 'pytest'; args = @('run', '--no-sync', 'pytest') }
)
$allPassed = $false
try {
    foreach ($command in $commands) {
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        $arguments = $command.args
        $log = Join-Path $reportDir ($command.name + '.log')
        # Native stderr is diagnostic output; the native exit code decides success.
        $priorPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $writer = [System.IO.StreamWriter]::new($log, $false, $utf8)
        $writer.AutoFlush = $true
        try {
            & uv @arguments 2>&1 | ForEach-Object {
                $line = $_.ToString()
                $writer.WriteLine($line)
                Write-Host $line
            }
        } finally { $writer.Dispose() }
        $exitCode = $LASTEXITCODE
        $ErrorActionPreference = $priorPreference
        $watch.Stop()
        if ($null -eq $exitCode) { $exitCode = 1 }
        $results += [ordered]@{ name = $command.name; command = ('uv ' + ($arguments -join ' '));
            exit_code = $exitCode; elapsed_seconds = $watch.Elapsed.TotalSeconds;
            log_sha256 = (Get-FileHash -LiteralPath $log -Algorithm SHA256).Hash.ToLowerInvariant();
            log_bytes = (Get-Item -LiteralPath $log).Length }
        Save-Json (Join-Path $reportDir 'steps.json') $results
        if ($exitCode -ne 0) { break }
    }
    $allPassed = ($results.Count -eq 4 -and @($results | Where-Object { $_.exit_code -ne 0 }).Count -eq 0)
} finally {
    $after = Source-Snapshot
    Save-Json (Join-Path $reportDir 'source-after.json') $after
    $same = (($before | ConvertTo-Json -Depth 8 -Compress) -ceq ($after | ConvertTo-Json -Depth 8 -Compress))
    $summary = [ordered]@{ stage = 'engineering_checks'; research_id = 'adaptive-short-20261014-v1-e1';
        evidence_id = 'adaptive-short-equity-20261014-v1';
        all_passed = ($allPassed -and $same); source_unchanged = $same;
        results = $results; report_dir = $reportDir; source = $after;
        research_passed = $false; real_data_run = $false }
    Save-Json (Join-Path $reportDir 'summary.json') $summary
    if ($summary.all_passed) {
        Save-Json (Join-Path $base 'engineering-checks-passed.json') $summary
    }
    Write-Host ('Engineering report: ' + $reportDir)
}
if (-not $summary.all_passed) { exit 1 }
exit 0
