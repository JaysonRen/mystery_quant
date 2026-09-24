"""Register independent reso strategy research commands."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import typer

from mystery_quant.config import get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.notify.dingtalk import send_markdown
from mystery_quant.reso_strategies.pool_workflow import run_candidate_pool
from mystery_quant.reso_strategies.workflow import (
    run_b1_candidate_scan,
    run_b1_legacy_scan,
    run_box_and_watch_scan,
    run_price_structure_scan,
    run_signal_day_scan,
    run_v2_legacy_scan,
    run_v3_compatibility_scan,
)
from mystery_quant.selection.reso_replay import replay_candidate_pool


def register_reso_commands(reso_app: typer.Typer) -> None:
    """Register a read-only strategy scan outside the platform daily run."""

    @reso_app.command("scan")
    def scan(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Scan three reso V3 price-structure candidates for an observed session."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_price_structure_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso scan status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso scan status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("b1")
    def scan_b1(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Scan B1 price-structure candidates using repository raw observations."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_b1_candidate_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso b1 status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso b1 status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("signal-day")
    def scan_signal_day(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Scan distinct S1, S2 and S7 signal-day strategies."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_signal_day_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso signal-day status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso signal-day status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("watch")
    def scan_box_and_watch(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Scan S3 box modes and S4/S5 signal-day observations."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_box_and_watch_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso watch status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso watch status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("b1-legacy")
    def scan_b1_legacy(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Replay the historical B1 direct scanner without trading side effects."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_b1_legacy_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso b1-legacy status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso b1-legacy status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("v2-legacy")
    def scan_v2_legacy(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Replay frozen V2 scores as a historical, non-trading comparison."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_v2_legacy_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso v2-legacy status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso v2-legacy status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("v3-compat")
    def scan_v3_compat(asof: str = typer.Option(..., "--asof")) -> None:
        """Map archived V3 codes to point-in-time research signals."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_v3_compatibility_scan(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso v3-compat status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso v3-compat status=succeeded output={path}")

    @reso_app.command("pool")
    def scan_pool(asof: str = typer.Option(..., "--asof"), notify: bool = False) -> None:
        """Save a deduplicated research pool and next-open plan bounds."""
        try:
            signal_date = date.fromisoformat(asof)
            settings = get_settings()
            path = run_candidate_pool(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError) as exc:
            typer.echo(f"reso pool status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso pool status=succeeded output={path}")
        if notify:
            _send_report(path, signal_date, settings.dingtalk_webhook, settings.dingtalk_secret)

    @reso_app.command("replay")
    def replay(
        asof: str = typer.Option(..., "--asof"), through: str = typer.Option(..., "--through")
    ) -> None:
        """Replay a saved research plan using observed raw opening prices."""
        try:
            signal_date, end_date = date.fromisoformat(asof), date.fromisoformat(through)
            settings = get_settings()
            path = replay_candidate_pool(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                signal_date,
                end_date,
                settings.research_output_dir / "reso_strategies",
            )
        except (DataError, OSError, ValueError, KeyError) as exc:
            typer.echo(f"reso replay status=failed error_type={type(exc).__name__}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"reso replay status=succeeded output={path}")


def _send_report(path: Path, signal_date: date, webhook: str | None, secret: str | None) -> None:
    report = json.loads(path.read_text(encoding="utf-8"))
    candidates = report["candidates"]
    rows = []
    for item in candidates[:10]:
        group_score = item.get("group_rank", item["score"] / 100) * 100
        rows.append(f"- {item['ts_code']} {item['strategy']} ({group_score:.2f})")
    status = [f"状态: {report['status']}"] if "status" in report else []
    body = "\n".join(
        [
            f"### {signal_date} 研究候选",
            "仅供人工复核",
            *status,
            f"候选数: {len(candidates)}",
            *rows,
        ]
    )
    result = send_markdown(webhook, secret, f"{signal_date} 研究候选", body)
    typer.echo(f"dingtalk status={'sent' if result.sent else result.reason}")
    if not result.sent:
        raise typer.Exit(code=1)
