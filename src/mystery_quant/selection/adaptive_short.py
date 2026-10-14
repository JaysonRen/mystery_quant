"""Deterministic Top10 and at most two signal-close orders per diagnostic batch."""

from __future__ import annotations

import pandas as pd

from mystery_quant.selection.adaptive_short_contract import VARIANTS


def freeze_candidates(features: pd.DataFrame) -> pd.DataFrame:
    """Freeze ranked candidates for all three stock variants, retaining the full Top10."""
    frames = []
    for variant in VARIANTS:
        eligible = features.loc[features.qualified].copy()
        if variant != "liquidity":
            eligible = eligible.loc[eligible.e3.lt(0) & eligible.e20_prev.ge(0)]
        key = "liquidity_previous20" if variant == "liquidity" else "e3"
        eligible = eligible.sort_values(
            ["signal_date", key, "ts_code"], ascending=[True, variant != "liquidity", True]
        )
        eligible["rank"] = eligible.groupby("signal_date").cumcount() + 1
        eligible["variant"] = variant
        frames.append(eligible.loc[eligible["rank"].le(10)])
    return pd.concat(frames, ignore_index=True)
