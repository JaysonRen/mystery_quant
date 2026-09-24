"""Expose legacy V3 strategy identities against point-in-time research signals."""

from __future__ import annotations

from datetime import date

import pandas as pd

RESULT_COLUMNS = (
    "trade_date",
    "ts_code",
    "legacy_strategy",
    "source_strategy",
    "source_event",
    "score",
    "state",
    "sector_breadth",
)


def map_v3_compatibility(
    price_structure: pd.DataFrame,
    b1: pd.DataFrame,
    signal_day: pd.DataFrame,
    leader_wave: pd.DataFrame,
    daily: pd.DataFrame,
    basic: pd.DataFrame,
    as_of: date,
) -> pd.DataFrame:
    """Map four archived V3 codes to frozen current research observations.

    Args:
        price_structure: Current V3 price breakout research candidates.
        b1: Current P1 bottom-repair candidates.
        signal_day: S2 price-recovery candidates.
        leader_wave: S3 validated box events.
        daily: Raw signal-day stock returns for optional peer breadth.
        basic: Stock-basic snapshot observed no later than the signal date.
        as_of: Requested signal day.

    Returns:
        Compatibility labels only; these rows never create independent orders.
    """
    mappings = []
    for frame, source_name, legacy_name, source_event in (
        (leader_wave, "S3_leader_second_wave", "leader_second_wave", None),
        (signal_day, "S2_strong_pullback", "strong_divergence_reflow", None),
        (b1, "B1_BOTTOM_REVERSAL", "oversold_repair", None),
    ):
        if frame.empty:
            continue
        matched = frame.loc[frame["strategy"].eq(source_name)].copy()
        if source_event is not None:
            matched = matched.loc[matched["event"].eq(source_event)]
        if not matched.empty:
            selected_columns = ["trade_date", "ts_code", "strategy", "score"]
            if source_name == "S3_leader_second_wave":
                selected_columns.append("event")
            mapped = matched.loc[:, selected_columns].rename(
                columns={"strategy": "source_strategy"}
            )
            mapped["legacy_strategy"] = legacy_name
            mapped["source_event"] = mapped.pop("event") if "event" in mapped else source_event
            mapped["state"] = "historical_compatibility_only"
            mapped["sector_breadth"] = None
            mappings.append(mapped)
    if (
        not price_structure.empty
        and not daily.empty
        and not basic.empty
        and {"ts_code", "industry"}.issubset(basic)
    ):
        snapshot = basic.loc[:, ["ts_code", "industry"]].drop_duplicates("ts_code")
        latest = daily.copy()
        latest["trade_date"] = pd.to_datetime(latest["trade_date"]).dt.date
        latest = latest.loc[latest["trade_date"].eq(as_of), ["ts_code", "pct_chg"]].copy()
        latest["pct_chg"] = pd.to_numeric(latest["pct_chg"], errors="coerce")
        peers = latest.merge(snapshot, on="ts_code", how="inner")
        peers = peers.loc[peers["industry"].notna() & peers["pct_chg"].notna()]
        if not peers.empty:
            grouped = peers.groupby("industry")["pct_chg"].agg(
                total="count", positive=lambda returns: returns.gt(0).sum()
            )
            candidates = price_structure.loc[
                price_structure["strategy"].eq("trend_breakout"),
                ["trade_date", "ts_code", "strategy", "score"],
            ].copy()
            candidates = candidates.merge(peers, on="ts_code", how="inner")
            candidates = candidates.join(grouped, on="industry")
            others = candidates["total"] - 1
            up_others = candidates["positive"] - candidates["pct_chg"].gt(0).astype(int)
            candidates["sector_breadth"] = up_others / others.where(others.gt(0))
            candidates = candidates.loc[others.ge(3) & candidates["sector_breadth"].ge(0.60)]
            if not candidates.empty:
                mapped = candidates.rename(columns={"strategy": "source_strategy"})
                mapped["legacy_strategy"] = "sector_resonance_breakout"
                mapped["source_event"] = None
                mapped["state"] = "historical_compatibility_only"
                mappings.append(mapped.loc[:, list(RESULT_COLUMNS)])
    if not mappings:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    return (
        pd.concat(mappings, ignore_index=True)
        .loc[:, list(RESULT_COLUMNS)]
        .sort_values(["legacy_strategy", "score", "ts_code"], ascending=[True, False, True])
        .reset_index(drop=True)
    )
