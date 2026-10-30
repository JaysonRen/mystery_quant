"""Thin independent capital-growth commands; no automatic platform integration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import typer
from loguru import logger

from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.capital_growth_artifacts import write_json
from mystery_quant.research.capital_growth import review_study, run_study
from mystery_quant.research.capital_growth_runtime import GrowthPaused, GrowthRuntime
from mystery_quant.selection.capital_growth_contract import TZ, GrowthError, validate_id
from mystery_quant.selection.capital_growth_daily import (
    load_recipe,
    prepare_daily_inputs,
    publish_failure,
    run_daily,
    train_recipe,
)
from mystery_quant.selection.capital_growth_nightly import needs_monthly_model, nightly_metadata


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _time(value: str | None) -> datetime | None:
    if value is None:
        return None
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise GrowthError("deadline requires timezone")
    return result


def _repository() -> DuckDBRepository:
    return DuckDBRepository(DuckDBStorage.from_settings(get_settings()))


def _paths() -> tuple[Path, Path]:
    root = resolve_project_path(Path("."))
    output = resolve_project_path(get_settings().capital_growth.output_root)
    if not output.resolve().is_relative_to((root / "outputs").resolve()):
        raise GrowthError("capital-growth output must remain inside outputs")
    return root, output


def _next_session(as_of: date) -> date | None:
    try:
        days = TushareFetcher.from_settings(get_settings()).fetch_open_trade_dates(
            as_of + timedelta(days=1),
            as_of + timedelta(days=32),
        )
        return min(d for d in days if d > as_of)
    except (DataError, ValueError):
        return None


def _invoke(
    action: Callable[[], dict[str, Any]], log_file: Path | None, result_file: Path | None = None
) -> None:
    sink = None
    try:
        _, output = _paths()
        path = (
            resolve_project_path(log_file)
            if log_file
            else output / "runtime/logs" / (uuid4().hex + ".log")
        )
        if not path.resolve().is_relative_to(output.resolve()):
            raise GrowthError("log path must remain inside capital-growth output")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise GrowthError("log file already exists")
        sink = logger.add(str(path), encoding="utf-8", backtrace=False, diagnose=False)
        result = action()
        if result_file:
            destination = resolve_project_path(result_file)
            if not destination.resolve().is_relative_to(output.resolve()):
                raise GrowthError("result path must remain inside capital-growth output")
            write_json(destination, result)
        typer.echo(
            f"capital-growth execution_status={result['execution_status']} "
            f"output={result.get('output_dir', result.get('model_dir', ''))} "
            f"reason={result.get('reason') or 'none'} "
            f"last_complete_day={result.get('last_complete_day') or 'none'}"
        )
        if result["execution_status"] == "paused":
            raise typer.Exit(75)
        if result["execution_status"] == "interrupted":
            raise typer.Exit(130)
        if result["execution_status"] == "failed":
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except GrowthPaused as exc:
        typer.echo(f"capital-growth execution_status=paused reason={exc}", err=True)
        raise typer.Exit(75) from None
    except GrowthError:
        typer.echo("capital-growth error=identity_or_input_conflict", err=True)
        raise typer.Exit(2) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except (DataError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        logger.error("capital-growth engineering_failure type={}", type(exc).__name__)
        raise typer.Exit(1) from None
    finally:
        if sink is not None:
            logger.remove(sink)


def register_capital_growth_commands(app: typer.Typer, research_app: typer.Typer) -> None:
    """Register frozen study/review and manual train/daily commands."""
    research = typer.Typer(help="Capital-growth V1 fixed research.")
    daily = typer.Typer(help="Capital-growth V1 manual account assistance.")
    research_app.add_typer(research, name="capital-growth")
    app.add_typer(daily, name="capital-growth")

    @research.command("study")
    def study(
        research_id: Annotated[str, typer.Option("--research-id")],
        stage: Annotated[str, typer.Option("--stage")] = "compare",
        resume: bool = typer.Option(False, "--resume"),
        upgrade_runtime: bool = typer.Option(False, "--upgrade-runtime"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Run the frozen matrix; comparison must be reviewed before evaluation."""

        def action() -> dict[str, Any]:
            root, output = _paths()
            return run_study(
                _repository(),
                root,
                output,
                validate_id(research_id),
                stage,
                resume=resume,
                upgrade_runtime=upgrade_runtime,
                settings=get_settings().capital_growth,
                progress=progress,
            )

        _invoke(action, log_file)

    @research.command("review")
    def review(
        research_id: Annotated[str, typer.Option("--research-id")],
        stage: Annotated[str, typer.Option("--stage")],
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Recompute saved economics without touching raw or rerunning models."""

        def action() -> dict[str, Any]:
            root, output = _paths()
            return review_study(
                root, output, validate_id(research_id), stage, get_settings().capital_growth
            )

        _invoke(action, log_file)

    @daily.command("train")
    def train(
        recipe: Annotated[Path, typer.Option("--recipe")],
        as_of: Annotated[str, typer.Option("--as-of")],
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
        result_file: Annotated[Path | None, typer.Option("--result-file", hidden=True)] = None,
    ) -> None:
        """Train one registered recipe without switching a platform model pointer."""

        def action() -> dict[str, Any]:
            root, output = _paths()
            return train_recipe(
                _repository(),
                root,
                output,
                resolve_project_path(recipe),
                _date(as_of),
                get_settings().capital_growth,
                progress=progress,
            )

        _invoke(action, log_file, result_file)

    @daily.command("daily")
    def daily_command(
        as_of: Annotated[str, typer.Option("--as-of")],
        account: Annotated[Path | None, typer.Option("--account")] = None,
        recipe: Annotated[Path | None, typer.Option("--recipe")] = None,
        model: Annotated[Path | None, typer.Option("--model")] = None,
        deadline: str | None = typer.Option(None, "--deadline"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
        prepared: Annotated[Path | None, typer.Option("--prepared", hidden=True)] = None,
        result_file: Annotated[Path | None, typer.Option("--result-file", hidden=True)] = None,
    ) -> None:
        """Publish current suggestions or a clearly dated watch-only report."""

        def action() -> dict[str, Any]:
            root, output = _paths()
            day = _date(as_of)
            try:
                return run_daily(
                    _repository(),
                    root,
                    output,
                    day,
                    account_dir=resolve_project_path(account) if account else None,
                    recipe_path=resolve_project_path(recipe) if recipe else None,
                    model_path=resolve_project_path(model) if model else None,
                    deadline=_time(deadline),
                    next_session=None if prepared else _next_session(day),
                    prepared=resolve_project_path(prepared) if prepared else None,
                )
            except (GrowthError, DataError, OSError, ValueError, RuntimeError) as exc:
                publish_failure(output, day, type(exc).__name__, deadline=_time(deadline))
                raise

        _invoke(action, log_file, result_file)

    @daily.command("prepare", hidden=True)
    def prepare(
        as_of: Annotated[str, typer.Option("--as-of")],
        destination: Annotated[Path, typer.Option("--destination")],
        account: Annotated[Path | None, typer.Option("--account")] = None,
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        result_file: Annotated[Path | None, typer.Option("--result-file")] = None,
    ) -> None:
        """Freeze the signal input before optional monthly training starts."""

        def action() -> dict[str, Any]:
            _, output = _paths()
            day = _date(as_of)
            path = resolve_project_path(destination)
            if not path.resolve().is_relative_to(output.resolve()):
                raise GrowthError("prepared input must remain inside output")
            runtime = GrowthRuntime(path.parent / "prepare-runtime", get_settings().capital_growth)
            prepare_daily_inputs(
                _repository(),
                output,
                day,
                path,
                _next_session(day),
                check=runtime.check,
                account_dir=resolve_project_path(account) if account else None,
            )
            return {"execution_status": "completed", "output_dir": str(path)}

        _invoke(action, log_file, result_file)

    @daily.command("failure-page", hidden=True)
    def failure_page(
        as_of: Annotated[str, typer.Option("--as-of")],
        reason: Annotated[str, typer.Option("--reason")] = "nightly_failure",
        deadline: str | None = typer.Option(None, "--deadline"),
    ) -> None:
        """Publish a database-independent watchdog status page."""

        def action() -> dict[str, Any]:
            _, output = _paths()
            validate_id(reason)
            return publish_failure(output, _date(as_of), reason, deadline=_time(deadline))

        _invoke(action, None)

    @daily.command("nightly-info", hidden=True)
    def nightly_info(
        result_file: Annotated[Path, typer.Option("--result-file")],
        bootstrap: bool = typer.Option(False, "--bootstrap"),
    ) -> None:
        """Return non-secret run metadata for the PowerShell supervisor."""

        def action() -> dict[str, Any]:
            _, output = _paths()
            settings = get_settings()
            now = datetime.now(TZ)
            if bootstrap:
                result = nightly_metadata(
                    output,
                    resolve_project_path(settings.db_path),
                    settings.capital_growth,
                    now,
                    None,
                )
                result.update(execution_status="completed", needs_train=False)
                return result
            repository = _repository()
            dates = repository.get_trading_dates(end_date=now.date())
            latest = dates[-1] if dates else None
            result = nightly_metadata(
                output, resolve_project_path(settings.db_path), settings.capital_growth, now, latest
            )
            # 信号目标来自现有交易日历；不能把活动库的旧末日当作当前行情。
            run_date = result["schedule"]["run_date"]
            try:
                expected_dates = TushareFetcher.from_settings(settings).fetch_open_trade_dates(
                    run_date - timedelta(days=32),
                    run_date,
                )
                expected = max(expected_dates)
                result["as_of"] = expected.isoformat()
                result["calendar_status"] = "known"
            except (DataError, ValueError):
                result["as_of"] = run_date.isoformat()
                result["calendar_status"] = "unknown"
            result["observed_date"] = latest.isoformat() if latest else None
            result["needs_train"] = False
            if result["recipe_path"] and latest and latest.isoformat() == result["as_of"]:
                recipe_path = resolve_project_path(Path(result["recipe_path"]))
                first = next(d for d in dates if (d.year, d.month) == (latest.year, latest.month))
                result["recipe_path"] = str(recipe_path)
                model = Path(result["model_path"]) if result["model_path"] else None
                try:
                    recipe = load_recipe(recipe_path, output)
                    result["needs_train"] = needs_monthly_model(model, recipe["recipe_id"], first)
                except (GrowthError, OSError, ValueError):
                    result["recipe_status"] = "unavailable"
            result["execution_status"] = "completed"
            if result["account_path"]:
                result["account_path"] = str(resolve_project_path(Path(result["account_path"])))
            return result

        _invoke(action, None, result_file)
