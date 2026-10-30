param([switch]$SkipPytest, [string]$ResumeFrom = '')
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$utf8 = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

function Save-Json($path, $value) {
    $temporary = $path + '.tmp'
    [System.IO.File]::WriteAllText($temporary, ($value | ConvertTo-Json -Depth 20), $utf8)
    Move-Item -LiteralPath $temporary -Destination $path -Force
}

function Source-Snapshot {
    $snapshot = [ordered]@{}
    $paths = @()
    foreach ($folder in @('src', 'tests', 'scripts', 'config')) {
        $paths += @(Get-ChildItem -LiteralPath (Join-Path $project $folder) -Recurse -File |
            Where-Object { $_.Extension -in @('.py', '.ps1', '.yaml') })
    }
    $paths += @(Get-Item -LiteralPath (Join-Path $project 'pyproject.toml'), (Join-Path $project 'uv.lock'))
    foreach ($path in ($paths | Sort-Object FullName)) {
        $relative = $path.FullName.Substring($project.Length + 1).Replace('\', '/')
        $snapshot[$relative] = (Get-FileHash -LiteralPath $path.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    return $snapshot
}

Push-Location $project
try {
    $base = Join-Path $project 'outputs/verification/adaptive-short-v2'
    $before = Source-Snapshot
    $results = @()
    if ($ResumeFrom) {
        $report = (Resolve-Path -LiteralPath $ResumeFrom).Path
        if (-not $report.StartsWith($base + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw 'Resume report must be inside outputs/verification/adaptive-short-v2.'
        }
        $previous = Get-Content -LiteralPath (Join-Path $report 'summary.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $expected = Get-Content -LiteralPath (Join-Path $report 'source.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        if (($before | ConvertTo-Json -Depth 8 -Compress) -cne ($expected | ConvertTo-Json -Depth 8 -Compress)) {
            throw 'Checked source changed; run a fresh check batch.'
        }
        $results = @($previous.results)
        if ($results.Count -ne 3 -or -not $previous.source_unchanged -or
            @($results | Where-Object { $_.exit_code -ne 0 }).Count -ne 0 -or
            (($results.name -join ',') -ne 'ruff,format,mypy')) {
            throw 'Resume requires exactly three successful initial checks.'
        }
        foreach ($step in $results) {
            $actual = (Get-FileHash -LiteralPath (Join-Path $report ($step.name + '.log')) -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actual -cne $step.log_sha256) { throw 'Prior check log changed.' }
        }
    } else {
        $report = Join-Path $base ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
        New-Item -ItemType Directory -Path $report -Force | Out-Null
        Save-Json (Join-Path $report 'source.json') $before
    }
    $commands = @(
        @{name='ruff'; args=@('run','--no-sync','ruff','check','.')},
        @{name='format'; args=@('run','--no-sync','ruff','format','--check','.')},
        @{name='mypy'; args=@('run','--no-sync','mypy','src')},
        @{name='pytest'; args=@('run','--no-sync','pytest')}
    )
    $start = $results.Count
    $end = $(if ($SkipPytest) { 3 } else { 4 })
    for ($index = $start; $index -lt $end; $index++) {
        $command = $commands[$index]
        $arguments = $command.args
        $log = Join-Path $report ($command.name + '.log')
        $writer = [System.IO.StreamWriter]::new($log, $false, $utf8)
        $writer.AutoFlush = $true
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        $priorPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & uv @arguments 2>&1 | ForEach-Object { $writer.WriteLine($_.ToString()); Write-Host $_ }
            $exitCode = $LASTEXITCODE
        } finally {
            $writer.Dispose()
            $ErrorActionPreference = $priorPreference
        }
        if ($null -eq $exitCode) { $exitCode = 1 }
        $results += [ordered]@{
            name=$command.name; exit_code=$exitCode; elapsed_seconds=$watch.Elapsed.TotalSeconds
            log_sha256=(Get-FileHash -LiteralPath $log -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        Save-Json (Join-Path $report 'steps.json') $results
        if ($exitCode -ne 0) { break }
    }
    $same = (($before | ConvertTo-Json -Depth 8 -Compress) -ceq ((Source-Snapshot) | ConvertTo-Json -Depth 8 -Compress))
    $passed = @($results | Where-Object { $_.exit_code -ne 0 }).Count -eq 0
    $summary = [ordered]@{
        all_passed=($results.Count -eq 4 -and $passed -and $same)
        source_unchanged=$same; results=$results; report_dir=$report
        pending_pytest=($results.Count -eq 3 -and $passed -and $same)
        real_data_run=$false; research_passed=$false
    }
    Save-Json (Join-Path $report 'summary.json') $summary
    Write-Host ('Engineering report: ' + $report)
    if (-not $passed -or -not $same) { exit 1 }
} finally { Pop-Location }
exit 0
