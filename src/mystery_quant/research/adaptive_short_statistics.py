"""Fixed date-block diagnostics and conservative decisions for independent batches."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mystery_quant.selection.adaptive_short_contract import YEARS


def interval(daily: pd.DataFrame, value: str, count: str | None = None) -> list[float] | None:
    """Resample 20-session blocks within each non-contiguous year, without splitting dates."""
    rng = np.random.Generator(np.random.PCG64(20261013))
    numerator = np.zeros(2000)
    denominator = np.zeros(2000)
    for year in YEARS:
        frame = daily.loc[daily.signal_date.map(lambda day: day.year).eq(year)]
        n = len(frame)
        if not n:
            continue
        if n < 20:
            return None
        starts = rng.integers(0, n - 19, size=(2000, (n + 19) // 20))
        indices = (starts[:, :, None] + np.arange(20)).reshape(2000, -1)[:, :n]
        values = frame[value].to_numpy(dtype=float)[indices]
        weights = frame[count].to_numpy(dtype=float)[indices] if count else np.ones_like(values)
        valid = np.isfinite(values)
        numerator += np.where(valid, values, 0).sum(axis=1)
        denominator += np.where(valid, weights, 0).sum(axis=1)
    means = numerator[denominator > 0] / denominator[denominator > 0]
    return [float(x) for x in np.quantile(means, [0.025, 0.975])] if len(means) else None
