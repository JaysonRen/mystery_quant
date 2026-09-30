"""Pure fixed-rule negative control for the surge peer study."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from typing import Literal, cast

import numpy as np
import pandas as pd

from mystery_quant.factors.surge_features import Revision, SurgeFeatureResult
from mystery_quant.strategies.surge_policy import SCENARIOS

Recipe = Literal["shape_only", "peer_diffusion"]
_FEATURES = (
    "signal_date",
    "ts_code",
    "board",
    "r1",
    "r5",
    "distance_ma20",
    "distance_high20",
    "range_ratio",
    "close_location",
    "peer_r3",
    "peer_breadth",
    "peer_acceleration",
    "peer_amount_ratio",
    "peer_minus_self",
    "peer_weight_mean",
)
_RAW = {
    "daily": ("trade_date", "ts_code", "close", "high", "amount"),
    "adj_factor": ("trade_date", "ts_code", "adj_factor"),
    "stock_limit": ("trade_date", "ts_code", "up_limit", "down_limit"),
    "status": ("trade_date", "ts_code", "st_status", "suspend_status"),
}
_CANDIDATE_COLUMNS = (
    "signal_date",
    "ts_code",
    "recipe",
    "rank",
    "score",
    "pattern_tag",
    "shape_score",
    "full_score",
    "signal_adj_factor",
    "calculation_revision",
)
_FUNNEL_COLUMNS = (
    "signal_date",
    "calculation_revision",
    "feature_rows",
    "eligible",
    "box",
    "repair",
    "pattern",
    "context",
    "shape_top5",
    "peer_top5",
)
_QUALIFICATION_COLUMNS = (
    "signal_date",
    "ts_code",
    "rule_status",
    "rule_reason",
    "is_box",
    "is_repair",
    "is_pattern",
    "pattern_reason",
    "is_context",
    "shape_score",
    "full_score",
)
_SUMMARY_COLUMNS = (
    "recipe",
    "rank_group",
    "cost_scenario",
    "calculation_revision",
    "signals",
    "resolved_count",
    "not_bought_count",
    "insufficient_lot_budget_count",
    "entry_unknown_count",
    "exit_unknown_count",
    "exit_blocked_count",
    "pending_count",
    "right_censored_count",
    "corporate_action_unknown_count",
    "label_missing_count",
    "unpaired_resolved_count",
    "other_status_count",
    "mean_net_return",
)


@dataclass(frozen=True)
class SurgeRuleFreeze:
    """Frozen rankings, daily funnel, and per-stock rule evidence."""

    revision: Revision
    candidates: pd.DataFrame
    funnel: pd.DataFrame
    qualification: pd.DataFrame

    def label_candidates(self) -> pd.DataFrame:
        """Return unique signal/code rows accepted by the event label builder."""
        return (
            self.candidates.sort_values(["signal_date", "rank", "ts_code"])
            .drop_duplicates(["signal_date", "ts_code"])[
                ["signal_date", "ts_code", "rank", "signal_adj_factor"]
            ]
            .reset_index(drop=True)
        )


@dataclass(frozen=True)
class SurgeRuleSummary:
    """Scenario events linked to frozen ranks and status-complete aggregates."""

    linked_events: pd.DataFrame
    metrics: pd.DataFrame


def _source_frame(frame: pd.DataFrame, fields: tuple[str, ...], name: str) -> pd.DataFrame:
    if not set(fields).issubset(frame.columns):
        raise ValueError(f"{name} columns are incomplete")
    result = frame.loc[:, list(fields)].copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"]).dt.date
    if result.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError(f"duplicate {name} natural key")
    return result


def _finite(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    return values.where(np.isfinite(values))


def _rank(values: pd.Series, mask: pd.Series) -> pd.Series:
    return values.where(mask).rank(method="average", pct=True)


def freeze_surge_rule_candidates(
    feature_result: SurgeFeatureResult,
    raw_frames: Mapping[str, pd.DataFrame],
    calendar: Sequence[date],
    signal_dates: Sequence[date],
    revision: Revision = "calculation_revision",
) -> SurgeRuleFreeze:
    """Freeze fixed box/repair rule rankings using T-known evidence only.

    Args:
        feature_result: Task-three features, quality, and calculation identity.
        raw_frames: Daily, adjustment, limit, and normalized status frames.
        calendar: Complete ordered market sessions through each signal date.
        signal_dates: Explicit sessions to freeze; no window is selected here.
        revision: Literal prototype or separately identified calculation revision.

    Returns:
        Frozen Top5 rows, daily funnel, and per-stock qualification evidence.
    """
    if revision not in ("literal", "calculation_revision"):
        raise ValueError("unsupported surge calculation revision")
    if feature_result.revision != revision:
        raise ValueError("feature and rule calculation revisions differ")
    features = feature_result.features
    feature_quality = feature_result.feature_quality
    if any(left >= right for left, right in pairwise(calendar)):
        raise ValueError("calendar must be strictly increasing")
    selected_dates = tuple(sorted(set(signal_dates)))
    if not set(selected_dates).issubset(calendar):
        raise ValueError("signal date is absent from market calendar")
    if not set(_FEATURES).issubset(features.columns):
        raise ValueError("surge feature columns are incomplete")
    if not {"signal_date", "ts_code", "feature_name", "valid_peer_count"}.issubset(
        feature_quality.columns
    ):
        raise ValueError("feature quality columns are incomplete")
    if features.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("duplicate surge feature natural key")
    if feature_quality.duplicated(["signal_date", "ts_code", "feature_name"]).any():
        raise ValueError("duplicate feature quality natural key")
    sources = {
        name: _source_frame(raw_frames[name], fields, name)
        for name, fields in _RAW.items()
        if name in raw_frames
    }
    if set(sources) != set(_RAW):
        raise ValueError("surge rule source frames are incomplete")
    if not selected_dates:
        return SurgeRuleFreeze(
            revision,
            pd.DataFrame(columns=list(_CANDIDATE_COLUMNS)),
            pd.DataFrame(columns=list(_FUNNEL_COLUMNS)),
            pd.DataFrame(columns=list(_QUALIFICATION_COLUMNS)),
        )
    dates = tuple(day for day in calendar if day <= selected_dates[-1])
    codes = sorted(features["ts_code"].astype(str).unique())
    daily = sources["daily"].merge(sources["adj_factor"], on=["trade_date", "ts_code"], how="left")
    daily = daily.merge(sources["stock_limit"], on=["trade_date", "ts_code"], how="left")
    daily = daily.merge(sources["status"], on=["trade_date", "ts_code"], how="left")
    daily["adjusted_close"] = _finite(daily["close"]) * _finite(daily["adj_factor"])
    daily["adjusted_high"] = _finite(daily["high"]) * _finite(daily["adj_factor"])
    daily.loc[_finite(daily["adj_factor"]).le(0), ["adjusted_close", "adjusted_high"]] = np.nan

    def wide(field: str) -> pd.DataFrame:
        return daily.pivot(index="trade_date", columns="ts_code", values=field).reindex(
            index=dates, columns=codes
        )

    adjusted_close = wide("adjusted_close")
    adjusted_high = wide("adjusted_high")
    r3_prev = (
        adjusted_close.shift(1).div(adjusted_close.shift(4).where(adjusted_close.shift(4).gt(0)))
        - 1
    )
    amount20 = (wide("amount") * 1000).rolling(20, min_periods=20).median()
    current = features.loc[features["signal_date"].isin(selected_dates)].reindex(
        columns=[*_FEATURES, "eligibility_reason"]
    )
    peer_quality = feature_quality.loc[
        feature_quality["feature_name"].eq("peer_r3"),
        ["signal_date", "ts_code", "valid_peer_count"],
    ]
    current = current.merge(
        peer_quality, on=["signal_date", "ts_code"], how="left", validate="one_to_one"
    )
    observations = []
    for field in (
        "close",
        "amount",
        "up_limit",
        "down_limit",
        "adj_factor",
        "st_status",
        "suspend_status",
    ):
        observations.append(
            daily.loc[
                daily["trade_date"].isin(selected_dates), ["trade_date", "ts_code", field]
            ].rename(columns={"trade_date": "signal_date"})
        )
    for observed in observations:
        current = current.merge(
            observed, on=["signal_date", "ts_code"], how="left", validate="one_to_one"
        )
    for field, matrix in (
        ("amount20", amount20),
        ("r3_prev", r3_prev),
        ("adjusted_close", adjusted_close),
        ("adjusted_high_prev", adjusted_high.shift(1)),
    ):
        values = (
            cast(pd.Series, matrix.loc[list(selected_dates)].stack())
            .rename(field)
            .rename_axis(["signal_date", "ts_code"])
        )
        current = current.merge(
            values.reset_index(), on=["signal_date", "ts_code"], how="left", validate="one_to_one"
        )
    numeric_fields = (
        "board",
        "r1",
        "r5",
        "distance_ma20",
        "distance_high20",
        "range_ratio",
        "close_location",
        "peer_r3",
        "peer_breadth",
        "peer_acceleration",
        "peer_amount_ratio",
        "peer_minus_self",
        "peer_weight_mean",
        "valid_peer_count",
        "close",
        "amount",
        "up_limit",
        "down_limit",
        "adj_factor",
        "amount20",
        "r3_prev",
        "adjusted_close",
        "adjusted_high_prev",
    )
    for field in numeric_fields:
        current[field] = _finite(current[field])
    current["amount"] *= 1000
    tick = 0.005 if revision == "literal" else 0.01
    hot = current["board"].map({0: 0.08, 1: 0.12, 2: 0.12})
    gain = current["board"].map({0: 0.04, 1: 0.06, 2: 0.06})
    box_low = current["board"].map({0: 0.95, 1: 0.92, 2: 0.92})
    box_high = current["board"].map({0: 1.02, 1: 1.03, 2: 1.03})
    repair_low = current["board"].map({0: -0.25, 1: -0.35, 2: -0.35})
    repair_high = current["board"].map({0: -0.08, 1: -0.12, 2: -0.12})
    current["rule_reason"] = current["eligibility_reason"].where(
        current["eligibility_reason"].isin(("input_invalid", "input_unknown")), ""
    )
    # 顺序只决定单个主原因；缺失与已知不合格始终分开记录。
    checks = (
        (current["board"].isna() | ~current["board"].isin([0, 1, 2]), "board_unknown"),
        (current["peer_weight_mean"].isna(), "graph_node_unknown"),
        (current["valid_peer_count"].isna(), "peer_count_unknown"),
        (current["valid_peer_count"].lt(10), "peer_count_below_floor"),
        (current["close"].isna(), "close_unknown"),
        (current["close"].lt(3), "close_below_floor"),
        (current["amount20"].isna(), "amount20_unknown"),
        (current["amount20"].lt(50_000_000), "amount20_below_floor"),
        (current["amount"].isna(), "amount_unknown"),
        (current["amount"].lt(20_000_000), "amount_below_floor"),
        (
            current["st_status"].isna()
            | current["suspend_status"].isna()
            | current["st_status"].eq("unknown")
            | current["suspend_status"].eq("unknown"),
            "risk_status_unknown",
        ),
        (
            current["st_status"].ne("not_marked") | current["suspend_status"].ne("not_marked"),
            "risk_status_marked",
        ),
        (current["up_limit"].isna(), "up_limit_unknown"),
        (current["down_limit"].isna(), "down_limit_unknown"),
        (current["close"].ge(current["up_limit"] - tick), "at_up_limit"),
        (current["adj_factor"].isna() | current["adj_factor"].le(0), "adjustment_unknown"),
        (
            current["r1"].isna() | current["r5"].isna() | current["distance_ma20"].isna(),
            "nonchase_input_unknown",
        ),
        (current["r1"].lt(0) | current["r1"].gt(gain), "r1_outside_rule_range"),
        (current["r5"].gt(hot) | current["distance_ma20"].gt(hot), "hot_or_above_ma20"),
    )
    for mask, reason in checks:
        current.loc[current["rule_reason"].eq("") & mask.fillna(False), "rule_reason"] = reason
    current["rule_status"] = np.where(
        current["rule_reason"].eq(""),
        "eligible",
        np.where(current["rule_reason"].str.contains("unknown"), "unknown", "ineligible"),
    )
    eligible = current["rule_status"].eq("eligible")
    d20 = current["distance_high20"]
    current["is_box"] = (
        (1 + d20).ge(box_low)
        & (1 + d20).le(box_high)
        & current["range_ratio"].le(1)
        & current["close_location"].ge(0.6)
    )
    current["is_repair"] = (
        d20.ge(repair_low)
        & d20.le(repair_high)
        & current["r3_prev"].lt(0)
        & current["adjusted_close"].gt(current["adjusted_high_prev"])
        & current["close_location"].ge(0.6)
    )
    current["is_pattern"] = eligible & (current["is_box"] | current["is_repair"])
    pattern_unknown = (
        current[
            [
                "distance_high20",
                "range_ratio",
                "close_location",
                "r3_prev",
                "adjusted_close",
                "adjusted_high_prev",
            ]
        ]
        .isna()
        .any(axis=1)
    )
    current["pattern_reason"] = np.where(
        current["is_pattern"],
        "",
        np.where(
            ~eligible,
            "base_rule_unavailable",
            np.where(pattern_unknown, "pattern_input_unknown", "pattern_not_matched"),
        ),
    )
    current["is_context"] = (
        current["is_pattern"] & current["peer_r3"].gt(0) & current["peer_breadth"].ge(0.55)
    )
    current["pattern_tag"] = np.select(
        [current["is_box"], current["is_repair"]], ["box", "repair"], default=""
    )
    for indices in current.groupby("signal_date", sort=False).groups.values():
        group = current.loc[indices]
        pattern = group["is_pattern"]
        shape = 0.5 * _rank(group["close_location"], pattern) + 0.5 * _rank(
            -group["range_ratio"], pattern
        )
        full = (
            0.30 * _rank(group["peer_acceleration"], pattern)
            + 0.25 * _rank(group["peer_breadth"], pattern)
            + 0.15 * _rank(group["peer_amount_ratio"], pattern)
            + 0.15 * _rank(group["peer_minus_self"], pattern)
            + 0.15 * shape
        )
        current.loc[indices, "shape_score"] = shape
        current.loc[indices, "full_score"] = full
    ranked = []
    funnel = []
    for day in selected_dates:
        group = current.loc[current["signal_date"].eq(day)]
        counts: dict[str, object] = {
            "signal_date": day,
            "calculation_revision": revision,
            "feature_rows": len(group),
            "eligible": int(group["rule_status"].eq("eligible").sum()),
            "box": int((group["rule_status"].eq("eligible") & group["is_box"]).sum()),
            "repair": int((group["rule_status"].eq("eligible") & group["is_repair"]).sum()),
            "pattern": int(group["is_pattern"].sum()),
            "context": int(group["is_context"].sum()),
        }
        for recipe, mask_column, score_column, count_column in (
            ("shape_only", "is_pattern", "shape_score", "shape_top5"),
            ("peer_diffusion", "is_context", "full_score", "peer_top5"),
        ):
            pool = group.loc[group[mask_column]].copy()
            if revision != "literal":
                pool = pool.loc[pool[score_column].notna()]
            picks = pool.sort_values(
                [score_column, "ts_code"],
                ascending=[False, True],
                na_position="last",
                kind="stable",
            ).head(5)
            counts[count_column] = len(picks)
            for rank, row in enumerate(picks.itertuples(index=False), start=1):
                ranked.append(
                    (
                        day,
                        row.ts_code,
                        recipe,
                        rank,
                        getattr(row, score_column),
                        row.pattern_tag,
                        row.shape_score,
                        row.full_score,
                        row.adj_factor,
                        revision,
                    )
                )
        funnel.append(counts)
    return SurgeRuleFreeze(
        revision,
        pd.DataFrame(ranked, columns=list(_CANDIDATE_COLUMNS)),
        pd.DataFrame(funnel, columns=list(_FUNNEL_COLUMNS)),
        current[list(_QUALIFICATION_COLUMNS)]
        .sort_values(["signal_date", "ts_code"])
        .reset_index(drop=True),
    )


def summarize_surge_rule_probe(frozen: SurgeRuleFreeze, events: pd.DataFrame) -> SurgeRuleSummary:
    """Join scenario labels to frozen ranks and count every outcome state.

    Args:
        frozen: Rule rankings fixed before any forward event is observed.
        events: Task-two scenario labels for unique signal/code candidates.

    Returns:
        Joined event rows and Top1/Top5 scenario aggregates.
    """
    required = {
        "signal_date",
        "ts_code",
        "calculation_revision",
        "cost_scenario",
        "entry_status",
        "exit_status",
        "net_return",
    }
    if not required.issubset(events.columns):
        raise ValueError("surge event columns are incomplete")
    if events.duplicated(["signal_date", "ts_code", "cost_scenario"]).any():
        raise ValueError("duplicate surge scenario event")
    scenario_names = tuple(f"{scenario}bp" for scenario in SCENARIOS)
    if not set(events["cost_scenario"]).issubset(scenario_names):
        raise ValueError("unsupported surge cost scenario")
    if not events.empty and set(events["calculation_revision"]) != {frozen.revision}:
        raise ValueError("rule and event calculation revisions differ")
    scenarios = pd.DataFrame({"cost_scenario": scenario_names})
    candidates = (
        frozen.candidates.assign(_join_key=1)
        .merge(scenarios.assign(_join_key=1), on="_join_key")
        .drop(columns="_join_key")
    )
    linked = candidates.merge(
        events.drop(columns="rank", errors="ignore"),
        on=["signal_date", "ts_code", "cost_scenario", "calculation_revision"],
        how="left",
        validate="many_to_one",
        indicator=True,
    )
    linked["net_return"] = _finite(linked["net_return"])
    linked["outcome"] = "other_status"
    linked.loc[linked["_merge"].eq("left_only"), "outcome"] = "label_missing"
    linked.loc[linked["exit_status"].eq("pending_label"), "outcome"] = "pending"
    linked.loc[linked["exit_status"].eq("right_censored"), "outcome"] = "right_censored"
    linked.loc[linked["exit_status"].eq("corporate_action_unknown"), "outcome"] = (
        "corporate_action_unknown"
    )
    linked.loc[linked["exit_status"].eq("exit_limit_blocked"), "outcome"] = "exit_blocked"
    linked.loc[linked["exit_status"].eq("exit_unknown"), "outcome"] = "exit_unknown"
    linked.loc[linked["exit_status"].eq("entry_unknown"), "outcome"] = "entry_unknown"
    linked.loc[linked["entry_status"].eq("not_bought"), "outcome"] = "not_bought"
    linked.loc[linked["entry_status"].eq("insufficient_lot_budget"), "outcome"] = (
        "insufficient_lot_budget"
    )
    linked.loc[
        linked["exit_status"].eq("resolved_proxy") & linked["net_return"].notna(), "outcome"
    ] = "resolved"
    if frozen.revision == "literal":
        resolved_pairs = (
            events.loc[
                events["exit_status"].eq("resolved_proxy") & _finite(events["net_return"]).notna()
            ]
            .groupby(["signal_date", "ts_code"])["cost_scenario"]
            .nunique()
        )
        common_keys = set(resolved_pairs.index[resolved_pairs.eq(len(SCENARIOS))])
        is_common = pd.Series(
            list(zip(linked["signal_date"], linked["ts_code"], strict=True)), index=linked.index
        ).isin(common_keys)
        linked.loc[linked["outcome"].eq("resolved") & ~is_common, "outcome"] = "unpaired_resolved"
    linked = linked.drop(columns="_merge")
    summaries = []
    for recipe in ("shape_only", "peer_diffusion"):
        for rank_group in ("Top1", "Top5"):
            for scenario in scenario_names:
                subset = linked.loc[
                    linked["recipe"].eq(recipe)
                    & linked["cost_scenario"].eq(scenario)
                    & (linked["rank"].eq(1) if rank_group == "Top1" else True)
                ]
                resolved = subset.loc[subset["outcome"].eq("resolved"), "net_return"]
                summaries.append(
                    (
                        recipe,
                        rank_group,
                        scenario,
                        frozen.revision,
                        len(subset),
                        len(resolved),
                        int(subset["outcome"].eq("not_bought").sum()),
                        int(subset["outcome"].eq("insufficient_lot_budget").sum()),
                        int(subset["outcome"].eq("entry_unknown").sum()),
                        int(subset["outcome"].eq("exit_unknown").sum()),
                        int(subset["outcome"].eq("exit_blocked").sum()),
                        int(subset["outcome"].eq("pending").sum()),
                        int(subset["outcome"].eq("right_censored").sum()),
                        int(subset["outcome"].eq("corporate_action_unknown").sum()),
                        int(subset["outcome"].eq("label_missing").sum()),
                        int(subset["outcome"].eq("unpaired_resolved").sum()),
                        int(subset["outcome"].eq("other_status").sum()),
                        float(resolved.mean()) if len(resolved) else np.nan,
                    )
                )
    return SurgeRuleSummary(linked, pd.DataFrame(summaries, columns=list(_SUMMARY_COLUMNS)))
