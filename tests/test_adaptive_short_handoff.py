"""Manual scripts run with a fake executable and record reusable checks."""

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
        "config/settings.yaml",
        "pyproject.toml",
        "uv.lock",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("offline fake fixture", "utf-8")
    (tmp_path / "scripts").mkdir()
    for name in ("adaptive-short-v2-checks.ps1", "adaptive-short-v2-probe.ps1"):
        shutil.copy2(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    binary = tmp_path / "fake-bin"
    binary.mkdir()
    return tmp_path, binary


def execute(root, binary, script, *arguments):
    env = os.environ.copy()
    env["PATH"] = str(binary) + os.pathsep + env["PATH"]
    return subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "scripts" / script),
            *arguments,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=60,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell handoff")
@pytest.mark.parametrize("exit_code", [0, 7])
def test_checks_log_exit_codes_and_stop_on_failure(handoff_project, exit_code):
    root, binary = handoff_project
    (binary / "uv.cmd").write_text(f"@echo OFFLINE_FAKE_UV\r\n@exit /b {exit_code}\r\n", "ascii")
    result = execute(root, binary, "adaptive-short-v2-checks.ps1")
    assert result.returncode == (0 if exit_code == 0 else 1)
    summary_path = next((root / "outputs/verification/adaptive-short-v2").glob("*/summary.json"))
    summary = json.loads(summary_path.read_text("utf-8"))
    assert summary["all_passed"] == (exit_code == 0)
    assert summary["source_unchanged"]
    assert len(summary["results"]) == (4 if exit_code == 0 else 1)
    assert not summary["real_data_run"] and not summary["research_passed"]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell handoff")
def test_checks_resume_only_pending_pytest_and_reject_changed_source(handoff_project):
    root, binary = handoff_project
    (binary / "uv.cmd").write_text("@echo OFFLINE_FAKE_UV %*\r\n@exit /b 0\r\n", "ascii")
    result = execute(root, binary, "adaptive-short-v2-checks.ps1", "-SkipPytest")
    assert result.returncode == 0
    summary_path = next((root / "outputs/verification/adaptive-short-v2").glob("*/summary.json"))
    report = summary_path.parent
    summary = json.loads(summary_path.read_text("utf-8"))
    assert summary["pending_pytest"] and len(summary["results"]) == 3
    result = execute(root, binary, "adaptive-short-v2-checks.ps1", "-ResumeFrom", str(report))
    assert result.returncode == 0 and b"pytest" in result.stdout
    assert b"ruff check" not in result.stdout
    assert json.loads(summary_path.read_text("utf-8"))["all_passed"]
    (root / "src/fixture.py").write_text("changed computation", "utf-8")
    assert (
        execute(root, binary, "adaptive-short-v2-checks.ps1", "-ResumeFrom", str(report)).returncode
        != 0
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell handoff")
@pytest.mark.parametrize("code", [0, 75, 130])
def test_probe_script_forwards_options_and_pause_exit_code(handoff_project, code):
    root, binary = handoff_project
    (binary / "uv.cmd").write_text(f"@echo OFFLINE_FAKE_UV %*\r\n@exit /b {code}\r\n", "ascii")
    result = execute(
        root,
        binary,
        "adaptive-short-v2-probe.ps1",
        "-ResearchId",
        "offline-job",
        "-PreflightOnly",
        "-Resume",
    )
    assert result.returncode == code
    assert b"--preflight-only" in result.stdout and b"--resume" in result.stdout
    assert not (root / "data/market.duckdb").exists()
