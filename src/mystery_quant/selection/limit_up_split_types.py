"""Shared value objects for v1 model splits and packed history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Final, Literal

import numpy as np
from numpy.typing import NDArray

CODE_DTYPE: Final[str] = "S12"
TrainMode = Literal["research", "weekly", "quick"]


@dataclass(frozen=True)
class PackedHistory:
    """Labeled history rows packed for slicing by signal date."""

    signal_dates: NDArray[np.datetime64]
    ts_codes: NDArray[np.bytes_]
    features: NDArray[np.float32]
    labels: NDArray[np.int8]
    net_returns: NDArray[np.float32]
    entry_prices: NDArray[np.float32]
    entry_dates: NDArray[np.datetime64]
    exit_prices: NDArray[np.float32]
    exit_dates: NDArray[np.datetime64]
    limit_up_targets: NDArray[np.int8]
    schema_fingerprint: str
    source_rows: int


@dataclass(frozen=True)
class ModelSplit:
    """One dated subset used for training, validation, or testing."""

    name: str
    signal_dates: NDArray[np.datetime64]
    ts_codes: NDArray[Any]
    features: NDArray[np.float32]
    labels: NDArray[np.int8]
    net_returns: NDArray[np.float32] | None = None
    entry_prices: NDArray[np.float32] | None = None
    entry_dates: NDArray[np.datetime64] | None = None
    exit_prices: NDArray[np.float32] | None = None
    exit_dates: NDArray[np.datetime64] | None = None
    limit_up_targets: NDArray[np.int8] | None = None

    @property
    def rows(self) -> int:
        """Number of packed rows."""
        return int(self.labels.shape[0])

    @property
    def positives(self) -> int:
        """Number of positive labels."""
        if self.labels.size == 0:
            return 0
        return int(np.sum(self.labels == 1))

    def labeled(self) -> ModelSplit:
        """Return rows whose profitability label is known for model fitting."""
        known = np.flatnonzero(np.isin(self.labels, (0, 1)))
        return ModelSplit(
            self.name,
            self.signal_dates[known],
            self.ts_codes[known],
            self.features[known],
            self.labels[known],
            None if self.net_returns is None else self.net_returns[known],
            None if self.entry_prices is None else self.entry_prices[known],
            None if self.entry_dates is None else self.entry_dates[known],
            None if self.exit_prices is None else self.exit_prices[known],
            None if self.exit_dates is None else self.exit_dates[known],
            None if self.limit_up_targets is None else self.limit_up_targets[known],
        )

    def date_bounds(self) -> tuple[date | None, date | None]:
        """Return the first and last signal dates, if any."""
        if self.signal_dates.size == 0:
            return None, None
        first = np.datetime64(self.signal_dates[0], "D")
        last = np.datetime64(self.signal_dates[-1], "D")
        return date.fromisoformat(str(first)), date.fromisoformat(str(last))


@dataclass(frozen=True)
class PreparedSplits:
    """Chronological train, early-stop, calibration, and test slices."""

    mode: TrainMode
    train: ModelSplit
    valid: ModelSplit
    probability_calibration: ModelSplit
    calibration: ModelSplit
    test: ModelSplit | None
    schema_fingerprint: str
    history_rows: int
