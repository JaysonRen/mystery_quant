"""Batch feature access over memmap arrays for low-RAM LightGBM training."""

from __future__ import annotations

from typing import Final

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray

SEQUENCE_BATCH_ROWS: Final[int] = 32768


class MemmapFeatureSequence(lgb.Sequence):
    """Read feature rows from a memmap without loading the full matrix.

    ``__len__`` is the row count, matching LightGBM's Sequence contract.
    """

    batch_size = SEQUENCE_BATCH_ROWS

    def __init__(
        self,
        features: NDArray[np.float32],
        *,
        batch_size: int = SEQUENCE_BATCH_ROWS,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self._features = features
        self.batch_size = batch_size

    def __len__(self) -> int:
        """Return the number of feature rows."""
        return int(self._features.shape[0])

    def __getitem__(self, idx: int | slice | list[int]) -> NDArray[np.float64]:
        """Return one row or a contiguous batch copied off the memmap.

        LightGBM Sequence sampling requires float64 even when the backing
        memmap is float32.
        """
        if isinstance(idx, (int, np.integer)):
            return np.ascontiguousarray(self._features[int(idx)], dtype=np.float64)
        if isinstance(idx, slice):
            return np.ascontiguousarray(self._features[idx], dtype=np.float64)
        if isinstance(idx, list):
            return np.ascontiguousarray(self._features[idx], dtype=np.float64)
        raise TypeError(f"Sequence index must be integer, slice or list, got {type(idx).__name__}")
