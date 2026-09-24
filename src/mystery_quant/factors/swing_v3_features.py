"""Market-session-aligned V3 feature transforms over narrow daily frames."""

from __future__ import annotations

from collections import deque

import numpy as np
import pandas as pd

_REQUIRED = (
    "r1_today",
    "r1_lag1",
    "r1_lag4",
    "overnight_1d",
    "intraday_mean_5d",
    "max_return_20d",
    "amount_ratio_5_20",
    "volatility_20d",
    "market_return_5d",
    "market_breadth_ma20",
)
_RANKED = (
    "r1_today",
    "r1_lag1",
    "r1_lag4",
    "overnight_1d",
    "intraday_mean_5d",
    "max_return_20d",
    "turnover_mean_20d",
    "amount_ratio_5_20",
    "volatility_20d",
    "log_circ_mv",
)
MODEL_COLUMNS = (
    *_RANKED,
    "market_return_5d",
    "market_breadth_ma20",
    "missing_turnover_mean20",
    "missing_log_circ_mv",
)
SOURCE_COLUMNS = (
    "signal_date",
    "ts_code",
    "return_1d",
    "intraday_return_1d",
    "turnover_rate",
    "amount_ratio_5_20",
    "volatility_20d",
    "log_circ_mv",
    "market_return_5d",
    "market_breadth_ma20",
    "market_price_coverage",
    "local_eligibility_status",
    "local_eligibility_reason",
    "reference_close_cents",
    "source_quality_flags",
    "log_median_amount20",
)


class V3RollingFeatures:
    """Keep at most nineteen previous *market* sessions for each daily frame."""

    def __init__(self) -> None:
        """Initialize the bounded history without changing source features."""
        self.history: deque[pd.DataFrame] = deque(maxlen=19)

    def transform(self, day: pd.DataFrame) -> pd.DataFrame:
        """Compute complete-window factors and ranks from T-known values only."""
        if day["ts_code"].duplicated().any():
            raise ValueError("daily feature codes must be unique")
        frame = day.copy().set_index("ts_code")
        numeric = (
            "return_1d",
            "intraday_return_1d",
            "turnover_rate",
            "amount_ratio_5_20",
            "volatility_20d",
            "log_circ_mv",
            "market_return_5d",
            "market_breadth_ma20",
        )
        frame[list(numeric)] = frame[list(numeric)].apply(pd.to_numeric, errors="coerce")
        result = frame.copy()
        result["r1_today"] = frame["return_1d"]
        result["r1_lag1"] = (
            self.history[-1]["return_1d"].reindex(frame.index) if self.history else np.nan
        )
        result["r1_lag4"] = (
            self.history[-4]["return_1d"].reindex(frame.index) if len(self.history) >= 4 else np.nan
        )
        denominator = 1 + frame["intraday_return_1d"]
        result["overnight_1d"] = (1 + frame["return_1d"]) / denominator.where(denominator > 0) - 1
        for column, length, output, aggregator in (
            ("intraday_return_1d", 5, "intraday_mean_5d", "mean"),
            ("return_1d", 20, "max_return_20d", "max"),
            ("turnover_rate", 20, "turnover_mean_20d", "mean"),
        ):
            if len(self.history) < length - 1:
                result[output] = np.nan
                continue
            values = np.stack(
                [
                    part[column].reindex(frame.index).to_numpy(dtype=float)
                    for part in list(self.history)[-(length - 1) :]
                ]
                + [frame[column].to_numpy(dtype=float)]
            )
            complete = np.isfinite(values).all(axis=0)
            result[output] = np.where(
                complete,
                values.mean(axis=0) if aggregator == "mean" else values.max(axis=0),
                np.nan,
            )
        result["amount_ratio_5_20"] = frame["amount_ratio_5_20"]
        result["volatility_20d"] = frame["volatility_20d"]
        result["log_circ_mv"] = frame["log_circ_mv"]
        required = result[list(_REQUIRED)].replace([np.inf, -np.inf], np.nan).notna().all(axis=1)
        result["feature_status"] = np.where(required, "available", "feature_unavailable")
        result["universe_status"] = frame["local_eligibility_status"].fillna("unknown")
        eligible = (result["universe_status"] == "eligible") & required
        result["missing_turnover_mean20"] = result["turnover_mean_20d"].isna().astype(int)
        result["missing_log_circ_mv"] = result["log_circ_mv"].isna().astype(int)
        for column in _RANKED:
            ranks = result.loc[eligible, column].rank(method="average", pct=True)
            result[column] = (2 * ranks - 1).reindex(frame.index).fillna(0)
        result.loc[result["missing_turnover_mean20"] == 1, "turnover_mean_20d"] = 0
        result.loc[result["missing_log_circ_mv"] == 1, "log_circ_mv"] = 0
        self.history.append(frame[list({*numeric})].copy())
        return result.reset_index()

    def advance_empty_session(self) -> None:
        """Prevent a missing stock day from shifting its next visible bar into a lag."""
        self.history.append(
            pd.DataFrame(columns=["return_1d", "intraday_return_1d", "turnover_rate"])
        )
