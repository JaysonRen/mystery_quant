param(
    [switch]$Watchdog,
    [string]$RunDirectory = ''
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$utf8 = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

function Save-State([string]$Path, $Value) {
    $temporary = $Path + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    [System.IO.File]::WriteAllText($temporary, ($Value | ConvertTo-Json -Depth 12), $utf8)
    Move-Item -LiteralPath $temporary -Destination $Path -Force
}

function Argument-String([string[]]$Values) {
    # Start-Process 在 Windows 使用原生命令行；为含空格的仓库路径保留参数边界。
    return (($Values | ForEach-Object {
        '"' + ([regex]::Replace($_, '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
    }) -join ' ')
}

function Start-Owned([string[]]$Arguments, [string]$Phase, [bool]$Heavy = $true) {
    $stdout = Join-Path $RunDirectory ($Phase + '.stdout.log')
    $stderr = Join-Path $RunDirectory ($Phase + '.stderr.log')
    $process = Start-Process -FilePath $script:uvPath -ArgumentList (Argument-String $Arguments) `
        -WorkingDirectory $project -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    Save-State (Join-Path $RunDirectory 'child.json') @{
        pid=$process.Id; started_utc=$process.StartTime.ToUniversalTime().ToString('o')
        phase=$Phase; heavy=$Heavy; run_directory=$RunDirectory
    }
    while (-not $process.HasExited) { Start-Sleep -Seconds 1; $process.Refresh() }
    $process.WaitForExit()
    $code = $process.ExitCode
    Save-State (Join-Path $RunDirectory ($Phase + '.result.json')) @{exit_code=$code; phase=$Phase}
    return $code
}

function Stop-OwnedHeavy {
    $path = Join-Path $RunDirectory 'child.json'
    if (-not (Test-Path -LiteralPath $path)) { return }
    $child = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $child.heavy -or $child.run_directory -cne $RunDirectory) { return }
    $process = Get-Process -Id $child.pid -ErrorAction SilentlyContinue
    if ($null -ne $process -and
        $process.StartTime.ToUniversalTime().ToString('o') -ceq $child.started_utc) {
        # 精确核对本 run 登记的 PID 与启动时间；不会枚举并终止其他 Python 进程。
        & taskkill /PID $process.Id /T /F | Out-Null
    }
}

Push-Location $project
try {
    $script:uvPath = (Get-Command uv -CommandType Application).Source
    if ($Watchdog) {
        $RunDirectory = (Resolve-Path -LiteralPath $RunDirectory).Path
        $plan = Get-Content -LiteralPath (Join-Path $RunDirectory 'plan.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $stop = [datetimeoffset]::Parse($plan.schedule.heavy_stop)
        $terminate = [datetimeoffset]::Parse($plan.schedule.terminate_by)
        $publish = [datetimeoffset]::Parse($plan.schedule.publish_by)
        while (-not (Test-Path -LiteralPath (Join-Path $RunDirectory 'published.json'))) {
            $plan = Get-Content -LiteralPath (Join-Path $RunDirectory 'plan.json') -Raw -Encoding UTF8 | ConvertFrom-Json
            $now = [datetimeoffset]::Now
            if ($now -ge $stop) {
                [System.IO.File]::WriteAllText((Join-Path $RunDirectory 'pause.request'), 'pause', $utf8)
            }
            if ($now -ge $terminate) { Stop-OwnedHeavy }
            if ($now -ge $publish -or (Test-Path -LiteralPath (Join-Path $RunDirectory 'worker-failed.json'))) {
                $reason = $(if ($now -ge $publish) { 'missed_deadline' } else { 'nightly_worker_failed' })
                & $script:uvPath run --no-sync mystery-quant capital-growth failure-page `
                    --as-of $plan.as_of --deadline $plan.schedule.publish_by --reason $reason
                Save-State (Join-Path $RunDirectory 'watchdog-result.json') @{exit_code=$LASTEXITCODE; reason=$reason}
                exit $(if ($LASTEXITCODE -eq 0) { 1 } else { $LASTEXITCODE })
            }
            Start-Sleep -Seconds 2
        }
        exit 0
    }

    # 首个子命令只导出非敏感配置，不初始化、重建或同步活动库。
    $configuredOutput = & $script:uvPath run --no-sync python -c "from mystery_quant.config import get_settings,resolve_project_path; print(resolve_project_path(get_settings().capital_growth.output_root))"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $bootstrap = Join-Path $configuredOutput ('runtime/bootstrap-' + [guid]::NewGuid().ToString('N') + '.json')
    & $script:uvPath run --no-sync mystery-quant capital-growth nightly-info --bootstrap --result-file $bootstrap
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $plan = Get-Content -LiteralPath $bootstrap -Raw -Encoding UTF8 | ConvertFrom-Json
    $RunDirectory = Join-Path $plan.output_root ('runtime/night-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $RunDirectory | Out-Null
    Save-State (Join-Path $RunDirectory 'plan.json') $plan
    $watcher = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -WindowStyle Hidden -PassThru `
        -WorkingDirectory $project -ArgumentList (Argument-String @('-NoProfile', '-ExecutionPolicy', 'Bypass',
        '-File', $PSCommandPath, '-Watchdog', '-RunDirectory', $RunDirectory))
    Save-State (Join-Path $RunDirectory 'watchdog.json') @{pid=$watcher.Id}
    $env:MQ_GROWTH_PAUSE_FILE = Join-Path $RunDirectory 'pause.request'
    $env:MQ_GROWTH_HEAVY_DEADLINE = $plan.schedule.heavy_stop
    $start = [datetimeoffset]::Parse($plan.schedule.start)
    $stop = [datetimeoffset]::Parse($plan.schedule.heavy_stop)
    if ([datetimeoffset]::Now -ge $stop) { throw 'Nightly launched after the heavy-work deadline.' }
    while ([datetimeoffset]::Now -lt $start) { Start-Sleep -Seconds 2 }
    if (-not $plan.database_exists) { throw 'Active database is not initialized.' }
    $code = Start-Owned @('run', '--no-sync', 'mystery-quant', 'data', 'sync-daily-all') 'sync'
    if ($code -ne 0) { throw 'Incremental sync did not complete cleanly.' }
    $info = Join-Path $RunDirectory 'after-sync.json'
    $code = Start-Owned @('run', '--no-sync', 'mystery-quant', 'capital-growth', 'nightly-info', '--result-file', $info) 'info'
    if ($code -ne 0) { throw 'Post-sync readiness failed.' }
    $plan = Get-Content -LiteralPath $info -Raw -Encoding UTF8 | ConvertFrom-Json
    Save-State (Join-Path $RunDirectory 'plan.json') $plan
    $input = Join-Path $RunDirectory 'input'
    $prepareArguments = @('run', '--no-sync', 'mystery-quant', 'capital-growth', 'prepare',
        '--as-of', $plan.as_of, '--destination', $input)
    if ($plan.account_path) { $prepareArguments += @('--account', $plan.account_path) }
    $code = Start-Owned $prepareArguments 'prepare'
    if ($code -ne 0) { throw 'Current signal input could not be frozen.' }
    $modelPath = $plan.model_path
    if ($plan.needs_train -and [datetimeoffset]::Now -lt $stop) {
        $training = Join-Path $RunDirectory 'training.json'
        $code = Start-Owned @('run', '--no-sync', 'mystery-quant', 'capital-growth', 'train',
            '--recipe', $plan.recipe_path, '--as-of', $plan.as_of, '--result-file', $training) 'train'
        if ($code -eq 0 -and (Test-Path -LiteralPath $training)) {
            $trained = Get-Content -LiteralPath $training -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($trained.execution_status -eq 'completed') {
                $modelPath = $trained.model_dir
                Save-State (Join-Path $plan.output_root 'runtime/nightly-model.json') $trained
            }
        }
    }
    $result = Join-Path $RunDirectory 'daily-result.json'
    $arguments = @('run', '--no-sync', 'mystery-quant', 'capital-growth', 'daily', '--as-of', $plan.as_of,
        '--prepared', $input, '--deadline', $plan.schedule.publish_by, '--result-file', $result)
    if ($plan.account_path) { $arguments += @('--account', $plan.account_path) }
    if ($plan.recipe_path) { $arguments += @('--recipe', $plan.recipe_path) }
    if ($modelPath) { $arguments += @('--model', $modelPath) }
    $code = Start-Owned $arguments 'daily' $false
    if ($code -ne 0) { throw 'Daily publication failed.' }
    $published = Get-Content -LiteralPath $result -Raw -Encoding UTF8 | ConvertFrom-Json
    Save-State (Join-Path $RunDirectory 'published.json') $published
    Write-Host ('Nightly output: ' + $RunDirectory)
    if ($published.deadline_status -eq 'missed_deadline') { exit 1 }
    exit 0
} catch {
    if ($RunDirectory -and (Test-Path -LiteralPath $RunDirectory)) {
        Save-State (Join-Path $RunDirectory 'worker-failed.json') @{error='nightly_worker_failed'; exit_code=1}
        Write-Host ('Nightly failed; watchdog status: ' + $RunDirectory)
    }
    exit 1
} finally { Pop-Location }
