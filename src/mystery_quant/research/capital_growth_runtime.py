"""Resource warnings and safe boundary pauses, separate from economic decisions."""

from __future__ import annotations

import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from mystery_quant.config import CapitalGrowthSettings
from mystery_quant.dataset.capital_growth_artifacts import read_json, write_json
from mystery_quant.research.adaptive_short_runtime import directory_bytes, tree_rss
from mystery_quant.selection.capital_growth_contract import TZ


class GrowthPaused(RuntimeError):
    """A recoverable resource or deadline boundary was reached."""


class GrowthRuntime:
    """Monitor this run without changing a candidate, sample size or economic identity."""

    def __init__(self, root: Path, settings: CapitalGrowthSettings) -> None:
        self.root, self.settings = root, settings
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "resources.json"
        prior = read_json(self.path) if self.path.exists() else {}
        self.previous_seconds = prior.get("elapsed_seconds", 0.0)
        self.peak = int(prior.get("peak_tree_rss_bytes", 0))
        self.start, self.sampled, self.scanned = time.monotonic(), -1e20, -1e20
        self.warnings: list[str] = list(prior.get("warnings", []))
        self.output_bytes = 0

    def check(self) -> None:
        """Pause cooperatively; callers publish only after a complete day or fit."""
        now = time.monotonic()
        pause = os.environ.get("MQ_GROWTH_PAUSE_FILE")
        if pause and Path(pause).is_file():
            raise GrowthPaused("nightly_heavy_stop")
        deadline = os.environ.get("MQ_GROWTH_HEAVY_DEADLINE")
        if deadline and datetime.now(TZ) >= datetime.fromisoformat(deadline):
            raise GrowthPaused("nightly_heavy_stop")
        if now - self.sampled < 0.5:
            return
        rss = tree_rss()
        self.peak = max(self.peak, rss)
        if now - self.scanned >= 30:
            self.output_bytes = directory_bytes(self.root)
            self.scanned = now
        elapsed = self.previous_seconds + now - self.start
        for condition, warning in (
            (elapsed >= self.settings.warn_seconds, "elapsed"),
            (self.output_bytes >= self.settings.warn_output_bytes, "output_size"),
        ):
            if condition and warning not in self.warnings:
                self.warnings.append(warning)
                logger.warning("capital-growth resource warning={}", warning)
        reason = (
            "rss"
            if rss >= self.settings.pause_rss_bytes
            else (
                "disk"
                if shutil.disk_usage(self.root).free < self.settings.pause_disk_free_bytes
                else None
            )
        )
        write_json(
            self.path,
            dict(
                elapsed_seconds=elapsed,
                peak_tree_rss_bytes=self.peak,
                current_tree_rss_bytes=rss,
                output_bytes=self.output_bytes,
                warnings=self.warnings,
                generated_at=datetime.now(TZ),
                pause_reason=reason,
            ),
        )
        self.sampled = now
        if reason:
            raise GrowthPaused(reason)

    def result(self, status: str, reason: str | None = None) -> dict[str, Any]:
        """Persist a truthful terminal or recoverable run state."""
        result = dict(
            execution_status=status,
            reason=reason,
            elapsed_seconds=self.previous_seconds + time.monotonic() - self.start,
            peak_tree_rss_bytes=self.peak,
            warnings=self.warnings,
        )
        write_json(self.root / "execution-status.json", result)
        return result
