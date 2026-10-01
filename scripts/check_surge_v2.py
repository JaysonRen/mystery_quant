"""Run the four offline checks with process activity, isolated logs and exit codes."""

from __future__ import annotations

import argparse
import subprocess
import time
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

from loguru import logger
from tqdm import tqdm  # type: ignore[import-untyped]  # 项目使用的 tqdm 没有内置类型存根。


def run_check(command: list[str], root: Path) -> int:
    """Stream command output while showing activity during silent work."""
    process = subprocess.Popen(
        command,
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert process.stdout is not None
    lines: Queue[str | None] = Queue()

    def read_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line.rstrip())
        lines.put(None)

    reader = Thread(target=read_output, daemon=True)
    reader.start()
    started = time.monotonic()
    try:
        # 没有已知测试总数时仅展示输出行活动与耗时，不填虚构完成百分比。
        with tqdm(total=None, desc=command[3], unit="output-line", ascii=True) as activity:
            while True:
                activity.set_postfix_str(f"elapsed={time.monotonic() - started:.1f}s")
                try:
                    line = lines.get(timeout=1)
                except Empty:
                    continue
                if line is None:
                    break
                tqdm.write(line)
                activity.update(1)
        return process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()
        reader.join(timeout=2)


def main() -> int:
    """Execute ordered standard checks, stopping at the first failed command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-file", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    path = (root / args.log_file).resolve()
    if not path.is_relative_to(root / "outputs" / "surge_peer_v2" / "checks"):
        parser.error("log file must lie in outputs/surge_peer_v2/checks")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("log file already exists")
    # 此脚本是独立进程，只替换默认 sink；文件仅记录阶段状态，不复制异常正文。
    logger.remove(0)
    console = logger.add(
        lambda message: tqdm.write(str(message).rstrip()), backtrace=False, diagnose=False
    )
    file_sink = logger.add(stream, backtrace=False, diagnose=False)
    started = time.monotonic()
    commands = (
        ["uv", "run", "--no-sync", "ruff", "check", "."],
        ["uv", "run", "--no-sync", "ruff", "format", "--check", "."],
        ["uv", "run", "--no-sync", "mypy", "src"],
        ["uv", "run", "--no-sync", "pytest"],
    )
    try:
        with tqdm(total=len(commands), desc="offline checks", unit="stage", ascii=True) as stages:
            for command in commands:
                stage_started = time.monotonic()
                logger.info("check_started command={}", " ".join(command))
                code = run_check(command, root)
                logger.info(
                    "check_finished command={} exit_code={} elapsed={:.3f}",
                    " ".join(command),
                    code,
                    time.monotonic() - stage_started,
                )
                if code:
                    return code
                stages.update(1)
        logger.info("checks_completed elapsed={:.3f}", time.monotonic() - started)
        return 0
    except KeyboardInterrupt:
        logger.warning("checks_interrupted elapsed={:.3f}", time.monotonic() - started)
        return 130
    except OSError as exc:
        logger.error("checks_failed error_type={}", type(exc).__name__)
        return 1
    finally:
        logger.remove(file_sink)
        logger.remove(console)
        stream.close()


if __name__ == "__main__":
    raise SystemExit(main())
