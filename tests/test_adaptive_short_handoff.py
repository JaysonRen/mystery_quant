"""PowerShell handoff runs with an offline fake executable in an isolated project."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def handoff_project(tmp_path):
    for name in (
        "src/fixture.py",
        "tests/fixture.py",
        "pyproject.toml",
        "uv.lock",
        "config/settings.yaml",
        "docs/research/adaptive-short/v1/adaptive-short-v1-development.md",
        "docs/research/adaptive-short/v1/adaptive-short-v1-audit.md",
        "docs/research/adaptive-short/v1/equity-input-development-20261014.md",
        "docs/research/adaptive-short/v1/equity-input-audit-20261014.md",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("offline fake fixture\n", "utf-8")
    (tmp_path / "scripts").mkdir()
    for name in (
        "adaptive-short-v1-checks.ps1",
        "adaptive-short-v1-probe.ps1",
        "adaptive-short-equity-checks.ps1",
    ):
        shutil.copy2(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    binary = tmp_path / "fake-bin"
    binary.mkdir()
    return tmp_path, binary


def execute(root, binary, name):
    env = os.environ.copy()
    env["PATH"] = str(binary) + os.pathsep + env["PATH"]
    return subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "scripts" / name),
        ],
        cwd=root,
        env=env,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=60,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell handoff")
@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize(
    "script, report_name",
    [
        ("adaptive-short-v1-checks.ps1", "adaptive-short-v1-20261013"),
        ("adaptive-short-equity-checks.ps1", "adaptive-short-equity-20261014"),
    ],
)
def test_engineering_script_records_steps_identity_logs_and_failure_stop(
    handoff_project, exit_code, script, report_name
):
    root, binary = handoff_project
    (binary / "uv.cmd").write_text(f"@echo OFFLINE_FAKE_UV\r\n@exit /b {exit_code}\r\n", "ascii")
    result = execute(root, binary, script)
    assert result.returncode == exit_code
    reports = root / "outputs/verification" / report_name
    summary_path = next(reports.glob("*/summary.json"))
    summary = json.loads(summary_path.read_text("utf-8"))
    assert summary["all_passed"] == (exit_code == 0)
    assert summary["source_unchanged"]
    assert len(summary["results"]) == (4 if exit_code == 0 else 1)
    assert summary["real_data_run"] is False and summary["research_passed"] is False
    assert (reports / "engineering-checks-passed.json").exists() == (exit_code == 0)


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell handoff")
def test_probe_script_does_not_start_uv_when_preflight_is_input_limited(handoff_project):
    root, binary = handoff_project
    (binary / "uv.cmd").write_text("@echo OFFLINE_FAKE_UV\r\n@exit /b 0\r\n", "ascii")
    assert execute(root, binary, "adaptive-short-v1-checks.ps1").returncode == 0
    preflight = root / "outputs/adaptive_short_v1/adaptive-short-20261013-v1-r2/preflight"
    preflight.mkdir(parents=True)
    (preflight / "decision.json").write_text(
        json.dumps({"can_start_probe": False, "research_conclusion": "input_limited"}), "utf-8"
    )
    result = execute(root, binary, "adaptive-short-v1-probe.ps1")
    assert result.returncode == 0 and b"input_limited" in result.stdout
    assert b"OFFLINE_FAKE_UV" not in result.stdout
