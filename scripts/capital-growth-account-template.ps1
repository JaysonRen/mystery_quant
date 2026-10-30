param(
    [Parameter(Mandatory = $true)][string]$AccountId,
    [Parameter(Mandatory = $true)][string]$AsOf
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $project
try {
    $program = @'
import sys
from datetime import date
from pathlib import Path
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.selection.capital_growth_account import create_account_template
from mystery_quant.selection.capital_growth_contract import validate_id
account_id = validate_id(sys.argv[1])
output = resolve_project_path(get_settings().capital_growth.output_root)
if not output.resolve().is_relative_to(resolve_project_path(Path("outputs")).resolve()):
    raise ValueError("output must remain inside outputs")
print(create_account_template(output / "accounts" / account_id / "input", account_id, date.fromisoformat(sys.argv[2])))
'@
    $program | & uv run --no-sync python - $AccountId $AsOf
    $resultCode = $LASTEXITCODE
} finally { Pop-Location }
exit $resultCode
