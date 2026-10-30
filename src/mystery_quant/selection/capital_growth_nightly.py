"""Injectable Beijing-time nightly schedule and small process-independent metadata."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from mystery_quant.config import CapitalGrowthSettings
from mystery_quant.dataset.capital_growth_artifacts import read_json
from mystery_quant.model.capital_growth import load_model
from mystery_quant.selection.capital_growth_contract import TZ, GrowthError


@dataclass(frozen=True)
class NightlySchedule:
    """One launch night; work can end on the following Beijing date."""

    run_date: date
    start: datetime
    heavy_stop: datetime
    terminate_by: datetime
    publish_by: datetime

    def action(self, now: datetime) -> str:
        """Return the strongest reached deadline, without relying on wall-clock sleeps."""
        if now.tzinfo is None:
            raise GrowthError("nightly clock must include timezone")
        if now >= self.publish_by:
            return "publish_failure_if_missing"
        if now >= self.terminate_by:
            return "terminate_owned_heavy_process"
        if now >= self.heavy_stop:
            return "request_safe_pause"
        return "wait_for_start" if now < self.start else "run"


def schedule_for(now: datetime, settings: CapitalGrowthSettings) -> NightlySchedule:
    """Resolve launches after midnight to the previous night; preserve late-start detection."""
    local = now.astimezone(TZ)
    day = local.date() - timedelta(days=1) if local.time() < time(12) else local.date()
    tomorrow = day + timedelta(days=1)
    result = NightlySchedule(
        day,
        datetime.combine(day, time.fromisoformat(settings.nightly_start), TZ),
        datetime.combine(tomorrow, time.fromisoformat(settings.heavy_stop), TZ),
        datetime.combine(tomorrow, time.fromisoformat(settings.terminate_by), TZ),
        datetime.combine(tomorrow, time.fromisoformat(settings.publish_by), TZ),
    )
    if not result.start < result.heavy_stop < result.terminate_by < result.publish_by:
        raise GrowthError("nightly times must be ordered across midnight")
    return result


def nightly_metadata(
    output: Path,
    db_path: Path,
    settings: CapitalGrowthSettings,
    now: datetime,
    latest: date | None,
) -> dict[str, Any]:
    """Expose only non-secret process configuration and an explicitly saved model pointer."""
    schedule = schedule_for(now, settings)
    model = None
    pointer_path = output / "runtime/nightly-model.json"
    if pointer_path.exists():
        pointer = read_json(pointer_path)
        if pointer.get("model_dir"):
            model = pointer["model_dir"]
    return dict(
        schedule=asdict(schedule),
        output_root=str(output),
        database_exists=db_path.is_file(),
        as_of=(latest or schedule.run_date).isoformat(),
        run_date=schedule.run_date,
        account_path=str(settings.account_path) if settings.account_path else None,
        recipe_path=str(settings.registered_recipe) if settings.registered_recipe else None,
        model_path=model,
        heavy_allowed=schedule.action(now) == "run",
    )


def needs_monthly_model(path: Path | None, recipe_id: str, first: date) -> bool:
    """Require this month's exact recipe; a failure can retain a checked older pointer."""
    if path is None:
        return True
    try:
        model = load_model(path, recipe_id=recipe_id)
        return bool(model.metadata["evaluation_start"] != first.isoformat())
    except (GrowthError, OSError, ValueError, KeyError):
        return True
