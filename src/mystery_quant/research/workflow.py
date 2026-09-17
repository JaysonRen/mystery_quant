"""CSV orchestration for fixed short-holding rules and execution sensitivities."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from mystery_quant.research.execution import evaluate_short_holding, net_after_costs
from mystery_quant.research.reporting import (
    paired_block_intervals,
    summarize_events,
    summarize_groups,
)
from mystery_quant.research.rules import select_research_rules
from mystery_quant.research.short_holding import _normalize_keys, select_daily_top10


def run_short_holding_research(
    feature_csv: Path,
    price_csv: Path,
    output: Path,
    score: str = "score",
    cost_rate: float = 0.003,
    use_rules: bool = False,
    periods_csv: Path | None = None,
    calendar_csv: Path | None = None,
) -> Path:
    """Publish fixed-horizon execution proxies, groups and prespecified sensitivities.

    Args:
        feature_csv: Caller-defined historical pool and point-in-time scores/factors.
        price_csv: Full-market CSV with adjustment, limit and suspension evidence.
        output: Destination within the current project's outputs directory.
        score: Supplied score column used when use_rules is False.
        cost_rate: Baseline approximate round-trip friction; default 30 basis points.
        use_rules: Use the three registered rules and fixed random reference.
        calendar_csv: Optional explicit market calendar from repository export.
        periods_csv: Optional explicitly frozen period/start_date/end_date ranges.
            All horizons share the T+4 boundary exclusion; no dates are inferred.

    Returns:
        Resolved output directory containing staged CSV/JSON reports. All three
        horizons and groups are retained; no best horizon or model is selected.
        Input evidence and historical pool eligibility remain caller responsibilities.

    Raises:
        ValueError: Invalid research contract, duplicates or output location.
        OSError: Input/output failure.
    """
    output = output.resolve()
    if not output.is_relative_to(Path("outputs").resolve()):
        raise ValueError("research output must be inside outputs")
    names = ["selected.csv", "parameters.json", "groups.csv", "uncertainty.json", "excluded.csv"]
    names += [f"trades_{days}d.csv" for days in (1, 2, 3)]
    names += ["summary.json"]
    if any(
        path.resolve() in {output / name for name in names} for path in (feature_csv, price_csv)
    ):
        raise ValueError("research output must not overwrite inputs")
    features = pd.read_csv(feature_csv, dtype={"signal_date": "string", "ts_code": "string"})
    prices = pd.read_csv(price_csv, dtype={"trade_date": "string", "ts_code": "string"})
    trading_dates = None
    if calendar_csv is not None:
        calendar_frame = pd.read_csv(calendar_csv, dtype="string")
        trading_dates = pd.DatetimeIndex(
            pd.to_datetime(calendar_frame["trade_date"], format="mixed")
        )
        if (
            trading_dates.hasnans
            or trading_dates.has_duplicates
            or not trading_dates.is_monotonic_increasing
        ):
            raise ValueError("calendar dates must be valid, unique and increasing")
    selections = (
        select_research_rules(features)
        if use_rules
        else {"supplied_score": select_daily_top10(features, score)}
    )
    selected = pd.concat(
        [frame.assign(method=name) for name, frame in selections.items()], ignore_index=True
    )
    excluded = selected.iloc[:0].copy()
    if periods_csv is not None:
        if periods_csv.resolve() in {output / name for name in names}:
            raise ValueError("research output must not overwrite inputs")
        selected, excluded = isolate_research_periods(selected, prices, periods_csv, trading_dates)
    else:
        selected["period"] = "unpartitioned"
    keys = ["signal_date", "ts_code"]
    unique = selected[keys].drop_duplicates().assign(rank=1)
    reports = {}
    grouped = []
    primary = {}
    by_horizon = {}
    for days in (1, 2, 3):
        evaluated = evaluate_short_holding(
            unique, prices, days, cost_rate, trading_dates=trading_dates
        ).drop(columns="rank")
        events = selected[[*keys, "rank", "method", "period"]].merge(
            evaluated, on=keys, how="left", validate="many_to_one"
        )
        by_horizon[days] = events
        for method in selections:
            part = events.loc[events["method"].eq(method)]
            key = f"{method}_{days}d" if use_rules else f"{days}d"
            reports[key] = summarize_events(part)
            primary[(method, days)] = part
            for cost in sorted({0.001, cost_rate, 0.005}):
                scenario = part.copy()
                net = net_after_costs(1 + scenario["gross_return"], cost)
                scenario["book_net_return"] = net
                scenario["net_return"] = net.where(scenario["status"].eq("completed"))
                scenario["is_win"] = (
                    (scenario["net_return"] > 0)
                    .astype("boolean")
                    .where(scenario["net_return"].notna())
                )
                grouped.append(
                    summarize_groups(scenario).assign(
                        method=method, holding_days=days, cost_rate=cost, entry_premium=0.0
                    )
                )
        for premium in (0.0025, 0.005):
            stressed = evaluate_short_holding(
                unique, prices, days, cost_rate, premium, trading_dates
            ).drop(columns="rank")
            stressed = selected[[*keys, "rank", "method", "period"]].merge(
                stressed, on=keys, how="left", validate="many_to_one"
            )
            for method in selections:
                part = stressed.loc[stressed["method"].eq(method)]
                grouped.append(
                    summarize_groups(part).assign(
                        method=method, holding_days=days, cost_rate=cost_rate, entry_premium=premium
                    )
                )
    uncertainty = {}
    if use_rules and not selected.empty:
        dates = _normalize_keys(prices, "trade_date")["trade_date"]
        calendar = pd.DatetimeIndex(
            sorted(
                dates[
                    dates.between(selected.signal_date.min(), selected.signal_date.max())
                ].unique()
            )
        )
        if trading_dates is not None:
            calendar = trading_dates
        for period in selected["period"].unique():
            reference = primary[("random", 2)]
            reference = reference.loc[reference["rank"].le(5) & reference["period"].eq(period)]
            period_dates = selected.loc[selected["period"].eq(period), "signal_date"]
            period_calendar = calendar[
                (calendar >= period_dates.min()) & (calendar <= period_dates.max())
            ]
            for method in selections:
                if method != "random":
                    part = primary[(method, 2)]
                    part = part.loc[part["rank"].le(5) & part["period"].eq(period)]
                    uncertainty[f"{period}:{method}"] = paired_block_intervals(
                        part, reference, period_calendar
                    )
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix=".pending-") as temporary:
        staging = Path(temporary)
        selected.to_csv(staging / "selected.csv", index=False)
        excluded.to_csv(staging / "excluded.csv", index=False)
        for days, events in by_horizon.items():
            events.to_csv(staging / f"trades_{days}d.csv", index=False)
        pd.concat(grouped, ignore_index=True).to_csv(staging / "groups.csv", index=False)
        pd.DataFrame(reports).to_json(staging / "summary.json", indent=2)
        pd.Series(uncertainty).to_json(staging / "uncertainty.json", indent=2)
        pd.Series(
            {
                "score": score,
                "methods": list(selections),
                "primary_holding_days": 2,
                "cost_rate": cost_rate,
                "cost_scenarios": sorted({0.001, cost_rate, 0.005}),
                "fee_per_side": cost_rate / 3,
                "slippage_per_side": cost_rate / 6,
                "entry_premiums": [0, 0.0025, 0.005],
                "random_seed": 20260915,
                "entry": "T+1 open",
                "exit": "T+1+holding_days close",
                "calendar": str(calendar_csv)
                if calendar_csv is not None
                else "union of price CSV trade dates",
                "interpretation": "adjusted event execution proxy; no portfolio simulation",
                "periods": str(periods_csv)
                if periods_csv
                else "unpartitioned; no independent period claim",
            }
        ).to_json(staging / "parameters.json", indent=2)
        for name in names:
            (staging / name).replace(output / name)
    return output


def isolate_research_periods(
    selected: pd.DataFrame,
    prices: pd.DataFrame,
    periods_csv: Path,
    trading_dates: pd.DatetimeIndex | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Isolate all horizons using the latest scheduled T+4 exit and explicit ranges.

    Args:
        selected: Fixed method/date/security/rank selections.
        prices: Full-market trading-date coverage.
        trading_dates: Explicit market sessions when supplied.
        periods_csv: period/start_date/end_date CSV, with disjoint inclusive ranges.

    Returns:
        Included and separately retained excluded rows; boundary exclusions depend
        only on the calendar and declared ranges, never on realized returns.

    Raises:
        ValueError: Period names or date ranges are missing, invalid or overlapping.
    """
    periods = pd.read_csv(periods_csv, dtype="string")
    required = {"period", "start_date", "end_date"}
    if not required.issubset(periods.columns) or periods.empty:
        raise ValueError("periods require period, start_date and end_date")
    for column in ("start_date", "end_date"):
        periods[column] = pd.to_datetime(periods[column], format="mixed", errors="coerce")
    periods = periods.sort_values("start_date")
    if (
        periods[list(required)].isna().any().any()
        or periods["period"].duplicated().any()
        or periods["start_date"].gt(periods["end_date"]).any()
        or periods["start_date"].le(periods["end_date"].shift()).any()
    ):
        raise ValueError("periods must be named, valid and nonoverlapping")
    calendar = pd.Series(
        sorted(_normalize_keys(prices, "trade_date")["trade_date"].unique())
        if trading_dates is None
        else trading_dates,
        dtype="datetime64[ns]",
    )
    mapping = pd.DataFrame({"signal_date": calendar, "latest_exit_date": calendar.shift(-4)})
    data = selected.merge(mapping, on="signal_date", how="left", validate="many_to_one")
    data["period"] = "outside_periods"
    data["exclusion_reason"] = "outside_periods"
    for row in periods.itertuples(index=False):
        in_period = data["signal_date"].between(row.start_date, row.end_date)
        data.loc[in_period, "period"] = row.period
        data.loc[in_period, "exclusion_reason"] = "boundary_or_unknown_exit"
        eligible = in_period & data["latest_exit_date"].le(row.end_date)
        data.loc[eligible, "exclusion_reason"] = ""
    included = data["exclusion_reason"].eq("")
    return data.loc[included].copy(), data.loc[~included].copy()
