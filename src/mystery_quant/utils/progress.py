"""Shared progress events for long-running application workflows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class ProgressUpdate:
    """One monotonic progress update for a named workflow stage."""

    task: str
    stage: str
    completed: int
    total: int
    unit: str
    detail: str = ""


ProgressCallback = Callable[[ProgressUpdate], None]
